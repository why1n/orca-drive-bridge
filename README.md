# Orca Drive Bridge

让 Windows 上的 Orca 从 Google Drive 收取纯文本任务，交给本机已经登录的 Codex 或 Antigravity，最后把一份简短的结果送回 Drive。适合在手机或另一台设备上准备任务，在自己的电脑上执行。

**不需要模型 API Key，不需要反向代理，也不用向公网开放端口。** 桥接器调用本机 CLI，不直接请求模型推理 API。rclone 会通过 OAuth 使用 Google Drive API，模型客户端仍会访问各自的服务。现有订阅、用量限制、云盘配额或计费设置依然有效。请自行核对账号的超额计费选项。

## 工作流程

1. 准备任务的人或工具把 Google Docs 或 UTF-8 文本放入私有的 inbox。桥接器不负责唤醒云端助手。
2. rclone 只列出收件夹直接子项，跳过快捷方式，按 txt 导出 Docs。连续两次扫描元数据一致后下载，复核内容并记入本地 SQLite。
3. 任务只能选择本机登记的项目和工作树。Orca 在本机启动独立 Chat，发送需求并按请求号等候完成。超时后续等，不自动重发。
4. 只收取能归属于该轮的最终回复或指定交接摘要。经过敏感特征扫描和默认的人工确认后，上传到 outbox 的 `<id>.result.txt`。上传前查重，回读一致后归档。不会同步整棵目录或删除云端原件。

## 快速上手

需要 Windows 10/11、Python 3.12、Git、rclone、带 CLI 的 Orca 和至少一种已登录的 Chat 代理。请先在 Orca 中打开有提交记录的目标 Git 仓库。CLI 需支持 `agent launch/send/wait/read` 和本地环境选择，已按 Orca 1.4.323 的 JSON 格式适配。

### 1. 安装

在下载的源码根目录打开 PowerShell。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

已有本地配置时跳过最后一步。仅编辑 `config.yaml`。把 `orca` 和 `rclone` 设为可信的 exe 绝对路径，也可保留模板中的命令名并将工具加入 PATH。可用 `Get-Command orca.exe,rclone.exe` 确认位置。

### 2. 授权和配置

- 双击 `setup_rclone.bat`，按向导创建类型为 `drive`、名称与 `remote` 一致的 remote（默认 gdrive）。浏览器授权，保存并按 q 退出。已有 remote 可直接退出做连接检查。凭据留在 `%APPDATA%\rclone\rclone.conf`。OAuth 向导可能临时使用本机回环地址。
- 创建两个私有 Drive 文件夹，将各自网址中 `/folders/` 后、不含查询参数的部分填入 `inbox_id`、`outbox_id`。不要公开共享目录。文件夹 ID 限定程序操作范围，不能收窄 OAuth 令牌本身的授权。
- 将 `projects.demo.path` 改成已在 Orca 登记的本机 Git 根目录。Windows 路径建议用 YAML 单引号，允许使用 `%USERPROFILE%`。工作树别名可选，必须属于同一仓库。不要登记桥接器目录、其父目录或子目录。
- 根据 `orca agent installed --environment local --json` 和 `orca agent models --agent codex --environment local --json` 的结果调整 `agents` 中的模型与思考强度。查询另一代理时换成 `antigravity`。示例值不保证适合所有账号。
- 设置 `blocked_names` 为本机禁止触及的目录名列表，默认示例为 Confidential、PrivateVault。它会检查任务文本、目标路径和返回摘要，忽略大小写和空白。请勿用太短的名称，避免误拦。
- 需要出站代理时，可在项目根目录创建私有 `local_env.bat`，每行写一个 `set HTTP_PROXY=代理地址` 或 `set HTTPS_PROXY=代理地址`。请填实际地址。程序只读取这两个字面值，不执行文件。无此文件时使用系统环境。

### 3. 试一单

先在无敏感数据的测试仓库验证，保留 `auto_dispatch: false` 与 `auto_upload: false`。在 inbox 新建标题为 `T-DEMO0001` 的单标签页 Google Doc，或新建 `T-DEMO0001.txt`。正文如下，复制时不含代码围栏。

```text
---
id: "T-DEMO0001"
target: "demo"
agent: "codex"
---
只阅读项目说明，用两句话概括主要功能，不修改文件。
END T-DEMO0001
```

