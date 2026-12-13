# `sercap` 專案架構與設計文件

> **跨平台輕量級 Bare-Metal UART MCP Server**

- **日期**：2026-12-13
- **版本／狀態**：v1.0（設計定稿，可供查閱與後續實作／調整）
- **專案正式名稱**：`sercap`
  - Python 套件與 CLI 指令：`sercap`
  - MCP Server 名稱：`sercap_mcp`
  - 工具前綴：`sercap_*`
  - 環境變數前綴：`SERCAP_*`
- **工作目錄備註**：目前文件置於現有工作區 `serd`；後續建置時可維持原目錄開發，或由使用者自行將目錄更名為 `sercap`。

---

## 1. 意圖與核心使用情境（Intent & Primary Workflow）

### 解決什麼問題
在 bare-metal 嵌入式開發中，開發者經常需要透過 UART 輸出驗證韌體行為。將 AI Agent 引入開發流程後，最核心的使用情境是：

> **Agent 自動在韌體程式碼加入 UART debug print → 編譯 → 燒錄並重開機 → 透過 `sercap` 自動擷取並檢視預期行為與時序 → 判讀異常或確認通過 → 調整程式碼／清理暫時輸出**

沒有專為此情境設計的 UART MCP 時，開發者必須手動在終端機盯著畫面並複製貼上 log，打斷自動化除錯迴圈；另一方面，許多既有的序列埠工具要嘛過重（常駐 daemon、複雜終端模擬），要嘛不適合 bare-metal（無背景緩衝導致漏接開機前幾行、容易被大量 `printf` 塞爆 LLM context、跨平台體驗差）。

`sercap` 的定位是一個**輕量、跨平台（Windows、Ubuntu/Linux、macOS）、單一行程的 MCP Server**：讓 Agent 能全自動串接 UART 觀察與驗證流程，同時把完整輸出即時寫入本機 log 檔，方便開發者隨時透過 `tail -f` / PowerShell `Get-Content -Wait` 即時觀看，或在事後回溯每一輪修改的實驗紀錄。

---

## 2. 設計哲學與架構原則（Design Philosophy）

這六條原則是 `sercap` 的核心邊界；日後調整功能或擴充時，建議優先檢查是否仍符合這些取捨：

1. **單一行程、零常駐負擔（Single-Process, Zero-Daemon）**
   MCP Server 走本機 `stdio`，生命週期完全跟隨 Agent session，結束即自動釋放序列埠。不引入常駐背景 daemon 或跨平台 IPC（Unix Socket / Named Pipe），把部署、權限與維運複雜度降到最低。
2. **觀察優先、寫入顯式授權（Observe-First, Opt-In Write）**
   Bare-metal 除錯絕大多數時間只需要「看」而不需要「輸入」。預設以 100% 唯讀模式運作，不註冊寫入工具，消除 Agent 誤送字元干擾開發板的風險；只有在明確傳入 `--allow-write`（或 `SERCAP_ALLOW_WRITE=1`）時，才啟用極簡純文字寫入逃生口。
3. **檔案導向的人機協作（File-Backed Human Observability）**
   不為了解決「人類也想看」而做複雜的多人終端機多工器。改以逐行 flush、允許並行讀取的本機 log 檔作為人機共用介面——開發者在 Linux 用 `tail -f`、在 Windows 用 `Get-Content -Wait` 都能即時觀看，而且天然留下按測試輪次（`[MARK]`）分段的除錯紀錄。
4. **保護 Agent Context Window（Bounded & Cursor-Driven I/O）**
   Bare-metal 韌體在主迴圈或 ISR 加上 `printf` 後，短時間內就可能輸出數千行。所有讀取／等待／搜尋工具都內建硬上限（行數與字元數），並以單調遞增序號 `seq` 與 `mark` 檢查點進行精準切片，避免一次傾倒大量原始 log 浪費 token 或淹沒關鍵錯誤。
5. **針對裸機髒環境防禦（Fault-Tolerant Embedded I/O）**
   設計上假設以下情況必然發生：重開機與切換 baud rate 瞬間會出現非 UTF-8 亂碼與 NUL 位元組、MCU 在 HardFault 前最後一行 `printf` 可能來不及印 `\n`、原生 USB-CDC 板子重開機時裝置會短暫消失再重現、韌體隨時可能卡死不再吐字。所有解碼、逾時刷新、重連與等待狀態機都圍繞這些常態打造。
