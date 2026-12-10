"""The app's own window on the PC, used by launch.pyw.

Three ways to show the page, tried in this order, each only when the one before cannot start:
  1. a window of our own (pywebview, drawn by Microsoft Edge WebView2, which ships with Windows 11);
  2. Microsoft Edge in app mode (a separate window with no tabs or address bar, its own profile folder);
  3. the default browser.

Also here: the one-window rule (a second start brings the open window to the front), the window's
remembered size and place (window.json in the data folder), and the start screen.

The server is a separate process: closing the window never stops it. Nothing in this file reads or writes
the collection.
"""
from __future__ import annotations

import ctypes
import html
import json
import os
import subprocess
import threading
import time
import webbrowser

TITLE = "Yu-Gi-Oh! Collection"
APP_ID = "YugiohCollection.App"      # Windows app id: own taskbar button; the shortcuts carry it too
STATE_FILE = "window.json"          # size, place, maximised
OPEN_FILE = "window-open.json"      # which window is open now (process id + window handle)
RELOAD_FILE = "window-reload"       # made by a second start that had to start the server again
DEFAULT_SIZE = (1400, 900)
MIN_SIZE = (640, 480)
BACKGROUND = "#0c0f1d"
MENU_KEEP = {"cut", "copy", "paste", "pasteAndMatchStyle", "selectAll", "undo", "redo"}

NAME_WINDOW = "the app window"
NAME_EDGE = "Microsoft Edge as an app window"
NAME_BROWSER = "the default browser"


class CannotStart(Exception):
    """This way of showing the page cannot start here; the next one is tried."""


class GiveUp(Exception):
    """Nothing more to try (the server did not start and the owner has been told)."""


# ------------------------------------------------------------------------------- remembered size and place

def load_state(data_dir) -> dict | None:
    """The saved window, or None when there is none or the file is damaged."""
    try:
        with open(os.path.join(str(data_dir), STATE_FILE), encoding="utf-8") as f:
            raw = json.load(f)
        state = {k: int(raw[k]) for k in ("x", "y", "width", "height")}
        state["maximized"] = bool(raw.get("maximized"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    if state["width"] < 100 or state["height"] < 100:
        return None
    return state


def save_state(data_dir, state: dict) -> bool:
    try:
        path = os.path.join(str(data_dir), STATE_FILE)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"x": int(state["x"]), "y": int(state["y"]), "width": int(state["width"]),
                       "height": int(state["height"]), "maximized": bool(state.get("maximized"))}, f)
        os.replace(tmp, path)
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _overlap(rect, screen) -> int:
    w = min(rect[2], screen[2]) - max(rect[0], screen[0])
    h = min(rect[3], screen[3]) - max(rect[1], screen[1])
    return w * h if w > 0 and h > 0 else 0


def place(saved: dict | None, screens: list, scale: float = 1.0) -> dict:
    """Where the window goes. `screens` are the usable areas (left, top, right, bottom), the main one first.

    A saved place is used when enough of it is still on a screen (a second monitor may be gone); it is made
    to fit that screen. Otherwise: 1400 x 900 (times the display scaling), or smaller to fit, in the middle
    of the main screen. Whether it was maximised is kept either way."""
    screens = [tuple(int(v) for v in s) for s in screens] or [(0, 0, 1280, 720)]
    maximized = bool(saved and saved.get("maximized"))
    if saved:
        rect = (saved["x"], saved["y"], saved["x"] + saved["width"], saved["y"] + saved["height"])
        best = max(screens, key=lambda s: _overlap(rect, s))
        seen = _overlap(rect, best)
        if seen >= 200 * 100 and seen * 4 >= saved["width"] * saved["height"]:
            sw, sh = best[2] - best[0], best[3] - best[1]
            width, height = min(saved["width"], sw + 16), min(saved["height"], sh + 16)
            x = min(max(saved["x"], best[0] - 8), best[2] + 8 - width)
            y = min(max(saved["y"], best[1]), best[3] + 8 - height)
            return {"x": x, "y": y, "width": width, "height": height, "maximized": maximized}
    main = screens[0]
    sw, sh = main[2] - main[0], main[3] - main[1]
    width = max(min(int(DEFAULT_SIZE[0] * scale), sw), min(MIN_SIZE[0], sw))
    height = max(min(int(DEFAULT_SIZE[1] * scale), sh), min(MIN_SIZE[1], sh))
    return {"x": main[0] + (sw - width) // 2, "y": main[1] + (sh - height) // 2,
            "width": width, "height": height, "maximized": maximized}


