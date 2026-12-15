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

"""The commands a Muse can invoke on a Windows gadget: a conservative subset.

On Linux the service runs as root and drops to a separate account for every
command. On Windows the service runs as the signed-in user, so a command gets
that user's full access. So by default Muse gets only ``device.health``.

``system.run`` (a PowerShell command line) is opt-in: list it in
``MUSEGADGET_WINDOWS_COMMANDS`` (comma-separated) in the service's
environment. ``file.read``/``file.write`` and the owner's drop-in commands
aren't ported yet.
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import socket
import subprocess
import time

from musegadget import __version__
from musegadget.executor import (
    COMMAND_SPECS, DEFAULT_TIMEOUT_S, KILL_GRACE_S, MAX_TIMEOUT_S, Account, Executor, _clip, error, ok,
)

log = logging.getLogger(__name__)

COMMANDS_ENV = "MUSEGADGET_WINDOWS_COMMANDS"
DEFAULT_COMMANDS = ("device.health",)
# Built-ins the Windows port can run when enabled.
OPTIONAL_COMMANDS = ("system.run",)

WINDOWS_SPECS = {
    **COMMAND_SPECS,
    "system.run": {
        **COMMAND_SPECS["system.run"],
        "description": (
            "Run a PowerShell command on this Windows PC (as the signed-in user, with that user's "
            "full access) and return its stdout, stderr and exit code. Output over 96 KiB per "
            "stream is truncated."
        ),
        "required": {"command": {"type": "string", "description": "PowerShell command line to run."}},
    },
}


def enabled_commands(environ=os.environ) -> tuple[str, ...]:
    """device.health, plus the optional built-ins MUSEGADGET_WINDOWS_COMMANDS names."""
    wanted = {name.strip() for name in environ.get(COMMANDS_ENV, "").split(",") if name.strip()}
    unknown = wanted - set(OPTIONAL_COMMANDS) - set(DEFAULT_COMMANDS)
    if unknown:
        log.warning("%s: ignoring commands the Windows port can't run: %s",
                    COMMANDS_ENV, ", ".join(sorted(unknown)))
    return DEFAULT_COMMANDS + tuple(name for name in OPTIONAL_COMMANDS if name in wanted)


class WindowsExecutor(Executor):
    def __init__(self, account: Account | None = None, enabled=None) -> None:
        super().__init__(account or Account.current(), ())
        self.enabled = tuple(enabled) if enabled is not None else enabled_commands()

    def specs(self, **metadata) -> dict:
        # Registration's size check runs over every built-in; Windows offers only what it enables.
        super().specs(**metadata)
        return {name: WINDOWS_SPECS[name] for name in self.enabled}

    def run(self, command: str, params: dict, timeout_ms: int | None = None) -> dict:
        if command not in self.enabled:
            return error(f"unsupported command: {command}")
        try:
            if command == "device.health":
                return ok(device_health())
            if command == "system.run":
                return self.system_run(params, timeout_ms)
        except Exception as exc:
            log.exception("%s failed", command)
            return error(f"{type(exc).__name__}: {exc}")
        return error(f"unsupported command: {command}")

    def system_run(self, params: dict, timeout_ms: int | None) -> dict:
        command = params.get("command")
        if not isinstance(command, str) or not command.strip():
            return error("command is required")
        requested = params.get("timeout_ms") or timeout_ms
        timeout_s = min(int(requested) / 1000 if requested else DEFAULT_TIMEOUT_S, MAX_TIMEOUT_S)
        cwd = params.get("cwd") or self.account.home
        log.info("system.run as %s (timeout %ss)", self.account.name, timeout_s)
        started = time.monotonic()
        argv = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
        try:
            proc = subprocess.Popen(
                argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
            )
        except OSError as exc:
            return error(f"could not start command: {exc}")
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc.pid)
            try:
                stdout, stderr = proc.communicate(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, stderr = proc.communicate()
        out, out_cut = _clip(stdout or b"")
        err, err_cut = _clip(stderr or b"")
        return ok({
            "stdout": out,
            "stderr": err,
            "exit_code": proc.returncode,
            "timed_out": timed_out,
            "truncated": out_cut or err_cut,
            "duration_ms": int((time.monotonic() - started) * 1000),
        })


def _kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False,
                   creationflags=subprocess.CREATE_NO_WINDOW)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def device_health() -> dict:
    health: dict = {"version": __version__, "hostname": socket.gethostname(), "platform": "windows"}
    kernel32 = ctypes.windll.kernel32
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    health["uptime_s"] = int(kernel32.GetTickCount64() // 1000)
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(_MemoryStatus)
    if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        health["memory_mb"] = {"total": status.ullTotalPhys // (1024 * 1024),
                               "available": status.ullAvailPhys // (1024 * 1024)}
    disk = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
    health["disk_gb"] = {"total": round(disk.total / 1e9, 1), "free": round(disk.free / 1e9, 1)}
    return health