6. **硬體無關的可測試性（Hardware-Independent Testability）**
   將底層 `pyserial` 隔離在極薄的 `SerialTransport` 抽象介面之後，讓所有切行、亂碼容錯、部分行逾時、斷線重連、等待狀態機與 MCP 工具契約測試都能在無實體開發板的 Windows / Linux 環境下秒級跑完。

---

## 3. 目標、非目標與反目標

### 目標（Goals）
- **跨平台一致體驗**：在 Windows（`COM*`）、Ubuntu/Linux（`/dev/ttyUSB*`、`/dev/ttyACM*`、`/dev/serial/by-id/*`）與 macOS（`/dev/cu.*`）皆可透過標準 Python 生態（`uvx` / `pipx` / `pip`）直接安裝執行。
- **不漏接開機與行為輸出**：背景讀取執行緒在開埠期間持續將資料寫入記憶體 ring buffer 與本機 log 檔。
- **支援「插 log → 燒錄 → 驗證行為」完整迴圈**：
  - `sercap_mark`：每輪燒錄／重開機前打檢查點，區隔不同韌體版本的輸出。
  - `sercap_wait_for`：支援三種裸機驗證模式——等特定關鍵字（regex）、等輸出靜默（`idle_ms`）、或擷取固定時間視窗（僅給 `timeout_s`，適用連續週期輸出）。
  - **毫秒級時序可見度**：每行輸出帶 UTC 毫秒時間戳，搭配 `mark` 查詢時附上相對毫秒差（`+ms`），方便 Agent 直接驗證初始化耗時、timer 週期與 watchdog 行為。
  - **選用 `auto_reconnect`**：支援原生 USB-CDC 板子重開機短暫掉埠後自動重連。
- **單 port 零摩擦、多 port 保留彈性**：僅開啟單一裝置時工具免填 `session_id`；底層仍以 registry 管理多組 session。

### 非目標（Non-Goals，v1 明確不做）
- 常駐背景 daemon、IPC 多工與人工即時雙向輸入（attach console）。
- 互動式終端機模擬器（VT100 畫面緩衝、複雜 shell prompt expect）。
- 硬體控制線操作（DTR / RTS 重開機或進 bootloader、UART Break）。
- 二進位封包解析或傳輸協定（Modbus、XMODEM/YMODEM、hex framer）。
- 遠端網路序列埠服務（Streamable HTTP、RFC 2217、TCP bridge）。
- 內建編譯／燒錄器呼叫（維持單一職責，由 Agent 自行串接外部 OpenOCD / probe-rs / J-Link / esptool 等工具）。

### 反目標（Anti-Goals，技術上能動但也視為失敗）
- 單次回傳過量原始 UART 輸出撐爆 LLM context。
- 目標板卡死或無輸出時工具無限期阻塞。
- 亂碼／NUL 位元組導致讀取執行緒崩潰或汙染 JSON-RPC `stdout`。
- 服務結束後殘留未釋放的序列埠，或在 Windows 上因 symlink 權限不足（`WinError 1314`）或獨佔鎖檔導致開埠失敗／無法並行讀取 log。
- 將內部除錯訊息印到 `stdout` 破壞 MCP `stdio` 協定（所有內部日誌一律寫向 `stderr`）。

---

## 4. 評估過的架構方案（Approaches）

| 方案 | 架構概要 | 取捨與評估 | 結果 |
|------|----------|------------|------|
| **方案 A（採用）** | **單一行程狀態式 MCP Server（Python + FastMCP + pyserial）+ 背景讀取執行緒 + 即時 Log 檔鏡像** | Agent 可完全自主跑完「開埠 → mark → 燒錄重開 → wait_for / 驗證時序 → 關埠」迴圈；`pyserial` + `pyproject.toml` 在 Windows / Ubuntu 跨平台最成熟；人工可透過 log 檔即時觀看與事後回溯。缺點為 session 重啟時 port 會關閉重開，且人工需雙向輸入前須先請 Agent 釋放 port。 | **採用**（使用者選定） |
| **方案 B** | **純檔案解耦架構（外部工具如 `tio --log` 收檔 + 唯讀 MCP 讀檔）** | 極致 Unix 風格、不搶 port、可通用於 QEMU/RTT log；但 Agent 無法自主開關 port、設 baud rate 或做自動重連，每次除錯前須先手動起好外部工具，自動化流程不完整。 | 放棄 |
| **方案 C** | **常駐背景 Daemon（`serd`）+ IPC + CLI attach + MCP 轉接層** | 支援人工與 Agent 同步雙向操作；但需維護 daemon 生命週期與跨平台 IPC 差異（Unix Socket vs Windows Named Pipe），對 bare-metal 觀察情境過度設計。 | 放棄 |
| **方案 D** | **無狀態 MCP（每次 tool call 才開啟序列埠）** | 實作最簡單，但 bare-metal 在燒錄／重開機瞬間即輸出關鍵 log，延遲開埠必然漏接資料。 | 放棄 |

