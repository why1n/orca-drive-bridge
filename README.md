# Orca Drive Bridge

让 Windows 上的 Orca 从 Google Drive 收取纯文本任务，交给本机已经登录的 Codex 或 Antigravity，最后把一份简短的结果送回 Drive。适合在手机或另一台设备上准备任务，在自己的电脑上执行。

**不需要模型 API Key，不需要反向代理，也不用向公网开放端口。** 桥接器调用本机 CLI，不直接请求模型推理 API。rclone 会通过 OAuth 使用 Google Drive API，模型客户端仍会访问各自的服务。现有订阅、用量限制、云盘配额或计费设置依然有效。请自行核对账号的超额计费选项。

## 免安装下载（Releases）

在本仓库右侧 **Releases** 下载同一版本的 `OrcaDriveBridge-windows-x64.zip` 和 `SHA256SUMS.txt`。这是 Windows x64 文件夹版，已包含 Python 和运行依赖，仍需自行安装 Git、rclone、Orca 和所用代理。没有 Release 时可用下方源码安装。

在下载目录打开 PowerShell，核对压缩包的 SHA256 后再解压。

```powershell
$zip = 'OrcaDriveBridge-windows-x64.zip'
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
if ((Get-Content .\SHA256SUMS.txt -Raw).Trim() -ne "$hash  $zip") { throw 'SHA256 mismatch' }
Expand-Archive $zip -DestinationPath .\bridge-install
```

开放源码构建的 exe 未做代码签名，Windows SmartScreen 首次运行可能提示未知发布者。请确认下载来源和校验值，校验只能核对文件是否与发布清单一致。来源不明或校验失败请停止运行，无需关闭系统防护。

将整个 OrcaDriveBridge 文件夹放在本机可写、不同步到云盘的位置。保留 `_internal`。首次配置可以直接双击 **OrcaDriveBridge.exe**（无 `config.yaml` 时会自动弹窗引导打开配置向导），或在目录打开 PowerShell 运行控制台入口：

```powershell
.\OrcaDriveBridge-cli.exe --init
```

配置完成后双击 **OrcaDriveBridge.exe** 即可无控制台进入托盘。配置、数据、日志和可选 assets 文件夹均与 exe 同级。下文的 `.\start_bridge.bat 参数` 在免安装版可直接使用 `.\OrcaDriveBridge-cli.exe 参数`（无需再加 `| Out-Host`），包括 `--doctor`、`--auth-gmail`、`--test-notify`、`--once`、`--close-review 任务号`。升级前退出托盘并备份本地配置和 data，勿直接在旧运行目录构建或覆盖数据库。

## 源码安装

双击 **setup.bat** 按向导配置，随后双击 **start_bridge_tray.bat**。开发者在装好运行依赖的独立环境中运行 `python -m pip install -r requirements-build.txt` 和 `.\build_exe.bat`，可生成 `dist\OrcaDriveBridge`。已有同名目录时先另行保存。main 的推送和拉取请求会在 Windows 上测试 Python 3.10、3.11、3.12。推送 v 开头的标签后，全部测试通过才会创建免安装包、校验清单并发布 Release。

## 工作流程

1. 准备任务的人或工具把 Google Docs 或 UTF-8 文本放入私有的 inbox。可选 Gmail API 提醒可用于触发云端助手，是否自动处理取决于收件端规则。
2. rclone 只列出收件夹直接子项，跳过快捷方式，按 txt 导出 Docs。连续两次扫描元数据一致后下载，复核内容并记入本地 SQLite。
3. 任务只能选择本机登记的项目和工作树。Orca 在本机启动独立 Chat，发送需求并按请求号等候完成。超时后续等，不自动重发。
4. 只收取能归属于该轮的最终回复或指定交接摘要。经过敏感特征扫描和默认的人工确认后，上传到 outbox 的 `<id>.result.txt`。上传前查重，回读一致后归档。不会同步整棵目录或删除云端原件。

## 5 分钟快速上手

准备 Windows 10/11、Python 3.10 或更高版本（含 tkinter）、Git、rclone 和已启动的 Orca。先在 Orca 登记一个有提交记录的 Git 仓库，登录 Codex 或 Antigravity 中至少一个。下载和首次 Google 授权时间因网络而异。

