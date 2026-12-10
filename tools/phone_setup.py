"""Phone set-up helper for the iPhone scan page. It only looks and prints: it never changes Tailscale's
serve list itself (that can need an administrator), and it never prints the PIN.

    python tools/phone_setup.py --check            what is in place and what is missing
    python tools/phone_setup.py --print-commands   the exact commands for you to run, once
    python tools/phone_setup.py --stamp-shell      (developers) record the phone page's fingerprint after
                                                   giving VERSION in web/phone/sw.js a new number
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ygocol import paths, phone  # noqa: E402

PORT = paths.PHONE_PORT


def look() -> dict:
    """Everything --check reports, as plain data (also used by the tests with canned answers)."""
    exe = phone.tailscale_exe()
    out = {"installed": exe is not None, "name": None, "running": False, "https": None, "port": PORT,
           "serve": {"https": False, "target": None, "ours": False}}
    if exe is None:
        return out
    status = phone._tailscale_json("status", "--json")
    return describe(status, phone._tailscale_json("serve", "status", "--json"), out)


def describe(status, serve, out=None) -> dict:
    out = out or {"installed": True, "name": None, "running": False, "https": None, "port": PORT,
                  "serve": {"https": False, "target": None, "ours": False}}
    if not isinstance(status, dict):
        return out
    out["running"] = status.get("BackendState") == "Running"
    out["name"] = phone.tailnet_name(status)
    domains = status.get("CertDomains")
    if isinstance(domains, list):
        out["https"] = bool(out["name"]) and out["name"] in [str(d).rstrip(".").lower() for d in domains]
    out["serve"] = phone.serve_entry(out["name"], PORT, serve if isinstance(serve, dict) else {})
    return out


def commands(info: dict) -> list[str]:
    serve = 'tailscale serve --bg --https=%d http://127.0.0.1:%d' % (PORT, PORT)
    lines = []
    if not info["installed"]:
        return ["Tailscale is not installed on this PC. Install it from https://tailscale.com/download, sign in",
                "with the same account as on the iPhone, then run this again."]
    if not info["running"] or not info["name"]:
        lines += ["Tailscale is installed but not signed in or switched off. Open Tailscale from the taskbar,",
                  "sign in, then run this again.", ""]
    if info["https"] is False:
        lines += ["HTTPS certificates are off for your Tailscale network. Switch them on once:",
                  "  open https://login.tailscale.com/admin/dns and press Enable HTTPS", ""]
    if info["serve"]["ours"]:
        lines += ["Port %d is already sent to this app. Nothing to run." % PORT]
    elif info["serve"]["https"] or info["serve"]["target"]:
        lines += ["Port %d is already used by another Tailscale serve entry (%s)." % (PORT, info["serve"]["target"]
                                                                                 or "https"),
                  "Do not overwrite it without checking what it is:",
                  "  tailscale serve status"]
    else:
        lines += ["Run this once, in PowerShell or the Command Prompt:",
                  "  " + serve,
                  "",
                  "If it answers Access denied, another program's entry needs an administrator: right-click",
                  "PowerShell, choose Run as administrator, and run the same line there."]
    lines += ["", "To undo it later:", "  tailscale serve --https=%d off" % PORT]
    if info["name"]:
        lines += ["", "Then on the iPhone (Tailscale on, same account) open in Safari:",
                  "  https://%s:%d/" % (info["name"], PORT),
                  "Share button, Add to Home Screen. The PIN is made in the app on the PC (Backups and Settings, Phone scanning, New PIN)."]
    return lines


def check_lines(info: dict) -> list[str]:
    def mark(ok):
        return "yes" if ok else ("no" if ok is False else "not known")
    lines = ["Tailscale installed:            %s" % mark(info["installed"])]
    if not info["installed"]:
        return lines
    lines += ["Tailscale running, signed in:   %s" % mark(info["running"]),
              "This PC's Tailscale name:       %s" % (info["name"] or "not known"),
              "HTTPS certificates switched on: %s" % mark(info["https"])]
    serve = info["serve"]
    if serve["ours"]:
        lines.append("Port %d served to this app:     yes" % PORT)
    elif serve["https"] or serve["target"]:
        lines.append("Port %d served to this app:     no, it points at something else (%s)" % (PORT, serve["target"]
                                                                                           or "https"))
    else:
        lines.append("Port %d served to this app:     no" % PORT)
    if info["name"] and serve["ours"]:
        lines.append("Address for the iPhone:         https://%s:%d/" % (info["name"], PORT))
    return lines


def stamp_shell() -> int:
    """Write web/phone/shell.lock.json = this version + the files' fingerprint. Refuses when the files changed
    but VERSION in sw.js did not (old phones would keep the old files)."""
    version, digest, lock = phone.shell_version(), phone.shell_fingerprint(), phone.shell_lock_path()
    if not version:
        print("web/phone/sw.js has no VERSION line.")
        return 1
    try:
        old = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    if old.get("version") == version and old.get("sha256") == digest:
        print("Nothing changed (%s)." % version)
        return 0
    if old.get("version") == version:
        print("The phone page files changed but VERSION in web/phone/sw.js is still %s." % version)
        print("Give it a new number first, then run this again.")
        return 1
    lock.write_bytes((json.dumps({"version": version, "sha256": digest}, indent=2) + "\n").encode("utf-8"))
    print("Recorded %s." % version)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Phone set-up helper (looks and prints only).")
    parser.add_argument("--check", action="store_true", help="what is in place and what is missing")
    parser.add_argument("--print-commands", action="store_true", help="the commands for you to run")
    parser.add_argument("--stamp-shell", action="store_true", help="record the phone page's fingerprint")
    args = parser.parse_args(argv)
    if args.stamp_shell:
        return stamp_shell()
    if not (args.check or args.print_commands):
        args.check = args.print_commands = True
    info = look()
    if args.check:
        print("\n".join(check_lines(info)))
    if args.check and args.print_commands:
        print()
    if args.print_commands:
        print("\n".join(commands(info)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
