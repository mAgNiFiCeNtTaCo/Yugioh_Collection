"""Drives headless Edge over the DevTools protocol with the standard library only (station B5 tests).

A tiny WebSocket client plus the handful of DevTools commands the page tests need. Edge runs with a temp
profile that is deleted after edge.wait(), downloads go into that temp profile, and the debugging port is
picked by Edge itself (port 0), so no fixed port other than the test server's is used.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
from pathlib import Path

EDGE_PATHS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]


def find_edge():
    for p in EDGE_PATHS:
        if os.path.isfile(p):
            return p
    return shutil.which("msedge")


class WebSocket:
    def __init__(self, host, port, path):
        self.sock = socket.create_connection((host, port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            part = self.sock.recv(4096)
            if not part:
                raise ConnectionError("DevTools closed the connection")
            head += part
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("DevTools refused the connection: %r" % head[:120])
        self.buf = head.split(b"\r\n\r\n", 1)[1]

    def send(self, text):
        data = text.encode("utf-8")
        mask = os.urandom(4)
        n = len(data)
        head = b"\x81" + (struct.pack("!B", 0x80 | n) if n < 126 else struct.pack("!BH", 0x80 | 126, n) if n < 65536
                          else struct.pack("!BQ", 0x80 | 127, n))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self, n):
        while len(self.buf) < n:
            part = self.sock.recv(65536)
            if not part:
                raise ConnectionError("DevTools closed the connection")
            self.buf += part
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self, timeout):
        """One whole text message, or None when nothing came within the timeout."""
        message = b""
        self.sock.settimeout(timeout)
        try:
            while True:
                try:
                    b1, b2 = self._read(2)
                except socket.timeout:
                    if message:
                        continue
                    return None
                self.sock.settimeout(30)
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", self._read(8))[0]
                data = self._read(n)
                op = b1 & 0x0F
                if op == 8:
                    raise ConnectionError("DevTools closed the connection")
                if op == 9:
                    continue
                message += data
                if b1 & 0x80:
                    return message.decode("utf-8", "replace")
        finally:
            self.sock.settimeout(30)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Browser:
    """Headless Edge with one tab. Use as a context manager, or call close()."""

    def __init__(self, width=1400, height=900, extra_args=()):
        edge = find_edge()
        if not edge:
            raise RuntimeError("Microsoft Edge was not found")
        self.profile = tempfile.mkdtemp(prefix="ygocol-web-test-")
        downloads = os.path.join(self.profile, "downloads")
        os.makedirs(os.path.join(self.profile, "Default"), exist_ok=True)
        os.makedirs(downloads, exist_ok=True)
        with open(os.path.join(self.profile, "Default", "Preferences"), "w", encoding="utf-8") as f:
            json.dump({"download": {"default_directory": downloads, "prompt_for_download": False}}, f)
        self.downloads = downloads
        self.proc = subprocess.Popen(
            [edge, "--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + self.profile, "--no-first-run",
             "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-background-networking",
             "--disable-component-update", "--disable-features=msEdgeSidebarV2,Translate", "--mute-audio",
             "--window-size=%d,%d" % (width, height), *extra_args, "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.ws = None
        self.session = None
        self.next_id = 0
        self.events = []
        try:
            port_file = Path(self.profile) / "DevToolsActivePort"
            deadline = time.time() + 30
            def read_port():
                try:
                    return port_file.read_text().split() if port_file.is_file() else []
                except OSError:                      # Edge is writing the file right now: look again
                    return []
            found = read_port()
            while len(found) < 2:
                if time.time() > deadline or self.proc.poll() is not None:
                    raise RuntimeError("Edge did not start its DevTools port")
                time.sleep(0.1)
                found = read_port()
            port, path = found[:2]
            self.ws = WebSocket("127.0.0.1", int(port), path)
            target = self.call("Target.createTarget", {"url": "about:blank"}, root=True)["targetId"]
            self.session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True}, root=True)["sessionId"]
            for domain in ("Page", "Runtime", "Network"):
                self.call(domain + ".enable")
            self.call("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": downloads}, root=True)
            self.resize(width, height)
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def call(self, method, params=None, root=False, timeout=30):
        self.next_id += 1
        mine = self.next_id
        msg = {"id": mine, "method": method, "params": params or {}}
        if not root and self.session:
            msg["sessionId"] = self.session
        self.ws.send(json.dumps(msg))
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = self.ws.recv(max(0.05, deadline - time.time()))
            if raw is None:
                continue
            data = json.loads(raw)
            if data.get("id") == mine:
                if "error" in data:
                    raise RuntimeError("%s failed: %s" % (method, data["error"].get("message")))
                return data.get("result", {})
            if "method" in data:
                self.events.append(data)
        raise TimeoutError(method + " did not answer")

    def pump(self, seconds=0.05):
        end = time.time() + seconds
        while True:
            raw = self.ws.recv(max(0.01, end - time.time()))
            if raw is not None:
                data = json.loads(raw)
                if "method" in data:
                    self.events.append(data)
            if time.time() >= end:
                return

    def resize(self, width, height):
        self.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})

    def goto(self, url):
        self.call("Page.navigate", {"url": url})

    def js(self, expression, timeout=30):
        out = self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True,
                                             "userGesture": True}, timeout=timeout)
        if "exceptionDetails" in out:
            detail = out["exceptionDetails"]
            raise RuntimeError("Page script failed: %s" % (detail.get("exception", {}).get("description") or detail.get("text")))
        return out.get("result", {}).get("value")

    def wait(self, expression, timeout=10, what=None):
        """Poll until the expression is truthy in the page; returns its value."""
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = self.js("(() => { const v = (%s); return v && typeof v === 'object' ? true : v; })()" % expression)
            except RuntimeError as e:
                last = e
            if last and not isinstance(last, Exception):
                return last
            self.pump(0.08)
        raise AssertionError("Timed out waiting for %s (last: %r)" % (what or expression, last))

    def key(self, key, code=None, vk=None):
        codes = {"Enter": 13, "Escape": 27, "ArrowLeft": 37, "ArrowRight": 39, "ArrowUp": 38, "ArrowDown": 40}
        base = {"key": key, "code": code or key, "windowsVirtualKeyCode": vk or codes.get(key, 0)}
        if key == "Enter":
            base["text"] = "\r"
        self.call("Input.dispatchKeyEvent", dict(base, type="keyDown" if key != "Enter" else "keyDown"))
        self.call("Input.dispatchKeyEvent", dict(base, type="keyUp"))

    def type(self, text):
        self.call("Input.insertText", {"text": text})

    def screenshot(self, path):
        data = self.call("Page.captureScreenshot", {"format": "png"})["data"]
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(base64.b64decode(data))

    def requests(self):
        """Every URL the page asked for so far (from the Network log)."""
        self.pump(0.1)
        return [e["params"]["request"]["url"] for e in self.events if e.get("method") == "Network.requestWillBeSent"]

    def console_errors(self):
        self.pump(0.05)
        out = []
        for e in self.events:
            if e.get("method") == "Runtime.exceptionThrown":
                d = e["params"]["exceptionDetails"]
                out.append(d.get("exception", {}).get("description") or d.get("text"))
            elif e.get("method") == "Runtime.consoleAPICalled" and e["params"].get("type") == "error":
                out.append(" ".join(str(a.get("value", a.get("description", ""))) for a in e["params"].get("args", [])))
        return out

    def close(self):
        try:
            if self.ws:
                try:
                    self.call("Browser.close", root=True, timeout=5)
                except Exception:
                    pass
                self.ws.close()
        finally:
            if self.proc.poll() is None:
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc.wait()
            for _ in range(20):                       # Edge's helpers let go of the profile a moment later
                shutil.rmtree(self.profile, ignore_errors=True)
                if not os.path.exists(self.profile):
                    break
                time.sleep(0.25)
