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

"""`musegadget run` without a console window, for a logon Scheduled Task (run it with pythonw.exe).

Its output goes to %LOCALAPPDATA%\\musegadget\\musegadget.log, started afresh
once it passes 5 MB (the previous one is kept as musegadget.log.1).
"""

import os
import sys
from pathlib import Path

MAX_LOG_BYTES = 5 * 1024 * 1024

log_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "musegadget"
log_dir.mkdir(parents=True, exist_ok=True)
log_path = log_dir / "musegadget.log"
try:
    if log_path.stat().st_size > MAX_LOG_BYTES:
        os.replace(log_path, log_path.with_name("musegadget.log.1"))
except OSError:
    pass
log = open(log_path, "a", encoding="utf-8", buffering=1, errors="replace")
sys.stdout = sys.stderr = log

from musegadget.cli import main  # noqa: E402  (after the output is in place)

sys.exit(main(["run"]))
