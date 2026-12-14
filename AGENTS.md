# sercap 專案指引

跨平台、觀察優先的 Bare-Metal UART MCP Server。設計見 `docs/superpowers/specs/2026-12-13-sercap-design.md`。

## 開發

```bash
.venv/bin/pytest -v
.venv/bin/ruff check src tests
```

提交前測試與 ruff 必須通過。

## Git 慣例

- 直接提交到 `main`，不開功能分支；不執行 `git push`，除非使用者明確指示。
- Conventional Commits：`feat|fix|refactor|docs|test|chore|ci: ...`，禁用 `update`、`wip` 等模糊主旨。
- 一個 commit 只處理一個模組或主題；程式碼與文件分開提交。
- AI 協作 commit 附 trailer：`Co-authored-by: Antigravity <noreply@google.com>`。
- 草稿計畫不進 repo（放 `~/dev/kb/inbox/`），倉庫內連結一律用相對路徑。

## 模組 scope

| scope | 路徑 |
|-------|------|
| buffer | `src/sercap/buffer.py` |
| config | `src/sercap/config.py` |
| log-writer | `src/sercap/log_writer.py` |
| transport | `src/sercap/transport.py` |
| session | `src/sercap/session.py` |
| manager | `src/sercap/manager.py` |
| formatters | `src/sercap/formatters.py` |
| server | `src/sercap/server.py`、`__main__.py` |
| tests | `tests/` |
| docs | `README*`、`docs/` |

範例：`fix(session): flush partial line after newline`。

## 文件同步

修改常數或預設值時，同一 commit 內 grep 並更新 `README*.md`、`docs/`、`src/`。
`README.md`（英文）與 `README.zh-TW.md`（繁中）結構一致，同步更新。
