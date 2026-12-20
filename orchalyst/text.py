"""Render untrusted labels as a single line of terminal text."""

import unicodedata


def clean(value):
    return "".join(
        c for c in str(value) if not unicodedata.category(c).startswith(("C", "Zl", "Zp"))
    )


def print_line(*parts, file=None):
    print(clean(" ".join(map(str, parts))), file=file)
