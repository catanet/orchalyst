"""Build a reproducible zipapp and a single-download shell installer, offline."""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "orchalyst"
ENTRY = b"from orchalyst.cli import main\nraise SystemExit(main())\n"


def version():
    for node in ast.parse((PACKAGE / "__init__.py").read_text(encoding="utf-8")).body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "__version__"
        ):
            value = ast.literal_eval(node.value)
            if isinstance(value, str) and re.fullmatch(
                r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value
            ):
                return value
    raise ValueError("Expected a numeric major.minor.patch version")


def inputs():
    yield ROOT / "LICENSE"
    for directory in (PACKAGE, PACKAGE / "app"):
        yield from sorted(directory.glob("*.py"))
    vendor = PACKAGE / "vendor"
    manifest = vendor / "VENDORED.json"
    yield manifest
    for dep in json.loads(manifest.read_text(encoding="utf-8")):
        mod = dep["module"]
        licenses = sorted((vendor / "LICENSES" / dep["name"]).glob("LICENSE*"))
        if not licenses or not (vendor / mod / "__init__.py").is_file():
            raise ValueError("Incomplete dependency: " + mod)
        yield from licenses
        yield (
            vendor
            / (dep["name"].replace("-", "_") + "-" + dep["version"] + ".dist-info")
            / "METADATA"
        )
        for p in sorted((vendor / mod).rglob("*")):
            if p.is_file() and (p.suffix in {".py", ".pyi"} or p.name in {"py.typed", "port.yaml"}):
                yield p


def archive():
    buf = io.BytesIO()
    buf.write(b"#!/usr/bin/env python3\n")
    with zipfile.ZipFile(buf, "w") as out:

        def add(name, data):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            out.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)

        add("__main__.py", ENTRY)
        for p in inputs():
            if p.resolve() != p or not p.is_relative_to(ROOT):
                raise ValueError("Refusing redirected release input")
            # importlib.metadata only discovers dist-info at the archive root.
            # Store vendor packages there, matching standard wheel installations.
            member = p.relative_to(ROOT).as_posix().removeprefix("orchalyst/vendor/")
            add(member, p.read_bytes())
    return buf.getvalue()


def build(dest: Path):
    dest = dest.resolve()
    if dest == ROOT or dest.is_relative_to(PACKAGE):
        raise ValueError("Build into dist/ or a separate directory to preserve the source files")
    app = archive()
    script = (ROOT / "install.sh").read_text(encoding="utf-8")
    replacements = {
        "@VERSION@": version(),
        "@DIGEST@": hashlib.sha256(app).hexdigest(),
        "@PAYLOAD@": base64.encodebytes(app).decode("ascii").rstrip(),
    }
    for key, value in replacements.items():
        if script.count(key) != 1:
            raise ValueError("Bad installer template: " + key)
        script = script.replace(key, value)
    dest.mkdir(parents=True, exist_ok=True)
    for name, data in [
        ("orchalyst.pyz", app),
        ("install.sh", script.encode()),
        ("orchalyst.cmd", (ROOT / "orchalyst.cmd").read_bytes()),
    ]:
        path = dest / name
        path.write_bytes(data)
        path.chmod(0o644 if name.endswith(".cmd") else 0o755)
        (dest / (name + ".sha256")).write_bytes(
            (hashlib.sha256(data).hexdigest() + "  " + name + "\n").encode()
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--tag", help="Require this version tag before building")
    args = parser.parse_args()
    if args.tag is not None and args.tag != "v" + version():
        parser.error("Expected v" + version())
    try:
        build(args.out)
    except ValueError as exc:
        parser.error(str(exc))
    print("Built orchalyst " + version() + " in " + str(args.out))


if __name__ == "__main__":
    main()
