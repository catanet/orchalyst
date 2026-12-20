"""Render the actual home screen for the README with a synthetic host."""

import io
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIQUE_ID = "orch"
LINE_CLIP = re.compile(
    r'<clipPath id="(?P<id>[\w-]+)-line-(?P<line>\d+)">\s*'
    r'<rect x="0" y="(?P<y>[\d.]+)" width="(?P<width>[\d.]+)" height="(?P<height>[\d.]+)"/>\s*'
    r"</clipPath>"
)


def add_missing_line_clips(svg, unique_id=UNIQUE_ID):
    """Define every row clip the text references.

    Rich's SVG export clips each text run to its row, but defines one clip fewer than the
    rows it references, so the last row points at a missing clip. Add it from the geometry
    of the clips Rich did write, formatted the way Rich formats them.
    """
    clips = [m for m in LINE_CLIP.finditer(svg) if m["id"] == unique_id]
    offsets = {int(m["line"]): float(m["y"]) for m in clips}
    referenced = {int(n) for n in re.findall(rf"url\(#{re.escape(unique_id)}-line-(\d+)\)", svg)}
    missing = sorted(referenced - offsets.keys())
    if missing:
        if not {0, 1} <= offsets.keys():
            raise ValueError("Cannot infer the row geometry from fewer than two clips")
        step = offsets[1] - offsets[0]
        last = clips[-1]
        added = "".join(
            f'\n<clipPath id="{unique_id}-line-{line}">\n'
            f'    <rect x="0" y="{format(offsets[0] + line * step, "g")}" '
            f'width="{last["width"]}" height="{last["height"]}"/>\n'
            "            </clipPath>"
            for line in missing
        )
        svg = svg[: last.end()] + added + svg[last.end() :]
    defined = set(re.findall(r'\bid="([^"]+)"', svg))
    undefined = sorted(set(re.findall(r"url\(#([^)]+)\)", svg)) - defined)
    if undefined:
        raise ValueError("SVG references undefined fragments: " + ", ".join(undefined))
    return svg


def render():
    """Return the home screen as SVG, using the app's own code and no daemon."""
    from orchalyst.app.launcher import load_vendor

    load_vendor()
    from rich.console import Console
    from rich.text import Text

    from orchalyst.app.display import frame
    from orchalyst.app.screens import home

    os.environ["WSL_DISTRO_NAME"] = "demo"
    os.environ.pop("NO_COLOR", None)
    view = frame(home(), 84, 14)
    out = Console(file=io.StringIO(), width=84, record=True, color_system="truecolor")
    out.print(Text.from_ansi(view), soft_wrap=True)
    svg = out.export_svg(title="orchalyst", unique_id=UNIQUE_ID)
    svg = re.sub(r"@font-face\s*\{[^}]*\}", "", svg)
    return add_missing_line_clips(svg)


def main():
    sys.path.insert(0, str(ROOT))
    svg = render()
    path = ROOT / ".github" / "assets" / "terminal.svg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg, encoding="utf-8")


if __name__ == "__main__":
    main()