运行 `.\start_bridge.bat`，等两轮扫描。派发和回传会分别展示待确认内容，输入大写 `YES` 批准，回车暂缓。检查 outbox 的 `T-DEMO0001.result.txt`。用 Ctrl+C 停止。若只想执行一轮，使用 `.\start_bridge.bat --once`，新任务通常需要至少运行两次。

## 任务单规则

| 字段 | 说明 |
| --- | --- |
| id | 必填，T- 后跟 8 至 32 个大写英文字母或数字，与文件名对应。新任务用新文档和新编号。 |
| target | 必填，对应本机项目代号。 |
| agent | 必填，codex 或 antigravity，必须在本机启用。 |
| worktree | 可选，填本机 worktrees 中登记的别名。省略时使用项目主目录。 |
| handoff_required | 可选，布尔值 true 或 false。开启后优先使用本轮有变化、首行为任务号的 HANDOFF_TO_GEMINI.md，否则读取最终回复。 |

头部只接受扁平字段，字符串用英文双引号，布尔值不加引号。头部上限 2 KiB，全文上限 64 KiB。最后一行必须是 END、一个空格和完整任务号。不要写命令、路径、凭据或附件。超过 1500 字节的需求会临时写入目标根目录的 `.orca-bridge-task.txt`，请在目标仓库忽略此文件。异常退出后请核实残留文件。摘要上限 8192 字节。

## 托盘与额度

- 双击 `start_bridge_tray.bat` 启动无控制台常驻。也可让 Windows 快捷方式直接运行虚拟环境的 `pythonw.exe`，参数为 `-X utf8 "tray_bridge.py"`，起始位置设为项目根目录。默认显示内置状态图标。可选自备含 256 像素帧的 `assets/bridge.ico`，程序会叠加状态点。
- 绿、黄、红分别表示运行、暂停或退出、需核实或异常。右键可暂停、恢复、刷新额度和打开日志。暂停轮询不会暂停额度更新。非交互模式不会替你批准任务，需人工确认时退出托盘并使用命令行。两个入口共用单实例锁，修改设置后重启。
- 可选额度快照需要已登录的 Codex 和 AGY 本机客户端。支持常见的 Windows 安装目录和 PATH 上的 `codex.exe`、`agy.exe`。只通过本机标准输入输出读取 Codex 的 `account/rateLimits/read` 及 `agy usage --json`，不会发送模型探活消息。
- 停止常驻后，`.\start_bridge.bat --report-quota` 会立即上传一次，不处理任务。定时上报默认关闭。开启 `quota_report_enabled` 后，常驻启动、每隔 `quota_report_interval_minutes` 分钟（默认 15）及任务回传归档后触发。这个授权独立于 auto_upload。
- 只覆盖 `outbox/quota_status.txt`，内容限定为本地和 UTC 采集时间、固定池名、剩余百分比和 UTC 重置时间。满额但没有重置时间时标为 `-`。失败会记入日志，旧快照可能过期。

## 安全与恢复

**能写 inbox 的人可以向你的本机代理提交任务。** 只允许可信来源写入。真实仓库可能被修改，代理使用当前用户权限。白名单、提示词和关键字过滤不能替代操作系统隔离，也不能防住所有提示注入、凭据泄露或误删。优先选专用账号、受限工作树和人工审核，保留模型客户端自身的权限确认。

本地日志在 `logs/bridge.log`。不要公开配置、日志、数据库、截图中的账号信息或任务快照。不要删除 `data/bridge.sqlite3`，否则旧文件可能再次被处理。Drive 允许同名文件，避免多台机器同时处理同一收件夹。

遇到 review，先核对 Orca 会话、目标仓库和 outbox。停掉常驻后运行 `.\start_bridge.bat --close-review T-DEMO0001`（替换实际任务号），输入 YES 仅关闭本地记录，不会重发、补传或取消正在执行的任务。确认旧操作结束后再决定是否另建新单。

## 测试和许可

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

测试使用模拟 CLI、合成数据和临时 Git 仓库。无需 OAuth 或真实模型调用。代码按 [MIT License](LICENSE) 发布。第三方程序、账号服务和自行添加的图标分别遵循各自的许可及服务条款。
