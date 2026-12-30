# MyBrain · 让 Codex 记住项目约定

开启自动学习后，MyBrain 会在后台整理你的决定和纠正，在相关问题出现时把有依据的经验交给 Codex 参考。

比如，今天在项目里定下「订单导出每个文件最多装 730 条记录，表头另算」。过几天新开对话，就可以直接问「按上次的规则，1500 条记录怎么拆？」

| 我想做什么 | 从这里开始 |
| --- | --- |
| 让 Mac 或 Linux 上的 Codex 自动学习 | [安装 Codex 学习功能](#macos-和-linux-自动学习) · Python 3.11+ 和已登录的 Codex CLI |
| 在 Windows x64 上自动学习、管理笔记和同步 | [Windows 安装包](#交给-codex-安装) · Codex 桌面端和 GitHub CLI |
| 在任一系统上搜索 Markdown 笔记、回读原文或接入 MCP | [通用版](#通用版) · Python 3.10+，本机离线检索 |

## macOS 和 Linux 自动学习

**开启一次，之后直接用 Codex。** 新 Git 仓库和普通项目目录会自动识别。项目经验只在原项目里使用。默认聊天之间，只有话题和前提能对上时才会提示之前的决定。你可以随时暂停学习或排除某个目录。

开启后，MyBrain 会处理新提交的消息和同一轮的简短答复。筛选通过的片段会通过你的 Codex 账号交给模型提炼，消耗账号额度。它会跳过检测到的敏感信息。涉及保密内容时，请提前排除目录或暂停。安装前的历史会话不会被扫描。

可以把这段话直接发给能操作本机的 Codex。

```text
https://github.com/Llugaes/brain-core
请按 README 的 macOS 和 Linux 步骤为当前用户开启 Codex 自动学习。
我同意用我的 Codex 额度处理筛选后的新对话片段。请检查两条 Hook 的信任状态，
告诉我怎么验证第一次学习、暂停学习和排除目录。
```

### 自己安装

先用 `codex --version` 和 `codex login status` 检查 CLI 和登录状态。需要支持 `UserPromptSubmit`、`Stop` 和 Hook 信任管理的 Codex，自动测试使用 0.180.0。克隆仓库或[下载源码 ZIP](https://github.com/Llugaes/brain-core/archive/refs/heads/main.zip) 解压，确认来源和版本后，在有 `codex_learning.py` 的目录运行。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: "cryptography>=45"
.venv/bin/python -I codex_learning.py enable
.venv/bin/python -I codex_learning.py status
```

看到 `enabled: true`，以及 `userPromptSubmit`、`stop` 都是 `trusted`，就可以重启 Codex，开始新对话。安装器只为这两条用户级 Hook 登记信任。请保留刚创建的 Python 虚拟环境。更新源码后重新运行 `enable`，已暂停的学习需要用 `resume` 恢复。

### 试一次自动学习

1. 在一个项目里告诉 Codex「最终决定，后台页面订单批量导出每个文件最多七百三十条记录，表头另算，各个分片都保留表头。请简短确认。」
2. 等这轮答复结束，再运行上面的 `status`。首次成功提炼后，`last_batch` 为 `ok`，`learned` 是当前有效经验数。`pending` 表示还有多少轮待处理。
3. 在同一个项目新开对话，问「后台页面订单批量导出，按之前定的方案，一千五百条记录会生成几个文件，算上表头各有多少行？」预期是 3 个文件，分别为 731、731 和 41 行。再次查看 `status`，`offered` 会统计提供过相关经验的轮次。

提问时只查本机记录。后台按项目分批提炼，每 24 小时最多 8 批，通常间隔至少 90 秒。用量到限、网络中断或重启后，后续符合条件的对话会再次检查待处理内容。若 `last_batch` 为 `failed`，请核对登录、网络和账号能否使用 `gpt-6.1-terra`。

### 暂停、排除和卸载

在源码目录运行 `.venv/bin/python -I codex_learning.py`，末尾加上需要的命令。

| 命令 | 效果 |
| --- | --- |
| `pause` / `resume` | 暂停或恢复采集、提炼和召回。暂停时丢弃未完成的学习，恢复后从新消息开始 |
| `exclude "/完整目录"` / `include "/完整目录"` | 排除或恢复这个目录及子目录。排除会清掉该范围内待处理的内容 |
| `uninstall` | 停用学习并移除这两条 Hook，保留已学经验。重启 Codex 后生效 |

已经发出的提炼请求可能继续消耗额度，暂停或排除后会丢弃相应的在途结果。本机数据在 Codex 主目录的 `mybrain-learning` 下，默认是 `~/.codex/mybrain-learning`。对话片段和经验正文加密保存，密钥也在这个仅限当前用户访问的目录里。请把整个目录当作私人资料保管。这个版本按本机账户保存，笔记检索可另行接入。

## 通用版

MyBrain 能从你的 Markdown 笔记里找出原话，标出文件名和行号。你可以直接在终端里查，也可以让支持本地 MCP 的助手帮你找。

如果助手能操作本机文件和终端，可以直接把这段话发给它。

```text
https://github.com/Llugaes/brain-core
请按 README 安装 MyBrain 通用版，初始化默认笔记目录，检查检索是否可用。
告诉我笔记放在哪里，以及怎样在当前客户端接入只读 MCP。
```

自己安装时，用 Git 克隆仓库，或[下载源码 ZIP](https://github.com/Llugaes/brain-core/archive/refs/heads/main.zip) 并解压。在有 `mybrain.py` 的目录里运行下面的命令。Windows 上可把 `python3` 换成 `py -3`。只需要带 SQLite FTS5 的 Python 标准库。

```sh
python3 mybrain.py init
```

打开命令输出的目录，默认是主目录下的 `MyBrain/我的笔记`。新建 UTF-8 文件 `周报.md`，第一行写「周报每周四提交，遇到节假日提前到上一个工作日。」已有笔记可以直接用，重复运行 `init` 会保留原文。

```sh
python3 mybrain.py search 周报
python3 mybrain.py read "notes/周报.md" --line 1
```

第一条命令会列出匹配片段。第二条命令用结果里的 `path` 和 `line` 回读原文。`python3 mybrain.py status` 可以查看收录数量。

**已有笔记目录？** 跳过初始化，在命令前加 `--notes` 和目录的绝对路径。例如 `python3 mybrain.py --notes "/data/我的笔记" search 周报`。每次只读选中的目录。请把笔记放在程序目录以外的专用文件夹里。

### 交给助手查询

运行 `python3 mybrain.py config`。用已有目录时，运行 `python3 mybrain.py --notes "/data/我的笔记" config`。把输出中的 `mybrain_notes` 合并到客户端的 `mcpServers`，或按客户端要求填写 `command` 和 `args`。配置包含本机路径，请保存在本机。重新连接后可以试试这个问题。

> 请用 mybrain_notes 查「周报」，引用节假日提交规则，标出文件名和行号。

客户端可以用 `memory_status` 查看数量、`memory_packet` 搜索、`memory_read` 回读。三个工具都只读。命令行检索在本机完成，索引只放在内存里。接入助手后，客户端会收到命中的原文，使用云端模型时这些片段可能随对话发出。

MyBrain 会跳过隐藏目录、链接、`private` 和 `归档` 等目录、开头 YAML 中标记了 `private: true` 的笔记，以及大于 2 MiB 的文件。

通用版随源码手动更新。在克隆的仓库里运行 `git pull --ff-only` 或重新下载 ZIP，然后重启客户端。移动源码后请重新生成配置。

## 交给 Codex 安装

以下步骤适用于 **Windows x64 安装包**。如果你想让 Codex 记住上次定下的 CSV 导入规则，或沿用你给团队写周报的习惯，可以在这个版本里开启自动学习。

安装前，请用自己的账号登录 Codex 桌面端和 GitHub CLI（`gh`）。程序仓公开可读。安装包自带 Python，普通用户权限即可安装。

**正在用 2.0 或 2.1？** 用下面「只查笔记」的指令，让 Codex 在原 Windows 账户重跑一次新版安装器，接上公开更新源。已有的笔记、学习开关、暂停状态和个人同步设置都会保留。装有开发主仓的电脑继续用原来的 Git 同步入口。

选一段复制到 Codex。两种方式都会自动检查更新并验证签名。如果拿到了指定版本的链接，请用它替换下面的仓库地址。

**只查笔记**

新用户可以从这里开始。以后想让 MyBrain 学习项目约定，随时可以在管理菜单里开启。

```text
https://github.com/Llugaes/brain-core
请按 README 为我安装或升级 MyBrain。首次安装只开启笔记检索和自动升级。
如果已经装过，请保留我的学习状态和个人设置。完成后告诉我笔记放在哪里。
```

**查笔记并开启自动学习**

开启后，MyBrain 会在本机记录默认聊天和项目中符合条件的对话与工具事件。整理经验和偏好时，它会通过你的 Codex 账号提交必要片段，消耗你的额度。请先确认你有权这样处理这些内容。

```text
https://github.com/Llugaes/brain-core
请按 README 为我安装 MyBrain，初始化个人笔记库。
请开启自动学习和自动升级，装好后帮我检查学习状态和笔记检索工具。
```

<details>
<summary>Codex 安装步骤与校验命令</summary>

### Codex 操作

1. 核实当前 Windows 用户目录。遇到已有开发主仓或其他人的资料，保留原状。用 `gh api repositories/1517540434` 核对公开仓 `Llugaes/brain-core`、所有者 ID `43494187`、默认分支 `main` 和非 fork 状态。凭据由本人在 GitHub CLI 中管理。
2. 收到仓库首页链接时，用 `gh api repos/Llugaes/brain-core/commits/main --jq .sha` 核对完整提交号，替换下方的 `main`。链接指定了提交时，按该提交读取安装说明和 `install.ps1`。无需将仓库克隆到笔记库。
3. 先检查启动器来源和内容，遵守 Windows PowerShell 执行策略，项目信任由本人确认。已在受信任的指定版本源码根目录时，可直接运行 `.\install.ps1`。**只有用户明确选择自动学习时才加 `-Learn`**。下例默认安装笔记检索或迁移旧版。首次开启学习时，将最后一行改成 `& $file -Learn`。

```powershell
$remote = gh api repositories/1517540434 | ConvertFrom-Json
if ($LASTEXITCODE -or $remote.id -ne 1517540434 -or $remote.owner.id -ne 43494187 -or
    $remote.full_name -cne 'Llugaes/brain-core' -or $remote.default_branch -cne 'main' -or
    $remote.private -ne $false -or $remote.fork -ne $false) { throw '请核对程序仓来源' }
$repo = $remote.full_name
$ref = 'main'
$meta = gh api "repos/$repo/contents/install.ps1?ref=$ref" | ConvertFrom-Json
if ($LASTEXITCODE -or !$meta.content) { throw '未取得启动器' }
$file = Join-Path $env:TEMP ("mybrain-" + [guid]::NewGuid().ToString('N') + '.ps1')
[IO.File]::WriteAllBytes($file, [Convert]::FromBase64String($meta.content))
Get-Content -LiteralPath $file -Encoding UTF8
# 检查后执行
& $file
```

4. 安装器核对仓库 ID、固定发行包摘要和独立签名。读回末行 JSON，确认 `installed`、`version`、`library`、`learning` 和 `tools`。首次安装应看到空的 `MyBrain\我的笔记`，由用户自己添加笔记。重装保留已有内容和学习状态。
5. 开启学习后，核实用户级 `my_brain` 和三条采集 Hook（`UserPromptSubmit`、`PostToolUse`、`Stop`）。在默认聊天或项目中新开任务验证。仅安装笔记时，在本人确认的 `MyBrain` 工作区验证。

</details>

### 装好以后

1. 在文件资源管理器地址栏输入 `%USERPROFILE%\MyBrain`，双击 `管理外脑.cmd`，选 **1** 打开“我的笔记”。
2. 在这里新建 `周报.md`，第一行写下「周报每周四提交，遇到节假日提前到上一个工作日。」用 UTF-8 编码保存。
3. 只查笔记时，在 Codex 里打开 `MyBrain` 文件夹。已开启自动学习时，直接在默认聊天或项目里新开一个任务。用下面的问题试一试。

   > 周报遇到节假日怎么交？请引用我的笔记，标出文件名和行号。

答案应该指向 `周报.md` 第 1 行。没找到时，先在菜单选 **2** 搜索 `周报`，看看 MyBrain 能否读到这篇笔记。

已有一整套 Markdown 笔记？选 **3** 以只读方式连接原来的文件夹，省去复制文件这一步。

### 我的资料放在哪里？

这个仓库只分发程序。笔记、学习记录、偏好、密钥和模型设置保存在你自己的 Windows 账户下。首次安装从空库开始，默认只在本机检索，无需绑定资料仓或填写密钥。跨设备同步、笔记正文同步、离线审核和向量服务由你分别决定。

双击 `管理外脑.cmd` 就能看到笔记数量、学习状态、同步设置和程序版本。

| 想做什么 | 菜单选择 |
| --- | --- |
| 搜索笔记或管理只读目录 | **2** 搜索资料，**3** 连接目录，**4** 断开参考 |
| 开启或暂停学习 | **5** 开启，**7** 暂停学习和同步 |
| 暂停某个目录的学习和自动召回 | **16** 排除，**17** 恢复。已有历史会保留 |
| 在自己的设备间同步 | **8** 配置本机隐私审核，**9** 绑定个人私有仓，**10** 单独管理笔记正文同步 |
| 配置向量服务 | **11** 打开设置，**12** 单独决定是否发送审核过的画像和问题摘要 |

开启正文同步后，笔记会以明文写入个人私有仓的 Git 历史。关闭同步后，已提交的历史仍会保留。请只在自己掌控的任务中使用私人笔记。

<details>
<summary>换个对话，哪些内容能接着用？</summary>

### 学习与整理

- **在同一个项目里**，MyBrain 优先参考你已确认的决定。默认聊天换会话后，只有前提相符、能对应到同一件事时才沿用。换到其他项目，只参考脱敏后的通用做法和有依据的个人偏好。你改口时，MyBrain 会回看原讨论，保留对象、条件和例外，证据不足的地方留待确认。
- **学习范围**包括你发起的默认聊天、Git 项目和普通工程目录。MyBrain 根据当前对话识别目录，菜单 **6** 兼容已有工作区。升级沿用已有授权、暂停和目录排除设置，跳过此前未覆盖的历史对话。已开启学习的用户会随签名更新自动获得后台整理功能。
- **新账户需要先积累记录。** 登录后，后台服务约每 90 秒合并一批新活动，完成时间取决于模型、可用记录和用量限制。提问时直接读取本机已有结果。其他项目首次用到某条经验时，后台会优先核对有依据的请求，摘要通过审核后可用于后续提问。
- **后台整理**按本地时间在凌晨 1 点后轮查偏好、3 点后归并到期的项目经验，无需另建定时任务。中途关机会在下次启动后接着处理。首次提炼偏好失败时，本机会保留证据索引，逐步延长重试间隔，跳过已撤回或超出授权的内容。额度不足时等待恢复，持续失败可在管理菜单查看。已撤回的版本即使由旧设备重传，也会保持撤回状态。

首次安装采用保守的本机用量限制。学习、同步、向量授权和用量设置按设备保存。可在 Windows PowerShell 查看近七天的汇总，查询本身不会启动学习。

```powershell
& "$HOME/.mybrain-core/python/python.exe" -B -X utf8 "$HOME/external-brain/scripts/brain_maintenance.py" review
```

</details>

<details>
<summary>怎么看连接状态、检查更新或卸载？</summary>

- 请 Codex 用 `my_brain` 的 `memory_status` 查看连接状态。`memory_packet` 查笔记，`memory_read` 按出处读原文，三个工具都只读。已有对话可能仍在用旧版工具，安装或升级后请新开任务。
- 登录时和之后约每小时自动检查签名更新，也可以在菜单选 **14** 立即检查。离线时继续使用本机版本，失败后自动重试。如果菜单的更新来源显示「私有发布仓」，这是旧版菜单文案。安装器 2.2 的默认来源是公开程序仓。选 **13** 可以改用共享更新目录。个人资料同步仍需单独绑定自己的私有仓。
- 仅验证首装文件时，在受信任的源码目录运行 `.\install.ps1 -VerifyOnly`。
- 卸载时运行安装包里的 `卸载.cmd`，或从本人用户主目录运行 `.mybrain-core\python\python.exe -I -S -B -X utf8 .mybrain-core\setup.py remove`。卸载后保留笔记和个人数据。

</details>

[维护与兼容性](MAINTAINING.md) · [安装约定](AGENTS.md) · [MIT 许可证](LICENSE)
