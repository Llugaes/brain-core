#Requires -Version 5.1
[CmdletBinding()]
param([switch] $Learn, [switch] $VerifyOnly)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = '1'
$env:GH_PROMPT_DISABLED = '1'
$env:GH_HOST = 'github.com'
$repoId = 1517540434
$publisher = 'lrqTkzBZLInpp4EvOS+ts09bZLNLRAVjhkZTU1cGBteZd/YbEr8R8YHeOufJ+UU2Gurd0PliR8fjpFy9rBUbYJ0LoJpvbzwUQPPagoGc+Rz79B4K2OLUVyMQb7DZLx6AkFK7nw2L3A/Dc+2s2lJBeRVZSrEyevTOswAdh86AbSB3ZZsOnTTIMgLDB9wpR0AcB/eP2iFljv6yHXj5chuAMIDRJdeFqVoSSmWBBrlWyGmOkn8TnLPeLAJYZLf4XPolpKucZtQQxMuYlDDjpQHtW3Pv8vMHTs+NFfnd4La76jJft3IC2f4ProcrBTEQWQsuTLnCplWoW6gTaXCp9d195hh/RoLnWfhN4nWqkgkgZ1/STt8rohZQ6jEGFKkCDk64UU7R3Qlur8Dyd6tS+TG+sanXFfxUHMQV2yclmyAo97JaJaEhd/CF4CqpmVcL87McYKaeUTHotV6dbghYBkwfmY79l9dweYbvuPW9zTcOFL4FV+/uUao7HwwBu1+AThWz'
$expected = '99895d202edac931d0d9efd11caca743319c08ee97053f341089bc96f2ad9c6f'
$tag = 'installer-v2.2.0'
$asset = 'MyBrain-Windows-x64.zip'
$root = [IO.Path]::GetFullPath($env:USERPROFILE)
$app = Join-Path $root '.mybrain-core'
$brain = Join-Path $root 'external-brain'
$space = Join-Path $root 'MyBrain'
$bin = Join-Path $app 'python\python.exe'
$program = Join-Path $brain 'scripts\core_runtime.py'
$state = Join-Path $app 'installed.json'
$cx = Join-Path $root '.codex'
if ([Environment]::OSVersion.Platform -ne 'Win32NT' -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw '需要 Windows x64。' }
if (($env:CODEX_HOME -and [IO.Path]::GetFullPath($env:CODEX_HOME).TrimEnd('\') -ne $cx) -or $env:BRAIN_VECTOR_HOME) { throw '请使用本人的默认用户目录。' }
if (Test-Path -LiteralPath (Join-Path $brain '.git')) { throw '已有开发主仓，保持原安装。' }
$gh = (Get-Command gh.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
function Invoke-MyBrainNative {
    param($Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "操作失败，退出码 $LASTEXITCODE。请先核对本人的仓库访问、网络及现有安装。" }
}
function Test-MyBrainArchive([string]$Archive) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Archive)
    try { $digest = $sha.ComputeHash($stream) } finally { $stream.Dispose(); $sha.Dispose() }
    if ([BitConverter]::ToString($digest).Replace('-','') -ne $expected) { throw '发行文件摘要不一致。' }
    $rsa = [Security.Cryptography.RSACryptoServiceProvider]::new()
    $rsa.PersistKeyInCsp = $false
    try {
        $rsa.FromXmlString("<RSAKeyValue><Modulus>$publisher</Modulus><Exponent>AQAB</Exponent></RSAKeyValue>")
        if ($rsa.KeySize -ne 3072 -or !$rsa.VerifyHash($digest, 'SHA256', [IO.File]::ReadAllBytes($Archive+'.sig'))) { throw '发行文件签名无效。' }
    } finally { $rsa.Dispose() }
}
$remote = Invoke-MyBrainNative $gh @('api',"repositories/$repoId") | ConvertFrom-Json
if ($remote.private -ne $false -or $remote.fork -ne $false -or $remote.id -ne $repoId -or
    $remote.owner.id -ne 43494187 -or $remote.full_name -cne 'Llugaes/brain-core' -or
    $remote.default_branch -cne 'main') { throw '公开程序仓身份不匹配。' }
if ($Learn -and !(Get-Command codex -ErrorAction SilentlyContinue) -and !(Test-Path (Join-Path $env:LOCALAPPDATA 'OpenAI\Codex\bin\*\codex.exe'))) { throw '请先安装 Codex。' }
$prior = $null
if (Test-Path -LiteralPath $state) {
    $prior = Get-Content -Raw -Encoding UTF8 -LiteralPath $state | ConvertFrom-Json
    $old = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $app 'channel.json') | ConvertFrom-Json
    if ($prior.home -ne $root -or $prior.schema -ne 'mybrain/core-v2' -or $old.key -cne $publisher -or $prior.publisher -cne $publisher) { throw '已有安装与本次发布身份不符。' }
}
# The signed kit checks the exact legacy channel and launcher before migrating.
$migrate = $prior -and $old.id -ne $repoId
if (!$prior -or $prior.removed -or $VerifyOnly -or $migrate) {
    $parent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    # Leave room for nested wheel license paths under Windows PowerShell 5.1.
    $tmp = Join-Path $parent ('mybrain-' + [guid]::NewGuid().ToString('N').Substring(0,16))
    $null = New-Item -ItemType Directory -Path $tmp -ErrorAction Stop
    try {
        $zip = Join-Path $tmp $asset
        Invoke-MyBrainNative $gh @('release','download',$tag,'--repo',$remote.full_name,'--pattern',$asset,'--pattern',($asset+'.sig'),'--dir',$tmp)
        Test-MyBrainArchive $zip
        if ($VerifyOnly) { Write-Output '已核对公开程序仓、发行文件摘要与签名。'; return }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        try {
            [IO.Compression.ZipFile]::ExtractToDirectory($zip, $tmp)
        } catch [IO.PathTooLongException] {
            throw '临时目录路径过长，请在 PowerShell 7 中重新运行安装器。'
        }
        $kit = Join-Path $tmp 'MyBrain-Setup'
        $setup = Join-Path $kit 'setup.py'
        $cli = Join-Path $kit 'python\python.exe'
        $ch = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $kit 'channel.json') | ConvertFrom-Json
        if ($ch.id -ne $repoId -or $ch.key -cne $publisher) { throw '信任根校验失败。' }
        $null = Invoke-MyBrainNative $cli @('-I','-S','-B','-X','utf8',$setup,'install')
    } finally {
        if ((Split-Path -Parent $tmp) -eq $parent -and (Split-Path -Leaf $tmp) -match '^mybrain-[0-9a-f]{16}$' -and (Test-Path -LiteralPath $tmp) -and (Get-Item -LiteralPath $tmp).FullName -eq $tmp -and !((Get-Item -LiteralPath $tmp).Attributes -band [IO.FileAttributes]::ReparsePoint) -and !(Get-ChildItem -LiteralPath $tmp -Attributes ReparsePoint -Recurse)) {
            Remove-Item -Recurse -LiteralPath $tmp
        }
    }
}
if ($prior -and !$prior.removed) {
    Invoke-MyBrainNative $bin @('-I','-S','-B','-X','utf8',(Join-Path $app 'setup.py'),'update')
}
$run = @('-I','-S','-B','-X','utf8',$program)
# Wait for the new supervisor's verified login check, including any pending upgrade.
if (!$prior -or $prior.removed) {
    $journal = Join-Path $app 'progress.json'
    $deadline = [DateTime]::UtcNow.AddSeconds(100)
    do {
        if (Test-Path -LiteralPath $journal) {
            $progress = Get-Content -LiteralPath $journal -Raw -Encoding utf8 | ConvertFrom-Json
            if ($progress.attempt) { break }
        }
        Start-Sleep -Milliseconds 750
    } while ([DateTime]::UtcNow -lt $deadline)
    if (!$progress.success -or $progress.update_error) { throw '已安装。首次升级核验未完成，请检查 GitHub 访问并重试。' }
}
$check = Invoke-MyBrainNative $bin ($run + 'check') | ConvertFrom-Json
if ($check.status -ne 'ready') { throw '自检未通过。' }
if ($Learn) {
    $null = Invoke-MyBrainNative $bin ($run + 'learn')
    $hook = Invoke-MyBrainNative $bin @('-I','-S','-B','-X','utf8',(Join-Path $brain 'scripts\install_codex_experience.py'),'status') | ConvertFrom-Json
    if (!$hook.user_library -or !(Test-Path -LiteralPath (Join-Path $cx 'engineering-experience\user-learning-v1.json'))) { throw '用户级学习服务或笔记检索未生效。' }
    foreach ($event in @('UserPromptSubmit','PostToolUse','Stop')) {
        if ($hook.enabled.$event -ne 'trusted') { throw '请核对 Codex 采集挂钩的信任状态。' }
    }
}
$status = Invoke-MyBrainNative $bin ($run + 'status') | ConvertFrom-Json
if (($Learn -and !$status.learning) -or !(Test-Path -LiteralPath (Join-Path $space '.codex\config.toml'))) { throw '学习或项目配置未生效。' }
if ($status.learning) { Write-Output '已启用用户级外脑。直接在 Codex 新聊天或新工程中使用。' }
[ordered]@{installed=$true;version=$status.version;library=$space;open=$space;notes=$status.notes.notes;learning=$status.learning;dataSync=$status.sync;tools=$check.tools;upgrades='signed'} | ConvertTo-Json -Compress
