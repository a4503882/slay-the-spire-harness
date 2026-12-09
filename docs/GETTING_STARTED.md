# 安装与 MCP 接入指南（Windows / Steam）

从全新克隆开始，按顺序完成 Python 环境、路径配置、Bridge 构建、游戏安装和 MCP 接入。
日常使用由 MCP 客户端中的当前模型决策，项目负责读取公开状态、执行合法动作并核对结果。

## 1. 准备依赖与游戏

- Windows、Git、PowerShell 7（运行 `pwsh` 打开；脚本使用 `utf8NoBOM`）。
- python.org 的 Python 3.10+，包含 `python.exe`、`pythonw.exe`、`venv` 和 `pip`。
  运行 `python --version` 和 `python -c "import sys; print(sys.executable)"` 确认解释器。
  Microsoft Store 的 WindowsApps 解释器不适合游戏子进程启动。
- JDK 21，目录中应有 `bin/javac.exe`。它用于编译 Java 8 兼容的 Bridge 和启动器；游戏使用自带 Java 8。
  Maven 3.9.16 由脚本下载并校验到项目的 `.tools/`，无需另装 Maven。
- 正版 Steam《杀戮尖塔 1》（app `646570`），已下载游戏及创意工坊的
  [ModTheSpire](https://steamcommunity.com/sharedfiles/filedetails/?id=1605060445) 和
  [BaseMod](https://steamcommunity.com/sharedfiles/filedetails/?id=1605833019)。
  CommunicationMod 使用本仓库构建的版本；`TimeMachine` 是已有安装的可选项，新安装无需它。

当前代码固定核对下列目标：

| 目标 | 固定版本 | 安装位置 |
| --- | --- | --- |
| Windows Steam 游戏 | build `10180494` | `<game>/desktop-1.0.jar`、`<game>/SlayTheSpire.exe` |
| ModTheSpire | `3.30.3` | `<workshop>/1605060445/ModTheSpire.jar` |
| BaseMod | `5.56.0` | `<workshop>/1605833019/BaseMod.jar` |
| 本仓库 Bridge | `1.2.1-sts-harness.4` | 构建后生成 |

`<game>` 是游戏目录，`<workshop>` 是该游戏的创意工坊内容目录。
版本和 SHA-256 同时校验；创意工坊当前下载的版本可能已更新。
遇到 `target hash mismatch` 时，按报错中的文件、预期值和实际值核对目标，
准备匹配的官方游戏/模组版本后再安装。支持范围见 [GAMEPLAY_SCOPE.md](GAMEPLAY_SCOPE.md)。
仓库提供源码，游戏本体、游戏素材、ModTheSpire 和 BaseMod JAR 由使用者自行安装。

## 2. 克隆并创建 Python 环境

在存放项目的父目录打开 PowerShell 7：

```powershell
git clone https://github.com/a4503882/slay-the-spire-harness.git
Set-Location -LiteralPath .\slay-the-spire-harness
python -m venv .venv
$StsProject = (Get-Location).Path
$StsPython = Join-Path $StsProject '.venv\Scripts\python.exe'
& $StsPython -m pip install -e .
```

`pip install -e .` 安装项目和运行依赖 `psutil`；MCP 服务端由项目实现，无需额外安装 MCP Python SDK。
本文显式调用虚拟环境解释器，无需激活环境，见 [Python venv 文档](https://docs.python.org/3/library/venv.html)。
测试依赖用 `& $StsPython -m pip install -e '.[test]'` 安装；旧桌面 GUI 的依赖为 `.[desktop]`，MCP 路径无需安装它。
每条命令成功后再执行下一条。后续命令沿用同一个终端的变量；新开终端时先进入克隆目录，再恢复：

```powershell
$StsProject = (Get-Location).Path
$StsPython = Join-Path $StsProject '.venv\Scripts\python.exe'
```

## 3. 配置游戏、创意工坊和 JDK 路径

在 Steam 游戏属性的“已安装文件”中浏览游戏目录，找到包含 `desktop-1.0.jar` 的完整路径。
输入目录时直接输入实际路径，不加引号。以下配置无需编辑源码：

```powershell
$env:STS_GAME_ROOT = (Resolve-Path -LiteralPath (Read-Host '游戏目录的完整路径')).Path
$StsSteamApps = Split-Path -Parent (Split-Path -Parent $env:STS_GAME_ROOT)
$env:STS_WORKSHOP_ROOT = Join-Path $StsSteamApps 'workshop\content\646570'
$env:STS_HARNESS_JDK = (Resolve-Path -LiteralPath (Read-Host 'JDK 21 根目录的完整路径')).Path
```

如果创意工坊位于另一个 Steam 库，请覆盖它：

```powershell
$env:STS_WORKSHOP_ROOT = (Resolve-Path -LiteralPath (Read-Host '包含两个模组编号目录的创意工坊 646570 目录')).Path
```

| 环境变量 | 用途 |
| --- | --- |
| `STS_GAME_ROOT` | 游戏根目录；构建、安装和启动均读取它 |
| `STS_WORKSHOP_ROOT` | 包含 `1605060445` 和 `1605833019` 的目录；省略时从游戏所在 Steam 库推导 |
| `STS_HARNESS_JDK` | JDK 根目录；未指定时优先使用 `JAVA_HOME` |

新机器请显式设置这些值。旧安装保留原默认路径，兼容已有工作流。
为使 Steam 启动的进程也能读取路径，将它们保存为当前用户的环境变量：

```powershell
foreach ($StsName in 'STS_GAME_ROOT', 'STS_WORKSHOP_ROOT', 'STS_HARNESS_JDK') {
    [Environment]::SetEnvironmentVariable($StsName, (Get-Item "Env:$StsName").Value, 'User')
}
```

保存后，在下一次启动游戏前完全退出并重新打开 Steam，使其继承更新后的环境变量。
仅在终端设置 `$env:...` 只影响该终端及随后启动的子进程。移动游戏目录后也要同步更新这些值。

## 4. 构建并安装 Bridge

保持《杀戮尖塔》已退出；Steam 可以保持开启。在项目根目录构建：

```powershell
.\tools\build_bridge.ps1
```

脚本会核对游戏和模组哈希、下载/复用 Maven、构建 Bridge，输出
`BRIDGE_BUILD=PASS` 和 `BRIDGE_VERSION=1.2.1-sts-harness.4`。
产物为 `vendor/CommunicationMod/target/CommunicationMod.jar`，记录为 `artifacts/build/bridge-build.json`。
首次构建需要网络下载 Maven 与 Java 依赖。若用脚本参数指定构建路径，也请将相同路径配置为上节环境变量，供安装和启动读取。

然后先检查、再写入游戏安装：

```powershell
& $StsPython -m sts_harness.steam_install --project-root $StsProject
& $StsPython -m sts_harness.steam_install --project-root $StsProject --apply
```

第一条检查依赖、构建启动器并执行无界面的 Java 8 自测，返回 `status: checked`；
第二条安装并返回 `status: installed`。报告写入 `artifacts/steam-live/install-report.json`。
失败时先处理报告中的 `error`。

安装器备份游戏目录中的 `config.json`，部署自有启动器、所需模组及安装清单。
原始配置备份为 `<game>/sts_harness/original-config.json`，清单为 `<game>/sts_harness/install.json`。
已有目标文件冲突、游戏版本变化或游戏仍在运行时，安装器会给出具体报错。

## 5. 设置 Steam 的正常启动入口

在同一终端生成适配当前克隆位置的启动参数：

```powershell
$StsPythonw = Join-Path $StsProject '.venv\Scripts\pythonw.exe'
'"{0}" "{1}" %command%' -f $StsPythonw, (Join-Path $StsProject 'tools\steam_live_entry.py')
```

复制输出的整行，到 Steam → 游戏属性 → 通用 → 启动选项。
保留路径两侧的双引号和末尾的 `%command%`。Steam 启动不会展开 PowerShell 变量，粘贴生成后的实际路径。
随后按正常的“开始游戏”启动，手动开始或继续一个已解锁的原版角色对局。

启动参数会进入 ModTheSpire/Bridge 启动器，并生成 `artifacts/steam-live/current.json`，供 MCP 发现当前游戏；默认使用 MCP 操作。
失败时查看 `artifacts/steam-live/last-launch.json` 与 `artifacts/steam-live/runs/<launch>/game.log`。
仅修改 packr 的 `config.json` 无法覆盖此 Windows Steam Play 路径，启动选项这一步仍需设置。

## 6. 在 MCP 客户端注册服务

使用支持 **stdio MCP** 的客户端。服务端运行在本机，使用当前客户端中的模型，无需给本项目配置模型 API Key。
在项目根目录的同一终端生成配置：

```powershell
$StsMcpConfig = @{
    mcpServers = @{
        'slay-the-spire' = @{
            command = $StsPython
            args = @('-m', 'sts_harness.mcp_server', '--project', $StsProject)
            cwd = $StsProject
            env = @{
                PYTHONPATH = (Join-Path $StsProject 'src')
                STS_GAME_ROOT = $env:STS_GAME_ROOT
                STS_WORKSHOP_ROOT = $env:STS_WORKSHOP_ROOT
            }
        }
    }
}
$StsMcpConfig | ConvertTo-Json -Depth 8
```

输出是包含实际绝对路径的 JSON。将 `slay-the-spire` 项合并到客户端已有的 `mcpServers` 中；
若客户端提供表单，分别填写 `command`、`args`、`env` 和工作目录。
`args` 是逐项数组，JSON 路径中的双反斜杠由生成器处理。`command` 使用 `.venv` 完整解释器路径，客户端无需继承终端的虚拟环境或 `PATH`。
重新加载 MCP 连接，在工具列表确认出现 `sts_status`、`sts_observe`、`sts_take_control`、`sts_plan`、`sts_pause`、`sts_release`。
逐字段协议见 [MCP_ADAPTER.md](MCP_ADAPTER.md)。

第一次连接按以下顺序检查：

1. 调用 `sts_status`，确认 `attached=true`、`game_alive=true` 和实际桥接版本。
   未启动游戏时服务仍可连接，`sts_status` 返回 `attached=false`、`game_alive=false` 和 `attach_error`；
   尚无发现文件时，`sts_observe` 返回 `LIVE_ATTACH_UNAVAILABLE`；记录的游戏已退出时返回 `GAME_NOT_RUNNING`。
   先完成第 5 节，再查询状态。
2. 调用 `sts_observe`，参数 `{"view":"play","full_context":true}`，检查角色、难度和状态。
3. 在明确授权模型接管后调用 `sts_take_control`。从返回的 `state.data` 读取观察、合法动作和 `control_generation`。
4. 让当前模型按合法动作提交 `sts_plan`，使用最新 `state.data.observation.observation_hash` 和 `state.data.control_generation`。
   格式及回执见 [连续计划与状态回执](../skills/play-slay-the-spire/references/operator-protocol.md)。
5. 完成后调用 `sts_release` 交还；暂停用 `sts_pause`。关闭 MCP 连接会释放控制，游戏和 Steam 保持运行。

可给模型这样的任务：“接管当前杀戮尖塔对局，完成这一章后交还控制。”
角色选择和进入对局由游戏完成，接入检查期间只需状态查询。

## 7. 可选：安装技能或通过 CLI 接入

支持技能的客户端可安装仓库中完整的 `skills/play-slay-the-spire/` 目录，包括 `SKILL.md`、`agents/` 和 `references/`。
技能指导模型使用已注册工具；MCP 服务注册仍按第 6 节完成。
[技能指南](../skills/play-slay-the-spire/SKILL.md)中的 `$StsProject` 指实际克隆目录，`$StsPython` 指该目录内的 `.venv/Scripts/python.exe`。

客户端没有直接 MCP 工具时，在项目根目录使用持久 CLI，沿用前文的变量：

```powershell
$StsStart = & $StsPython .\tools\mcp_live_client.py start --max-plans 80 | ConvertFrom-Json
$StsSession = $StsStart.session_directory
@'
{"op":"status"}
'@ | & $StsPython .\tools\mcp_live_client.py request $StsSession --view play
```

确认连接和目标后再接管：

```powershell
@'
{"op":"take_control"}
'@ | & $StsPython .\tools\mcp_live_client.py request $StsSession --view play
```

后续 `plan`、`pause`、`release`、`close` 均发给同一个 `$StsSession`。
结束时先发送 `{"op":"release"}`，再发送 `{"op":"close"}`，保持相同的命令结构。
CLI 与直接 MCP 二选一，维护一个动作发送者。详见 [OPERATOR_PLANS.md](OPERATOR_PLANS.md)。

## 8. 常见问题与恢复

| 现象 | 检查方法 |
| --- | --- |
| `No module named sts_harness` / `psutil` | 用第 2 节同一个 `$StsPython` 安装；核对 MCP 的 `command` 和 `PYTHONPATH` |
| 找不到 JAR、游戏或 `javac.exe` | 核对三个路径变量；JDK 填根目录，创意工坊填 `646570` 目录 |
| `target hash mismatch` / `unexpected Steam app/build manifest` | 按第 1 节准备固定版本，阅读报错中的具体文件与哈希 |
| Steam 错误 `0x5` / `pythonw` 不可用 | 确认基础 Python 来自 python.org，虚拟环境有 `Scripts/pythonw.exe`，启动选项保留引号 |
| `LIVE_ATTACH_UNAVAILABLE`、`GAME_NOT_RUNNING`、`attached=false` | 完成安装与启动选项；重开 Steam 继承环境；检查 `last-launch.json` |
| 有工具却未接管 | 先进入原版对局，再明确调用 `sts_take_control`；连接默认只观察 |
| `STALE_PLAN` / 控制代次变化 | 读取新的公开状态后重新决策；手动操作或新对局会改变旧绑定 |

恢复普通 Steam 启动时清空启动选项即可。
需要恢复 packr 配置时，退出游戏，按 [STEAM_LIVE.md](STEAM_LIVE.md#diagnostics-and-restoration) 核对安装清单后还原备份。
移动项目或重建虚拟环境后，重新生成启动选项和 MCP 配置，并在游戏关闭时重新运行安装检查。
