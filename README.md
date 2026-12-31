> **Archived (v0.4.1 — 2026-12-31)**
>
> This project is feature-complete at **v0.4.1** (389 tests passing, bilingual Windows release) and is now **archived (read-only)**.
> It served as a complete end-to-end experiment in zero-port, zero-API cloud-drive orchestration for Orca. For personal workflows, invoking native coding agent CLIs directly has proven simpler and lighter, so no further updates are planned.

English | [简体中文](README.zh-CN.md)

# Orca Drive Bridge

**Send tasks from your phone, run on your local Orca agents, read results in Google Drive** — works with any compatible local Orca agent (verified with Codex & Antigravity).

[![Download Windows x64 Release](https://img.shields.io/badge/Download-Windows%20x64%20Portable-09835D?style=for-the-badge)](https://github.com/why1n/orca-drive-bridge/releases/latest)

**No model API keys, no reverse proxy, no open inbound ports.** The bridge runs locally on Windows, polls your private Google Drive `inbox` via `rclone`, dispatches tasks to your signed-in Orca agents, and writes short, sanitized plain-text summaries back to `outbox`. Existing subscriptions, rate limits, Drive quotas, and billing settings of your local tools continue to apply.

```text
  [Phone / Browser]
         │  Write Google Doc or .txt ticket
         ▼
  [Google Drive: inbox]
         │  rclone poll (outbound-only, 2 stable checks)
         ▼
  [Orca Drive Bridge (Windows Tray)]  ◄── Manual approval (default ON)
         │  orca agent launch / send / wait / read
         ▼
  [Any Local Orca Agent]  (Codex, Antigravity, or any installed Orca agent)
         │  Sanitized plain-text summary (no secrets / local paths)
         ▼
  [Google Drive: outbox]  ──►  Read <id>.result.txt on your phone
```

---

## Quick Start (Windows x64 Portable — No Python Required)

The portable Windows x64 zip already bundles Python and all runtime dependencies. You only need **Git**, **rclone**, and **Orca** (with at least one installed and signed-in agent).

### 1. Install Prerequisites

Install via `winget` in PowerShell, or download directly:

```powershell
winget install --id Git.Git -e
winget install --id Rclone.Rclone -e
```

- **Git for Windows**: https://git-scm.com/download/win
- **rclone**: https://rclone.org/downloads/
- **Orca** *(installed separately; not bundled and not installed by the `winget` commands above)*:
  - Obtain and install the Orca desktop app and CLI (`orca.exe`, typically located at `%LOCALAPPDATA%\Programs\orca\resources\bin\orca.exe` or on your `PATH`) from your Orca distribution channel.
  - Launch Orca, sign in to at least one local agent (such as Codex, Antigravity, or any other Orca-compatible agent), and register at least one local Git repository (with at least one commit).
  - You can verify Orca CLI readiness in PowerShell with `orca agent installed --environment local --json` (if `orca.exe` is not on `PATH`, the setup wizard will auto-detect common install locations or let you enter its full path).

### 2. Download & Run the First-Time Wizard

1. Download **`OrcaDriveBridge-windows-x64.zip`** from [Releases](https://github.com/why1n/orca-drive-bridge/releases/latest).
2. Extract the entire `OrcaDriveBridge` folder (keep `_internal` next to the `.exe` files) into a local writable folder that is **not** cloud-synced (for example `C:\Tools\OrcaDriveBridge`).
3. Double-click **`OrcaDriveBridge.exe`**. On first launch (missing or blank `config.yaml`), it prompts to open the interactive setup wizard:
   - Choose your UI language (**English** or **简体中文**).
   - Confirm auto-detected `git`, `rclone`, and `orca` paths (retries on typos or missing tools).
   - Select any installed Orca agent(s), model, and optional reasoning effort.
   - Enter a short project alias (e.g., `demo`) and your local Git repo root.
   - Network check: if direct Google HTTPS works, HTTP proxy setup is skipped automatically; otherwise enter your proxy (`http://127.0.0.1:<port>`).
   - Authorize **Google Drive** in your browser (**tip:** use a dedicated Google account rather than your primary personal Drive). Gmail notifications are **Optional** and skipped during initial setup.
   - Auto-create `Orca_Bridge/inbox` and `Orca_Bridge/outbox`, or paste two existing folder links/IDs.
   - Confirm starting the tray app. If you don't see the icon right away, click the **`^`** hidden icon arrow at the bottom-right of the Windows taskbar.

> You can also run the wizard or environment check anytime from PowerShell:
> ```powershell
> .\OrcaDriveBridge-cli.exe --init
> .\OrcaDriveBridge-cli.exe --doctor
> ```
> `--doctor` checks config, Google HTTPS, Drive permissions, Git repos, and Orca CLI compatibility. It writes and keeps one small marker file (`bridge-doctor-<id>.txt`) in `outbox` and never dispatches tasks.

### 3. Send Your First Test Task

Keep `auto_dispatch: false` and `auto_upload: false` for your first test. In your Google Drive `inbox` folder, create a single-tab Google Doc titled **`T-DEMO0001`** (or upload **`T-DEMO0001.txt`**) with the following content (replace `demo` / `codex` with your configured project alias and agent ID — or right-click the tray icon and choose **Create Sample Task Template** to generate a pre-filled ticket):

```text
---
id: "T-DEMO0001"
target: "demo"
agent: "codex"
---
Read the repository README and summarize the project in two sentences. Do not modify any files.
END T-DEMO0001
```

Wait two poll cycles, then right-click the tray icon → **Review Pending Tasks** to preview and approve dispatch, and later approve upload. Check `outbox` for `T-DEMO0001.result.txt`.

---

## Task Ticket Format

| Field | Description |
| --- | --- |
| `id` | Required. `T-` followed by 8–32 uppercase letters/digits, matching the filename or Google Doc title. Always use a new ID for a new task. |
| `target` | Required. Registered project alias in `config.yaml`. |
| `agent` | Required. Any valid Orca agent ID (letter followed by letters, digits, `_`, or `-`) enabled under `agents` in `config.yaml`. |
| `worktree` | Optional. Named worktree alias registered under `projects.<target>.worktrees`. Uses the main repo path when omitted. |
| `handoff_required` | Optional boolean (`true` / `false`). When `true`, prefers a newly updated `HANDOFF_TO_GEMINI.md` whose first line is the task ID; otherwise reads the agent's final reply. (Default handoff filename is `HANDOFF_TO_GEMINI.md`; custom handoff filenames may be added in a future release.) |

- **Mobile-friendly headers**: Curly quotes (`“”`), full-width colons (`：`), and em/en dashes (`—`/`–`) in the header/END line are normalized automatically. Google Docs accidentally titled `T-DEMO0001.txt` are also recognized.
- **Same-language replies**: Agents are instructed to reply in brief plain text using the **same language as the task**, with the task ID on line 1 (Markdown wrappers like `**T-DEMO0001**` or `` `T-DEMO0001` `` are accepted).
- **Content boundaries**: Public HTTPS URLs and normal engineering prose (`Summary:`, `Changes:`, `function`, `class`, `At startup`, `python -m pytest`, `graceful shutdown`, `fix password validation`, `No app password`, etc.) are allowed. Local absolute paths, private/loopback IPs, dangerous shell/git commands (`rm -rf`, `git push`, `git merge`, `python -c`, `bash -c`, etc.), secrets/credentials, and email addresses are blocked.
- **Manual soft-override & 64 KiB cap**: Summaries default to a 64 KiB cap (`max_result_bytes`, default `65536`); longer outputs are truncated with `[Truncated]` (or `[已截断]` in Chinese) instead of failing. In manual upload mode (`auto_upload: false`), if a summary only triggers the suspected-code/formatting check (with no secrets, paths, or emails), the tray review dialog displays a safety banner so you can inspect and decide whether to approve or discard.
- **Long tasks (> 1500 bytes)**: Written temporarily to `.orca-bridge-task.txt` in the target repo root and automatically cleaned up (when content matches) on completion, review, or close. Add `.orca-bridge-task.txt` to your repo's `.gitignore`.

---

## System Tray & Quota Snapshots

- **Status badge colors**:
  - **Green**: Running normally (including while waiting for an agent — hover the icon to see elapsed wait time).
  - **Blue**: Waiting for your manual approval (**Review Pending Tasks**).
  - **Yellow**: Polling paused or exiting.
  - **Red**: Needs manual verification (`review`), polling error, quota error (for Codex/AGY), or Gmail auth expiry.
- **Tray menu**:
  - **View Status**, **Review Pending Tasks** (Approve / Close & Discard / Defer), and **View Exceptions & Rejections** are right at the top.
  - **Create Sample Task Template** generates a copy-ready `T-DEMO0001` ticket pre-filled with your configured project & agent.
  - **Language: 简体中文 / 切换语言: English** switches tray language live and updates `language` in `config.yaml`.
  - **Update & Upload Quota Snapshot** triggers an on-demand quota refresh.
- **Quota snapshots (Codex & Antigravity only)**:
  - Quota collection reads local `codex app-server` (`account/rateLimits/read`) and `agy usage --json` without sending any LLM probe messages, and overwrites only `outbox/quota_status.txt`.
  - If neither `codex` nor `antigravity` is enabled in `config.yaml`, quota refresh is skipped gracefully without raising an error or turning the tray icon red.
  - Disabled by default (`quota_report_enabled: false`). You can run `.\OrcaDriveBridge-cli.exe --report-quota` manually after stopping the tray.

---

## Safety & Recovery

> **Anyone who can write to your `inbox` folder can submit tasks to your local agent.** Keep both Drive folders strictly private. Whitelists, prompts, and filters are defense-in-depth and cannot replace OS isolation. Start with a dedicated Google account, a restricted worktree, and manual approval (`auto_dispatch: false`, `auto_upload: false`).

- Sanitized logs are stored in `logs/bridge.log` (never records command bodies, raw stderr, or secrets).
- Never delete `data/bridge.sqlite3` unless you intentionally want existing inbox files re-processed. Avoid running multiple machines against the same inbox folder.
- To discard a `review`, `pending`, or `ready` task without resending, click **Close / Discard** in the tray review dialog, or stop the tray and run:
  ```powershell
  .\OrcaDriveBridge-cli.exe --close-review T-DEMO0001
  ```

---

## Advanced

### Verify Release SHA256 Checksum

Unsigned open-source Windows binaries may trigger Windows SmartScreen. Verify the download source and SHA256 before extracting (never disable Windows Defender):

```powershell
$zip = 'OrcaDriveBridge-windows-x64.zip'
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
if ((Get-Content .\SHA256SUMS.txt -Raw).Trim() -ne "$hash  $zip") { throw 'SHA256 mismatch' }
Expand-Archive $zip -DestinationPath .\bridge-install
```

### Source Installation & Local Build

Requires **Windows 10/11**, **Python 3.10+** (with `pip` and `tkinter`), **Git**, **rclone**, and **Orca**.

1. Double-click **`setup.bat`** to create `.venv`, install `requirements.txt`, and run `--init`.
2. Double-click **`start_bridge_tray.bat`** to run in the tray (or use `.\start_bridge.bat --doctor` / `--once` / `--close-review <ID>`).
3. To build the portable package locally:
   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
   .\build_exe.bat
   ```
   Output is created in `dist\OrcaDriveBridge` with both `OrcaDriveBridge.exe` and `OrcaDriveBridge-cli.exe`.

### Optional: Gmail API Notifications

Email notifications are **Optional** and disabled by default (`notify_email_enabled: false`). When enabled, the bridge sends sanitized `DONE`, `REVIEW`, and `REJECTED` status emails via HTTPS 443 (`notify_email_mode: gmail_api`, no App Password required).

1. **Use a dedicated Google account** for Drive relay and notifications.
2. In [Google Cloud Console](https://console.cloud.google.com/apis/library/gmail.googleapis.com), create/select a project and enable **Gmail API**.
3. Open **APIs & Services → OAuth consent screen → Audience (Test users)** and **add your own Gmail address under Test users** (otherwise Google will block login with `Error 403: access_denied` in Testing mode).
   > **Important (7-day expiry):** While your OAuth consent screen is in External **Testing** mode, Google expires refresh tokens every **7 days**. When expired, the tray icon turns red and alerts you to re-run `--auth-gmail`.
4. Under **Clients / Credentials**, create a **Desktop app** OAuth client and save the downloaded JSON as `data/gmail_client.json`. (Default `--init` does not write a custom `client_id` into `rclone.conf`.)
5. In `config.yaml`, set `notify_email_enabled: true` and `notify_email_to: "your-address@gmail.com"`, then run:
   ```powershell
   .\OrcaDriveBridge-cli.exe --auth-gmail
   .\OrcaDriveBridge-cli.exe --test-notify
   ```
   *(Source install: replace `.\OrcaDriveBridge-cli.exe` with `.\start_bridge.bat`.)*
6. **SMTP fallback**: You can alternatively set `notify_email_mode: smtp` (default `smtp.gmail.com:465`) and put `set "ORCA_SMTP_PASS=your-app-password"` in a private `local_env.bat`.

### Manual `config.yaml` Options

Copy `config.example.yaml` to `config.yaml` to configure manually:
- `language`: `en` (default) or `zh-CN` (`zh` is also accepted).
- `agents`: Authorize any Orca agent ID. Both `model` and `effort` (`low`, `medium`, `high`, `xhigh`) are **optional** — omit either to use the agent's default. Example:
  ```yaml
  agents:
    codex: {model: gpt-6.3-astra, effort: medium}
    claude_code: {model: anthropic/claude-sonnet:latest}
    custom-agent: {}
  ```
- `projects`: Register local Git repo roots (use YAML single quotes on Windows; `%USERPROFILE%` is supported). Optional per-project keys: `worktrees` (must share the same Git repo), `allow_network: false`, `allow_temp_dir: false`.
- `max_result_bytes`: Outbox summary cap in bytes (`1024`–`524288`, default `65536`).
- `blocked_names`: Directory names blocked across tasks, paths, and results (default `["RestrictedFolder", "DemoVault"]`).
- `local_env.bat`: Optional private file for `set HTTP_PROXY=...` / `set HTTPS_PROXY=...` (literal values only; never executed).

---

## Tests & License

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

All tests run offline with mocked CLIs, synthetic fixtures, and disposable Git repositories. Released under the [MIT License](LICENSE).
