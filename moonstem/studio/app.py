"""Open the Moonstem Studio window: `python -m moonstem studio [--snapshot out.html] [--universe U] [--query Q]`."""
from __future__ import annotations

import sys
from pathlib import Path

from .api import StudioApi, snapshot_html

WEB = Path(__file__).parent / "web"


def code_stamp() -> str:
    """Changes whenever a file of the page changes (size or time)."""
    import hashlib
    h = hashlib.sha1()
    for f in sorted(WEB.glob("*.*")):
        st = f.stat()
        h.update(f"{f.name}:{st.st_size}:{st.st_mtime_ns}".encode())
    return h.hexdigest()[:10]


def page_url() -> str:
    # The window's browser (WebView2) caches pages. A new ?v= after each update means a fresh copy.
    return f"{WEB / 'index.html'}?v={code_stamp()}"


def open_window(api, title: str = "Moonstem Studio"):
    """Create the Studio window with its fixes (copy/paste, icon). Used by the app and by tests."""
    import webview
    # text_select: pywebview blocks selecting text by default, which also blocks copying it
    window = webview.create_window(title, url=page_url(), js_api=api, text_select=True,
                                   width=1440, height=900, min_size=(1100, 700), background_color="#0b0c0e")
    def use_icon():
        # pywebview on Windows is a WinForms window: give it Moonstem's icon instead of Python's
        try:
            from ..shortcut import icon_path, write_icon
            ico = icon_path() if icon_path().exists() else write_icon(icon_path())
            from System.Drawing import Icon  # pythonnet, which pywebview already uses on Windows
            window.native.Icon = Icon(str(ico))
        except Exception:
            pass                             # just cosmetic
    window.events.shown += use_icon

    def editing_menu():
        # pywebview turns off the right-click menu (Cut / Copy / Paste) unless in debug mode. Turn it
        # back on. WebView2 settings may only be changed on the window's own (UI) thread: Invoke runs it there.
        try:
            from System import Action
            form = window.native
            def enable():
                form.browser.webview.CoreWebView2.Settings.AreDefaultContextMenusEnabled = True
            form.Invoke(Action(enable))
        except Exception:
            pass                             # older pywebview / not Windows: keyboard shortcuts still work
    window.events.loaded += editing_menu
    return window


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = list(argv)

    def opt(name, default=None):
        if name in args:
            i = args.index(name)
            val = args[i + 1] if i + 1 < len(args) else default
            del args[i:i + 2]
            return val
        return default

    snapshot, universe, query = opt("--snapshot"), opt("--universe", "real"), opt("--query")
    if snapshot:
        out = snapshot_html(None, universe, snapshot, query)
        print(f"✓ snapshot: {out}")
        return 0
    from ..db import leave_caller_folder
    leave_caller_folder()               # the window stays open: don't lock the folder it was started from
    try:
        import webview
    except ImportError:
        print("Moonstem Studio needs pywebview: pip install -e \".[studio]\"")
        return 1
    api = StudioApi()
    import threading
    # warm up the meaning model and caches while the window opens, so the first search is fast
    # Load the model BEFORE taking the bridge lock (recall holds it), so the map's first draw doesn't wait.
    from .. import semantic as _semantic

    def warm():
        try:
            _semantic.get_embedder()
        except Exception:
            pass
        api.recall("warm up", "real")
    threading.Thread(target=warm, daemon=True).start()
    open_window(api)
    try:
        webview.start(private_mode=False)
    finally:
        api.close()
    return 0
