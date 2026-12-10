"""The card scanner's program parts ("the scanner pack"), downloaded only when the owner asks for them.

The installer and the no-install zip carry only the light parts (the app, its window, Pillow). The scanner
needs about 1 GB more: PyTorch (the processor-only build), transformers, NumPy, OpenCV, the two text readers
and Windows' own text reader. They are installed with pip into the app's own Python (python\\Lib\\site-packages
beside the app), in two runs, each from one official place only:

    1. torch            from the PyTorch processor-only index   https://download.pytorch.org/whl/cpu
    2. everything else  from the Python Package Index           https://pypi.org/simple

Every version is pinned in scanner_pins.txt (read from the PC the app was built and tested on), with --no-deps
so nothing else is pulled in, and only ready-made wheels (never built from source). Downloads that finished
stay in pip's own cache, so after the app was closed halfway the next try carries on from there.

    install(progress, stop)        the background job (jobs.submit("scanner", ...))
    can_install() -> (bool, why)   only a copy with its own Python can do this
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path

from . import net, paths

PINS_FILE = Path(__file__).with_name("scanner_pins.txt")
TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
PYPI_INDEX = "https://pypi.org/simple"
SIZE_TEXT = "about 1 GB"                 # about 275 MB to download, 1.1 GB once unpacked (2026-12-10)

_proc_lock = threading.Lock()
_proc = None


class Stopped(Exception):
    """The owner skipped the step (or the app is closing) while pip ran."""


def python_exe() -> Path:
    return paths.ROOT / "python" / "python.exe"


def can_install() -> tuple[bool, str]:
    if not paths.bundled():
        return False, ("This copy runs from the project folder, not from the installer. Install the scanner "
                       "there with: .venv\\Scripts\\python.exe -m pip install -r requirements.txt")
    if net.OFFLINE or os.environ.get("YGOCOL_OFFLINE"):
        return False, "The app is set to stay offline, so nothing can be downloaded."
    if not PINS_FILE.is_file():
        return False, "The list of scanner parts (scanner_pins.txt) is missing from the app folder."
    return True, ""


def pins() -> tuple[list[str], list[str]]:
    """(torch lines, every other line) of scanner_pins.txt."""
    torch, rest = [], []
    for line in PINS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if not re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9.+!_-]+", line):
            raise ValueError("not a pinned line: %r" % line)
        (torch if line.lower().startswith("torch==") else rest).append(line)
    return torch, rest


def commands() -> list[tuple[str, list[str], int]]:
    """[(what, argv, how many packages)] for the two pip runs."""
    exe = str(python_exe())
    torch, rest = pins()
    base = [exe, "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "--no-warn-script-location",
            "--progress-bar", "off", "--only-binary=:all:", "--no-deps"]
    out = []
    if torch:
        out.append(("torch", base + ["--index-url", TORCH_INDEX] + torch, len(torch)))
    if rest:
        out.append(("rest", base + ["--index-url", PYPI_INDEX] + rest, len(rest)))
    return out


def _env() -> dict:
    env = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TARGET", "PIP_PREFIX",
                 "PIP_USER", "PIP_REQUIRE_VIRTUALENV", "PIP_FIND_LINKS", "PIP_NO_INDEX"):
        env.pop(name, None)
    env["PYTHONNOUSERSITE"] = "1"                 # never into (or from) this Windows user's own Python folders
    env["PYTHONUTF8"] = "1"
    return env


def _run(argv, on_line, stop):
    """Run pip, hand each output line to on_line, and stop it when `stop` is set. Returns (exit code, tail)."""
    global _proc
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            env=_env(), cwd=str(paths.ROOT), creationflags=flags, text=True, encoding="utf-8",
                            errors="replace", bufsize=1)
    with _proc_lock:
        _proc = proc

    def watch():
        while proc.poll() is None:
            if stop is not None and stop.wait(0.5):
                try:
                    proc.kill()
                except OSError:
                    pass
                return

    threading.Thread(target=watch, name="scanner-pack-stop", daemon=True).start()
    tail = []
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                tail = (tail + [line])[-12:]
                on_line(line)
        code = proc.wait()
    finally:
        proc.stdout.close()
        with _proc_lock:
            _proc = None
    if stop is not None and stop.is_set():
        raise Stopped()
    return code, tail


_COLLECT = re.compile(r"^(?:Collecting|Requirement already satisfied:) ([A-Za-z0-9._-]+)")
_DOWNLOAD = re.compile(r"^\s*Downloading (\S+?)(?:-\d[^\s]*)?\.whl \(([^)]+)\)")


def install(progress, stop=None) -> str:
    """The background job. progress(fraction, message). Raises net.NetError with plain words on failure."""
    ok, why = can_install()
    if not ok:
        raise net.NetError(why)
    runs = commands()
    total = sum(n for _, _, n in runs) or 1
    # The bar: torch alone is about half of the download and of the unpacking, so each run gets its share
    # (torch 0.02 to 0.47, the rest 0.47 to 0.92); inside a run it moves by parts, then by "putting in place".
    spans, lo = {}, 0.02
    for what, _argv, _n in runs:
        width = 0.9 * (0.5 if len(runs) > 1 else 1.0)
        spans[what] = (lo, width)
        lo += width
    seen, now = [0], {"run": runs[0][0] if runs else "", "count": 1, "done": 0}
    progress(0.01, "Asking for the scanner parts")

    def at(share):
        start, width = spans.get(now["run"], (0.02, 0.9))
        return start + width * min(1.0, share)

    def on_line(line):
        part = min(seen[0], total)
        hit = _COLLECT.match(line)
        if hit:
            seen[0] += 1
            now["done"] += 1
            part = min(seen[0], total)
            progress(at(0.6 * (now["done"] - 1) / now["count"]),
                     "Getting part %d of %d: %s" % (part, total, hit.group(1)))
            return
        hit = _DOWNLOAD.match(line)
        if hit:
            name = hit.group(1).split("/")[-1].split("-")[0]
            progress(at(0.6 * (now["done"] - 0.5) / now["count"]),
                     "Downloading %s (%s), part %d of %d" % (name, hit.group(2), part, total))
            return
        if line.startswith("Installing collected packages"):
            progress(at(0.65), "Putting the parts in place (this takes a minute)")

    for what, argv, count in runs:
        now.update(run=what, count=max(1, count), done=0)
        code, tail = _run(argv, on_line, stop)
        if code != 0:
            text = " ".join(tail[-3:])
            if re.search(r"(?i)connection|resolve|timed out|network|proxy|ssl", text):
                raise net.NetError("The scanner parts could not be downloaded (no connection to %s). Check the "
                                   "internet connection and press Continue to try again; parts that finished "
                                   "downloading are kept." % ("download.pytorch.org" if what == "torch" else "pypi.org"))
            if re.search(r"(?i)no space|disk full|errno 28", text):
                raise net.NetError("The disk is full, so the scanner parts could not be put in place. Free up "
                                   "about 2 GB and press Continue.")
            raise net.NetError("The scanner download stopped with a problem. Press Continue to try again. "
                               "pip said: %s" % text[-300:])
        progress(at(1.0), "%d of %d parts are in place" % (min(seen[0], total), total))
    progress(0.95, "Checking the scanner")
    from . import scan
    scan.recheck()
    ready, why = scan.available()
    if not ready:
        raise net.NetError("The scanner parts were downloaded, but the scanner still cannot start. " + why)
    return "The card scanner is installed."


def running() -> bool:
    with _proc_lock:
        return _proc is not None and _proc.poll() is None
