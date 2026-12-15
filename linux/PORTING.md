# Windows port (`windows-port` branch)

Runs the Linux SDK's `musegadget` package on Windows 10/11, so a PC can pair
with the Muse app as a community device and local programs can talk to Muse
through `musegadget send-user-msg`. Linux behavior is unchanged: every Windows
path is behind `sys.platform == "win32"` or lives in a new module.

## What is platform-specific, and what the port does

| Area | Linux | Windows |
|---|---|---|
| BLE pairing | `ble_server.py`: BlueZ over D-Bus/GLib | `ble_server_windows.py` + `data/windows_ble_helper.cs`: WinRT `GattServiceProvider`, in a small C# helper compiled on first use by the .NET Framework's own `csc.exe` against `System32\WinMetadata` (no SDK, no third-party bindings) |
| Pairing logic | `pairing.py`, `ble_setup.py`, `ble_framing.py` | unchanged, shared |
| State dir | `/var/lib/musegadget` (root) | `%LOCALAPPDATA%\musegadget\state` (the user's) |
| Owner lock | `fcntl.flock` | `msvcrt.locking` (`winplat.lock_fd`) |
| Local socket | AF_UNIX `/run/musegadget/musegadget.sock`, group-restricted | loopback TCP on a random port; port and a random token in `%LOCALAPPDATA%\musegadget\run\endpoint.json`; each connection's first line is `{"auth": token}` (`winplat.serve_local`/`connect_local`) |
| Signals | `loop.add_signal_handler` | `signal.signal` (Ctrl-C, Ctrl-Break) |
| Commands | `executor.py`: root drops to `--run-as` | `executor_windows.py`: runs as the signed-in user; only `device.health` unless `MUSEGADGET_WINDOWS_COMMANDS=system.run` (PowerShell) |
| Trust store check | OpenSSL CA file/dir | Windows ROOT/CA stores (`ssl.enum_certificates`), same distrusted-root list |
| Crash record | `/proc/.../boot_id`, `os.kill(pid, 0)` | registry `BootId`, `OpenProcess` (`os.kill(pid, 0)` is Ctrl-C on Windows) |
| Wi-Fi SSID shown in pairing | nmcli / wpa_cli | `netsh wlan show interfaces` |
| Service | systemd / OpenRC / dinit, `install.sh` | foreground `musegadget run`, or `windows\install.ps1` (Scheduled Task at logon) |

Not ported (import-safe, simply unavailable): voice/video calls, wake word,
`musegadget chat` (curses), `doctor`, `file.read`/`file.write`, drop-in
commands, `install.sh`.

## Pairing limits on Windows (tested with the iOS Muse app)

1. **The name.** Windows reserves the advertisement's Local Name: setting
   `BluetoothLEAdvertisement.LocalName` throws, and a raw `0x09` section is
   refused. The service is advertised under the radio's name (the computer
   name), and the Muse app lists only `MuseGadget...` names. Fix that works:
   set the adapter's `Local Name` (REG_BINARY, ASCII plus NUL) under
   `HKLM\SYSTEM\CurrentControlSet\Enum\USB\<VID&PID>\<instance>\Device Parameters`,
   then `pnputil /restart-device <instance>` (administrator). The app then
   finds the PC, and the handshake, app consent and Wi-Fi list all work.
2. **The MTU (blocking).** The iPhone and Windows agree on an ATT MTU of 527,
   so the app writes `provision_v2` in 524-byte chunks, over the 512-byte
   attribute limit, and Windows drops them before they reach the helper. The
   app spins on the Wi-Fi step, then says "Couldn't connect to device". This
   is the symptom AGENTS.md describes for BlueZ without `ExchangeMTU = 256`.
   Windows has no API or setting to cap a GATT server's MTU
   (`GattSession.MaxPduSize` is read-only), so pairing can't finish on
   Windows itself.

