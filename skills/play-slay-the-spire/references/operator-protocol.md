# 连续计划与状态回执

优先使用当前会话已注册的直接 MCP `sts_plan`；工具未注册时才用现有 CLI 的
`mcp_live_client.py request $StsSession --view play`，在同一次终端调用中以标准输入
提交 JSON 并读取 stdout。已有 UTF-8 文件也支持 `--file`，不作为逐轮默认流程。
示例 ID、观察哈希和控制代次必须换成本次公开状态的真实值。

## 请求形状

直接 `sts_take_control` 默认保留 `control` / `identity`，并返回 `state.mode=play` 的
自足完整公开紧凑视图；服务端同时保存绑定观察。`sts_plan` 的参数直接放在顶层：

```json
{
  "expected_observation_hash": "sha256:current_observation_hash",
  "control_generation": 7,
  "max_seconds": 30,
  "view": "play",
  "full_context": false,
  "steps": [
    {"type": "play_card", "payload": {"card_instance_id": "current_card", "target_id": "current_enemy"}, "yield_after": true}
  ]
}
```

`expected_observation_hash` 和 `control_generation` 必填，分别取自
`state.data.observation.observation_hash` 与 `state.data.control_generation`；不能用
`state.id` 代替观察哈希。`view` 默认 `play`，可选 `decision` / `raw`；
`full_context` 为布尔值。需要展开恢复时调用
`sts_observe`，参数为 `{"view":"play","full_context":true}`。

CLI 观察/控制请求仍只含 `op`：`status`、`observe`、`take_control`、`pause`、
`release`、`close`。CLI 计划请求仍只含 `op` 和 `plan`，不传 `control_generation`
（由 session 维护）：

```json
{
  "op": "plan",
  "plan": {
    "expected_observation_hash": "sha256:current_observation_hash",
    "max_seconds": 30,
    "steps": [
      {"type": "play_card", "payload": {"card_instance_id": "current_energy_card"}},
      {"type": "play_card", "payload": {"card_instance_id": "current_attack_card", "target_id": "current_enemy"}},
      {"type": "end_turn"}
    ]
  }
}
```

`expected_observation_hash` 取自当前重建后的 `state.data.observation.observation_hash`，
**不是**状态增量包本身的 `state.id`。不要手写 action_id 来绕过最新合法动作解析。

计划为 1–32 个明确步骤，`0 < max_seconds <= 45`；每个计划最多 32 个原生动作，
每个 workflow 最多 8 个原生步骤。时间/数量限制与 pause/release/cancel 在原生动作
之间检查，在途动作仍按 H1 的现有超时与校验完成。每个原生步骤都经过相同的
权限、最新哈希、风险检查和审计，workflow 不扩大授权。普通步骤必须有 `type`，
可加精确 `label`、`payload` 子集、`guards` 和 `yield_after`；匹配必须对应恰好一个
当前合法动作。普通计划仍在回合、房间或战斗边界停下。

常见 `type`：`play_card`、`end_turn`、`use_potion`、`discard_potion`、
`choose_option`、`choose_map_node`、`rest_site_action`、`buy_item`、
`select_cards`、`remove_card`、`proceed`、`return_or_skip`。
实际可用性以当前公开合法项为准；play / decision 视图的
`state.data.legal_actions` 是数组，raw 观察的合法动作文档含 `actions`。

可用 guards：`decision_kind`、`turn` 相等；`min_hp`、`min_gold`、`min_energy`
下限；`max_price` 上限。缺少所需状态会失败，不默认当成满足。

购买与选择同样可以连续执行。例如已观察并确定要购买的两件商品可按精确标签
分两步 `buy_item`，各自设置 `max_price`。不要在计划里硬编码动态 `shop_item_id`
或 `choice_id` 的未来值。

决策视图的合法项提供可直接复制的 `step`，默认采用唯一标签和稳定 payload 子集。
若 `binding=current_decision_only`，通常是多个奖励同名，必须保留本次精确 ID；
这种步骤只能作为当前计划第一步，不能排在其他动作后。`binding=ambiguous`
不能直接提交，不能把“第一个匹配”当作替代。无标记也不保证未来一直合法，执行器
仍逐步解析和检查，停止后不能自动重发剩余步骤。

## 一次提交一段操作

把下面 JSON 放在同一次终端调用的单引号 here-string 中，经管道送给
`mcp_live_client.py request $StsSession --view play`。提交和读取 stdout
属于同一次调用，不单独写文件或再调用查看文件。

例如：已经看到并决定领取的遗物、金币、药水，以及**唯一一项**卡牌奖励：

```json
{"op":"plan","plan":{"expected_observation_hash":"sha256:<current>","steps":[
  {"type":"choose_option","label":"Claim relic reward"},
  {"type":"choose_option","label":"Claim gold reward"},
  {"type":"choose_option","label":"Claim potion reward"},
  {"type":"choose_option","label":"Claim card reward","yield_after":true}
]}}
```