# ----------------------------------------------------------------------------------------- one window only

class _Win32:
    """The few Windows calls the one-window rule needs (tests pass a fake instead)."""

    def __init__(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel32.CreateMutexW.restype = ctypes.c_void_p
        self.kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        self.kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        for name in ("IsWindow", "IsIconic", "SetForegroundWindow", "BringWindowToTop", "IsWindowVisible"):
            getattr(self.user32, name).argtypes = [ctypes.c_void_p]
        self.user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        self.user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        self.user32.GetForegroundWindow.restype = ctypes.c_void_p
        self.user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]

    def claim(self, name):
        """(handle, True when we are the first to hold this name)."""
        ctypes.set_last_error(0)
        handle = self.kernel32.CreateMutexW(None, 0, name)
        return handle, bool(handle) and ctypes.get_last_error() != 183      # ERROR_ALREADY_EXISTS

    def release(self, handle):
        if handle:
            self.kernel32.CloseHandle(handle)

    def is_window(self, hwnd):
        return bool(self.user32.IsWindow(hwnd))

    def window_pid(self, hwnd):
        pid = ctypes.c_ulong(0)
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def to_front(self, hwnd):
        if self.user32.IsIconic(hwnd):
            self.user32.ShowWindow(hwnd, 9)                                  # SW_RESTORE
        self.user32.BringWindowToTop(hwnd)
        self.user32.SetForegroundWindow(hwnd)
        if self.user32.GetForegroundWindow() != hwnd:                        # Windows said no: flash it instead
            self.user32.FlashWindow(ctypes.c_void_p(hwnd), 1)
        return True

    def ask_to_close(self, hwnd):
        return bool(self.user32.PostMessageW(hwnd, 0x0010, None, None))      # WM_CLOSE

    def windows_of(self, pid):
        """Visible top-level windows with a title that belong to this process."""
        found = []
        kind = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

        def each(hwnd, _):
            if self.user32.IsWindowVisible(hwnd) and self.window_pid(hwnd) == pid \
                    and self.user32.GetWindowTextLengthW(hwnd) > 0:
                found.append(hwnd)
            return 1

        self.user32.EnumWindows(kind(each), None)
        return found


class OneWindow:
    """Only one app window per data folder and port.

    The process that owns the window holds a named lock and writes window-open.json (its process id and
    the window's handle). A second start reads that file and brings the window to the front."""

    def __init__(self, data_dir, port, win=None, name=None):
        self.path = os.path.join(str(data_dir), OPEN_FILE)
        self.reload_path = os.path.join(str(data_dir), RELOAD_FILE)
        self.name = name or "YugiohCollection-window-%d" % int(port)
        self.win = win or _Win32()
        self.handle = None

    def claim(self) -> bool:
        """True when no other window process holds the lock (we hold it now)."""
        self.handle, first = self.win.claim(self.name)
        if not first:
            self.win.release(self.handle)
            self.handle = None
        return first

    def release(self):
        self.win.release(self.handle)
        self.handle = None
        self.forget()

    def note(self, hwnd, pid=None):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"pid": int(pid or os.getpid()), "hwnd": int(hwnd)}, f)
        except OSError:
            pass

    def forget(self):
        for path in (self.path, self.reload_path):
            try:
                os.remove(path)
            except OSError:
                pass

    def other(self):
        """The open window's handle, or None (no file, or the window in it is gone)."""
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            pid, hwnd = int(raw["pid"]), int(raw["hwnd"])
        except (OSError, ValueError, TypeError, KeyError):
            return None
        if not self.win.is_window(hwnd) or self.win.window_pid(hwnd) != pid:
            return None
        return hwnd

    def bring_forward(self, wait=10.0, sleep=time.sleep) -> bool:
        """Bring the open window to the front. Waits a little: the other start may still be opening it."""
        end = time.monotonic() + wait
        while True:
            hwnd = self.other()
            if hwnd:
                self.win.to_front(hwnd)
                return True
            if time.monotonic() >= end:
                return False
            sleep(0.25)

    def ask_reload(self):
        """Tell the open window to load the page again (the server behind it was started again)."""
        try:
            with open(self.reload_path, "w", encoding="utf-8") as f:
                f.write("reload")
        except OSError:
            pass

    def ask_reload_if_open(self):
        if self.other():
            self.ask_reload()

    def take_reload(self) -> bool:
        try:
            os.remove(self.reload_path)
            return True
        except OSError:
            return False

    def close_other(self) -> bool:
        hwnd = self.other()
        return bool(hwnd) and self.win.ask_to_close(hwnd)


