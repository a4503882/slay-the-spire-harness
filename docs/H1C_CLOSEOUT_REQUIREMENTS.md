# H1-C 正确性修复后收尾要求

日期：2026-09-05。本文是交给执行模型的任务要求，不是验收通过报告。

## 1. 任务目标与范围

在当前正确性修复基础上，完成 H1-C scripted baseline 的正式 native suite、独立验证和文档收尾，交付可由 Master 手动签收的证据。

工作目录：`C:\Users\a4503\Documents\Auto\slay-the-spire-harness`。

只处理 H1-C 收尾及阻碍收尾的具体缺陷。不要实现 H2、调用模型 provider、制作 UI、增加 tactical solver、扩大 seed 矩阵、增加角色或并行运行。不要重构 KR，也不要创建子代理或额外 Codex 任务。

开始时读取适用的 AGENTS.md，检查实际分支、HEAD 和工作区；保留他人的改动。本文中的状态是交接快照，执行前须核实，不能强制 reset 回快照。

## 2. 已确认的交接状态

- 分支：`codex/h1c-scripted-baseline`。
- HEAD：`58d404fb68cb15a4dedf4aad432ab92d2d235323`，提交标题 `Harden harness correctness after H1 review`。
- 编写本文前工作区干净；本地分支相对本地记录的 origin 分支领先 1 个提交。未刷新远端，不能据此声称实时远端状态。
- 五项审查问题已有修复：事件 choice_index 关联、战斗结束语义、动作超时后 episode 失败冻结、完整公开返回值的隐藏字段边界、地图目标的严格后置验证。不要把旧审查当成五项尚未实现的任务重新做。
- 修复后 H1-B corpus：`artifacts/h1b-corpus/h1b-20260905-045155`；其 `h1b-independent-verification.json` 当前为 `valid=true`、`failures=[]`。
- H1-C 历史成功 suite：`artifacts/h1c-scripted-corpus/h1c-scripted-smoke-v1-20260905-014815`。`docs/H1C_SCRIPTED_ACCEPTANCE.md` 仍引用它；不能把它直接当成修复后 HEAD 的通过证据。

最后一组 H1-C：

`artifacts/h1c-scripted-corpus/h1c-scripted-smoke-v1-20260905-050220/suite-report.json`

| 项目 | 已读取的结果 |
| --- | --- |
| suite | `status=failed` |
| halt_reason | `suite halted after isolation/lifecycle failure in scripted_greedy--amiya20260904` |
| random legal | `passed`，自然终局 `DEFEAT_COMBAT`，第 8 层 |
| greedy | `failed`，`terminal_reached=false`，第 18 层，`FAILED_POLICY` |
| greedy driver error | `ConnectionResetError: [WinError 10054]` |
| 最新 suite 独立验证文件 | 未生成 |

greedy run 目录：

`artifacts/h1c-runs/h1c-greedy-20260905-050534-0c643f63`

其 `episode-report.json` 已确认：`timed_out=false`、`java_exit_code=0`、`normal_guard.unchanged=true`、`changes=[]`、`owned_java_stopped=true`、`owned_worker_stopped=true`、`residual_related_processes=[]`，但 `sidecar_descriptor_removed=false`。

旧任务以 interrupted 结束。连接重置和中断时间相关不等于已经证明根因；也不能从上述失败直接推断正常存档被改动。stderr 中的 `Could not connect to Steam. Is it running?` 不能脱离成功 run 对照就认定为故障原因；正式 launcher 本身要求交互式 Steam 退出。

## 3. 执行顺序

### A. 有界诊断

先读失败 run 的 `episode-report.json`、`baseline-driver.json`、`summary.json`、`normal-guard-result.json` 和日志末尾，仅在需要时查看相关事件或代码。不要向上下文倾倒整份 raw-states、transitions 或数 MB 日志。

判断失败是否与外部中断一致，还是存在可定位的生命周期、descriptor 清理或连接处理缺陷。证据不足时写明“不确定”，不要编造根因。只有可复现或有明确证据的产品缺陷才修改代码；给真实修复补最小有意义的回归测试。不能为绿灯放宽 verifier、去掉守卫、吞异常或把连接失败改写成自然终局。

不要求把外部中断完全取证清楚才重跑：若无活跃相关进程且 preflight 满足，可用一次正常完整 suite 检验。若同类失败再次发生，先诊断，不盲目反复运行。

### B. 固定本次验证对象

记录运行开始时 HEAD 与实际源码状态。正式 suite 期间不要改动生产源码、工具、bridge 或 suite 配置。若必须修复，应终止当前验证尝试的成功认定，修好后重新运行受影响的验证。

当前配置使用 `benchmarks/h1c-scripted-smoke.v1.json`：Ironclad、Ascension 0、`player_visible.v1`、原生 seed `AMIYA20260904`、random/greedy 两种 v1.0.0 策略、每 case 2000 决策和 1800 秒上限。保持原配置，不为绕过失败提高上限或调整策略。

原生败北是合法终局，不要求通关，也不要求复制历史层数或分数。截断、异常退出和测试控制器强制送死不能算策略正常完成。

### C. 自动化检查与正式运行

规范检查入口如下，不要使用裸 `python -m pytest -q` 代替整棵进程树的 PYTHONPATH 设置：