1. 双击 **setup.bat**。它先尝试 `py -3.12`，再尝试 `python`、`python3` 和 `py -3`，复用或创建项目的 `.venv`，安装运行依赖后进入 `--init`。已有 config.yaml 时直接保留，不覆盖任何配置。
2. 核对发现的 Git、rclone 和 Orca 程序，只接受可信的 exe 路径。用数字选择代理、模型与思考强度，填写项目英文代号及 Git 根目录。下方示例使用 demo 和 codex，请按实际选择修改。
3. 检查代理并完成浏览器授权。代理可填 `http://127.0.0.1:端口`，不需要代理可直连。已有 local_env.bat 保持原样。**建议优先使用独立的 Google 专用小号作为中转网盘**，不要与个人主力私人网盘混用。向导只为新 remote 启动浏览器，已有 Drive remote 直接复用，凭据留在用户目录下的 rclone.conf（注意：默认 `--init` 不会在 `rclone.conf` 写入自定义 `client_id`）。
4. 选择在私有云盘创建或复用 `Orca_Bridge/inbox` 和 `Orca_Bridge/outbox`，也可以分别粘贴两个已有文件夹的完整 Drive 链接或 ID。向导确认可读后写入 config.yaml，默认人工审核，邮件和额度上报均关闭。
5. 运行下方体检，然后双击 `start_bridge_tray.bat`（免安装版双击 `OrcaDriveBridge.exe`）。在右下角托盘中右键选择 **审核待确认任务**，预览后分别批准派发和上传，或点暂缓 / 作废关闭。需要提醒云端助手时，按下文配置 **Gmail API**。

### 环境体检

```powershell
.\start_bridge.bat --doctor
```

体检检查配置、Google HTTPS 连通性、Drive 目录、Git 仓库及工作树、Orca 代理模型和命令参数。**每次会在 outbox 真实写入并回读一个独立的 bridge-doctor-随机编号.txt**，只含固定测试标记。它不会删除云端原件，测试文件可自行清理。无需派单、登录 Gmail 或调用模型。托盘的“运行环境体检”会先请求确认。

已有虚拟环境可直接运行 `.\.venv\Scripts\python.exe bridge.py --init`。若要手动配置，先将 config.example.yaml 复制为 config.yaml，已有文件不要覆盖。需要代理时可参考 local_env.example.bat。

### 手动配置与更多项目

- 双击 `setup_rclone.bat`，按向导创建类型为 `drive`、名称与 `remote` 一致的 remote（默认 gdrive）。浏览器授权，保存并按 q 退出。已有 remote 可直接退出做连接检查。凭据留在 `%APPDATA%\rclone\rclone.conf`。OAuth 向导可能临时使用本机回环地址。
- 创建两个私有 Drive 文件夹，将各自网址中 `/folders/` 后、不含查询参数的部分填入 `inbox_id`、`outbox_id`。不要公开共享目录。文件夹 ID 限定程序操作范围，不能收窄 OAuth 令牌本身的授权。
- 将 `projects.demo.path` 改成已在 Orca 登记的本机 Git 根目录。Windows 路径建议用 YAML 单引号，允许使用 `%USERPROFILE%`。工作树别名可选，必须属于同一仓库。不要登记桥接器目录、其父目录或子目录。每个项目下可选配置 `allow_network`（默认 `false`）和 `allow_temp_dir`（默认 `false`）：关闭时派发提示词保持“仅当前工作区、不接触外部文件、不联网”；开启对应项后仅放宽任务所需的读取/测试，严禁外发敏感凭据，托盘审核弹窗顶部也会显眼标注当前权限模式。
- 顶层 `max_result_bytes` 控制 outbox 摘要字节上限，默认 65536 字节（64 KiB），超过上限时保留有效前缀并追加 `[已截断]` 标记，不再硬判 `REVIEW`。
- 根据 `orca agent installed --environment local --json` 和 `orca agent models --agent codex --environment local --json` 的结果调整 `agents` 中的模型与思考强度。查询另一代理时换成 `antigravity`。示例值不保证适合所有账号。
- 设置 `blocked_names` 为本机禁止触及的目录名列表，默认示例为 RestrictedFolder、DemoVault。它会检查任务文本、目标路径和返回摘要，忽略大小写和空白。请勿用太短的名称，避免误拦。
- 需要出站代理时，可在项目根目录创建私有 `local_env.bat`，每行写一个 `set HTTP_PROXY=代理地址` 或 `set HTTPS_PROXY=代理地址`。请填实际地址。程序只读指定的字面值，不执行文件。无此文件时使用系统环境。

### 试一单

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

启动托盘等两轮扫描，在“审核待确认任务”预览。也可改用命令行 `.\start_bridge.bat`，派发和回传会分别展示待确认内容，输入大写 `YES` 批准，回车暂缓。检查 outbox 的 `T-DEMO0001.result.txt`。用 Ctrl+C 停止。若只想执行一轮，使用 `.\start_bridge.bat --once`，新任务通常需要至少运行两次。

## 任务单规则