---

## 5. 系統架構與模組劃分

### 5.1 整體資料流

```text
MCU (UART)
   │  (COMx / /dev/ttyUSBx / /dev/ttyACMx)
   ▼
PySerialTransport (實作 SerialTransport Protocol；測試時換成 FakeSerialTransport)
   │
   ▼
SerialSession 背景讀取執行緒
   │  (timeout=50ms, UTF-8 增量容錯解碼, 部分行逾時刷新, 選用 auto_reconnect)
   ├──► RingBuffer (單調遞增 seq、checkpoint 標記、threading.Condition 喚醒)
   └──► LogFileWriter (逐行 flush、UTF-8 允許並行讀取、更新 latest.path 與盡力 symlink)
           │
           ▼
SessionManager (多 port registry、預設 active session 解析、寫入守門、lifespan 統一清理)
           │
           ▼
FastMCP Server ("sercap_mcp", stdio transport)
   ├── 預設常駐工具（純觀察與生命週期管理）：
   │     sercap_list_ports, sercap_open, sercap_close, sercap_status,
   │     sercap_mark, sercap_read, sercap_wait_for, sercap_search
   └── 僅於 --allow-write / SERCAP_ALLOW_WRITE=1 動態註冊：
         sercap_write
```

### 5.2 專案目錄結構

採用標準 Python `src/` layout，相容 `uvx`、`pipx`、`pip install -e .` 與 `python -m sercap`：

```text
<repo-root>/
├── pyproject.toml
├── README.md
├── docs/
│   └── superpowers/
│       └── specs/
│           └── 2026-12-13-sercap-design.md
├── src/
│   └── sercap/
│       ├── __init__.py
│       ├── __main__.py        # CLI 進入點：解析參數、設定 stderr logging、啟動 stdio MCP
│       ├── config.py          # 跨平台預設路徑、環境變數（SERCAP_*）與執行期設定
│       ├── transport.py       # SerialTransport Protocol、PySerialTransport、port 掃描封裝
│       ├── buffer.py          # LogEntry 資料結構、RingBuffer、游標分頁與截斷追蹤
│       ├── log_writer.py      # 跨平台即時 flush log 寫入器、latest.path 與盡力 symlink
│       ├── session.py         # SerialSession：背景讀取執行緒、解碼／部分行刷新、斷線與自動重連、wait_for 狀態機、條件寫入
│       ├── manager.py         # SessionManager：多 session 管理、預設 session 解析、關閉與清理
│       ├── formatters.py      # 共用 Markdown / JSON 格式化（含毫秒時間戳與 +ms）、跨平台錯誤指引
│       └── server.py          # create_server(config) 工廠函式、lifespan、Pydantic 模型與條件式工具註冊
└── tests/
    ├── fakes.py               # FakeSerialTransport（模擬位元組流、部分行、斷線／重連、亂碼、寫入記錄）
    ├── test_buffer.py
    ├── test_log_writer.py
    ├── test_session.py
    ├── test_manager.py
    └── test_server.py
```

---

## 6. 核心設計細節

