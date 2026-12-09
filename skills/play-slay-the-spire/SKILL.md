---
name: play-slay-the-spire
description: 由当前客户端模型通过本机 Slay the Spire 原生 Harness 接管和游玩《杀戮尖塔1》，支持四个原版角色、A0–A20、连续计划、暂停交还与结果核对。用于接管当前游戏、继续一章或一局；不用于杀戮尖塔2、固定攻略或后台另起模型。
---

# 杀戮尖塔原生游玩

**调用本技能的当前模型负责决策。** DeepSeek harness、Antigravity 和 Codex 使用同一套本地接口。默认不启动 OpenCode、Codex CLI 或其他模型；`run_h2_opencode.ps1`、model driver 和正式基准脚本不是本技能的默认游玩入口。

本技能只教接入、观察、提交计划和核对结果，不包含路线、配牌、事件答案或任何一局的存档。游戏效果由原生游戏执行，模型只能依据 `player_visible.v1` 观察和当前合法动作做决定。

## 安装、路径与接入

- 首次使用先完成项目 `docs/GETTING_STARTED.md`，或阅读仓库的[安装与 MCP 接入指南](https://github.com/a4503882/slay-the-spire-harness/blob/main/docs/GETTING_STARTED.md)。其中包含依赖、路径配置、Bridge 安装、Steam 启动选项和可生成实际路径的 MCP 配置。
- 项目：实际克隆的 `slay-the-spire-harness` 根目录，下文记为 `$StsProject`。技能目录与项目目录可以不同；执行工具时先进入项目根目录。
- Python：项目虚拟环境 `.venv\Scripts\python.exe`，下文记为 `$StsPython`。在项目根目录运行 `python -m venv .venv`，再用该解释器运行 `-m pip install -e .`；基础解释器使用 python.org 的 Python 3.10+。
- 游戏与模组路径由 `STS_GAME_ROOT`、`STS_WORKSHOP_ROOT` 指定，构建 JDK 由 `STS_HARNESS_JDK` 或 `JAVA_HOME` 指定。按安装指南配置并让 Steam 继承环境变量。
- 默认入口：当前会话已经注册的直接 MCP `sts_plan`；没有该工具时，使用项目内持久客户端 `tools\mcp_live_client.py` 和 `--view play`。不为切换入口编辑全局配置或重启 App。
- 四个角色：`IRONCLAD`、`THE_SILENT`、`DEFECT`、`WATCHER`；进阶为整数 **0–20**。扩展范围需要游戏实际加载桥接 `1.2.1-sts-harness.4`；旧桥接仅保留铁甲战士 A0。
- 正常 Steam 游戏拥有自己的存档和解锁。不要修改存档、解锁状态、属性、随机数或游戏内存，也不要读取隐藏抽牌顺序、未来奖励、种子、原始 UUID 或原生私有日志来决定打法。

**启动执行器不等于启动游戏或新开一局。** MCP 只接管已运行、已进入对局的正常 Steam 游戏，不提供 `env.reset`、关闭游戏或任意原生命令。游戏未运行时，按 Master 的游玩授权使用正常 Steam 启动入口；角色选择、继续存档和新局进入由游戏完成。菜单、角色不匹配或尚未进入对局时，保持观察并说明还需要的游戏内操作。不要运行基准新局或外部模型驱动来代替当前接管。

## 接管

先确定本次是继续当前游戏、打一章还是完成整局，并说明停止点。沿用已有且确认属于当前任务的执行器；没有执行器时才启动一份。不要把“最新目录”自动当成自己的会话，也不要建立两个动作发送者。

当前工具已提供 `sts_plan` 时，优先直接 MCP。Master 已授权且目标已确认后，调用 `sts_take_control`；默认返回兼容的 `control` / `identity` 与 `state.mode=play` 的自足完整公开紧凑视图，服务端保存本次绑定观察。保存 `state.data.control_generation`，直接从本次视图规划。连接或目标不明确时先核对 `sts_status` / `sts_observe`。需要展开完整公开上下文时，用 `sts_observe` 的 `{"view":"play","full_context":true}`。不另开 CLI 动作发送者。

只有当前工具未注册 `sts_plan` 时，才走下列 CLI 入口：

```powershell
$StsProject = (Get-Location).Path  # 当前目录应为项目克隆根目录
$StsPython = Join-Path $StsProject '.venv\Scripts\python.exe'
& $StsPython .\tools\mcp_live_client.py start --max-plans 160
```

保存返回的 `session_directory` 为 `$StsSession`。示例的 160 是执行器计划数预算，可按任务规模设置；项目默认是 80，失效计划也计数。它不是 token 预算，不得用另建执行器绕过 Master 明确设定的预算。

**CLI 在同一次终端调用中，用标准输入提交 JSON，并读取返回的 play 视图。** 不先调用文件编辑工具创建 `req_plan_*.json`。Master 已明确授权接管且当前目标已确认时，直接 `take_control`，它会返回最新观察；只在连接或目标不明确时先使用 `status` / `observe` 核对。两条入口都要检查实际桥接版本、角色/难度、章节和可操作状态。

```powershell
@'
{"op":"take_control"}
'@ | & $StsPython .\tools\mcp_live_client.py request $StsSession --view play
```

每次终端调用若不共享变量，就在项目根目录重新设置上述变量，并保留本次返回的实际 `$StsSession`。PowerShell 标准输入示例使用 ASCII JSON；中文精确标签写成 JSON Unicode 转义（如 `\u5b89\u5b81`），避免默认管道编码损坏。可优先使用当前公开的卡牌实例、目标、地图节点 ID。已有 UTF-8 文件仍支持 `--file`，但不作为逐轮默认流程。

## 由当前模型持续游玩

首次提交计划前读 [计划格式、状态增量与异常](references/operator-protocol.md)。之后按需查阅，不逐轮重读技能、源码或整份日志。

1. 根据 `state.data.observation` 和 `state.data.legal_actions` 规划一段明确动作。合法项的 `step` 可直接放进计划；它已去掉可避免的动态 ID。战斗、购物、选牌与确认、领奖和已知导航都用连续计划，不机械地每张牌或每个按钮单独调用模型。
2. 直接提交 `sts_plan`，或在一次 CLI 终端调用里提交 `op=plan` 并消费 stdout。直接 MCP 的 `expected_observation_hash`、`control_generation` 是顶层必填字段；CLI 的计划仍包在 `plan` 里，由会话维护控制代次。普通计划保留回合/房间边界。已决定的商店删牌、纯收尾导航或开入口，可使用参考里的显式 workflow；遇到新的决策就停。新抽牌、新选项或随机效果会影响后续决定时，在该动作后设置 `yield_after: true`，不预猜未来实例 ID。
3. 核对 `stop_reason`、`stop_kind`、`stop_step`、`receipts` 和 `native_actions_verified`，使用返回的 `state` 继续决策。直接 MCP 的 play 视图每次自足；CLI 的重复描述和非操作上下文可用引用/增量，按参考维护 `state.data.context` 与描述表。正常流程不用再打开响应文件、写状态解析脚本或额外 `observe`。
4. 遇到回合结束后的保留牌、预知或“选择一张牌”界面，按当前选择/确认动作继续。`end_turn` 返回选牌界面时不要再次结束回合；选择获得的卡牌也可能是新的实例 ID。
5. 到达授权停止点、原生胜负结算或 Master 要求停止时，释放控制；CLI 再关闭本任务自己的客户端。自然失败如实报告，不能自动重开来替换本局结果。

购买以合法动作和公开限制为准，不能只看金币。例如已持有 **Sozu（添水）** 时不能获得药水；已有药水仍能使用或丢弃。发现与原生限制矛盾的合法项时不要试点，应暂停该动作并报告。

“打一章”应跟踪实际章节边界：本章全部 Boss 和奖励结束、进入下一章，或进入本局原生胜负结算。**A20 第三章第一场 Boss 胜利不是整章完成。** 在上一章已完成的奖励房接手时，先说明这次实际准备推进哪一章。没有要求继续时，不自动进入下一章继续战斗。

## 等待与成本

`request` 是本地阻塞请求；给终端足够的等待时间，通常先等 30 秒。宿主返回正在运行的命令或工具单元 ID 时，续等那一次调用，不能再次提交相同计划。Codex 尽量把续等放在同一个工具编排单元；其他宿主使用等效的终端等待工具，避免把空轮询变成一轮轮模型请求。

默认用直接 MCP 的 `view=play` 或 CLI 的 `--view play`；`decision` 和 `raw` 仍兼容。CLI 丢失牌组/地图/描述上下文时，对同一个 `request_id` 调用 `result --view play --full-context`，从已存公开记录恢复，不重复动作。直接 MCP 可用 `sts_observe(view='play', full_context=true)` 恢复完整公开上下文。手动操作后需要新状态时才重新观察。宜使用独立游玩对话，接口不会清空宿主已有历史；输出文本缩短不等于模型请求、token 或费用已经降低。

## 停止、未知结果与交还

直接 MCP 用 `sts_pause` 暂停、`sts_take_control` 恢复、`sts_release` 交还；MCP 取消通知可中断在途计划。CLI 控制请求仍经标准输入和 `request --view play`：`{"op":"pause"}` 暂停，`{"op":"take_control"}` 恢复，`{"op":"release"}` 交还，`{"op":"close"}` 释放并断开客户端。它们不关闭用户的 Steam 游戏。计划可在每个原生动作之间响应 pause/release/cancel；在途原生动作先完成现有 H1 校验，再响应中断。

**`NATIVE_ACTION_OUTCOME_UNKNOWN`、`EPISODE_FAILED` 或 post-state 超时意味着该原生会话不能继续提交。** 不换 ID 重发、不新开客户端绕过撤权、不延长超时假装成功、不用鼠标键盘试探。若只是外层调用未拿到回复，CLI 先用原 `request_id` 查询相同结果；直接 MCP 不重发计划，需要时只读核对。详细区分见参考。

结束时核对交还回执，保留游戏现场。报告实际角色/难度、起止章节与楼层、生命、胜负或停止原因、已验证动作数、日志目录和控制状态。胜利需要原生 `victory=true`/一致的终局状态，不能用命令退出码、剧情文字或 worker 的 `passed` 代替。

原生记录属于 `human_supervised`，不能当作纯模型基准成绩。token 用量要读取对应宿主的真实记录，执行器计数不能冒充模型用量；输入中的缓存和输出中的推理不要重复相加。只有 Master 要求审计或排障时，再读项目 `docs\MCP_ADAPTER.md`、`docs\GAMEPLAY_SCOPE.md` 或运行独立验证器。

制作、分发或检查本技能时不启动游戏、不抢控制、不发真实动作来冒充验证。实机验收由 Master 完成。