这只是匹配格式示例，不是固定领奖策略。遗物触发额外选牌、药水不可领取或
存在两个同名奖励时，按实际信息分段，不能猜选项。看完新卡牌并决定跳过后：

```json
{"op":"plan","plan":{"expected_observation_hash":"sha256:<new>","steps":[
  {"type":"return_or_skip","label":"Skip"},
  {"type":"proceed"}
]}}
```

已决定选择哪张牌，且当前界面需要确认时，可把选择、确认和继续放在一起。
使用实际卡牌实例 ID；不复制随每一步变化的 `selection_template_id`：

```json
{"op":"plan","plan":{"expected_observation_hash":"sha256:<current>","steps":[
  {"type":"select_cards","payload":{"card_instance_ids":["current_card"],"confirm":false}},
  {"type":"select_cards","payload":{"confirm":true}},
  {"type":"proceed"}
]}}
```

`remove_card` 的字段是单数 `card_instance_id`。有些单选会自动结束界面，不需要
第二个确认动作；有些手牌选择必须确认。不要把一个界面的流程套给所有选择。

静默猎手的回合末保留牌、观者的 Scry/Choose One、药水选牌都可能产生战斗内
选择界面。选牌、获得卡牌、打出卡牌是不同步骤；选择奖励后读取实际获得的卡牌
实例。机器人的充能/激发和观者的姿态变化通过合法卡牌/药水完成，没有额外的
任意设置充能球或姿态命令。

## 显式 workflow

workflow 表达当前已经决定的具体目标，不自动选择打法或新选项。步骤可放入直接
MCP 的 `steps` 或 CLI 的 `plan.steps`。

已确定从商店删除某张当前牌组卡牌时：

```json
{"type":"shop_remove","payload":{"card_instance_id":"current_card","max_price":75}}
```

它自动打开删牌界面、选择该实例并按需要确认；结果要求确切扣费与仅目标卡牌消失。
价格超过 `max_price`、目标不唯一或出现额外选择时停止，不能把其他卡牌当作替代。

已确定下一地图目标时：

```json
{"type":"navigate","payload":{"map_node_id":"node_2_5","open_on_arrival":"shop"}}
```

`navigate` 只处理纯收尾/Proceed 并到达指定公开地图节点。省略 `open_on_arrival`
时默认以 `TARGET_ROOM_ENTERED` 停止；该字段只可为 `shop` 或 `chest`，打开相应
入口后以 `NEW_DECISION` 停止，不继续购物或领奖。Boss 目标必须使用当前公开的
完整 `boss_...` ID，笼统的“boss”不构成授权。

已在目标房间入口时，可单独用 `{"type":"open_shop","payload":{}}` 或
`{"type":"open_chest","payload":{}}`；打开入口后以 `NEW_DECISION` 停止。
待领奖励（包括满栏而无法合法领取的药水）、带新代价的事件、多选界面、错误节点
均以 `NEEDS_DECISION` 停下交回模型，不代领、代选、丢弃药水或另选路线。

## 读取 play 视图

直接 `sts_plan` 返回 `stop_reason`、`stop_kind`、`stop_step`、`receipts`、
`native_actions_verified` 和 `state`。直接 MCP 的 play 视图每次都是自足基线；
读取当前观察、动作及描述表即可规划，不依赖上一条工具输出。

CLI 响应有 `result`、`state`、`counters`、`local_calls` 和 `request_id`；相同的
停止字段与动作回执位于 `result`。`receipts` 是已验证前缀，外层 `ok=true`
不保证整个计划完成，`native_actions_verified` 不等于模型请求数。

默认 CLI `--view play` 返回 `state.mode=play`：当前决策、手牌数值和每个合法
`step` / 目标都保留。重复描述可改为 `description_ref`，从
`state.data.descriptions.set` 查取；`mode=full` 重建描述表，`mode=changes`
合并 `set` 并删除 `remove`。牌组、遗物、出牌计数和公开抽牌多重集可按实例增量：
`mode=full` 使用完整 `set` 与 `order`；`mode=changes` 按 ID 浅合并 `set`，删除
`remove_fields` 和 `remove` 指定项，有 `order` 时更新顺序。缺失/重复身份时保留
完整集合。丢失上下文时读同一请求的 `result --view play --full-context`，获得展开的
描述和完整公开列表，不重复执行动作。

兼容的 `--view decision` 返回 `state.mode=decision`：

- `state.data.observation` 是本次结果的完整当前决策，包括手牌、敌人、药水、
  姿态、充能球、选择界面等。`observation_hash` 仍是原始公开观察的哈希。
- `state.data.legal_actions` 是数组；复制其中的 `step` 到计划，再按需要加 guards。
  卡牌已包含的描述/数值不在动作 presentation 中重复；不同的数值和价格仍保留。
- `state.data.context.mode=full` 时，以 `context.set` 替换已存的牌组、遗物、地图。
  `mode=changes` 时，仅替换 `set` 中的整块内容，删除 `remove` 列出的块，其余保留。
  `--full-context` 可在任一次结果查询中补全这些信息。
