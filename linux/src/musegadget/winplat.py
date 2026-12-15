# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""What the Windows port does differently from Linux, in one place.

The rest of the package calls these only behind ``sys.platform == "win32"``
(``IS_WINDOWS``), so Linux behaves exactly as before.

- State lives per user under ``%LOCALAPPDATA%\\musegadget``: the service runs
  as the signed-in user, not as root, and that folder's default ACL already
  keeps other accounts out.
- The local socket is a loopback TCP listener plus a random token, both in an
  endpoint file next to the state (``serve_local``/``connect_local``). Every
  connection sends the token as its first line; asyncio can't serve AF_UNIX
  sockets on Windows.
- The owner lock is a ``msvcrt`` byte-range lock instead of ``flock``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# The first line a local client sends: {"auth": "<token>"}.
AUTH_TIMEOUT_S = 10
MAX_AUTH_LINE = 1024


def base_dir() -> Path:
    """%LOCALAPPDATA%\\musegadget (the user's own, not roaming)."""
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(root) / "musegadget"


def default_state_dir() -> Path:
    return base_dir() / "state"


def default_socket_path() -> Path:
    """The endpoint file: where the service says which loopback port and token to use."""
    return base_dir() / "run" / "endpoint.json"


def default_commands_dir() -> Path:
    return base_dir() / "commands.d"


# -- Owner lock ---------------------------------------------------------------

def lock_fd(fd: int) -> None:
    """Block until this process holds an exclusive lock on ``fd``'s first byte."""
    import msvcrt

    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.05)


def unlock_fd(fd: int) -> None:
    import msvcrt

    with contextlib.suppress(OSError):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


# -- Boot and process checks (error_report.py) --------------------------------

def boot_id() -> str:
    """A value that changes on every boot: the kernel's BootId counter, or ""."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Session Manager"
                            r"\Memory Management\PrefetchParameters") as key:
            value, _ = winreg.QueryValueEx(key, "BootId")
        return f"windows-boot-{int(value)}"
    except (OSError, ValueError, ImportError):
        return ""


def is_running(pid: int) -> bool:
    """Whether a process with ``pid`` is running. (os.kill(pid, 0) would send it Ctrl-C on Windows.)"""
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # Access denied means it exists but is another account's.
        return ctypes.get_last_error() == 5
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


# -- Trust store (tls.py) -----------------------------------------------------

def trust_store_certificates() -> list[bytes] | None:
    """DER certificates in the Windows ROOT and CA stores, which Python's ssl trusts on Windows; None if unreadable."""
    import ssl

    found: list[bytes] = []
    try:
        for store in ("ROOT", "CA"):
            for der, encoding, _trust in ssl.enum_certificates(store):
                if encoding == "x509_asn":
                    found.append(der)
    except (OSError, AttributeError):
        return None
    return found or None


# -- Local socket -------------------------------------------------------------

def _write_endpoint(path: Path, port: int, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps({"host": "127.0.0.1", "port": port, "token": token,
                               "pid": os.getpid()}), encoding="utf-8")
    os.replace(tmp, path)


async def serve_local(handler, path: Path, *, limit: int) -> asyncio.AbstractServer:
    """Serve ``handler(reader, writer)`` on loopback, for clients that know the endpoint file's token."""
    token = secrets.token_urlsafe(32)

    async def authenticated(reader, writer) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), AUTH_TIMEOUT_S)
            request = json.loads(line[:MAX_AUTH_LINE]) if line else None
            given = request.get("auth") if isinstance(request, dict) else None
            if not isinstance(given, str) or not secrets.compare_digest(given, token):
                raise PermissionError
        except (PermissionError, ValueError, asyncio.TimeoutError, OSError):
            log.warning("refused a local connection without the endpoint token")
            writer.close()
            return
        await handler(reader, writer)

    server = await asyncio.start_server(authenticated, "127.0.0.1", 0, limit=limit)
    port = server.sockets[0].getsockname()[1]
    _write_endpoint(path, port, token)
    log.info("accepting messages on 127.0.0.1:%d (endpoint %s)", port, path)
    return server


def _endpoint(path: Path) -> tuple[str, int, str]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return str(data["host"]), int(data["port"]), str(data["token"])
    except FileNotFoundError:
        raise ConnectionRefusedError(f"the service isn't running (no {path})") from None
    except (KeyError, TypeError, ValueError):
        raise ConnectionRefusedError(f"unreadable endpoint file {path}") from None


def connect_local(path: Path, timeout: float) -> socket.socket:
    """A connected, authenticated socket to the running service."""
    host, port, token = _endpoint(path)
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        sock.sendall(json.dumps({"auth": token}).encode() + b"\n")
    except BaseException:
        sock.close()
        raise
    return sock


async def open_local_connection(path: Path, *, limit: int):
    """asyncio streams to the running service, authenticated."""
    host, port, token = _endpoint(path)
    reader, writer = await asyncio.open_connection(host, port, limit=limit)
    writer.write(json.dumps({"auth": token}).encode() + b"\n")
    await writer.drain()
    return reader, writer


# -- Wi-Fi (network.py) -------------------------------------------------------

def active_wifi_ssid() -> str | None:
    """The SSID Windows' WLAN service reports as connected, or None."""
    import subprocess

    try:
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True,
                             text=True, errors="replace", timeout=5, check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    connected = False
    ssid = None
    for line in out.splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "state":
            connected = value.lower() == "connected"
        elif key == "ssid" and value:
            ssid = value
        if connected and ssid:
            return ssid
    return None
