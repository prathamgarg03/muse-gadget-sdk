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

## Known limitation: the advertised name

Windows reserves the advertisement's Local Name for the OS. Setting
`BluetoothLEAdvertisement.LocalName` throws, and a raw `0x09` data section is
refused (verified on this PC). The GATT service UUID is advertised. The name a
phone sees is the PC's Bluetooth name (its computer name), not
`MuseGadgetXXXXXX`. If the Muse app finds devices only by name, pairing needs
the radio's name changed for the session. See "Pairing" below.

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

## Pairing on Windows

```powershell
$env:MUSEGADGET_SDK_TOKEN = '...'   # or put it in %LOCALAPPDATA%\musegadget\state\sdk_token
musegadget -v pair                  # first run builds the BLE helper into %LOCALAPPDATA%\musegadget\bin
musegadget run                      # or windows\install.ps1 for a Scheduled Task at logon
musegadget send-user-msg --wait 120 "question"
```

In the Muse app: Settings > Devices > Developer mode > Allow community
devices, then Add Device. Because of the name limitation above, the device may
show up under this PC's Bluetooth name rather than `MuseGadgetXXXXXX`, or not
at all if the app filters by name.
