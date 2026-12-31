> **项目已封存（v0.4.1 · 2026-12-31）**
>
> 本项目已在 **v0.4.1** 完成全部预定目标（389 项测试全绿、双语打包发布），现正式**归档为只读状态，不再更新**。
> 这是一次关于「零公网端口、零 API 费用、基于 Google Drive 异步调度本地 Agent」的完整工程实验。在实际使用中，直接调用原生 CLI 的轻量化方案更为顺手，因此在此体面收官。

[English](README.md) | 简体中文

# Orca Drive Bridge

**在手机上发任务，在本机 Orca 代理上执行，在 Google Drive 里看结果** —— 兼容任意本机 Orca 代理（已实测 Codex 与 Antigravity）。

[![下载 Windows x64 免安装版](https://img.shields.io/badge/Download-Windows%20x64%20Portable-09835D?style=for-the-badge)](https://github.com/why1n/orca-drive-bridge/releases/latest)

**不需要模型 API Key，不需要反向代理，也不用向公网开放端口。** 桥接器运行在你的 Windows 电脑上，通过 `rclone` 轮询私有 Google Drive `inbox`，调用本机已登录的 Orca 代理执行任务，并把脱敏后的简短纯文本摘要写回 `outbox`。你现有的订阅、用量限制、云盘配额和计费设置照常生效。

```text
  [手机 / 浏览器]
         │  新建 Google 文档或 .txt 任务单
         ▼
  [Google Drive: inbox]
         │  rclone 轮询（仅主动出站，连续 2 轮稳定校验）
         ▼
  [Orca Drive Bridge（Windows 托盘）]  ◄── 默认开启人工审核
         │  orca agent launch / send / wait / read
         ▼
  [任意本机 Orca 代理]  （Codex、Antigravity 或任意已安装 Orca 代理）
         │  脱敏纯文本摘要（过滤密钥 / 本机路径 / 邮箱）
         ▼
  [Google Drive: outbox]  ──►  在手机查看 <任务号>.result.txt
```

---

## 5 分钟快速上手（Windows x64 免安装版，无需 Python）

免安装版压缩包已经内置 Python 和全部运行依赖，无需自己装 Python，只需准备好 **Git**、**rclone** 和 **Orca**（并在 Orca 中至少登录一个代理）。

### 1. 安装前置工具

可直接在 PowerShell 用 `winget` 安装，或通过官网链接下载：

```powershell
winget install --id Git.Git -e
winget install --id Rclone.Rclone -e
```

- **Git for Windows**：https://git-scm.com/download/win
- **rclone**：https://rclone.org/downloads/
- **Orca** *（需单独获取安装，不包含在本免安装包内，也不会由上面的 `winget` 命令安装）*：
  - 请先通过你的 Orca 官方/既有分发渠道安装 Orca 桌面端及其命令行工具 `orca.exe`（常见路径为 `%LOCALAPPDATA%\Programs\orca\resources\bin\orca.exe` 或已加入 `PATH`）。
  - 启动 Orca，至少安装并登录一个本机代理（如 Codex、Antigravity 或其他兼容代理），并登记至少一个已有提交记录的本机 Git 仓库。
  - 可在 PowerShell 运行 `orca agent installed --environment local --json` 确认 CLI 就绪（若未加入 `PATH`，首次配置向导也会自动探测常见安装路径，或允许手动填写完整路径）。

### 2. 下载并运行首次配置向导

1. 前往 [Releases](https://github.com/why1n/orca-drive-bridge/releases/latest) 下载 **`OrcaDriveBridge-windows-x64.zip`**。
2. 将整个 `OrcaDriveBridge` 文件夹（保留 `_internal` 目录）解压到本机可写、**不同步云盘**的目录（例如 `C:\Tools\OrcaDriveBridge`）。
3. 双击 **`OrcaDriveBridge.exe`**。首次启动（缺少或为空白模板 `config.yaml`）时会自动弹窗引导打开配置向导：
   - 第一步选择界面语言（**English** 或 **简体中文**）。
   - 核对自动识别的 `git`、`rclone`、`orca` 路径（路径输错或未安装时支持直接重试，不会直接闪退）。
   - 选择 Orca 中已安装的任意代理、模型和可选思考强度（无思考强度的模型会自动跳过该项）。
   - 填写项目英文代号（默认 `demo`）与已在 Orca 登记的本机 Git 根目录。
   - 网络检测：如果能直连 Google，向导会自动跳过 HTTP 代理询问；无法直连时再提示填写代理（如 `http://127.0.0.1:端口`）。
   - 在浏览器完成 **Google Drive** 授权（**建议优先使用独立的 Google 专用小号作为中转网盘**）。Gmail 提醒为**可选项**，首次向导不强制配置。
   - 自动创建或复用 `Orca_Bridge/inbox` 和 `Orca_Bridge/outbox`，也可粘贴已有文件夹链接或 ID。
   - 完成后询问是否立即启动托盘。如果任务栏右下角没直接看到图标，请点开 **`^`** 隐藏图标抽屉查看。

> 随时可以在 PowerShell 中运行向导或环境体检：
> ```powershell
> .\OrcaDriveBridge-cli.exe --init
> .\OrcaDriveBridge-cli.exe --doctor
> ```
> `--doctor` 会检查配置、Google HTTPS、Drive 读写、Git 仓库与 Orca CLI 兼容性，并在 `outbox` 写入保留一个固定测试标记文件（`bridge-doctor-<编号>.txt`），不会派发任务。

### 3. 发你的第一单测试任务

首次测试建议保持 `auto_dispatch: false` 和 `auto_upload: false`。在 Google Drive 的 `inbox` 文件夹新建标题为 **`T-DEMO0001`** 的单标签页 Google 文档（或上传 **`T-DEMO0001.txt`**），填入以下内容（也可以右键托盘图标选择 **生成首单测试模板** 自动套入你的项目和代理名）：

```text
---
id: "T-DEMO0001"
target: "demo"
agent: "codex"
---
只阅读项目说明，用两句话概括主要功能，不修改文件。
END T-DEMO0001
```

等待两轮扫描后，右键托盘图标 → **审核待确认任务** 分别预览并批准派发与上传，随后在 `outbox` 查看 `T-DEMO0001.result.txt`。

---

## 任务单规则

| 字段 | 说明 |
| --- | --- |
| `id` | 必填，`T-` 后跟 8 至 32 个大写英文字母或数字，与文件名或文档标题一致。新任务请使用新编号。 |
| `target` | 必填，对应本机 `config.yaml` 中登记的项目代号。 |
| `agent` | 必填，任意合法 Orca 代理 ID（字母开头，含字母/数字/`_`/`-`），且已在 `config.yaml` 的 `agents` 中启用。 |
| `worktree` | 可选，填本机 `worktrees` 中登记的别名。省略时使用项目主目录。 |
| `handoff_required` | 可选布尔值（`true` / `false`）。开启后优先使用本轮更新、首行为任务号的 `HANDOFF_TO_GEMINI.md`，否则读取最终回复。（当前固定兼容 `HANDOFF_TO_GEMINI.md`，后续版本可扩展自定义交接文件名。） |

- **手机输入容错**：任务头与结束行里的弯双引号（`“”`）、全角冒号（`：`）和长破折号（`—`/`–`）会自动转换；文档标题误带 `.txt` 也可识别。
- **同语种回复**：代理默认按与任务单相同的语言给出简短纯文本摘要，首行单独写任务号（兼容 `**T-DEMO0001**`、`` `T-DEMO0001` `` 等 Markdown 包裹）。
- **内容边界**：允许公开 HTTPS 链接和常见中英文开发表达（如 `Summary:`、`Changes:`、`function`、`class`、`At startup`、`python -m pytest`、`graceful shutdown`、`fix password validation`、`No app password` 等）。禁止本机绝对路径、内网地址、高危命令短语（如 `rm -rf`、`git push`、`git merge`、`python -c`、`bash -c`）、密钥凭据和邮箱。
- **64 KiB 上限与人工软放行**：摘要默认上限 65536 字节（`max_result_bytes` 可调），超限自动截断并追加 `[已截断]`（英文模式下为 `[Truncated]`），不再硬判 `REVIEW`。人工上传模式（`auto_upload: false`）下，若仅命中“疑似代码/格式”规则且无高危凭据、路径或邮箱特征，审核弹窗顶部会显示安全提示，由机主核对后决定放行或作废关闭。
- **长任务（> 1500 字节）**：自动写入目标仓库根目录 `.orca-bridge-task.txt`，并在任务完成、进入 `review` 或关闭时按内容匹配自动清理。请将该文件加入目标仓库 `.gitignore`。

---

## 托盘与额度快照

- **角标颜色含义**：
  - **绿色**：正常运行（含任务等待执行中，悬停可见已等待时长）。
  - **蓝色**：有任务等待人工审核（**审核待确认任务**）。
  - **黄色**：已暂停轮询或正在退出。
  - **红色**：有任务需人工核实、轮询异常、额度刷新失败（仅 Codex/AGY）或 Gmail 授权失效。
- **托盘菜单**：
  - 顶部优先展示 **查看状态**、**审核待确认任务**（支持批准 / 作废关闭 / 暂缓）和 **查看异常任务**（含最近拒收记录）。
  - **生成首单测试模板** 可直接生成套好当前项目和代理名的测试单，选中即可复制。
  - **切换语言: English / Language: 简体中文** 支持实时切换界面语言并自动同步到 `config.yaml`。
  - **立即更新并上传额度快照** 位于靠后工具区，方便按需手动触发。
- **额度快照（仅 Codex / Antigravity）**：
  - 只通过本机标准输入输出读取 Codex `account/rateLimits/read` 及 `agy usage --json`，不发送模型探活消息，只覆盖 `outbox/quota_status.txt`。
  - 如果本机未启用 Codex 或 Antigravity（例如仅使用其他 Orca 代理），额度刷新会优雅跳过并提示不支持，不会抛异常也不会把托盘标红。
  - 默认关闭定时上报（`quota_report_enabled: false`）；停止常驻后可用 `.\OrcaDriveBridge-cli.exe --report-quota` 手动刷新一次。

---

## 安全与恢复

> **能写 `inbox` 的人可以向你的本机代理提交任务。** 请务必保持云盘文件夹私有。白名单、提示词和关键字过滤不能替代操作系统隔离，建议优先使用独立 Google 小号、受限工作树并保持默认人工审核（`auto_dispatch: false`、`auto_upload: false`）。

- 脱敏日志保存在 `logs/bridge.log`（不记录命令正文、原始 stderr 或密钥）。
- 不要删除 `data/bridge.sqlite3`，否则旧任务文件可能被重复处理；避免多台电脑同时轮询同一个 `inbox`。
- 作废 `review`、`pending` 或 `ready` 任务时，可直接在托盘审核弹窗点击 **作废关闭**，或停掉托盘后运行：
  ```powershell
  .\OrcaDriveBridge-cli.exe --close-review T-DEMO0001
  ```

---

## 进阶指南

### 校验免安装包 SHA256

开源构建的 exe 未做代码签名，Windows SmartScreen 首次运行可能提示未知发布者。请确认下载来源和校验值后再解压（无需关闭系统防护）：

```powershell
$zip = 'OrcaDriveBridge-windows-x64.zip'
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
if ((Get-Content .\SHA256SUMS.txt -Raw).Trim() -ne "$hash  $zip") { throw 'SHA256 mismatch' }
Expand-Archive $zip -DestinationPath .\bridge-install
```

### 源码安装与本地打包

需要 **Windows 10/11**、**Python 3.10+**（含 `pip` 和 `tkinter`）、**Git**、**rclone** 和 **Orca**。

1. 双击 **`setup.bat`** 创建 `.venv`、安装依赖并进入 `--init` 向导。
2. 双击 **`start_bridge_tray.bat`** 启动托盘（命令行可用 `.\start_bridge.bat --doctor` / `--once` / `--close-review 任务号`）。
3. 本地打包免安装版：
   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
   .\build_exe.bat
   ```
   产物在 `dist\OrcaDriveBridge`，同时包含 `OrcaDriveBridge.exe` 与 `OrcaDriveBridge-cli.exe`。

### 可选：Gmail API 邮件提醒

邮件通知为**可选项**，默认关闭（`notify_email_enabled: false`）。启用后默认通过 HTTPS 443 发信（`notify_email_mode: gmail_api`），无需应用专用密码。

1. **建议使用独立 Google 专用小号**作为中转网盘与发信账号。
2. 在 [Google Cloud 控制台](https://console.cloud.google.com/apis/library/gmail.googleapis.com) 为你的项目启用 **Gmail API**。
3. 打开 **API 和服务 → OAuth 同意屏幕 → 目标对象（Test users / 测试用户）**，**务必将你自己的 Gmail 地址添加到测试用户（Test Users）列表**，否则测试模式下授权会报 `Error 403: access_denied`。
   > **重要提醒（7 天过期）：** Google OAuth 同意屏幕处于外部测试（Testing）模式时，刷新令牌 **7 天必过期**。过期后托盘图标会变红并弹出提醒，重新运行 `--auth-gmail` 即可恢复。
4. 在 **客户端 / 凭据** 页面创建 **桌面应用（Desktop app）** OAuth 客户端，将下载的 JSON 存为 `data/gmail_client.json`（默认 `--init` 不会在 `rclone.conf` 写入自定义 `client_id`）。
5. 在 `config.yaml` 设置 `notify_email_enabled: true` 和 `notify_email_to: "你的邮箱@gmail.com"`，然后执行：
   ```powershell
   .\OrcaDriveBridge-cli.exe --auth-gmail
   .\OrcaDriveBridge-cli.exe --test-notify
   ```
   *（源码安装版请将 `.\OrcaDriveBridge-cli.exe` 替换为 `.\start_bridge.bat`。）*
6. **SMTP 备选模式**：也可设为 `notify_email_mode: smtp`（默认 `smtp.gmail.com:465`），并在私有 `local_env.bat` 中写入 `set "ORCA_SMTP_PASS=应用专用密码"`。

### 手动配置说明

可将 `config.example.yaml` 复制为 `config.yaml` 手动编辑：
- `language`：`en`（默认）或 `zh-CN`（也支持简写 `zh`）。
- `agents`：可填写任意 Orca 代理 ID，`model` 和 `effort`（`low`/`medium`/`high`/`xhigh`）均为**可选项**，省略时使用代理默认设置。示例：
  ```yaml
  agents:
    codex: {model: gpt-6.3-astra, effort: medium}
    claude_code: {model: anthropic/claude-sonnet:latest}
    custom-agent: {}
  ```
- `projects`：填写已在 Orca 登记的本机 Git 根目录（Windows 路径建议用 YAML 单引号，支持 `%USERPROFILE%`），可选 `worktrees`、`allow_network: false`、`allow_temp_dir: false`。
- `max_result_bytes`：摘要字节上限（`1024` 至 `524288`，默认 `65536`）。
- `blocked_names`：禁止触及的目录名列表（默认 `["RestrictedFolder", "DemoVault"]`）。
- `local_env.bat`：可选私有文件，仅按字面读取 `set HTTP_PROXY=...` / `set HTTPS_PROXY=...`，不执行脚本。

---

## 测试与许可

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

测试全部离线运行，使用模拟 CLI、合成数据和临时 Git 仓库。本项目按 [MIT License](LICENSE) 开源。
