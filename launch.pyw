"""Yu-Gi-Oh! Collection: start the server in the background and open the app window.

    pythonw launch.pyw            start the server (if it is not running) and open the app window
    pythonw launch.pyw --browser  the same, but open the page in the default browser instead
    pythonw launch.pyw --quiet    start without opening anything
    pythonw launch.pyw --stop     stop it and close the window (everything is saved)
    pythonw launch.pyw --restart  stop, then start again (after an update)
    pythonw launch.pyw --stop --quiet --only-this-copy
                                  what the installer runs: stop it without a message, and only when the app
                                  running is this copy (another copy of the app on this PC is left running)

The window is the app's own (pywebview on Microsoft Edge WebView2). When that cannot start, Microsoft Edge
opens as an app window; when that cannot either, the default browser. Closing the window closes only the
window: the server keeps running for the phone, the daily price refresh and the backups. Starting the app
while its window is open brings that window to the front. The server's messages, and which kind of window
was used, go to server.log in the data folder.
Tests set YGOCOL_PORT (never 5680) and YGOCOL_DATA, and YGOCOL_NO_DIALOG=1 to print instead of showing boxes.
"""
import ctypes
import http.client
import os
import socket
import subprocess
import sys
import time
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from ygocol import desktop, paths  # noqa: E402

LIVE_PORT = paths.PC_PORT
PORT = int(os.environ.get("YGOCOL_PORT", str(LIVE_PORT)))
DATA = str(paths.data_dir())
LOG = os.path.join(DATA, "server.log")
URL = "http://127.0.0.1:%d/" % PORT
TITLE = desktop.TITLE
ICON = os.path.join(ROOT, "assets", "app.ico")
LOG_MAX = 2 * 1024 * 1024
START_SECONDS = 60
NO_DIALOG = bool(os.environ.get("YGOCOL_NO_DIALOG"))   # read once: tests print instead of showing boxes
SILENT = False                                          # --stop --quiet: no message at all (the installer)
CONNECT_SECONDS = 0.5      # a server on this PC accepts at once; Windows takes 2 s to refuse a closed port


def message(text, error=False):
    if SILENT:
        return
    if NO_DIALOG or os.environ.get("YGOCOL_NO_DIALOG"):
        print(("ERROR: " if error else "") + text)
        return
    ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)


def ask(method, path):
    """(status, server name) from our port, or (None, None) when nothing answers."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=3)
        conn.sock = socket.create_connection(("127.0.0.1", PORT), timeout=CONNECT_SECONDS)
        conn.sock.settimeout(3)
        headers = {"Host": "127.0.0.1:%d" % PORT}
        if method != "GET":
            headers["Content-Length"] = "0"
        conn.request(method, path, None, headers)
        reply = conn.getresponse()
        reply.read()
        conn.close()
        return reply.status, reply.getheader("Server") or ""
    except OSError:
        return None, None


def running():
    """True = our server answers, False = something else holds the port, None = nothing there."""
    status, name = ask("GET", "/api/status")
    if status is None:
        return None
    return name.startswith("YugiohCollection")


def this_copy():
    """True when the app answering on our port runs from this folder (an older app that cannot say: False)."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=3)
        conn.request("GET", "/api/setup/where", None, {"Host": "127.0.0.1:%d" % PORT})
        reply = conn.getresponse()
        body = reply.read()
        conn.close()
        if reply.status != 200:
            return False
        import json
        folder = json.loads(body.decode("utf-8")).get("app_folder") or ""
        if not folder:
            return False
        try:                                   # one may be the short 8.3 form Windows gives some folders
            return os.path.samefile(folder, ROOT)
        except OSError:
            return os.path.normcase(os.path.realpath(folder)) == os.path.normcase(os.path.realpath(ROOT))
    except (OSError, ValueError, AttributeError):
        return False


def rotate_log():
    try:
        if os.path.getsize(LOG) > LOG_MAX:
            os.replace(LOG, LOG + ".1")
    except OSError:
        pass


def note(text):
    """One line of our own in server.log (which kind of window was used, and why)."""
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as log:
            log.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), text))
    except OSError:
        pass


def open_log_for_server():
    """server.log opened so that every write of the server lands at the end of the file. With a plain "a" file
    the server gets a handle with a position of its own, and its next line overwrites the lines this launcher
    adds meanwhile (which window was used)."""
    try:
        import msvcrt
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                    ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        handle = k32.CreateFileW(LOG, 0x0004 | 0x00100000, 0x7, None, 4, 0x80, None)  # append only, OPEN_ALWAYS
        if handle in (None, ctypes.c_void_p(-1).value):
            raise OSError("CreateFileW failed")
        return os.fdopen(msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_APPEND), "a", encoding="utf-8")
    except (OSError, ImportError, AttributeError):
        return open(LOG, "a", encoding="utf-8")


