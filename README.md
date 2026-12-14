# sercap

English | [繁體中文](README.zh-TW.md)

A cross-platform, lightweight, **observe-first** bare-metal UART MCP server.

Built for the embedded debug loop where an AI agent adds UART debug prints to firmware, builds and flashes it, then verifies the expected behavior and timing. The full serial output is also written to a local log file in real time, so developers can follow along or review it afterwards.

## Features

- **Single lightweight process (no daemon)**: started over MCP `stdio`; the serial port is released when it exits. Works on Windows (`COM*`), Linux (`/dev/ttyUSB*`, `/dev/ttyACM*`) and macOS (`/dev/cu.*`).
- **Read-only by default**: no write tool is registered unless you pass `--allow-write` (or set `SERCAP_ALLOW_WRITE=1`), which enables a minimal plain-text `sercap_write`.
- **Verification primitives for bare metal**:
  - `sercap_mark`: set a checkpoint before flashing/rebooting to separate each test round.
  - `sercap_wait_for`: three modes — wait for a regex match, wait for output silence (`idle_ms`), or capture a fixed time window (only `timeout_s`, for continuous main-loop/ISR output).
  - **Millisecond timing**: UTC millisecond timestamps and `+ms` offsets relative to the last mark.
  - **Dirty-data defenses**: incremental UTF-8 decoding with error tolerance, NUL stripping, cross-chunk `\r\n` normalization, a 100 ms flush for partial lines (so the last `printf` before a HardFault is not lost), ANSI-stripped matching, and optional `auto_reconnect` for native USB-CDC boards that re-enumerate on reset.
- **File-based human collaboration**: every line is flushed to a local log and `latest.path` is updated (on POSIX a best-effort `latest.log` symlink too), so you can tail it live on Windows or Linux.
- **LLM context protection**: all read/wait/search calls have hard line and character caps, with monotonic `seq` cursor pagination and eviction hints.

## Installation

Requires Python >= 3.10.

```bash
# Local development install (Linux / macOS)
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Windows (PowerShell)
py -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
```

With `uv` / `pipx`:

```bash
pipx install .
# or run straight from the repo with uvx
uvx --from /path/to/sercap sercap
```

## MCP client configuration

### Linux (default read-only mode)

```json
{
  "mcpServers": {
    "sercap": {
      "command": "/path/to/sercap/.venv/bin/sercap"
    }
  }
}
```

### Windows (PowerShell / local venv)

```json
{
  "mcpServers": {
    "sercap": {
      "command": "C:\\path\\to\\sercap\\.venv\\Scripts\\sercap.exe"
    }
  }
}
```

### Optional write mode (`--allow-write`) and custom log directory

```json
{
  "mcpServers": {
    "sercap": {
      "command": "sercap",
      "args": ["--allow-write", "--log-dir", "/tmp/sercap-logs"]
    }
  }
}
```

Environment variables are also supported (precedence: CLI flag > environment variable > OS default):

| Environment variable | CLI flag | Description | Default |
|----------------------|----------|-------------|---------|
| `SERCAP_LOG_DIR` | `--log-dir` | Local log directory | Linux: `$XDG_STATE_HOME/sercap/logs` (fallback `~/.local/state/sercap/logs`)<br>Windows: `%LOCALAPPDATA%\sercap\logs`<br>macOS: `~/Library/Logs/sercap` |
| `SERCAP_MAX_BUFFER_LINES` | `--max-buffer-lines` | Per-session in-memory ring buffer size (lines) | `10000` |
| `SERCAP_ALLOW_WRITE` | `--allow-write` | Enable `sercap_write` (`1`/`true`/`yes`) | `false` (read-only) |

## Viewing the log live

After a port is opened, `sercap_open` and `sercap_status` return the full `log_file` path and also write it to `<log_dir>/latest.path`:

- **Linux / macOS**:
  ```bash
  tail -f "$(cat ~/.local/state/sercap/logs/latest.path)"
  # or: tail -f ~/.local/state/sercap/logs/latest.log
  ```
- **Windows (PowerShell)**:
  ```powershell
  Get-Content -Path (Get-Content "$env:LOCALAPPDATA\sercap\logs\latest.path") -Wait
  ```

## MCP tools

| Tool | Description |
|------|-------------|
| `sercap_list_ports` | List local serial ports (VID/PID, description, serial number, open state) |
| `sercap_open` | Open a port, start background capture and the live log (supports `auto_reconnect`) |
| `sercap_close` | Stop capture, flush and close the log, release the OS port |
| `sercap_status` | Show open/disconnected session state, cursors, log path and write mode |
| `sercap_mark` | Write a named checkpoint (call before flashing/rebooting) |
| `sercap_read` | Cursor-forward pagination or last-N lines (with ms timestamps and `+ms`) |
| `sercap_wait_for` | Wait for a regex match, silence (`idle_ms`) or a fixed time window |
| `sercap_search` | Search the in-memory buffer or the full local log (`scope="file"`) |
| `sercap_write` | Registered only with `--allow-write`; sends plain text and logs `[TX]` |

## Development and testing

```bash
.venv/bin/pytest -v
.venv/bin/ruff check src tests
```

See the [design document](docs/superpowers/specs/2026-12-13-sercap-design.md) (Traditional Chinese) for design philosophy and architecture decisions.

## Contributors

- cy023
- Antigravity (AI assistant, co-author)

## License

[MIT](LICENSE)