### 6.1 技術棧、CLI 參數與雙層寫入守門
- **Python**：`>= 3.10`（相容 Ubuntu LTS、Windows 最新 Python 與本機 Python 3.14）。
- **核心相依**（保持極簡）：`mcp`（FastMCP）、`pyserial`、`pydantic`（v2）。
- **進入點**：`sercap = "sercap.__main__:main"`（亦支援 `python -m sercap`）。
- **執行期設定優先順序**：CLI 參數 > 環境變數 > 內建預設值：
  - `--log-dir <path>` / `SERCAP_LOG_DIR`：自訂 log 輸出目錄。
  - `--max-buffer-lines <int>` / `SERCAP_MAX_BUFFER_LINES`：記憶體 ring buffer 上限（預設 `10000`）。
  - `--allow-write` / `SERCAP_ALLOW_WRITE`（`1`/`true`/`yes`）：預設 `False`（純唯讀模式）。
- **雙層寫入守門**：
  1. **工具層**：`create_server(config)` 僅在 `config.allow_write == True` 時向 `FastMCP` 註冊 `sercap_write`；預設模式下 MCP `tools/list` 完全不暴露寫入工具。
  2. **核心層**：`SessionManager.write()` 與 `SerialSession.write()` 亦檢查 `allow_write`，未開啟時拋出 `PermissionError`。
- **日誌紀律**：所有內部診斷訊息一律輸出到 `sys.stderr`，絕不寫入 `sys.stdout`。

### 6.2 資料模型與裸機解碼規則（`buffer.py` / `session.py`）
每筆擷取記錄為不可變的 `LogEntry`：
- `seq: int`：每個 session 獨立的 1-based 單調遞增序號（即使舊資料遭 ring buffer 淘汰仍持續遞增）。
- `ts: datetime`：UTC 毫秒精度時間戳記（同時保存 `monotonic_ms: float` 或直接由 `ts` 計算與 `mark`／基準時間的相對毫秒差 `+ms`，不受系統校時跳動影響時優先採 `monotonic_ms` 計算差值）。
- `kind: Literal["rx", "tx", "marker", "event"]`：區分 MCU 輸出、送出文字、檢查點與生命週期事件。
- `text: str`：解碼後的單行文字（去除結尾換行符）。
- `partial: bool`：是否為無換行逾時刷出的殘行（預設 `False`）。

**Bare-metal 專屬解碼與緩衝處理**：
1. **亂碼與 NUL 容錯**：以 `codecs.getincrementaldecoder("utf-8")(errors="replace")` 增量解碼（避免多位元組 UTF-8 跨 chunk 被切斷時誤判為亂碼），並移除或轉義 `\x00`（NUL）。
2. **換行符正規化**：正確處理 `\r\n`、`\n` 與獨立 `\r`，不把 `\r\n` 誤拆成多餘空行。
3. **部分行逾時刷新（Partial-line flush）**：若韌體印出 `printf("fault pc=0x%x", pc)` 後未換行即停機或 HardFault，背景執行緒在 `partial_flush_ms`（預設 `100ms`）內無後續位元組時，會將殘留緩衝以 `partial=True` 刷出為 `LogEntry`，避免遺失當機前最後一行。
4. **ANSI 色碼處理**：`text` 與 log 檔保留原始解碼文字；`sercap_wait_for` 與 `sercap_search` 在比對時預設剝除 ANSI escape sequence（`strip_ansi=True`），確保 `^ERROR:` 不受前綴色碼影響。
5. **Ring Buffer 淘汰與截斷告知**：預設保留 `10,000` 行。若請求的 `since_seq` 早於現存最舊 `seq`，明確回傳 `truncated: true` 與 `dropped_count`，並提示查閱完整本機 log 檔。

### 6.3 序列埠生命週期、斷線處理與選用 `auto_reconnect`（`session.py` / `manager.py`）
- **背景讀取執行緒**：以 `timeout=0.05` 秒循環呼叫 `read(4096)`，兼顧低延遲、低 CPU 佔用、部分行逾時刷新與即時停止回應。
- **不操弄 DTR/RTS**：僅設定 `baudrate`、`bytesize=8`、`parity="N"`、`stopbits=1`。
- **狀態機**：`open` / `reconnecting` / `disconnected` / `closed`。
- **斷線行為（依 `auto_reconnect` 切換）**：
  - 預設 `auto_reconnect=False`（適合外接 USB-UART 與需要外部工具共用串口燒錄的情境）：遇到 `SerialException` / `OSError` 時寫入 `[EVENT] disconnected: ...`、狀態轉為 `disconnected`、立即喚醒所有 `wait_for`，同時保留 buffer 與 log 檔供事後檢查。
  - 開啟 `auto_reconnect=True`（適合原生 USB-CDC 開發板在每次燒錄重啟時短暫消失再重現的情境）：遇斷線時寫入 `[EVENT] reconnecting: ...`、狀態轉為 `reconnecting`，背景執行緒先釋放舊句柄並以短間隔（例如 `200ms`）嘗試重開同一 `port`，成功後寫入 `[EVENT] reconnected` 並恢復 `open` 繼續擷取（期間仍不阻塞 `read`／`status`，且若呼叫 `sercap_close` 會立即中止重連迴圈；進行中的 `sercap_wait_for` 不會因短暫重枚舉提早中斷，會等到條件達成或 `timeout_s` 屆滿）。
