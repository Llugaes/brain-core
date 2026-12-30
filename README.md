# MyBrain · 给 Codex 的私人外脑

你可以直接问 Codex 笔记里写过什么，让它找出 Markdown 原文，标明文件名和行号。开启自动学习后，MyBrain 还会整理你确认过的项目约定和个人偏好，换个对话也能接着用。

| 你可以这样问 Codex | 用到的功能 |
| --- | --- |
| 周报碰上节假日要提前交还是顺延？帮我找出笔记里的原话。 | 查本机笔记，附上出处 |
| 按我们上次定的导入规则，CSV 表头要区分大小写吗？ | 自动学习，回顾当前项目的决定 |
| 帮我按平时给团队写周报的习惯整理这份草稿。 | 自动学习，参考适合这类读者的偏好 |

## 交给 Codex 安装

安装前，请在 **Windows x64** 上用自己的账号登录 Codex 桌面端和 GitHub CLI（`gh`）。程序仓公开可读。安装包自带 Python，普通用户权限即可安装。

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

## 装好以后

1. 在文件资源管理器地址栏输入 `%USERPROFILE%\MyBrain`，双击 `管理外脑.cmd`，选 **1** 打开“我的笔记”。
2. 在这里新建 `周报.md`，第一行写下「周报每周四提交，遇到节假日提前到上一个工作日。」用 UTF-8 编码保存。
3. 只查笔记时，在 Codex 里打开 `MyBrain` 文件夹。已开启自动学习时，直接在默认聊天或项目里新开一个任务。用下面的问题试一试。

   > 周报遇到节假日怎么交？请引用我的笔记，标出文件名和行号。

答案应该指向 `周报.md` 第 1 行。没找到时，先在菜单选 **2** 搜索 `周报`，看看 MyBrain 能否读到这篇笔记。

已有一整套 Markdown 笔记？选 **3** 以只读方式连接原来的文件夹，省去复制文件这一步。

## 我的资料放在哪里？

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

## 学习与整理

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