| 字段 | 说明 |
| --- | --- |
| id | 必填，T- 后跟 8 至 32 个大写英文字母或数字，与文件名对应。新任务用新文档和新编号。 |
| target | 必填，对应本机项目代号。 |
| agent | 必填，codex 或 antigravity，必须在本机启用。 |
| worktree | 可选，填本机 worktrees 中登记的别名。省略时使用项目主目录。 |
| handoff_required | 可选，布尔值 true 或 false。开启后优先使用本轮有变化、首行为任务号的 HANDOFF_TO_GEMINI.md，否则读取最终回复。 |

手机输入的弯双引号、全角冒号和长破折号会在任务头中自动转换。Docs 标题误带 .txt 也可以识别，同一 ID 出现多个同名或等价文件时请先解决冲突。头部只接受扁平字段，字符串用英文双引号，布尔值不加引号。头部上限 2 KiB，全文上限 64 KiB。最后一行必须是 END、一个空格和完整任务号。可以写公开 HTTPS 链接、常见英文词（如 `main` / `master` / `merge` / `push`）及中英文斜杠表达，桥接器不访问这些链接。禁止本机绝对路径、内网地址、危险命令短语（如 `git push` / `git merge` / `rm -rf`）、凭据或附件。网址检查只针对字面内容，不验证域名实际解析的地址。摘要可包含行内反引号、简短相对路径、分号、Markdown 分割线 `---`、`1: xxx` 列表、常见英文词（如 `error` / `info` / `debug` / `public` / `return`）和测试比例，首行任务号兼容 `**T-...**` / `` `T-...` `` 等 Markdown 包裹；禁止高危凭据、邮箱和内网路径。人工上传模式（`auto_upload: false`）下，若仅命中“疑似代码/格式”而无高危凭据特征，审核弹窗顶部会给出安全提示，由机主核对后决定放行或作废关闭。超过 1500 字节的需求会临时写入目标根目录的 `.orca-bridge-task.txt`，请在目标仓库忽略此文件，任务完成、进入 `review` 或关闭时会自动清理内容匹配的临时文件。摘要默认上限 65536 字节（可由 `max_result_bytes` 调整），超限自动截断并追加 `[已截断]`。

## 托盘与额度

- 双击 `start_bridge_tray.bat` 启动无控制台常驻。也可让 Windows 快捷方式直接运行虚拟环境的 `pythonw.exe`，参数为 `-X utf8 "tray_bridge.py"`，起始位置设为项目根目录。默认显示内置状态图标。可选自备含 256 像素帧的 `assets/bridge.ico`，程序会叠加状态点。
- 绿、蓝、黄、红分别表示正常运行（含任务等待中，悬停可见等待时长）、待人工审核、暂停或退出、需核实或真正异常（含轮询/额度/邮件授权失败）。右键可暂停、恢复、点击 **立即更新并上传额度快照** 和打开日志。暂停轮询不会暂停额度更新。“查看异常任务”除展示待核实任务外，还会展示最近被拒收的文件名与脱敏原因。“审核待确认任务”支持「批准」「作废关闭」「暂缓」三个操作，批准派发拿到 `send` 回执后立即返回后台等待，不会卡住窗口。修改 config.yaml 后选“重新加载配置”，加载失败会保留原配置。更改 local_env.bat 后请重启。两个入口共用单实例锁。
- 额度快照只查询 agents 已启用的客户端。可单独使用 Codex 或 AGY，缺少一方时只上报可用一方。至少一个额度池必须同时有 5h 和 weekly 窗口。config.yaml 顶层可选填 `codex` 和 `agy` 的 exe 路径。支持常见的 Windows 安装目录和 PATH 上的 `codex.exe`、`agy.exe`。只通过本机标准输入输出读取 Codex 的 `account/rateLimits/read` 及 `agy usage --json`，不会发送模型探活消息。
- 停止常驻后，`.\start_bridge.bat --report-quota` 会立即上传一次，不处理任务。定时上报默认关闭。开启 `quota_report_enabled` 后，常驻启动、每隔 `quota_report_interval_minutes` 分钟（默认 15）及任务回传归档后触发。这个授权独立于 auto_upload。
- 只覆盖 `outbox/quota_status.txt`，内容限定为本地和 UTC 采集时间、固定池名、剩余百分比和 UTC 重置时间。满额但没有重置时间时标为 `-`。失败会记入日志，旧快照可能过期。

## 可选的 Gmail 提醒

在 `config.yaml` 设置 `notify_email_enabled: true`，将 `notify_email_to` 填为自己的 Gmail 地址。默认模式 `notify_email_mode: gmail_api` 通过 HTTPS 443 发信，复用 `local_env.bat` 的 HTTPS_PROXY 或 HTTP_PROXY。无需应用专用密码。