- **預設 Session 解析**：未指定 `session_id` 時，若僅有 1 個 session 則自動選用；若開啟多個 session 則回傳錯誤並列出所有可用 `session_id`。
- **優雅清理（Lifespan Cleanup）**：透過 `FastMCP(..., lifespan=...)` 在服務結束時關閉所有序列埠與 log 檔案句柄。

### 6.4 跨平台 Log 檔與人為檢視（`log_writer.py` / `config.py`）
- **預設 Log 目錄**（`--log-dir` > `SERCAP_LOG_DIR` > OS 慣例目錄）：
  - **Windows**：`%LOCALAPPDATA%\sercap\logs`（fallback `~/AppData/Local/sercap/logs`）
  - **Linux / Ubuntu**：`$XDG_STATE_HOME/sercap/logs`（fallback `~/.local/state/sercap/logs`）
  - **macOS**：`~/Library/Logs/sercap`
- **檔名格式**：`YYYYMMDD-HHMMSS_<sanitized_port>.log`（例：`20261213-231500_COM3.log`、`20261213-231500_ttyUSB0.log`）。
- **並行讀取友善**：UTF-8 開啟並逐筆 `flush()`，不加獨佔鎖，確保 Linux `tail -f` 與 Windows PowerShell `Get-Content -Path "<path>" -Wait` 可即時同步查看。
- **Log 行格式**：
  ```text
  [2026-12-13T15:15:01.123Z] [RX] === Bootloader v1.2 ===
  [2026-12-13T15:15:02.004Z] [MARK] --- iter_01_dma_fix ---
  [2026-12-13T15:15:02.156Z] [RX] [DBG] dma_irq_cnt=1 elapsed=152ms
  [2026-12-13T15:15:03.410Z] [RX~] HardFault at PC=0x08001234
  [2026-12-13T15:15:03.520Z] [EVENT] disconnected: device disconnected
  ```
  （`[RX~]` 代表 `partial=True` 的未換行逾時刷新輸出；開啟 `--allow-write` 並送出資料時記錄為 `[TX]`。）
- **最新 Log 定位**：
  - 每次開埠必更新 `<log_dir>/latest.path`（寫入最新 log 檔絕對路徑，Windows / Linux 100% 相容）。
  - 在 POSIX 與具備權限的環境盡力更新 `<log_dir>/latest.log` symlink（失敗靜默忽略，絕不讓開埠報錯）。
  - `sercap_open` 與 `sercap_status` 回傳完整 `log_file` 路徑及對應當前 OS 的即時檢視指令提示。

### 6.5 查詢、時序顯示與等待語意規格

#### A. 共用游標與 `since_mark` 規則（`read` / `wait_for` / `search`）
1. **未設 mark 就傳 `since_mark=True`**：回傳明確可行動錯誤（`Error: No mark set on session '<id>'. Call sercap_mark first, or omit since_mark / pass since_seq=0.`），絕不靜默退回過時舊資料。
2. **`since_seq` 與 `since_mark=True` 互斥**：同時提供時由 Pydantic 回報驗證錯誤。
3. **嚴格大於邊界（`entry.seq > since_seq`）**：將上次的 `next_seq` 傳入下一次 `since_seq` 不會重複讀到同一行；`since_mark=True` 等同以 `last_mark_seq` 為起點。

