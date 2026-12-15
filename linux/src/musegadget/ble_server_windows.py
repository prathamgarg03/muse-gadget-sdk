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

"""Windows GATT peripheral for Muse Gadget setup: ble_server.py's counterpart.

The GATT server itself is WinRT's ``GattServiceProvider``, hosted by a small
C# helper (``data/windows_ble_helper.cs``). It is compiled on first use with
the C# compiler of the .NET Framework that every Windows install carries,
against the WinRT metadata in ``System32\\WinMetadata``: nothing to download
and no third-party Python bindings. This module runs it and speaks its line
protocol (see the .cs file), and implements the same Transport and lifecycle
as the BlueZ ``BleServer``.

Windows reserves the advertisement's local name for itself: an application
can't advertise ``MuseGadgetXXXXXX``. Phones see this PC's Bluetooth name.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from musegadget.ble_framing import CHUNK_STAGGER_S, MAX_PACKET_BYTES
from musegadget.ble_setup import BluetoothUnavailable

log = logging.getLogger(__name__)

# ble_server.py's, which can't be imported here: it needs D-Bus.
SERVICE_UUID = "7fdd3d1c-38ea-46cf-8b46-314ecf5f240c"
RX_UUID = "4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01"
TX_UUID = "d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c"

HELPER_SOURCE = Path(__file__).with_name("data") / "windows_ble_helper.cs"
# Set to 0 or 1 to also advertise the Linux client's manufacturer data (company 0xFFFF, paired flag) in a second,
# non-connectable advertisement. Off by default.
MANUFACTURER_FLAG_ENV = "MUSEGADGET_WINDOWS_MANUFACTURER_FLAG"
READY_TIMEOUT_S = 20
_ASSUMED_MTU = MAX_PACKET_BYTES + 3
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _windir() -> Path:
    return Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows")


def _csc() -> Path:
    for framework in ("Framework64", "Framework"):
        candidate = _windir() / "Microsoft.NET" / framework / "v4.0.30319" / "csc.exe"
        if candidate.is_file():
            return candidate
    raise BluetoothUnavailable(
        "Can't build the Bluetooth helper: the .NET Framework 4 C# compiler (csc.exe) isn't there. "
        "Turn on .NET Framework 4.8 in Windows Features and pair again.")


def helper_path() -> Path:
    """The built helper for this source, compiling it first if needed."""
    from musegadget import winplat

    source = HELPER_SOURCE.read_bytes()
    target = winplat.base_dir() / "bin" / f"musegadget-ble-{hashlib.sha256(source).hexdigest()[:12]}.exe"
    if target.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    csc = _csc()
    framework = csc.parent
    metadata = _windir() / "System32" / "WinMetadata"
    partial = target.with_suffix(f".{os.getpid()}.tmp.exe")
    command = [
        str(csc), "-nologo", "-optimize+", "-target:exe", f"-out:{partial}",
        f"-r:{metadata / 'Windows.Foundation.winmd'}",
        f"-r:{metadata / 'Windows.Devices.winmd'}",
        f"-r:{metadata / 'Windows.Storage.winmd'}",
        f"-r:{framework / 'System.Runtime.dll'}",
        f"-r:{framework / 'System.Runtime.InteropServices.WindowsRuntime.dll'}",
        str(HELPER_SOURCE),
    ]
    log.info("building the Bluetooth helper %s", target.name)
    result = subprocess.run(command, capture_output=True, text=True, errors="replace",
                            check=False, creationflags=_NO_WINDOW)
    if result.returncode != 0:
        log.error("csc failed:\n%s", result.stdout + result.stderr)
        raise BluetoothUnavailable("Couldn't build the Bluetooth helper; run with -v for the compiler's output.")
    os.replace(partial, target)
    return target


class BleServer:
    """Owns the GATT service while setup is open; implements the setup Transport."""

    def __init__(self, local_name: str, on_write: Callable[[bytes], None],
                 on_disconnect: Callable[[], None]) -> None:
        self._local_name = local_name
        self._on_write = on_write
        self._on_disconnect = on_disconnect
        self._mtu = _ASSUMED_MTU
        self._lock = threading.Lock()       # _mtu, _connected
        self._send_lock = threading.Lock()  # the helper's stdin
        self._connected = False
        self._proc: subprocess.Popen | None = None
        self._stopping = threading.Event()

    # -- Transport --------------------------------------------------------------

    def mtu(self) -> int:
        with self._lock:
            return self._mtu

    def send_packets(self, packets: list[bytes]) -> None:
        for i, packet in enumerate(packets):
            if i:
                time.sleep(CHUNK_STAGGER_S)
            self._send("N " + base64.b64encode(packet).decode("ascii"))

    def disconnect(self, delay: float) -> None:
        timer = threading.Timer(delay, self._send, args=("D",))
        timer.daemon = True
        timer.start()

    # -- Lifecycle --------------------------------------------------------------

    def open(self) -> None:
        """Start the GATT service and advertising, or raise ``BluetoothUnavailable`` saying why it won't."""
        args = [str(helper_path()), SERVICE_UUID, RX_UUID, TX_UUID]
        flag = os.environ.get(MANUFACTURER_FLAG_ENV, "").strip()
        if flag in ("0", "1"):
            args.append(flag)
        self._proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="ascii", errors="replace", bufsize=1, creationflags=_NO_WINDOW,
        )
        deadline = time.monotonic() + READY_TIMEOUT_S
        ready = threading.Event()
        failure: list[str] = []

        def wait_ready():
            for line in self._proc.stdout:
                line = line.rstrip("\r\n")
                if line == "READY":
                    ready.set()
                    return
                if line.startswith("E "):
                    failure.append(line[2:])
                    return
                self._handle(line)
            failure.append("the Bluetooth helper exited")

        waiter = threading.Thread(target=wait_ready, daemon=True)
        waiter.start()
        waiter.join(max(0.0, deadline - time.monotonic()))
        if not ready.is_set():
            self._kill()
            reason = failure[0] if failure else "the Bluetooth helper didn't start in time"
            raise BluetoothUnavailable(
                f"Bluetooth setup couldn't start: {reason}. Check that Bluetooth is on in Settings > "
                "Bluetooth & devices, then pair again.")
        log.info("GATT service registered; Windows advertises it under this PC's Bluetooth name "
                 "(it reserves the name for itself), not %s", self._local_name)

    def run(self) -> None:
        """Serve until :meth:`stop` or the helper exits, after :meth:`open`. Blocks."""
        proc = self._proc
        try:
            for line in proc.stdout:
                self._handle(line.rstrip("\r\n"))
        finally:
            self._kill()

    def stop(self) -> None:
        self._stopping.set()
        self._send("S")
        proc = self._proc
        if proc is not None:
            def reap():
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            threading.Thread(target=reap, daemon=True).start()

    # -- Internals --------------------------------------------------------------

    def _send(self, line: str) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        with self._send_lock:
            try:
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass   # it has exited; run() sees that

    def _handle(self, line: str) -> None:
        kind, _, rest = line.partition(" ")
        if kind == "W":
            mtu_text, _, data = rest.partition(" ")
            self._set_mtu(mtu_text)
            with self._lock:
                self._connected = True
            try:
                value = base64.b64decode(data, validate=True)
            except ValueError:
                log.warning("Bluetooth helper sent a malformed write")
                return
            self._on_write(value)
        elif kind == "M":
            self._set_mtu(rest)
        elif kind == "X":
            with self._lock:
                was = self._connected
                self._connected = False
                self._mtu = _ASSUMED_MTU
            log.info("device disconnected")
            if was:
                self._on_disconnect()
        elif kind == "ADV":
            log.info("advertising: %s", rest)
        elif kind == "E":
            log.error("Bluetooth helper: %s", rest)
        elif kind == "L":
            log.info("%s", rest)
        elif line:
            log.debug("Bluetooth helper: %s", line)

    def _set_mtu(self, text: str) -> None:
        try:
            mtu = int(text)
        except ValueError:
            return
        if mtu <= 0:
            return
        with self._lock:
            if mtu != self._mtu:
                self._mtu = mtu
                log.info("ATT MTU %d", mtu)

    def _kill(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            self._send("S")
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        with self._send_lock:
            try:
                proc.stdin.close()
            except OSError:
                pass   # its pipe is already gone
