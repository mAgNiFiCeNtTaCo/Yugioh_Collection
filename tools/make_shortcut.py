"""Make the "Yu-Gi-Oh! Collection" shortcut on the Desktop and in the Start menu, or take them away again.

    .venv\\Scripts\\python.exe tools\\make_shortcut.py            make (or remake) both shortcuts
    .venv\\Scripts\\python.exe tools\\make_shortcut.py --remove   take both away

The shortcut starts .venv\\Scripts\\pythonw.exe launch.pyw in the project folder, with the app's icon. The
Desktop is the one Windows itself names (a Desktop moved into OneDrive included). Running it again replaces
the shortcuts; it never makes a second one. The shortcuts carry the app's Windows id, the same one its window
uses, so a taskbar pin made from the open window starts the app too.
Tests pass --desktop and --start-menu with temp folders.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import uuid
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ygocol import desktop  # noqa: E402

NAME = desktop.TITLE + ".lnk"
DESCRIPTION = "Open Yu-Gi-Oh! Collection"
FOLDER_DESKTOP = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"
FOLDER_PROGRAMS = "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}"     # Start menu > Programs

CLSID_SHELL_LINK = "{00021401-0000-0000-C000-000000000046}"
IID_SHELL_LINK_W = "{000214F9-0000-0000-C000-000000000046}"
IID_PERSIST_FILE = "{0000010B-0000-0000-C000-000000000046}"
IID_PROPERTY_STORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
PKEY_APP_ID = ("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}", 5)    # System.AppUserModel.ID
VT_LPWSTR = 31


class GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text):
        g = cls()
        ctypes.memmove(g.data, uuid.UUID(text).bytes_le, 16)
        return g


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("value", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


def known_folder(folder_id: str) -> Path:
    """A folder as Windows names it (follows a Desktop that OneDrive or the owner moved)."""
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    out = ctypes.c_wchar_p()
    fid = GUID.of(folder_id)
    hr = shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out))
    if hr != 0:
        raise OSError("Windows did not name the folder %s (error %#x)" % (folder_id, hr & 0xFFFFFFFF))
    try:
        return Path(out.value)
    finally:
        ole32.CoTaskMemFree(out)


class _Com:
    """The three COM calls a shortcut needs, through their tables of functions (standard library only)."""

    def __init__(self):
        self.ole32 = ctypes.WinDLL("ole32")
        self.ole32.CoInitialize(None)

    def create(self):
        ptr = ctypes.c_void_p()
        hr = self.ole32.CoCreateInstance(ctypes.byref(GUID.of(CLSID_SHELL_LINK)), None, 1,
                                         ctypes.byref(GUID.of(IID_SHELL_LINK_W)), ctypes.byref(ptr))
        if hr != 0:
            raise OSError("Windows could not make a shortcut object (error %#x)" % (hr & 0xFFFFFFFF))
        return ptr

    @staticmethod
    def call(obj, index, *args, argtypes=()):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table[index])
        hr = fn(obj, *args)
        if hr < 0:
            raise OSError("a shortcut call failed (error %#x)" % (hr & 0xFFFFFFFF))
        return hr

    def query(self, obj, iid):
        out = ctypes.c_void_p()
        self.call(obj, 0, ctypes.byref(GUID.of(iid)), ctypes.byref(out), argtypes=(ctypes.c_void_p, ctypes.c_void_p))
        return out

    def release(self, obj):
        if obj:
            self.call(obj, 2)


W = ctypes.c_wchar_p
INT = ctypes.c_int


def write_shortcut(path: Path, target: str, arguments: str, workdir: str, icon: str, app_id: str,
                   description: str = DESCRIPTION) -> None:
    com = _Com()
    link = com.create()
    store = persist = None
    try:
        com.call(link, 20, target, argtypes=(W,))                        # SetPath
        com.call(link, 11, arguments, argtypes=(W,))                     # SetArguments
        com.call(link, 9, workdir, argtypes=(W,))                        # SetWorkingDirectory
        com.call(link, 7, description, argtypes=(W,))                    # SetDescription
        com.call(link, 17, icon, 0, argtypes=(W, INT))                   # SetIconLocation
        store = com.query(link, IID_PROPERTY_STORE)
        key = PROPERTYKEY(GUID.of(PKEY_APP_ID[0]), PKEY_APP_ID[1])
        text = ctypes.create_unicode_buffer(app_id)
        value = PROPVARIANT(vt=VT_LPWSTR, value=ctypes.cast(text, ctypes.c_void_p).value)
        com.call(store, 6, ctypes.byref(key), ctypes.byref(value), argtypes=(ctypes.c_void_p, ctypes.c_void_p))
        com.call(store, 7)                                               # Commit
        persist = com.query(link, IID_PERSIST_FILE)
        com.call(persist, 6, str(path), 1, argtypes=(W, INT))            # Save
    finally:
        com.release(persist)
        com.release(store)
        com.release(link)


def read_shortcut(path: Path) -> dict:
    """What a shortcut points to (for the tests and for checking by hand)."""
    com = _Com()
    link = com.create()
    store = persist = None
    try:
        persist = com.query(link, IID_PERSIST_FILE)
        com.call(persist, 5, str(path), 0, argtypes=(W, wintypes.DWORD))  # Load
        buf = ctypes.create_unicode_buffer(1024)
        out = {}
        com.call(link, 3, buf, 1024, None, 4, argtypes=(ctypes.c_wchar_p, INT, ctypes.c_void_p, wintypes.DWORD))
        out["target"] = buf.value                                       # GetPath (SLGP_RAWPATH)
        com.call(link, 10, buf, 1024, argtypes=(ctypes.c_wchar_p, INT))
        out["arguments"] = buf.value
        com.call(link, 8, buf, 1024, argtypes=(ctypes.c_wchar_p, INT))
        out["workdir"] = buf.value
        index = INT(0)
        com.call(link, 16, buf, 1024, ctypes.byref(index), argtypes=(ctypes.c_wchar_p, INT, ctypes.c_void_p))
        out["icon"] = buf.value
        store = com.query(link, IID_PROPERTY_STORE)
        key = PROPERTYKEY(GUID.of(PKEY_APP_ID[0]), PKEY_APP_ID[1])
        value = PROPVARIANT()
        com.call(store, 5, ctypes.byref(key), ctypes.byref(value), argtypes=(ctypes.c_void_p, ctypes.c_void_p))
        out["app_id"] = ctypes.wstring_at(value.value) if value.vt == VT_LPWSTR and value.value else None
        ctypes.WinDLL("ole32").PropVariantClear(ctypes.byref(value))
        return out
    finally:
        com.release(persist)
        com.release(store)
        com.release(link)


def what(root: Path = ROOT, icon=None) -> dict:
    """The shortcut's target, arguments, working folder and icon for this project folder."""
    return {"target": str(root / ".venv" / "Scripts" / "pythonw.exe"),
            "arguments": '"%s"' % (root / "launch.pyw"),
            "workdir": str(root),
            "icon": str(icon) if icon else str(root / "assets" / "app.ico")}