#### B. 毫秒時間戳與相對時間差（`+ms`）
- `sercap_read` 與 `sercap_wait_for` 回傳每筆記錄時：
  - **JSON 格式**：包含 `seq`、`ts`（ISO-8601 UTC 毫秒）、`delta_ms`（相對於基準點 `mark` 或本次視窗起點／session 開啟時間的毫秒數）、`kind`、`text`、`partial`。
  - **Markdown 格式**：精簡呈現如 `[15:15:02.156 +152ms] [RX] [DBG] dma_irq_cnt=1`（無 `mark` 基準時呈現時間戳與相鄰／相對起點毫秒差），讓 Agent 一眼看懂行為時序且不浪費 token。

#### C. `sercap_read` 範圍與分頁方向
1. **未提供 `since_seq`、`since_mark`、`tail` 時**：預設取**最新 `limit` 行（tail）**。
2. **提供 `since_seq` 或 `since_mark=True`（無 `tail`）時**：採**正向分頁**，從起點往後回傳最多 `limit` 行（且受 `max_chars` 上限約束），附 `has_more` 與 `next_seq` 供續讀。
3. **`tail` 可與 `since_seq` / `since_mark=True` 併用**：表示「取該起點之後的最後 `tail` 行（受 `limit` / `max_chars` 約束）」。

#### D. `sercap_wait_for` 狀態機（三種驗證模式）
1. **模式彈性**：`pattern` 與 `idle_ms` 皆為選填：
   - **僅提供 `pattern`**：等待 regex 命中（`status="matched"`）或逾時（`status="timeout"`）。
   - **僅提供 `idle_ms`**：先等到起點後**至少一筆新 `rx` 輸出**，再等到連續靜默達 `idle_ms`（`status="idle"`）；若在 `timeout_s` 內始終無任何新輸出，回傳 `status="timeout"`。
   - **同時提供 `pattern` 與 `idle_ms`**：採 **OR** 語意——命中 regex（`status="matched"`）或收字後靜默達 `idle_ms`（`status="idle"`）任一先發生即提早返回。
   - **兩者皆不提供（固定時間視窗擷取）**：持續收集輸出直到 `timeout_s` 屆滿並回傳 `status="window_complete"`，專為「主迴圈／ISR 持續印出週期性 debug print，想收 2～3 秒觀察行為」的情境設計。
2. **預設起點**：若未提供 `since_seq` 與 `since_mark=True`，從呼叫當下最新的 `seq` 往後等（不誤中舊 log）。
3. **只對 `rx` 行觸發**：`pattern` 比對與 `idle_ms` 活動認定僅針對 `kind="rx"`；若 `auto_reconnect=False` 且 session 斷線或被關閉，立即喚醒回傳 `status="disconnected"`。
4. **回傳視窗截斷方向**：起點至結束期間行數超過 `max_return_lines`（預設 `100`，上限 `500`）或字元上限時，保留**尾段（含命中行與前方上下文）**，並回傳 `omitted_leading_lines` 與 `next_seq`。

---

## 7. MCP 工具介面設計（`sercap_mcp`）

所有工具統一使用 `sercap_` 前綴、Pydantic v2 嚴格驗證（`extra="forbid"`）、標準 MCP annotations，並支援 `response_format: "markdown" | "json"`（預設 `"markdown"`）。所有可能阻塞的 I/O 皆以 `asyncio.to_thread` 執行，不阻塞 MCP event loop。