```powershell
Set-Location -LiteralPath 'C:\Users\a4503\Documents\Auto\slay-the-spire-harness'
.\tools\run_tests.ps1
.\tools\run_h1c_scripted.ps1 -SkipBuild
.\tools\verify_h1c_scripted.ps1 -SuiteDir '.\artifacts\h1c-scripted-corpus\<本次实际生成的目录>'
```

上面的 `-SkipBuild` 仅在前一步 bridge build 成功且 bridge/依赖未变化时使用，避免同一流程重复构建。若已找到与当前源码、工具和 bridge 完全匹配的完整检查记录，可复用并明确引用，无需为新时间戳再跑一次；找不到可核对记录时运行规范检查一次。不改源码的文档收尾不需要另加测试。

执行前让现有 launcher 验证游戏、mod、bridge 和隔离条件。若交互式 Steam 或已有相关游戏进程阻塞 preflight，停在该具体条件并让 Master 处理；不能擅自关闭 Steam、操作 Windows UI、广泛结束 Java/Python 进程或绕过守卫。无关 Java 进程不是可清理目标。

允许通过项目现有非交互式 CLI launcher 进行上述自动化 native 测试。Master 亲自进行所有人工验收；本任务没有授权 Computer Use 或 Windows UI 自动验收。

新运行必须使用新目录。保留旧失败报告和 traces，不修改历史 JSON 来让失败变成通过，不拼接两个不同 suite 的 case 来制造成功结果。

### D. 核对通过证据

新 suite 必须同时满足：

1. runner 退出成功，suite `status=passed`，配置的两个 case 均通过并有自然终局；failed/truncated/not-run 均为 0。
2. 独立 verifier 退出成功，输出 `valid=true`、`failures=[]`、`case_errors=[]`；需要实际生成并读取验证产物，不能只信 runner 自报。
3. 两个策略使用相同 native seed 矩阵和环境指纹，策略结果分开；无 combined score，无 H1-B acceptance runs 混入，tactical solver 仍标记未实现。
4. 公开策略输入、policy-decision chain、H1 transition/action proof 和 offline replay 通过现有独立校验；不能靠手动解释把未验证动作豁免。
5. 两个 run 的 normal-data guard 均 unchanged、changes 为空；所属 Java/worker 已停止、相关残留列表为空、descriptor 正常清理。若不满足，仍判失败并报告具体项。
6. 从每个 run 的 `environment.json` 中读取 `harness.files`，逐个对照当前文件 SHA-256，并按现有 fingerprint 收集规则检查遗漏或新增文件；mismatch/missing/unrecorded 均为 0。对 bridge 核对记录值与实际构建产物，并记录本次源版本与环境指纹。

既有 H1-A/H1-B 证据在实现与环境匹配时复用。仅当本次修改影响它们的语义、bridge 或 verifier 时，补跑受影响检查或 native gate，并解释必要性；不要默认重跑整套里程碑。若旧证据与当前实现不匹配，必须标为历史证据，不能冒充当前版本通过。

## 4. 文档与交付

成功后更新 `docs/H1C_SCRIPTED_ACCEPTANCE.md`、README 的当前状态，以及 SPEC 中确实需要更新的状态描述：

- 保留历史成功与失败记录的身份，新增或明确标注本次修复后成功证据。
- 写出验证的源码版本、bridge 版本/哈希、suite/run 目录、两种策略的实际结果、独立验证文件和关键报告 SHA-256。
- 记录此次失败诊断的结论与证据边界；若修了缺陷，解释触发条件和修复。
- 强调单 seed suite 是接口与运行基础设施的 smoke，不宣称统计强度优势。
- 自动化通过与 Master 手动签收分开。尚未通过时如实记录阻塞，不能提前改成 Passed。

保留原始游戏文件、正常存档、历史 corpus、可复用工具与构建缓存。不要执行 git clean、批量归档/删除、上传原始游戏数据或重写旧提交。不需要 push、merge 或创建 PR；本任务完成条件是本地实现（如必要）、自动化证据与文档齐备，提交发布另按 Master 明确指令执行。

最终给 Master 的回复控制在可快速核对的范围：

1. 完成/未完成结论，以及实际变更文件。
2. 诊断结论；事实与推断分开。
3. 自动化检查结果、suite 的 2 个 case 结果、独立 verifier 结果。
4. 源文件/bridge 哈希匹配、guard 与进程清理结果。
5. 本次验收文档、suite-report 和 independent-verification 的可点击绝对路径。
6. 手动验收步骤：阅读新证据，确认两 case 终局和验证为真，核对隔离结果；Master 明确签收前不宣称人工验收通过。

## 5. 成本与停止条件

单模型顺序完成，不创建子代理。优先读摘要和日志尾部；长运行使用有界等待并按阶段报告，避免反复输出“无错误”。不要扫描整个 Auto 工作区或访问无关项目，也不需要联网研究。

达到 D 中全部条件并完成文档后立即停止，不继续 H2、不扩大 benchmark、不再重复证明同一结果。遇到无法自动解决的具体 preflight/守卫条件，报告准确阻塞和已保留的证据，等待 Master；不能用旧成功记录或更弱标准替代本次结果。