def start():
    """Start the server in the background and wait until it answers (up to a minute)."""
    os.makedirs(DATA, exist_ok=True)
    rotate_log()
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(exe):
        exe = sys.executable
    cmd = [exe, "-u", os.path.join(ROOT, "run.py"), "--port", str(PORT), "--data", DATA]
    with open_log_for_server() as log:
        log.write("\n--- started %s ---\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        log.flush()
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
                                | subprocess.CREATE_NEW_PROCESS_GROUP)
    end = time.monotonic() + START_SECONDS
    while time.monotonic() < end:
        time.sleep(0.25)
        if running():
            return True
        if proc.poll() is not None:                     # it stopped (the reason is in server.log): no use waiting
            return bool(running())
    return False


def stop():
    """True when it was running and has stopped."""
    if not running():
        return False
    ask("POST", "/api/quit")
    end = time.monotonic() + 10
    while time.monotonic() < end:
        time.sleep(0.25)
        if running() is None:
            return True
    return False


def log_tail():
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-6:]).strip()
    except OSError:
        return ""


def not_started():
    message("Yu-Gi-Oh! Collection did not start within %d seconds.\n\nThe reason is in the file server.log in "
            "%s. Its last lines:\n\n%s" % (START_SECONDS, DATA, log_tail()), error=True)


def server_ready():
    """For the ways that need the server up before they open: start it if needed, or tell the owner and stop."""
    if running():
        return
    if not start():
        not_started()
        raise desktop.GiveUp()


def window_icon():
    """The Blue-Eyes logo made from the art in the data folder, or the app's own drawn icon without it."""
    try:
        from ygocol import logo
        return logo.ensure(DATA) or ICON
    except Exception:                                   # noqa: BLE001  never let the icon stop the start
        return ICON


def ways(one):
    """The ways to show the page, in the order they are tried."""
    return [
        (desktop.NAME_WINDOW, lambda opened: desktop.show_window(
            URL, DATA, window_icon(), one, opened, is_running=lambda: bool(running()), start_server=start, log=note,
            log_path=LOG, wait_seconds=START_SECONDS)),
        (desktop.NAME_EDGE, lambda opened: desktop.show_edge_app(URL, DATA, one, opened, server_ready)),
        (desktop.NAME_BROWSER, lambda opened: desktop.show_browser(URL, opened, server_ready)),
    ]


def open_app():
    """Open the app window, or bring the one that is already open to the front."""
    one = desktop.OneWindow(DATA, PORT)
    if not one.claim():                                 # a window is open (or just opening) in another process
        if running() is None:                           # ...but the server behind it was stopped
            if not start():
                not_started()
                return
            one.ask_reload()
        if not one.bring_forward():
            note("window: another start holds the window but it did not show; nothing opened")
        return
    try:
        if desktop.open_first(ways(one), note) is None:
            message("The page could not be opened. Open %s in your browser yourself." % URL, error=True)
    except desktop.GiveUp:
        pass
    finally:
        one.release()


def main(args=None):
    global SILENT
    args = sys.argv[1:] if args is None else args
    if "--stop" in args:
        SILENT = "--quiet" in args
        if "--only-this-copy" in args and running() and not this_copy():
            message("Another copy of Yu-Gi-Oh! Collection is running, so it was left running.")
            return
        state = running()
        closed = desktop.OneWindow(DATA, PORT).close_other()
        if state is None:
            message("Yu-Gi-Oh! Collection was not running." + (" Its window is closed." if closed else ""))
        elif state is False:
            message("Another program is using port %d, so there is nothing of ours to stop." % PORT, error=True)
        elif stop():
            message("Stopped. Everything is saved. Open Yu-Gi-Oh! Collection again to bring it back.")
        else:
            message("It did not stop. Try again in a minute.", error=True)
        return
    if "--restart" in args:
        stop()
    state = running()
    if state is False:
        message("Port %d is used by another program, so Yu-Gi-Oh! Collection cannot start." % PORT, error=True)
        return
    if "--quiet" in args or "--browser" in args:
        if state is None and not start():
            not_started()
            return
        if "--restart" in args:
            desktop.OneWindow(DATA, PORT).ask_reload_if_open()
        if "--browser" in args:
            note("window: opened in %s (asked for with --browser)" % desktop.NAME_BROWSER)
            webbrowser.open(URL)
        return
    open_app()


if __name__ == "__main__":
    main()