def logo_icon():
    """The Blue-Eyes logo from the data folder (ygocol/logo.py), or None to keep the app's own icon."""
    try:
        from ygocol import logo, paths
        return logo.ensure(paths.data_dir())
    except Exception:                                   # noqa: BLE001
        return None


def places(desktop_dir=None, start_dir=None) -> list:
    return [Path(desktop_dir) if desktop_dir else known_folder(FOLDER_DESKTOP),
            Path(start_dir) if start_dir else known_folder(FOLDER_PROGRAMS)]


def make(folders, root: Path = ROOT, icon=None) -> list:
    spec = what(root, icon)
    missing = [p for p in (spec["target"], str(root / "launch.pyw"), spec["icon"]) if not os.path.isfile(p)]
    if missing:
        raise FileNotFoundError("Not found: %s. Set up the app first (see README.md)." % ", ".join(missing))
    made = []
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / NAME
        write_shortcut(path, spec["target"], spec["arguments"], spec["workdir"], spec["icon"], desktop.APP_ID)
        made.append(path)
    return made


def remove(folders) -> list:
    gone = []
    for folder in folders:
        path = folder / NAME
        if path.exists():
            path.unlink()
            gone.append(path)
    return gone


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Make or remove the Yu-Gi-Oh! Collection shortcuts.")
    parser.add_argument("--remove", action="store_true", help="take the shortcuts away")
    parser.add_argument("--desktop", help=argparse.SUPPRESS)
    parser.add_argument("--start-menu", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    folders = places(args.desktop, args.start_menu)
    if args.remove:
        gone = remove(folders)
        for path in gone:
            print("Removed %s" % path)
        if not gone:
            print("There were no Yu-Gi-Oh! Collection shortcuts to remove.")
        return 0
    try:
        # the real shortcuts get the Blue-Eyes logo; test runs (folders given) keep the project's own icon
        made = make(folders, icon=None if (args.desktop or args.start_menu) else logo_icon())
    except (OSError, FileNotFoundError) as exc:
        print("The shortcuts were not made: %s" % exc)
        return 1
    for path in made:
        print("Made %s" % path)
    print("Double-click Yu-Gi-Oh! Collection on the Desktop (or find it in the Start menu) to open the app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