**What works:** pair once on another machine with this PC's identity, then
copy the pairing back (as `docs/raspberry-pi-2-headless.md` does). It was done
on a Mac with Meta's `anant/macos-client` branch:

1. Copy `identity.json` and `sdk_token` from `%LOCALAPPDATA%\musegadget\state`
   into a private folder on the Mac, and run
   `MUSEGADGET_STATE_DIR=<folder> musegadget pair` there. If the Mac's
   `/etc/ssl/cert.pem` still has the distrusted roots, point `SSL_CERT_FILE`
   at a copy without them (filter with `tls.distrusted_name`).
2. In the Muse app, add `MG-mac`.
3. Copy the new `pairing.json` back into Windows' state folder, delete the
   folder on the Mac, and run `musegadget run` on Windows.

Undo the radio rename afterwards: delete the `Local Name` value and restart
the adapter.

## Tests on Windows

From `linux/`: `python -m pytest --continue-on-collection-errors`. On this
PC (Python 3.13, cryptography 51, websockets 17.4) the result is 1364 passed,
76 failed and 5 collection errors. Every failure is a Linux-only test of
code that Windows doesn't use:

- Collection errors: `test_command_guard` (`pwd`), `test_commands`
  (`os.geteuid`), `test_install_sh` (`pty`), `test_terminal_chat` and
  `test_terminal_chat_ui` (`curses`).
- POSIX executor and fileops (`test_executor`, `test_fileops`): bash,
  `select` on pipes, uid switching. The Windows executor has its own tests.
- OpenSSL CA file and directory checks (`test_tls`). Windows reads its own
  certificate stores instead.
- BlueZ over a fake D-Bus and rfkill sysfs (7 in `test_pair`), nmcli and
  wpa_cli (`test_network*`), voice and wake word (`test_voice_cli`,
  `test_wakeword_cli`, 1 in `test_server_hosts`), drop-in commands (2 in
  `test_link_client`), POSIX file modes (`test_identity`), `mkfifo`
  (`test_send_user_msg`), `/proc` boot id faking (`test_error_report`).
- `test_config`: one test uses `select` on a pipe. The other uses a
  245-character file name, which goes past Windows' 260-character path
  limit unless long paths are turned on.

The local socket, `send-user-msg`, `--wait`, the service, the Noise link
client and the pairing flow tests all pass. A few test fixtures got a
Windows branch: an endpoint file instead of an AF_UNIX socket, and the
fake BLE server registered for `ble_server_windows` too.
`tests/test_windows_port.py` covers the new modules.

## Running on Windows

```powershell
$env:MUSEGADGET_SDK_TOKEN = '...'   # or put it in %LOCALAPPDATA%\musegadget\state\sdk_token
musegadget -v pair                  # first run builds the BLE helper into %LOCALAPPDATA%\musegadget\bin
musegadget run                      # or windows\install.ps1 for a Scheduled Task at logon
musegadget send-user-msg --wait 120 "question"
```

`musegadget pair` on Windows itself stops at the Wi-Fi step (see "Pairing
limits" above); pair on another machine and copy `pairing.json` over. Verified
end to end: after the Mac pairing, `musegadget run` on Windows registered with
Muse, and `send-user-msg --wait` returned Instagram research. `../mcp/` has an
MCP server for agents on top of it.

To keep it running without a console, `windows\run_service.pyw` runs
`musegadget run` under `pythonw.exe` and writes output to
`%LOCALAPPDATA%\musegadget\musegadget.log` (rotated at 5 MB). The Scheduled
Task used here runs it at logon and restarts it every minute if it exits:

```powershell
$py = "<venv>\Scripts\pythonw.exe"
$a = New-ScheduledTaskAction -Execute $py -Argument '"<repo>\linux\windows\run_service.pyw"' -WorkingDirectory "<repo>\linux"
$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
     -ExecutionTimeLimit 0 -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask musegadget -Action $a -Trigger $t -Settings $s
```
