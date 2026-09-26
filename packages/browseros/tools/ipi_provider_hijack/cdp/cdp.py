#!/usr/bin/env python3
"""Minimal CDP-over-WebSocket client.

The environment has no websockets library and the extension's pages are not
exposed through the MCP `tabs` tool, so this speaks RFC6455 directly: handshake,
masked client frames, unmasked server frames. Enough for Runtime.evaluate.
"""

import base64
import json
import os
import socket
import struct
import urllib.request


def targets():
    with urllib.request.urlopen("http://127.0.0.1:9005/json/list", timeout=5) as r:
        return json.load(r)


class WS:
    def __init__(self, url):
        _, _, rest = url.partition("://")
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        if b"101" not in buf.split(b"\r\n")[0]:
            raise RuntimeError(f"handshake failed: {buf[:200]!r}")
        self.rest = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _recv(self, n):
        while len(self.rest) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("socket closed")
            self.rest += chunk
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def send(self, text):
        data = text.encode()
        head = bytearray([0x81])
        n = len(data)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        head += mask
        self.sock.sendall(bytes(head) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        b0, b1 = self._recv(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._recv(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._recv(8))[0]
        payload = self._recv(n)
        if b1 & 0x80:
            mask = payload[:4]
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload[4:]))
        return payload.decode("utf-8", "replace")

    def call(self, method, params=None):
        self._id += 1
        mid = self._id
        self.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.recv())
            if msg.get("id") == mid:
                return msg

    def evaluate(self, expr, timeout_hint=30000):
        r = self.call("Runtime.evaluate", {
            "expression": expr,
            "awaitPromise": True,
            "returnByValue": True,
            "userGesture": True,
            "timeout": timeout_hint,
        })
        if "error" in r:
            return {"error": r["error"]}
        res = r["result"]
        if res.get("exceptionDetails"):
            return {"exception": res["exceptionDetails"].get("text"),
                    "detail": (res["exceptionDetails"].get("exception") or {}).get("description")}
        return {"value": res["result"].get("value")}


def connect(url_substring):
    for t in targets():
        if url_substring in t.get("url", ""):
            return WS(t["webSocketDebuggerUrl"]), t
    raise RuntimeError(f"no target matching {url_substring!r}")
