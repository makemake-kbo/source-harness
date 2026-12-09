"""Minimal Source RCON client.

The TF2 client started with `-usercon +ip 127.0.0.1 +rcon_password X
+net_start` accepts RCON on its own TCP port and runs commands in the
*client's* console - works in menus, in-game, on remote servers, and needs
no X input focus.
"""
from __future__ import annotations

import socket
import struct
import time

AUTH, AUTH_RESPONSE, EXEC, RESPONSE = 3, 2, 2, 0


class RconError(RuntimeError):
    pass


class Rcon:
    def __init__(self, host: str, port: int, password: str, timeout: float = 5):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self._id = 0
        self._auth(password)
        # The client's first exec after auth tends to come back empty; burn it.
        try:
            self.exec("", timeout=min(timeout, 3))
        except (RconError, OSError):
            pass

    def close(self):
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _send(self, typ: int, body: str) -> int:
        self._id += 1
        data = struct.pack("<ii", self._id, typ) + body.encode() + b"\x00\x00"
        self.sock.sendall(struct.pack("<i", len(data)) + data)
        return self._id

    def _recvn(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise RconError("connection closed")
            buf += chunk
        return buf

    def _recv(self) -> tuple[int, int, str]:
        (size,) = struct.unpack("<i", self._recvn(4))
        data = self._recvn(size)
        rid, typ = struct.unpack("<ii", data[:8])
        return rid, typ, data[8:-2].decode(errors="replace")

    def _auth(self, password: str) -> None:
        rid = self._send(AUTH, password)
        while True:
            got, typ, _ = self._recv()
            if typ == AUTH_RESPONSE:
                if got == -1:
                    raise RconError("rcon auth failed")
                if got == rid:
                    return

    def exec(self, command: str, timeout: float = 10) -> tuple[str, bool]:
        """Run one command line. Returns (output, complete).

        Measured on the TF2 client's -usercon: execution is reliable, but
        the captured *output* of a request is occasionally dropped (~5-10%),
        and the reply can be split across packets. So the command and a
        marker echo go in ONE line (same execution/redirect window): if the
        marker comes back, the output is complete; if not, the command still
        ran but its output was lost (complete=False)."""
        marker = f"__tf2h_{self._id + 1}__"
        rid = self._send(EXEC, f"{command}; echo {marker}")
        buf = ""
        got_reply = False
        self.sock.settimeout(timeout)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                got, typ, body = self._recv()
            except (socket.timeout, TimeoutError):
                if got_reply:          # reply arrived but no marker: output lost
                    break
                raise
            if got != rid:
                continue               # stale packet from an earlier request
            got_reply = True
            buf += body
            if marker in buf:
                return buf.split(marker)[0].rstrip(" "), True
            self.sock.settimeout(0.4)  # wait briefly for continuation packets
        else:
            raise RconError(f"timeout waiting for reply to {command!r}")
        return buf.replace(marker, ""), False