| 工具名稱 | 用途 | 關鍵參數 | Annotations |
|----------|------|----------|-------------|
| `sercap_list_ports` | 列出本機可用序列埠（含 VID/PID、描述、序號與開啟狀態） | `response_format` | `readOnly=True`, `idempotent=True`, `openWorld=False` |
| `sercap_open` | 開啟序列埠並啟動背景擷取與即時 log 檔 | `port`, `baudrate=115200`, `name?`, `bytesize=8`, `parity="N"`, `stopbits=1`, `auto_reconnect=False`, `log_path?`, `response_format` | `readOnly=False`, `destructive=False`, `idempotent=False`, `openWorld=True` |
| `sercap_close` | 停止擷取／重連、flush 並關閉 log 檔、釋放 OS 序列埠 | `session_id?`, `response_format` | `readOnly=False`, `destructive=False`, `idempotent=True`, `openWorld=True` |
| `sercap_status` | 檢視 session 狀態、游標、log 路徑、`auto_reconnect`、`allow_write` 與錯誤資訊 | `session_id?`, `response_format` | `readOnly=True`, `idempotent=True`, `openWorld=False` |
| `sercap_mark` | 寫入命名檢查點並記錄 `last_mark_seq` 與基準時間戳 | `label="mark"`, `session_id?`, `response_format` | `readOnly=False`, `destructive=False`, `idempotent=False`, `openWorld=False` |
| `sercap_read` | 增量讀取或取尾端 N 行（附毫秒時間戳與 `+ms`，強制行數與字元上限） | `session_id?`, `since_seq?`, `since_mark=False`, `tail?`, `limit=100` (max 500), `max_chars=16000` (max 64000), `include_events=True`, `response_format` | `readOnly=True`, `idempotent=True`, `openWorld=False` |
| `sercap_wait_for` | 等待 regex 命中、靜默完成或固定時間視窗擷取 | `pattern?`, `idle_ms?`, `timeout_s=10.0` (max 120.0), `since_seq?`, `since_mark=False`, `strip_ansi=True`, `max_return_lines=100` (max 500), `session_id?`, `response_format` | `readOnly=True`, `idempotent=False`, `openWorld=True` |
| `sercap_search` | 在記憶體 buffer 或當前 session 完整 log 檔中檢索（支援前後文） | `query`, `regex=False`, `ignore_case=True`, `context_lines=2` (max 10), `scope="buffer"\|"file"`, `since_mark=False`, `limit=50` (max 200), `strip_ansi=True`, `session_id?`, `response_format` | `readOnly=True`, `idempotent=True`, `openWorld=False` |
| `sercap_write` *(僅 `--allow-write` 註冊)* | 送出純文字（例：觸發測試按鍵），同時記錄 `[TX]` 至 buffer 與 log | `data`, `append_newline=True`, `newline="\n"`, `session_id?`, `response_format` | `readOnly=False`, `destructive=True`, `idempotent=False`, `openWorld=True` |

### 典型「自動插 UART Debug Print 驗證行為」流程
1. Agent 呼叫 `sercap_list_ports` → 辨識開發板的 `/dev/ttyACM0`（或 `COM4`）。
2. Agent 呼叫 `sercap_open(port="/dev/ttyACM0", baudrate=115200, auto_reconnect=True)`（外接 USB-UART 則維持 `False`）→ 取得 `log_file` 路徑，開發者可同步開終端機檢視。
3. Agent 在韌體關鍵路徑插入 debug `printf`（如 `[DBG] init_ok`、`[DBG] irq_tick`），完成編譯。
4. Agent 呼叫 `sercap_mark(label="iter_01_check_irq")` 設下本輪基準點。
5. Agent 呼叫外部燒錄工具燒錄並 reset MCU。
6. Agent 視觀察對象呼叫：
   - 驗證特定事件／錯誤：`sercap_wait_for(pattern="init_ok|HardFault|ASSERT", idle_ms=2000, since_mark=True, timeout_s=15.0)`
   - 驗證週期行為／時序：`sercap_wait_for(since_mark=True, timeout_s=3.0)` → 直接檢查回傳的 `+ms` 間隔是否符合預期。
7. 若發現異常，呼叫 `sercap_read(since_mark=True)` 或 `sercap_search(query="ERR|Fault", since_mark=True)` 深入追查，修正韌體後進入 `iter_02`。
8. 除錯結束後清理暫時 `printf` 並呼叫 `sercap_close()` 釋放裝置。

### 跨平台可行動錯誤訊息設計
- **Linux `PermissionError`**：提示將使用者加入 `dialout`（或 Arch 的 `uucp`）群組並重新登入，或檢查是否被 `tio`/`minicom`/`picocom` 佔用。
- **Windows `PermissionError` / `Access is denied`**：提示 `COM` 埠正被 PuTTY、Tera Term、VS Code Serial Monitor 或 Arduino IDE 等程式佔用，關閉後重試。
- **裝置不存在（`FileNotFoundError` / `SerialException`）**：建議呼叫 `sercap_list_ports` 確認最新埠名（例如 USB 重插後編號變更）。

---

## 8. 跨平台測試策略

