"""MCP server (stdio) that lets coding agents ask Muse questions through this PC's Muse gadget.

Our own code, Python standard library only: it speaks MCP's JSON-RPC over
stdin/stdout itself and talks to the running ``musegadget run`` service over
its local endpoint (the same path ``musegadget send-user-msg --wait`` uses).

Tools:
  ask_muse(question, session_id?, wait_seconds?)  Ask Muse and wait for its answer.
  muse_history(limit?, session_id?)               Recent questions and answers asked through this server.

Each question goes to a Muse side chat, not the user's main chat. Without a
session_id a new one is started; pass the returned session_id to follow up in
the same conversation.

Run it with the musegadget venv's Python, e.g.
  C:\\Users\\you\\Projects\\muse\\linux\\.venv\\Scripts\\python.exe C:\\...\\mcp\\muse_mcp.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "muse", "version": "0.1.0"}
DEFAULT_WAIT_S = 300
MAX_WAIT_S = 600            # the service's own limit (service.MAX_WAIT_S)
SESSION_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")
MAX_QUESTION_CHARS = 20000

TOOLS = [
    {
        "name": "ask_muse",
        "description": (
            "Ask Muse (Meta's AI assistant) a question and wait for its answer. Muse has tools other agents "
            "lack, notably researching Instagram accounts and posts. Write a self-contained question. Each call "
            "without session_id starts a new Muse side chat; pass the session_id from a previous result to ask a "
            "follow-up in the same conversation. Answers usually take 10-120 seconds."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "What to ask Muse."},
                "session_id": {"type": "string",
                               "description": "Continue this Muse side chat (from an earlier ask_muse result)."},
                "wait_seconds": {"type": "integer", "minimum": 1, "maximum": MAX_WAIT_S,
                                 "description": f"How long to wait for the answer. Default {DEFAULT_WAIT_S}."},
            },
            "required": ["question"],
        },
    },
    {
        "name": "muse_history",
        "description": "Recent questions sent with ask_muse and Muse's answers, newest first (kept on this PC).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "How many. Default 10."},
                "session_id": {"type": "string", "description": "Only this side chat."},
            },
        },
    },
]


def _base_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "musegadget"


HISTORY_FILE = Path(os.environ.get("MUSE_MCP_HISTORY") or _base_dir() / "mcp-history.jsonl")
_history_lock = threading.Lock()


# -- Talking to the musegadget service ----------------------------------------

def _ask_service(request: dict, wait_s: int) -> dict:
    """Send one request to the running service and return its JSON reply."""
    from musegadget import config

    if sys.platform == "win32":
        from musegadget import winplat
        sock = winplat.connect_local(config.socket_path(), timeout=10)
    else:
        import socket
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect(str(config.socket_path()))
    with sock:
        sock.settimeout(wait_s + 30)
        sock.sendall(json.dumps(request).encode() + b"\n")
        line = sock.makefile("rb").readline()
    if not line:
        raise ConnectionError("the musegadget service closed the connection without answering")
    return json.loads(line)


def ask_muse(args: dict) -> tuple[str, bool]:
    question = args.get("question")
    if not isinstance(question, str) or not question.strip():
        return "question is required", True
    if len(question) > MAX_QUESTION_CHARS:
        return f"question is over {MAX_QUESTION_CHARS} characters", True
    session_id = args.get("session_id") or str(uuid.uuid4())
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        return "session_id must be letters, digits and dashes", True
    wait_s = args.get("wait_seconds", DEFAULT_WAIT_S)
    if not isinstance(wait_s, int) or isinstance(wait_s, bool) or not 1 <= wait_s <= MAX_WAIT_S:
        return f"wait_seconds must be a whole number from 1 to {MAX_WAIT_S}", True

    started = time.time()
    try:
        reply = _ask_service({"message": question, "session_id": session_id, "wait": wait_s}, wait_s)
    except (OSError, ValueError) as exc:
        return (f"Couldn't reach the musegadget service on this PC ({exc}). Is `musegadget run` running?"), True

    if not reply.get("ok"):
        unknown = reply.get("sent") == "unknown"
        text = f"{'May not have been delivered' if unknown else 'Not delivered'}: {reply.get('error') or reply}"
        _record(session_id, question, None, text, started)
        return text, True
    answer = reply.get("reply")
    detail = reply.get("detail") or ""
    if not isinstance(answer, str):
        text = f"Sent to Muse (session_id {session_id}), but no answer came: {detail}"
        _record(session_id, question, None, text, started)
        return text, True
    note = f"\n\n[Muse was still answering: {detail}]" if reply.get("partial") else ""
    _record(session_id, question, answer, detail if reply.get("partial") else "", started)
    body = answer or "(Muse finished without a text answer.)"
    return f"{body}{note}\n\nsession_id: {session_id}", False


def _record(session_id: str, question: str, answer: str | None, problem: str, started: float) -> None:
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)), "session_id": session_id,
             "question": question, "answer": answer, "problem": problem or None,
             "seconds": round(time.time() - started, 1)}
    try:
        with _history_lock:
            HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(HISTORY_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def muse_history(args: dict) -> tuple[str, bool]:
    limit = args.get("limit", 10)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        return "limit must be a whole number from 1 to 50", True
    session_id = args.get("session_id")
    try:
        with _history_lock:
            lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    except OSError as exc:
        return f"Couldn't read the history: {exc}", True
    entries = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if session_id and entry.get("session_id") != session_id:
            continue
        entries.append(entry)
        if len(entries) >= limit:
            break
    if not entries:
        return "No questions asked through this server yet.", False
    return json.dumps(entries, ensure_ascii=False, indent=2), False


HANDLERS = {"ask_muse": ask_muse, "muse_history": muse_history}


# -- MCP over stdio (JSON-RPC 2.0, one message per line) ----------------------

_out_lock = threading.Lock()


def _send(message: dict) -> None:
    data = json.dumps(message, ensure_ascii=False) + "\n"
    with _out_lock:
        sys.stdout.write(data)
        sys.stdout.flush()


def _result(msg_id, result: dict) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def _call_tool(msg_id, params: dict) -> None:
    name = params.get("name")
    handler = HANDLERS.get(name)
    if handler is None:
        _error(msg_id, -32602, f"unknown tool: {name}")
        return
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        _error(msg_id, -32602, "arguments must be an object")
        return
    try:
        text, is_error = handler(args)
    except Exception as exc:  # noqa: BLE001 - report to the agent rather than die
        text, is_error = f"{type(exc).__name__}: {exc}", True
    _result(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_error})


def handle(message: dict) -> None:
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}
    if msg_id is None:          # a notification (initialized, cancelled, ...): nothing to answer
        return
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        _result(msg_id, {"protocolVersion": version, "capabilities": {"tools": {}},
                         "serverInfo": SERVER_INFO,
                         "instructions": "Use ask_muse for questions only Muse can answer, such as Instagram "
                                         "research. Answers come from the user's own Muse account."})
    elif method == "ping":
        _result(msg_id, {})
    elif method == "tools/list":
        _result(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        # Answers take a while; run each call on its own thread so pings and other calls still get answers.
        threading.Thread(target=_call_tool, args=(msg_id, params), daemon=True).start()
    else:
        _error(msg_id, -32601, f"method not found: {method}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            _error(None, -32700, "parse error")
            continue
        if isinstance(message, list):
            for item in message:
                if isinstance(item, dict):
                    handle(item)
        elif isinstance(message, dict):
            handle(message)


if __name__ == "__main__":
    main()