1. **建议使用独立 Google 专用小号**作为中转网盘与发信账号。在 [Google Cloud 控制台](https://console.cloud.google.com/apis/library/gmail.googleapis.com) 为 OAuth 客户端所属项目启用 Gmail API。**重要：Google OAuth 同意屏幕处于外部测试（Testing）模式时，刷新令牌 7 天必过期**，过期后托盘图标会变红并弹出气泡提醒（日志见 `TOKEN_HTTP_400` 或 `AUTH_REQUIRED`），需重新运行 `--auth-gmail` 授权。
2. 仅使用自己信任的桌面应用客户端。**默认 `--init` 不会在 `rclone.conf` 中写入自定义 `client_id`**，请自行在 Google Cloud 创建桌面应用（Desktop app）OAuth 客户端，将下载的 JSON 存为 `data/gmail_client.json`。仅当你手动在 `%APPDATA%\rclone\rclone.conf` 为当前 Drive remote 配置过自定义 `client_id`/`client_secret` 时，程序才会在缺少 `data/gmail_client.json` 时只读复用它们（不使用 Drive 令牌）。
3. 运行 `.\start_bridge.bat --auth-gmail`（免安装版用 `.\OrcaDriveBridge-cli.exe --auth-gmail`），在浏览器选择对应邮箱，只同意 Gmail 发信权限。此时临时监听 127.0.0.1 随机端口，收到授权回调或等待 3 分钟后关闭。以命令行提示为准。刷新令牌仅保存在本机 `data/gmail_token.json`，短期访问令牌只在内存中使用。请妥善保护本机文件，不要分享、同步或提交这些文件。
4. 运行 `.\start_bridge.bat --test-notify`（免安装版用 `.\OrcaDriveBridge-cli.exe --test-notify`）发送一封真实的 [OrcaBridge] TEST 邮件，不处理任务。重启常驻或托盘进程加载新配置。令牌失效或切换客户端后重新运行授权命令。若提示 SEND_HTTP_403，先核对 Gmail API 是否启用和账号授权。

选择 `notify_email_mode: smtp` 可切回原 SMTP_SSL 模式，默认使用 smtp.gmail.com 的 465 端口。此模式仍需在私有 `local_env.bat` 写入 `set "ORCA_SMTP_PASS=应用专用密码"`，不要填写账号登录密码。两种模式不会在失败时自动切换，避免重复发信。

归档并确认回读后发送 DONE，进入人工核实时发送 REVIEW，拒收时发送 REJECTED。拒收通知只带合法任务号和固定状态码，不转发任务内容。邮件仅含任务编号、目标代号、代理名、状态及结果文件名或固定状态码。每个任务的每种状态最多尝试一次，失败或中途退出可能漏信，详情看本地日志。收件后的自动处理由邮箱和云端助手决定。

## 安全与恢复

**能写 inbox 的人可以向你的本机代理提交任务。** 只允许可信来源写入。真实仓库可能被修改，代理使用当前用户权限。白名单、提示词和关键字过滤不能替代操作系统隔离，也不能防住所有提示注入、凭据泄露或误删。优先选专用账号、受限工作树和人工审核，保留模型客户端自身的权限确认。

本地日志在 `logs/bridge.log`。工具失败时可按阶段、工具、退出码和脱敏分类排查，不记录命令正文或原始 stderr。不要公开配置、日志、数据库、截图中的账号信息或任务快照。不要删除 `data/bridge.sqlite3`，否则旧文件可能再次被处理。Drive 允许同名文件，避免多台机器同时处理同一收件夹。

开启自动上传时，拒收和人工核实分别写入独立的 <id>.rejected.txt 和 <id>.review.txt，内容只有 REJECTED 或 REVIEW。回执不会覆盖已有结果，路由变更时不向新位置回传旧任务。历史待确认任务在开启自动模式后仍需命令行手动确认。review 不会阻止后续新单，尚在等待的请求只续等、不重发。

遇到 review 或想作废待审单（`pending` / `ready`），先核对 Orca 会话、目标仓库和 outbox。可在托盘“审核待确认任务”直接点击「作废关闭」，或停掉常驻后运行 `.\start_bridge.bat --close-review T-DEMO0001`（免安装版用 `.\OrcaDriveBridge-cli.exe --close-review T-DEMO0001`，替换实际任务号），输入 YES 仅关闭本地记录并清理内容匹配的临时任务文件，不会重发、补传或取消正在执行的任务。确认旧操作结束后再决定是否另建新单。

## 测试和许可

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

测试使用模拟 CLI、合成数据和临时 Git 仓库。无需 OAuth 或真实模型调用。代码按 [MIT License](LICENSE) 发布。第三方程序、账号服务和自行添加的图标分别遵循各自的许可及服务条款。
