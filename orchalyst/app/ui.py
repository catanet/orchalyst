"""Full-screen terminal loop. Independent checks run off the input thread."""

import asyncio
from concurrent.futures import Future
from threading import Thread

from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from ..core import Issue
from ..text import clean
from .display import frame
from .screens import Page, home, open_page
from .screens import DATA_ERRORS, SETUP_OUTPUT, Entry, SetupFailure, error_page


REFRESHABLE = {"projects", "reviews", "models", "setup", "restore", "backups", "preview", "toggle"}


async def read_page(item: Entry):
    result: Future[Page] = Future()

    def read():
        if result.set_running_or_notify_cancel():
            try:
                page = open_page(item)
            except BaseException as exc:
                result.set_exception(exc)
            else:
                result.set_result(page)

    # A dismissed read can finish in the background without delaying terminal exit.
    Thread(target=read, daemon=True).start()
    return await asyncio.wrap_future(result)


def run():
    stack = [home()]
    kb = KeyBindings()
    loading = ""
    writable = False
    pending: asyncio.Task[None] | None = None
    last_size = None

    def render():
        nonlocal last_size
        size = app.output.get_size()
        if size != last_size:
            for page in stack:
                page.offset = -1
                if page.reviewed_rows is not None:
                    page.reviewed_rows.clear()
                    page.review_offset = 0
            last_size = size
        return ANSI(frame(stack[-1], size.columns, size.rows, loading))

    @kb.add("up")
    @kb.add("down")
    @kb.add("j")
    @kb.add("k")
    @kb.add("pageup")
    @kb.add("pagedown")
    def move(event):
        if pending is not None:
            return
        page = stack[-1]
        key = event.key_sequence[0].key
        step = -1 if key in ("up", "k", "pageup") else 1
        if key in ("pageup", "pagedown"):
            distance = page.visible_rows * step
            if page.item_list and page.items:
                page.index = max(0, min(len(page.items) - 1, page.index + distance))
                page.offset = -1
            else:
                page.offset = max(0, page.offset + distance)
        elif page.items:
            page.index = (page.index + step) % len(page.items)
            page.offset = -1
        else:
            page.offset = max(0, page.offset + step)

    @kb.add("c-c")
    @kb.add("c-d")
    @kb.add("q")
    @kb.add("Q")
    def quit_app(event):
        nonlocal loading
        if not writable:
            if pending is not None:
                loading = "Stopping…"
            event.app.exit()

    @kb.add("escape")
    @kb.add("backspace")
    def back(event):
        nonlocal loading, pending
        if pending is not None:
            if not writable and event.key_sequence[0].key == "escape":
                pending.cancel()
                pending = None
                loading = ""
        elif len(stack) > 1:
            stack.pop()

    @kb.add("c-r")
    def refresh(event):
        nonlocal pending
        source = stack[-1].source
        if pending is None and source is not None and source.action in REFRESHABLE:
            pending = event.app.create_background_task(load(event, source, replace=True))

    @kb.add("enter")
    def choose(event):
        nonlocal pending
        page = stack[-1]
        if pending is not None or not page.items:
            return
        if not page.can_open:
            page.offset = -1
            return
        item = page.items[page.index]
        if item.action == "apply":
            if event.app.output.get_size() != last_size:
                return
            if page.review_offset is not None:
                page.offset = page.review_offset
                return
        if item.action == "quit":
            event.app.exit()
            return
        if item.action == "home":
            stack[:] = [home()]
            return
        if item.action == "back":
            stack.pop()
            return
        pending = event.app.create_background_task(load(event, item))

    async def load(event, item, replace=False):
        nonlocal loading, writable, pending
        page = stack[-1]
        writable = item.action == "apply"
        loading = "Saving and verifying…" if writable else "Loading " + clean(item.title) + "…"
        event.app.invalidate()
        try:
            if writable:
                loop = asyncio.get_running_loop()

                def show_saving():
                    nonlocal loading
                    loading = "Saving and verifying…"
                    event.app.invalidate()

                if SETUP_OUTPUT.locked():
                    loading = "Waiting for the previous read…"
                    event.app.invalidate()
                next_page = await asyncio.to_thread(
                    open_page, item, on_apply_start=lambda: loop.call_soon_threadsafe(show_saving)
                )
            else:
                next_page = await read_page(item)
        except (Issue, SetupFailure, *DATA_ERRORS) as exc:
            next_page = error_page(exc, item)
        finally:
            if pending is asyncio.current_task():
                loading = ""
                writable = False
                pending = None
        if replace or item.action == "toggle":
            next_page.index = min(page.index, max(0, len(next_page.items) - 1))
            stack.pop()
        if item.action == "apply":
            stack[:] = [home()]
        next_page.source = item
        stack.append(next_page)
        event.app.invalidate()

    window = Window(FormattedTextControl(render, show_cursor=False), wrap_lines=False)
    app: Application[None] = Application(layout=Layout(window), key_bindings=kb, full_screen=True)
    app.ttimeoutlen = 0.15
    app.run()
    return 0