# ------------------------------------------------------------------------------------------ choosing a way

def open_first(ways, log) -> str | None:
    """Try each (name, way) in order; way(opened) calls opened() once the page is really showing, and raises
    CannotStart when it cannot be used here. One line goes to the log: which way was used and why the ones
    before it were not. -> the name used, or None."""
    reasons = []
    for name, way in ways:
        said = []

        def opened(name=name, said=said):
            if not said:
                said.append(1)
                log("window: opened in %s%s" % (name, (" (" + "; ".join(reasons) + ")") if reasons else ""))

        try:
            way(opened)
        except CannotStart as exc:
            reasons.append("%s could not start: %s" % (name, exc))
            continue
        except GiveUp:
            raise
        except Exception as exc:                                  # a broken way must not stop the next one
            reasons.append("%s could not start: %r" % (name, exc))
            continue
        opened()
        return name
    log("window: the page could not be opened (%s)" % "; ".join(reasons))
    return None


# ----------------------------------------------------------------------------------- 1. the pywebview window

def webview2_version(winreg=None) -> str | None:
    """The installed Microsoft Edge WebView2 version, or None. Without it pywebview would fall back to the
    old Internet Explorer engine, which cannot show the page, so we do not start it at all."""
    if winreg is None:
        import winreg
    key = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    places = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\%s" % key),
              (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\%s" % key),
              (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\%s" % key)]
    for root, path in places:
        try:
            with winreg.OpenKey(root, path) as k:
                version = str(winreg.QueryValueEx(k, "pv")[0])
        except OSError:
            continue
        if version and version != "0.0.0.0":
            return version
    return None


def start_screen() -> str:
    return _screen("Starting...", "Yu-Gi-Oh! Collection is starting. This takes a few seconds.")


def failed_screen(log_path, seconds=60) -> str:
    return _screen("Yu-Gi-Oh! Collection did not start",
                   "It did not answer within %d seconds. The reason is in the file server.log:" % seconds,
                   str(log_path), "Close this window and open Yu-Gi-Oh! Collection again.")


def _screen(heading, *lines) -> str:
    body = "".join("<p>%s</p>" % html.escape(line) for line in lines)
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>%s</title><style>"
            "html,body{height:100%%;margin:0;background:%s;color:#e9e6f5;font:16px 'Segoe UI',sans-serif}"
            "body{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center}"
            "h1{font-size:28px;font-weight:600;color:#e2b64f;margin:0 0 12px}p{margin:4px 24px;color:#b9b6cc;"
            "overflow-wrap:anywhere}</style></head><body><h1>%s</h1>%s</body></html>"
            % (html.escape(TITLE), BACKGROUND, html.escape(heading), body))


def is_ours(uri: str, origin: str) -> bool:
    """A page of the app itself (or one of our own start screens)?"""
    uri = str(uri or "")
    return uri.startswith(origin) or uri.startswith(("about:", "data:text/html"))


def is_web(uri: str) -> bool:
    return str(uri or "").lower().startswith(("http://", "https://"))


def download_note(path, done: bool) -> str:
    """The words shown in the window when a download ends (WebView2 shows nothing of its own here)."""
    name, folder = os.path.basename(str(path)), os.path.dirname(str(path))
    if done:
        return "Saved %s in the folder %s." % (name, folder)
    return "%s was not saved. Try again." % name


def toast_script(text: str, error: bool = False) -> str:
    """A message in the page's own message corner (#toasts), gone after a while; an alert box if there is none."""
    return ("(function(t,e){var b=document.getElementById('toasts');if(!b){alert(t);return;}"
            "var d=document.createElement('div');d.className='toast'+(e?' toast-error':'');"
            "d.setAttribute('role',e?'alert':'status');var s=document.createElement('span');s.className='toast-msg';"
            "s.textContent=t;var x=document.createElement('button');x.className='toast-close';x.type='button';"
            "x.setAttribute('aria-label','Close this message');x.textContent='\\u00d7';x.onclick=function(){d.remove();};"
            "d.append(s,x);b.append(d);setTimeout(function(){d.remove();},e?20000:10000);})(%s,%s)"
            % (json.dumps(text), "true" if error else "false"))


def show_window(url, data_dir, icon, one, opened, is_running, start_server, log, log_path, wait_seconds=60):
    """Open our own window and stay until it is closed. Raises CannotStart when it cannot be used.

    is_running() -> the server answers now; start_server() -> start it and wait (True when it answers)."""
    version = webview2_version()
    if not version:
        raise CannotStart("Microsoft Edge WebView2 is not installed")
    try:
        import webview
    except Exception as exc:
        raise CannotStart("pywebview is not installed (%s)" % exc)

    origin = url if url.endswith("/") else url + "/"
    data_dir = str(data_dir)
    need_start = not is_running()
    box = {"main": None, "child": None, "loaded": False, "failed": None, "keep": []}

    webview.settings["ALLOW_DOWNLOADS"] = True                    # a Save box, then Edge's own download note
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    def leave(uri):
        if is_web(uri):
            webbrowser.open(uri)

    def open_child(uri):
        """A link of our own that asks for a new window (the Rarity guide): a second app window."""
        child = box["child"]
        try:
            if child is not None and child in webview.windows:
                child.load_url(uri)
                child.restore()
                child.show()
                return
        except Exception:
            pass
        title = ("Rarity guide - " + TITLE) if "/guide/" in uri else TITLE
        box["child"] = make(title, uri, main=False)

    def on_new_window(sender, args):
        args.Handled = True
        uri = str(args.Uri)
        if uri.startswith(origin):
            threading.Thread(target=open_child, args=(uri,), daemon=True).start()
        else:
            leave(uri)

    def on_navigate(sender, args):
        uri = str(args.Uri)
        if not is_ours(uri, origin):
            args.Cancel = True                                    # never show another site inside the app
            leave(uri)

    def on_permission(sender, args):
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind as Kind
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState as State
        camera = args.PermissionKind == Kind.Camera and str(args.Uri).startswith(origin)
        args.State = State.Allow if camera else State.Deny        # the camera, for this page only

    def on_menu(sender, args):
        """Right-click: only the text items (cut, copy, paste...). No Inspect, Back, Save as, Print."""
        items = args.MenuItems
        for i in range(items.Count - 1, -1, -1):
            if str(items[i].Name) not in MENU_KEEP:
                items.RemoveAt(i)
        if items.Count == 0:
            args.Handled = True

    def on_download(sender, args):
        """Runs after pywebview's Save box (its handler was added first): say in the window when the file is
        saved, or that it was not. WebView2 shows no download note of its own in this window."""
        if args.Cancel:
            return
        core = sender

        def changed(op, _):
            from Microsoft.Web.WebView2.Core import CoreWebView2DownloadState as DState
            if op.State == DState.InProgress:
                return
            done = op.State == DState.Completed
            if not done and "UserCanceled" in str(op.InterruptReason):
                return
            try:
                core.ExecuteScriptAsync(toast_script(download_note(str(op.ResultFilePath), done), error=not done))
            except Exception:
                pass

        args.DownloadOperation.StateChanged += changed
        box["keep"].append(changed)

    def hook(window, main):
        def on_ready(sender, args):
            if not args.IsSuccess:
                box["failed"] = "WebView2 did not start: %s" % args.InitializationException
                threading.Thread(target=window.destroy, daemon=True).start()
                return
            core = sender.CoreWebView2
            s = core.Settings
            s.AreDevToolsEnabled = False
            s.AreDefaultContextMenusEnabled = True                # trimmed in on_menu
            s.AreBrowserAcceleratorKeysEnabled = True             # Ctrl + and Ctrl - zoom, F5 loads again
            s.IsStatusBarEnabled = False
            s.IsZoomControlEnabled = True
            core.PermissionRequested += on_permission
            core.ContextMenuRequested += on_menu
            core.DownloadStarting += on_download

        def before_show():
            form = window.native
            browser = form.browser
            browser.on_new_window_request = on_new_window         # looked up when WebView2 is ready
            browser.webview.NavigationStarting += on_navigate
            browser.webview.CoreWebView2InitializationCompleted += on_ready
            box["keep"] += [on_ready]
            if main:
                _restore_place(form, data_dir)
                one.note(int(form.Handle.ToInt64()))

        def on_loaded():
            if main and not box["loaded"]:
                box["loaded"] = True
                opened()

        def on_closing():
            if main:
                _save_place(window.native, data_dir)

        window.events.before_show += before_show
        window.events.loaded += on_loaded
        window.events.closing += on_closing

    def make(title, target, main, page=None):
        window = webview.create_window(title, url=target, html=page, width=DEFAULT_SIZE[0],
                                       height=DEFAULT_SIZE[1], min_size=MIN_SIZE, background_color=BACKGROUND,
                                       text_select=True, zoomable=True)
        hook(window, main)
        return window

    def bring_up():
        if need_start:
            if start_server():
                box["main"].load_url(url)
            else:
                box["main"].load_html(failed_screen(log_path, wait_seconds))
        while True:                                               # a second start may ask for a fresh page
            time.sleep(1)
            if one.take_reload():
                try:
                    box["main"].load_url(url)
                except Exception:
                    pass

    try:
        _own_taskbar_button()
        box["main"] = make(TITLE, None if need_start else url, main=True,
                           page=start_screen() if need_start else None)
        threading.Thread(target=_watch_main, args=(webview, box), daemon=True).start()
        worker = threading.Thread(target=bring_up, daemon=True)
        webview.start(worker.start, private_mode=False, storage_path=os.path.join(data_dir, "webview"),
                      icon=icon if icon and os.path.isfile(icon) else None)
    except Exception as exc:
        if box["loaded"]:
            log("window: the app window closed with an error: %r" % exc)
            return
        raise CannotStart(repr(exc))
    if not box["loaded"]:
        raise CannotStart(box["failed"] or "the window closed before the page showed")


def _watch_main(webview, box):
    """Closing the main window closes the Rarity guide window too, so nothing is left running unseen."""
    main = box["main"]
    main.events.closed.wait()
    child = box["child"]
    try:
        if child is not None and child in webview.windows:
            child.destroy()
    except Exception:
        pass


def _own_taskbar_button():
    """Our own button on the taskbar (with our icon), not one shared with every other Python program."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


def _screens():
    import System.Windows.Forms as WinForms
    screens = sorted(WinForms.Screen.AllScreens, key=lambda s: 0 if s.Primary else 1)
    return [(s.WorkingArea.Left, s.WorkingArea.Top, s.WorkingArea.Right, s.WorkingArea.Bottom) for s in screens]


def _restore_place(form, data_dir):
    import System.Windows.Forms as WinForms
    from System.Drawing import Point, Size
    try:
        scale = float(getattr(form, "_scale", 1.0) or 1.0)
        spot = place(load_state(data_dir), _screens(), scale)
        form.StartPosition = WinForms.FormStartPosition.Manual
        form.Location = Point(spot["x"], spot["y"])
        form.Size = Size(spot["width"], spot["height"])
        if spot["maximized"]:
            form.WindowState = WinForms.FormWindowState.Maximized
    except Exception:
        pass                                                      # the window still opens, in Windows' own place


def _save_place(form, data_dir):
    import System.Windows.Forms as WinForms
    try:
        normal = form.WindowState == WinForms.FormWindowState.Normal
        b = form.Bounds if normal else form.RestoreBounds
        save_state(data_dir, {"x": b.X, "y": b.Y, "width": b.Width, "height": b.Height,
                              "maximized": form.WindowState == WinForms.FormWindowState.Maximized})
    except Exception:
        pass


# ----------------------------------------------------------------------------- 2. Microsoft Edge in app mode

def find_edge(env=None, exists=os.path.isfile) -> str | None:
    env = os.environ if env is None else env
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = env.get(var)
        if base:
            exe = os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            if exists(exe):
                return exe
    return None


def edge_command(exe, url, profile_dir) -> list:
    return [exe, "--app=%s" % url, "--user-data-dir=%s" % profile_dir, "--no-first-run",
            "--no-default-browser-check", "--window-size=%d,%d" % DEFAULT_SIZE]


def show_edge_app(url, data_dir, one, opened, server_ready, popen=subprocess.Popen, find=find_edge,
                  wait_window=15.0, sleep=time.sleep):
    """Edge as a separate window with no tabs or address bar. Stays until that window is closed."""
    exe = find()
    if not exe:
        raise CannotStart("Microsoft Edge was not found")
    server_ready()
    profile = os.path.join(str(data_dir), "edge-app")
    try:
        os.makedirs(profile, exist_ok=True)
        proc = popen(edge_command(exe, url, profile))
    except OSError as exc:
        raise CannotStart("Microsoft Edge did not start (%s)" % exc)
    opened()
    end = time.monotonic() + wait_window
    while proc.poll() is None and time.monotonic() < end:         # find its window for the one-window rule
        found = one.win.windows_of(proc.pid)
        if found:
            one.note(found[0], proc.pid)
            break
        sleep(0.25)
    proc.wait()


# ------------------------------------------------------------------------------------ 3. the default browser

def show_browser(url, opened, server_ready, open_url=webbrowser.open):
    server_ready()
    if not open_url(url):
        raise CannotStart("no browser answered")
    opened()