所有核心邏輯依賴 `SerialTransport` 抽象介面，確保 Windows 與 Ubuntu 無需實體開發板即可執行完整測試：
- **跨平台單元與整合測試**：透過 `FakeSerialTransport` 驗證：
  - `\r\n` / `\n` / `\r` 切行、多位元組 UTF-8 跨 chunk 解碼、非 UTF-8 亂碼與 NUL 容錯。
  - 部分行逾時刷新（`partial=True`）。
  - `RingBuffer` 滿載淘汰、`since_seq` 截斷標記、正向分頁與 `tail` 併用、`+ms` 相對時間差計算。
  - `sercap_wait_for` 完整狀態機（regex 命中、`idle` 先收字再靜默、`timeout`、`pattern + idle_ms` OR、`window_complete` 固定視窗、ANSI 剝除比對、未設 mark 報錯、斷線喚醒、`auto_reconnect` 重連不斷裂、尾段截斷）。
  - `LogFileWriter` 在無 symlink 權限下正常運作、`latest.path` 正確更新、與並行讀取不衝突。
  - `SessionManager` 預設 session 解析、重複開埠拒絕、lifespan 統一釋放。
  - `server.py` 驗證預設模式不註冊 `sercap_write`、開啟 `--allow-write` 後註冊並記錄 `[TX]`、雙層守門與 Markdown/JSON 輸出格式。
- **Linux 條件端對端測試（`pytest.mark.skipif(os.name != "posix")`）**：使用 `pty.openpty()` 驗證真實 `PySerialTransport` 讀取與釋放。

---

## 9. 日後演進與擴充指引（Evolution & Extension Hooks）

本節記錄日後若需求成長，各類擴充應如何掛接而不破壞既有架構：

| 日後可能新增的需求 | 建議擴充位置 | 架構約束與注意事項 |
|--------------------|--------------|--------------------|
| **DTR/RTS 重開機或進 bootloader** | `SerialTransport` 增加 `set_dtr`/`set_rts`；`server.py` 增加選用控制工具 | 應歸入 `--allow-write` 或獨立 `--allow-control` 權限守門，避免預設模式下誤觸發板子重啟。 |
| **二進位封包／Hex Dump 檢視** | `SerialSession` 增加可選 `mode="hex"` 格式化管線 | 保持預設純文字行解碼路徑不變，避免影響 `printf` log 的可讀性與搜尋效率。 |
| **多 Agent 或跨機遠端共用同一塊板子** | 外層將 `FastMCP` 傳輸由 `stdio` 切換為 `streamable_http`（或包一層輕量服務） | `SessionManager`、`SerialSession`、`RingBuffer`、`LogFileWriter` 均不依賴 `stdio`，核心邏輯零重寫。 |
| **與燒錄器／建置腳本聯動** | 維持在 Agent 工作流層組合外部 CLI（OpenOCD / probe-rs / J-Link）與 `sercap_mark` / `sercap_wait_for` | 不把特定燒錄器耦合進 `sercap`，維持 `sercap` 專注序列埠擷取的單一職責。 |
| **長期大量 Log 磁碟空間控管** | `LogFileWriter` / `config.py` 加入可選 log rotation 或保留份數上限 | 預設仍為每次開埠獨立 log 檔，避免覆蓋開發者尚待比對的歷史紀錄。 |

---

## 10. 決策分工摘要

### 使用者已確認的部分
- **專案名稱**：`sercap`（`sercap_mcp`、`sercap_*`、`SERCAP_*`）。
- **核心架構**：方案 A — 單一行程狀態式 MCP Server + 即時本機 log 檔鏡像（非 daemon）。
- **核心情境**：bare-metal 嵌入式開發，Agent 自動在韌體加 UART debug print、燒錄後自動檢視預期行為與時序。
- **寫入權限**：預設唯讀（不暴露寫入工具），僅於 `--allow-write` / `SERCAP_ALLOW_WRITE=1` 才啟用 `sercap_write`。
- **跨平台需求**：Windows、Ubuntu/Linux 等環境皆方便使用，支援本機 log 檔即時與事後檢視。
- **額外納入的裸機微調**：`sercap_wait_for` 固定時間視窗擷取、輸出附毫秒時間戳與 `+ms` 相對時間差、`sercap_open` 選用 `auto_reconnect=False`。

### 留給實作階段決定的細節
- `pyproject.toml` build backend 選用（`hatchling` 或 `setuptools`）與開發依賴（`pytest`、`ruff`）。
- `formatters.py` 中 Markdown 輸出的細部排版。
- 測試 fixture 組織與內部 helper 函式切分。
