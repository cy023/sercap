# sercap

[English](README.md) | 繁體中文

跨平台、輕量級、**觀察優先（Observe-First）**的 Bare-Metal UART MCP Server。

專為「**AI Agent 自動在韌體加 UART debug print → 編譯燒錄 → 自動檢視預期行為與時序**」的嵌入式除錯迴圈設計，同時把完整序列埠輸出即時寫入本機 log 檔，方便開發者隨時同步查看或事後翻查。

## 核心特色

- **輕量單一行程（零 Daemon）**：透過 MCP `stdio` 啟動，結束自動釋放序列埠，跨平台相容 Windows（`COM*`）、Ubuntu/Linux（`/dev/ttyUSB*`、`/dev/ttyACM*`）與 macOS（`/dev/cu.*`）。
- **預設 100% 唯讀安全邊界**：預設不註冊任何寫入工具；僅於明確加上 `--allow-write`（或設定 `SERCAP_ALLOW_WRITE=1`）時，才啟用極簡純文字 `sercap_write`。
- **為 Bare-Metal 打造的驗證原語**：
  - `sercap_mark`：燒錄／重開機前打檢查點，切分每一輪測試輸出。
  - `sercap_wait_for`：支援三種模式——等待 regex 命中、等待輸出靜默（`idle_ms`）、或固定時間視窗擷取（僅給 `timeout_s`，適用主迴圈／ISR 連續輸出）。
  - **毫秒時序可見度**：回傳 UTC 毫秒時間戳與相對於 `mark` 的 `+ms` 時間差。
  - **裸機髒資料防禦**：UTF-8 增量亂碼容錯、NUL 剔除、跨 chunk `\r\n` 正規化、無換行部分行 100ms 逾時刷新（避免 HardFault 前最後一行 `printf` 遺失）、ANSI 色碼剝除比對，以及選用 `auto_reconnect`（因應原生 USB-CDC 重開機瞬間重枚舉）。
- **檔案導向人機協作**：逐行 flush 寫入本地 log 檔並更新 `latest.path`（POSIX 環境另盡力維護 `latest.log` symlink），Windows 與 Linux 皆可並行即時檢視。
- **LLM Context Window 保護**：所有讀取／等待／搜尋皆有行數與字元硬上限，並支援單調 `seq` 游標正向分頁與淘汰提示。

## 安裝方式

需要 Python >= 3.10。

```bash
# 本機開發安裝（Ubuntu / Linux / macOS）
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Windows (PowerShell)
py -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
```

若使用 `uv` / `pipx`：

```bash
pipx install .
# 或直接透過 uvx 從 repo 執行
uvx --from /path/to/sercap sercap
```

## MCP 客戶端設定範例

### Ubuntu / Linux（預設唯讀模式）

```json
{
  "mcpServers": {
    "sercap": {
      "command": "/path/to/sercap/.venv/bin/sercap"
    }
  }
}
```

### Windows（PowerShell / 本機 venv）

```json
{
  "mcpServers": {
    "sercap": {
      "command": "C:\\path\\to\\sercap\\.venv\\Scripts\\sercap.exe"
    }
  }
}
```

### 啟用選用寫入模式（`--allow-write`）與自訂 log 目錄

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

也支援以環境變數設定（優先順序：CLI 參數 > 環境變數 > OS 預設）：

| 環境變數 | CLI 參數 | 說明 | 預設值 |
|----------|----------|------|--------|
| `SERCAP_LOG_DIR` | `--log-dir` | 本機 log 檔存放目錄 | Linux: `$XDG_STATE_HOME/sercap/logs`（fallback `~/.local/state/sercap/logs`）<br>Windows: `%LOCALAPPDATA%\sercap\logs`<br>macOS: `~/Library/Logs/sercap` |
| `SERCAP_MAX_BUFFER_LINES` | `--max-buffer-lines` | 單一 session 記憶體 ring buffer 行數上限 | `10000` |
| `SERCAP_ALLOW_WRITE` | `--allow-write` | 啟用 `sercap_write`（`1`/`true`/`yes`） | `false`（唯讀） |

## 人為即時檢視 Log

開啟序列埠後，`sercap_open` 與 `sercap_status` 都會直接回傳完整 `log_file` 路徑，並同時寫入 `<log_dir>/latest.path`：

- **Ubuntu / Linux / macOS**：
  ```bash
  tail -f "$(cat ~/.local/state/sercap/logs/latest.path)"
  # 或直接 tail -f ~/.local/state/sercap/logs/latest.log
  ```
- **Windows (PowerShell)**：
  ```powershell
  Get-Content -Path (Get-Content "$env:LOCALAPPDATA\sercap\logs\latest.path") -Wait
  ```

## 可用 MCP 工具一覽

| 工具 | 說明 |
|------|------|
| `sercap_list_ports` | 列出本機可用序列埠（含 VID/PID、描述、序號與開啟狀態） |
| `sercap_open` | 開啟序列埠並啟動背景擷取與即時 log 檔（支援 `auto_reconnect`） |
| `sercap_close` | 停止擷取、flush 並關閉 log 檔、釋放 OS 序列埠 |
| `sercap_status` | 檢視開啟中／斷線的 session 狀態、游標、log 路徑與寫入模式 |
| `sercap_mark` | 寫入命名檢查點（燒錄／重開機前呼叫） |
| `sercap_read` | 游標正向分頁或取尾端 N 行（附毫秒時間戳與 `+ms`） |
| `sercap_wait_for` | 等待 regex 命中、靜默完成（`idle_ms`）或固定時間視窗擷取 |
| `sercap_search` | 在記憶體 buffer 或完整本機 log 檔（`scope="file"`）中檢索 |
| `sercap_write` | 僅於 `--allow-write` 註冊；送出純文字並記錄 `[TX]` |

## 開發與測試

```bash
.venv/bin/pytest -v
.venv/bin/ruff check src tests
```

詳細設計哲學與架構決策見 [設計文件](docs/superpowers/specs/2026-12-13-sercap-design.md)。

## 貢獻者

- cy023
- Antigravity（AI 助理，共同作者）

## 授權

[MIT](LICENSE)
