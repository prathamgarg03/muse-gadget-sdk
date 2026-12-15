# Muse MCP server

A small MCP server (stdio, Python standard library only) that lets coding
agents ask Muse questions through this PC's Muse gadget, for example to
research Instagram accounts and posts.

It needs the gadget paired and `musegadget run` running (see
`linux/PORTING.md`). It talks to the service over its local endpoint, the
same path as `musegadget send-user-msg --wait`.

## Tools

| Tool | What it does |
|---|---|
| `ask_muse(question, session_id?, wait_seconds?)` | Sends the question to a Muse side chat and returns the answer plus its `session_id`. Without `session_id` it starts a new side chat; pass one back to follow up. `wait_seconds` is 1-600 (default 300). |
| `muse_history(limit?, session_id?)` | Questions and answers asked through this server, newest first, from `%LOCALAPPDATA%\musegadget\mcp-history.jsonl`. |

Questions never go to your main Muse chat.

## Register it

Command: the musegadget venv's Python; argument: this script.

```json
{
  "mcpServers": {
    "muse": {
      "command": "C:\\Users\\gargp\\Projects\\muse\\linux\\.venv\\Scripts\\python.exe",
      "args": ["C:\\Users\\gargp\\Projects\\muse\\mcp\\muse_mcp.py"]
    }
  }
}
```

Claude Code: `claude mcp add muse -s user -- C:\Users\gargp\Projects\muse\linux\.venv\Scripts\python.exe C:\Users\gargp\Projects\muse\mcp\muse_mcp.py`

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.muse]
command = 'C:\Users\gargp\Projects\muse\linux\.venv\Scripts\python.exe'
args = ['C:\Users\gargp\Projects\muse\mcp\muse_mcp.py']
```
