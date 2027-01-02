# Runloom 研发交接给 Dot

> **历史交接记录。** 以下仅保留 2026-12-28 候选状态及其当时授权与证据，不是当前主线缺口清单。当前产品方向见 [VISION](VISION.md)，已实现及待验收见 [PRODUCT-LOG](PRODUCT-LOG.md)、[REVIEW-SCORECARD](REVIEW-SCORECARD.md)，实际发布边界见 [RELEASE](RELEASE.md)。

**2026-12-28 UTC · 供接手审阅 · 保持草稿。** 此分支保留候选源码和各自独立的修复补丁。没有发布、改动试点、处理决策或调用模型。接手人请先读[验收与证据](handoff/ACCEPTANCE.md)，再决定下一轮的范围。

## 先分清三个版本

| 对象 | 可核对的精确版本 | 状态 |
|---|---|---|
| 公开主线与最近一次试点核对 | [PR #8](https://github.com/medivhc/runloom/pull/8) · `ba7fc7e4bbfff38675296fa0069e0a85ac49807f` | 公开 main 已合入。原 Linux 试点记录核对了 29 个 API 文件、9 个主机模块、8 份报告和备份。服务只监听本机回环地址 |
| 原工作区候选 | `candidate/verified-closeout` · `751d2885cffe04286e8b6509b0d59c0aaa1e8373` | 从上述主线增加 11 次提交。原件通过 275 项回归。未合入主线，未部署。在原库可达提交、引用及 reflog 中未找到以 `757` 开头的版本 |
| 本 PR | `handoff/dot-runloom-20261228` · 加入交接资料前的源码树 `a6f7afce087ee581eb2c0576087d3f8b8fc4967f` | 以公开主线为父版本，提取候选的 26 份变更文件。25 份与原候选逐字节一致，`go_review.py` 保留主线原有提示词，移除候选新增的两行。未把后续补丁应用到源码，未执行功能回归 |

原件 Git 树为 `d5ad4cf6636f76738ff2caf764c0f8b19c608e48`。本机分支名仅用于找回原历史，不能假设 GitHub 上存在同名分支。[sources.json](handoff/sources.json) 列出原分支、完整提交与树、逐文件原始及导出 SHA-256、补丁摘要。只有 `withheld=true` 的两处省略了新增提示词。原始模型输入、身份材料、账本和日志均留在原环境。

## 原需求和设计取舍

原规格为 `SYSTEM-SPEC.md` v1.1，2026-12-27。§12 从账本、队列和面板、甘特图、自动串联、多项目资源推进到双环自进化。§13 的九项对应[验收表](handoff/ACCEPTANCE.md)。目标是让 Agent 操作工作台，拆解目标、执行研发、组织独立评审和复验、沉淀经验，并在负责人控制下改进项目和工作流。负责人保留目标、队列顺序和关键决策。

范围为单团队 Linux 试点、10 个席位、Runloom 自研和 nexus-next 公开测试项目。OpenCode v2 的 Go 模型必须按调用时的实际价格核验为零。暂缓迁移、消息通知和公网开放。多人真实使用、多主机和长期负载仍需单独验证。

- **状态正本**由 SQLite 保存。FastAPI 在写事务内完成派发、租约和回执判定，浏览器使用状态摘要和按权限获取的正文。报告和测试日志留在对应执行机，避免把不同工作区同名文件拼成一份证据。
- **工作区隔离**让自研和业务项目分别使用固定身份、项目绑定、基线及独立目录。逐任务授权约束可写文件。脚本披露另外绑定轮次、策略和文件摘要，防止旧授权被重复使用。
- **证据独立**要求先核对 Git、断网门禁和摘要，再判断模型结论。解析失败时仍可保留已核验的执行机记录，阶段继续阻塞。结构化诊断同时保留评审问题和未验证项，避免一种状态遮住另一种。
- **演进可回退**要求项目经验有来源和复核，工作流变更有基线、试验期、排除明细与回滚。小样本结果只能用于试点判断。主机执行器和 API 镜像分开管理，切换镜像不会同步主机源码。

## 从需求到归档的调用路径

| 入口与依赖 | 数据流和控制点 |
|---|---|
| `index.html`、`static/` → `app.py`、`api_policy.py` | 接口按团队令牌确定身份。owner 管队列、授权、决策和恢复，member 可提任务，viewer 默认只读摘要，正文另受开关控制。采集与执行身份分离。交卷正文限 256 KiB，采集请求体限 1 MiB |
| `coordinator.py` → `issue_intake.py`、`goal_tracking.py`、`evolution.py` | 协调者通过接口或 MCP 操作，整理目标、计划和建议。公开 Issue 只读接入，变更后须再确认。批准计划、接受目标和授权执行是不同动作 |
| `queue_ops.py` → `dispatch.py`、`leases.py`、`self_scope.py` | 排序校验前序快照。执行器主动领取符合依赖、项目、能力和授权的阶段。事务内固定领取模型与租约，拒绝串领和过期交卷。超时可回队，达到尝试上限转人工，有历史的运行须回原工作区 |
| `worker.py`、`self_worker.py` → `module_edit.py`、`project_edit.py`、`web_cases.py`、`web_edit.py`、`go_review.py` | 执行机在临时 Git 工作区操作。受限适配器执行本机独立测试，网络隔离仅针对测试容器。外部推理另需外发许可。自研走独立身份和项目策略 |
| `delivery.py` → `submissions.py`、`verdicts.py` → `ledger.py`、`verify_restore.py` | 交付先落盘，按执行机、交卷编号和摘要幂等核对。服务复核租约、领取路由与当前路由、会话及 verdict。核验账本时按执行机匹配报告根目录。恢复演练复制到临时目录 |
| `diagnostics.py`、`evolution.py`、`knowledge_release.py` | 按报告收集信号，提议经验或流程变化。经复核的项目知识按范围注入，错误反馈可降级。实验只允许受限规则，越界变更拒绝并审计 |
| `pilot.py`、`monitoring.py`、`verify_endurance.py`、`release_pilot.py` | 心跳、监测和版本切换分开。单实例切换须核对清单、备份、健康检查与回退点。见 [RELEASE.md](RELEASE.md)、[双执行器监测](DUAL-MONITOR.md) 和 [多目录核验](LEDGER-ROOTS.md) |

### 状态机与审批边界

任务状态取 `queued / running / blocked / awaiting_decision / done / failed / dropped`。阶段、任务状态、模型 verdict、证据完整性和发布状态各自判断。实际跳转由 `app.chain`、`submissions.advance` 及决策处理共同确定。

- S 从 develop、review 开始，评审通过可直接进 evidence。M 与 L 先走 grill、异构 contract-review 和范围确认，再开发、评审、复验。L 另加 product-review。
- 请求修改走 fix 和 re-verify。必须更换会话，规格评审须换模型。同模型实现评审、开放 TRIAGE、BLOCKED、PARTIAL 和证据含 NOT_RUN 等情况进入决策。合格 evidence 仍需人确认归档。归档不触发合并或发布。
- 原规范 §7 区分自动只读与测试、异构裁判放行的低风险操作、负责人一次性授权的高风险操作。L 级范围、合并、发布、破坏性批量操作、凭证或权限变更、外发与费用不得由 Agent 自批。§8 要求先盘点、五面比较、核验生产调用路径、同类扫描、失败与清理检查、复盘留证。

## 后续工作分别保存

以下四组都从原 `751d288` 分出。补丁是独立文本，按一个补丁、一个干净工作区检查，没有集成顺序或合并结论。

| 原本地引用与提交 | 交付内容 | 开放项 |
|---|---|---|
| `fix/bounded-gates` · `c5ff451061f1b953c895dd804d2ffc38f146c864` | [原 #9 门禁日志](handoff/patches/gate-logs.patch) 限制合并输出、历史读取和超时清理 | 只供与 Dot 对照。还要检查 TAP 摘要超过交卷上限 |
| `fix/trusted-routes` · `af522c27aeaa9d10fc8a0528a47187e4f7d8f70f` | [#4 N2](handoff/patches/triage-items.patch) 在服务端和执行机核对显式条目，省去 `worker.py` 的提示词改动 | 交叉评审要求修改。分支名不能证明 N1 已实现 |
| `fix/state-history` · `2a08adabd2047087f9532e3ab072f0189a3c3deb` | [#4 N4](handoff/patches/quota-warning.patch) 费用缺报提示及浏览器断言 | N3 只做了容量测量和规格。实体手机待验 |
| `fix/issue-limits-and-release` · `5a2b334642e3107ac88fdd61e6536c2032ceb26a` | [Issue、重新规划和 CI](handoff/patches/issue-replan-ci.patch) 合并展示该分支的三次提交 | 发布互斥未实现。工作流以补丁保存，未启用 GitHub Actions |

最后一行依次为 `2c6da6a2650c98fbba37078a4dae44276d699c75` 的每页 8 MiB、100 条及残缺响应检查，`d49cb773ce46ba88b34a122746a3ef54eefabad2` 的已完成前缀和下一任务 ID 核对，及 `5a2b334` 的开发依赖、Ruff 与 CI 草案。

## Dot 接手顺序

1. 先对照 [Dot 的独立 #9 候选](https://github.com/medivhc/runloom/commit/1f7c5fee2adfc8b62fce928e20c17ffefb5d7732)。`dot/runloom-gate-output-limit` 基于公开 `ba7fc7e`，核对时领先一个提交。两套方案都限制为 1 MiB 并关闭 Docker 日志副本。Dot 用 `gate_limits.py`，另有验证脚本和工作流。原版用 `gate_logs.py`，还涉及 `check_web.py`、`prepare_change.py` 和 `self_worker.py`。请逐处核对 751 的回执处理与读写覆盖，选一套实现，避免叠加。此处只比较源码，未运行 Dot 的测试。
2. 复核 [#4](https://github.com/medivhc/runloom/issues/4) 的 N2 负例，另行确认是否可引入自研的重复计数修复。N1 服务端路由约束、N3 历史窗口、[#9](https://github.com/medivhc/runloom/issues/9) 发布和领取互斥均未完成。原分支名不代表上述能力已具备。
3. 由负责人分别核定隔离 L 归档和移植、两个试点证据决策、隔离 Web 复验、后续流程实验的范围。旧批准不可复用。任何新外发、真实推理、部署或合并均需另行授权。
4. 若后续获准形成新候选，请基于实际选定版本独立评审并重做集成验收。原回归数据不自动覆盖此导出、补丁组合或 Dot 分支。交接到此为止。
