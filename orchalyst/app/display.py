"""Shape a terminal-sized Rich frame. Treat project metadata as literal text."""

import io
import os

from rich.console import Console
from rich.text import Text
from rich.theme import Theme

from .. import __version__
from ..text import clean
from .screens import Page, host_label

PALETTE = Theme(
    {
        "logo": "bold #ff5968 on #301a21",
        "bar": "bold #f6f1f3 on #301a21",
        "accent": "bold #ff7482",
        "strong": "bold",
        "muted": "#a1a1aa",
        "good": "#51d4aa",
        "warn": "#ffc578",
        "focus": "bold #ffffff on #87243a",
        "hint": "#fcdce2 on #87243a",
    }
)


def frame(page: Page, width: int, height: int, loading="") -> str:
    if height < 5 or width < 13:
        page.can_open = False
        page.visible_rows = 1
        return (loading or "Enlarge the terminal")[:max(1, width - 1)]
    width -= 1
    out = io.StringIO()
    console = Console(
        file=out,
        width=width,
        theme=PALETTE,
        force_terminal=True,
        highlight=False,
        color_system=None if "NO_COLOR" in os.environ else "truecolor",
    )

    def put(line: Text):
        line.truncate(width, overflow="ellipsis", pad=True)
        console.print(line, soft_wrap=True)

    label = Text("  ◆  ", "logo")
    label.append("orchalyst   ", "bar")
    label.append("v" + __version__ + "   /   " + clean(host_label()), "bar")
    label.append(" " * max(0, width - label.cell_len), "bar")
    put(label)
    put(Text("  " + clean(page.title), "strong"))
    body = []
    if height >= 12:
        body.append(Text(""))
    review_start = len(body)
    for msg, style in page.lines:
        row = Text(clean(msg), style=style)
        body.extend(Text("  ").append_text(part) for part in row.wrap(console, width - 2))
    review_end = len(body)
    if page.lines and page.items:
        body.append(Text(""))
    before = len(body)
    for i, entry in enumerate(page.items):
        chosen = i == page.index
        style = "focus" if chosen else "strong"
        row = Text("  › " if chosen else "    ", style)
        title = Text(clean(entry.title), style)
        if width >= 60:
            col = min(32, width // 2 - 2)
            title.truncate(col - 1, overflow="ellipsis", pad=True)
            row.append_text(title)
            row.append(" " + clean(entry.hint), "hint" if chosen else "muted")
        else:
            row.append_text(title)
        row.append(" " * max(0, width - row.cell_len), style)
        body.append(row)
    if page.items and width < 60:
        body.append(Text("  " + clean(page.items[page.index].hint), "muted"))
    size = height - 4
    page.visible_rows = size
    if page.offset < 0:
        page.offset = before + page.index - size + 1 if page.items else 0
    page.offset = max(0, min(page.offset, max(0, len(body) - size)))
    page.can_open = page.offset <= before + page.index < page.offset + size
    visible = body[page.offset : page.offset + size]
    if page.reviewed_rows is not None:
        review_rows = range(review_start, review_end)
        page.reviewed_rows.update(
            range(max(review_start, page.offset), min(review_end, page.offset + len(visible)))
        )
        page.review_offset = next((i for i in review_rows if i not in page.reviewed_rows), None)
    for line in visible:
        put(line)
    for _ in range(size - len(visible)):
        put(Text(""))
    more = page.offset > 0 or len(body) > size
    if loading:
        put(Text("  ◌  " + loading, "warn"))
    elif page.review_offset is not None:
        put(Text("  PgUp/PgDn to review before applying", "warn"))
    elif more:
        put(
            Text(
                f"  {page.offset + 1}–{page.offset + len(visible)} of {len(body)}  ·  PgUp / PgDn",
                "muted",
            )
        )
    else:
        put(Text(""))
    keys = (
        "  ↑↓ Move   Enter Open   Esc Back   q Quit"
        if page.items
        else "  ↑↓ Scroll   Esc Back   q Quit"
    )
    if width < 45:
        keys = "  ↑↓  Enter  Esc  q"
    put(Text(keys.ljust(width), "bar"))
    return out.getvalue().rstrip("\n")
