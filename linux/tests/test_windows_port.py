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

"""The Windows port's own pieces (winplat.py, executor_windows.py, ble_server_windows.py)."""

import asyncio
import base64
import json
import os
import sys
import threading

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def test_local_endpoint_needs_the_token(tmp_path):
    from musegadget import winplat

    endpoint = tmp_path / "run" / "endpoint.json"

    async def main():
        async def handler(reader, writer):
            line = await reader.readline()
            writer.write(json.dumps({"ok": True, "echo": json.loads(line)}).encode() + b"\n")
            await writer.drain()
            writer.close()

        server = await winplat.serve_local(handler, endpoint, limit=1 << 20)
        try:
            def client():
                with winplat.connect_local(endpoint, timeout=5) as sock:
                    sock.sendall(b'{"message": "hi"}\n')
                    return json.loads(sock.makefile("rb").readline())

            reply = await asyncio.to_thread(client)
            assert reply == {"ok": True, "echo": {"message": "hi"}}

            data = json.loads(endpoint.read_text())
            reader, writer = await asyncio.open_connection(data["host"], data["port"])
            writer.write(b'{"auth": "wrong"}\n{"message": "hi"}\n')
            await writer.drain()
            assert await reader.read() == b""   # refused: closed without an answer
            writer.close()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(main())


def test_owner_lock_excludes_another_holder(tmp_path):
    from musegadget import config

    order = []
    with config.owner_lock(tmp_path):
        other = threading.Thread(target=lambda: (config.owner_lock(tmp_path).__enter__(), order.append("other")))
        other.start()
        other.join(0.3)
        order.append("first")
    other.join(5)
    assert order == ["first", "other"]


def test_save_and_load_json(tmp_path):
    from musegadget import config

    config.save_json("x.json", {"a": 1}, tmp_path)
    assert config.load_json("x.json", tmp_path) == {"a": 1}


def test_crash_record_helpers_never_signal():
    from musegadget import error_report

    assert error_report._boot_id().startswith("windows-boot-")
    assert error_report._is_running(os.getpid())
    assert not error_report._is_running(2 ** 31 - 3)


def test_trust_store_is_readable():
    from musegadget import tls

    assert tls.check_trust_store() is not None


def test_windows_executor_is_conservative(monkeypatch):
    from musegadget.executor_windows import WindowsExecutor, enabled_commands

    monkeypatch.delenv("MUSEGADGET_WINDOWS_COMMANDS", raising=False)
    executor = WindowsExecutor()
    assert set(executor.specs(node_id="gadget-abcdef")) == {"device.health"}
    assert executor.run("system.run", {"command": "echo hi"})["ok"] is False
    assert executor.run("file.read", {"path": "C:\\x"})["ok"] is False
    health = executor.run("device.health", {})
    assert health["ok"] and health["payload"]["uptime_s"] > 0

    assert enabled_commands({"MUSEGADGET_WINDOWS_COMMANDS": "system.run, file.write"}) == (
        "device.health", "system.run")


def test_windows_system_run_when_enabled():
    from musegadget.executor_windows import WindowsExecutor

    executor = WindowsExecutor(enabled=("device.health", "system.run"))
    result = executor.run("system.run", {"command": "Write-Output 'hi'; exit 3"})
    assert result["ok"], result
    assert result["payload"]["stdout"].strip() == "hi"
    assert result["payload"]["exit_code"] == 3

    slow = executor.run("system.run", {"command": "Start-Sleep 30", "timeout_ms": 1000})
    assert slow["payload"]["timed_out"] is True


def test_ble_server_speaks_the_helper_protocol():
    """The line protocol, without Bluetooth: writes, MTU and disconnects reach the callbacks."""
    from musegadget.ble_server_windows import BleServer

    writes, disconnects = [], []
    server = BleServer("MuseGadgetABCDEF", on_write=writes.append, on_disconnect=lambda: disconnects.append(1))
    server._handle("X")                      # not connected yet: no callback
    server._handle("W 247 " + base64.b64encode(b"\x01\x02").decode())
    assert writes == [b"\x01\x02"] and server.mtu() == 247
    server._handle("M 185")
    assert server.mtu() == 185
    server._handle("X")
    assert disconnects == [1] and server.mtu() == 163