- 本地按状态哈希链还原指定请求的记录，不会偷偷读取游戏新状态，也不会因为
  响应文件较新就换成另一次请求。无需自己写脚本拼 delta。

`view_error=PLAY_VIEW_UNAVAILABLE` / `DECISION_VIEW_UNAVAILABLE` 表示本地记录无法还原，保留的 `result`
仍是动作真实结果。读取**同一个** request_id 的 `--view raw` 进行核对，不重发。

排障时可选 `--view raw`，原始格式保持兼容：

- `state.mode == "baseline"`：将 `state.data` 保存为完整状态，将 `state.id` 保存为版本。
- `state.mode == "delta"`：先断言 `state.base` 等于上次版本；按 JSON Pointer 删除
  `remove` 路径，再将 `set` 的路径替换/插入为对应值，最后保存新的 `state.id`。
- JSON Pointer 中 `~1` 表示 `/`，`~0` 表示 `~`；数组整体替换，未提及的字段保留。
- `state.mode == "unavailable"` 或缺少基线时不能猜。需要新基线可显式 `observe`；
  如果错误是原生结果未知/episode 已失败，观察仅用于核对，不允许恢复提交。

完整状态可保存在本次会话的自有公开状态文件中。客户端不得将 raw-states、
sidecar 描述符、controller nonce 或游戏存档拼进这份文件或模型输入。

## 停止原因与处置

| 返回 | 下一步 |
| --- | --- |
| `PLAN_COMPLETE` | 核对回执和状态，再决定下一段 |
| `END_TURN` / `REQUESTED_YIELD` | 从返回的新回合或选择界面重新规划 |
| `ROOM_OR_RUN_CHANGED` / `COMBAT_BOUNDARY_CHANGED` | 检查新房间、战斗和授权范围；原计划尾部不再执行 |
| `TARGET_ROOM_ENTERED` / `NEW_DECISION` / `NEEDS_DECISION*` | 检查目标房间或新决策；重新规划，不能假定 workflow 已替模型选择 |
| `EPISODE_ENDED` | 核对原生胜负或截断原因、释放、停止；不能直接当作胜利 |
| `ACTION_UNAVAILABLE` / `ACTION_AMBIGUOUS` / `GUARD_FAILED:*` | 查看已验证前缀与当前动作；纠正匹配或改变计划，不能盲目重发 |
| `STALE_PLAN` / `CONTROL_CHANGED` / `STALE_CONTROL_GENERATION` | 刷新并核对手动接管、run_id、控制代次；不能复用旧计划 |
| `PLAN_TIME_LIMIT` / `PLAN_ACTION_LIMIT` / `WORKFLOW_STEP_LIMIT` / `PLAN_BUDGET_EXHAUSTED` | 如实报告已完成范围和限制；不得伪装完成或绕过 Master 的预算 |
| `OPERATOR_INTERRUPT` | 核对最后已验证原生动作和控制状态；不继续原计划尾部 |
| `NATIVE_ACTION_OUTCOME_UNKNOWN` / `EPISODE_FAILED` / `ACTION_NOT_VERIFIED` / `SUBMISSION_FAILED` | 停止提交并保留证据，不自动恢复、重启或重放 |

若 `request` 外层超时或连接丢失，不能推断动作失败或回滚。用该次的真实请求 ID
查询持久回复，**不发第二个 plan**：

```powershell
& $StsPython .\tools\mcp_live_client.py result $StsSession $RequestId --view play --full-context
```

`REQUEST_IN_PROGRESS` / `PLAN_IN_PROGRESS` 表示已有正常请求；继续等/查原请求。
直接 MCP 不重发未知结果的 `sts_plan`，需要时只读核对；`pause/release/cancel`
可在原生动作之间中断。CLI 的 `pause/release/close`
是允许的中断操作。不要通过删 request.lock、清目录或重开 worker 解除它。
已关闭/死亡的 worker 目录不能重新启动。原生结果未知时，即使另建 worker，
也不得继续向同一个失败原生会话提交动作。

## 日志与核对

本次 `session_directory` 下的 `requests/` 是待处理请求，`running/` 保留已处理请求，
`responses/` 是原始回复；这些由执行器自动留存，不需要手工再建一套 req 文件。
项目 `artifacts/mcp-sessions/` 保存 MCP 审计，`artifacts/steam-live/runs/` 保存
对应游戏/sidecar 记录。凭本次返回或绑定的身份选择目录，不能凭“最新”猜对应关系。

要求独立审计时，先关闭自己的 MCP 会话，再指定准确的 MCP 与原生运行目录：

```powershell
.\tools\verify_mcp_session.ps1 -SessionDir $McpSessionDir -RunDir $NativeRunDir -OutputPath $ReportFile
```

必须提供 `-RunDir`，并核对 native_session_id 对应。旧日志应保留原样；源码变化后
历史审计不通过不能靠重写旧记录消除。验证器结果与 Master 的画面/实机验收分开报告。
