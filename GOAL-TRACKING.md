# 目标跟踪、经验复用与实验核对

## 从批准计划到总体验收

执行机仍按原有任务和决策流程工作。目标页展示每一步关联的运行、当前状态和已归档比例。运行等待决策时优先核查阶段证据。协调者每次巡检在 `agent/inbox.tracking` 读取进度，`agent/report` 的 `goal_actions` 列出受阻、暂停、等待决策和待总体验收的目标。状态由当前账本计算，无需等待下次巡检才能更新页面。

- 目标中的步骤终止时，本地规则结合最后一次阶段结论生成替代建议。建议保留原始范围和等级。负责人可在目标页核对范围和验收标准，保留或提高等级，确认后才加入队尾。原运行及其审计记录保留。只有同一目标内紧随该步骤、尚未开始的排队任务会改为依赖替代任务。其他目标的依赖和在途任务不会自动改变。新任务不继承旧的公开测试授权。
- 所有步骤归档且具有最终验收记录后，负责人逐项查阅报告并确认总目标。服务端复核阶段报告摘要，记录负责人、时间和各步骤证据。此操作不会合并代码、发布版本或自主批准运行。
- 接口均使用现有身份。读取 `GET /api/state` 的 `evolution.goals[].progress`，以其中的 `revision` 提交 `POST /api/goals/replan`（id、revision、title、grade、eta）或 `POST /api/goals/accept`（id、revision）。进度变化返回 409，须刷新核对。协调者、成员、执行机及只读用户无权执行两种批准操作。

## 经验与流程效果

知识条目按关联的运行分别计数。已分配表示系统为任务选择了该条知识，使用、未用和有误只统计实际提交的反馈。不能由分配次数推断模型阅读、采纳或排错成效。

流程实验的 `impact.baseline` 和 `impact.observed` 只取原有评估所用的运行。rate 是异常运行的比例，rework 是 fix 阶段次数，seconds 是各阶段开始到交卷的时长之和。usd 合计已上报金额，全部缺失返回 null，missing_cost 记录缺报阶段数。样本数可能不同，原始合计不能证明成本或耗时改善。保留和回滚继续遵循现有质量门槛，未擅自变更审批条件。

## 验证

运行 `python -m pytest -q test_tracking.py test_evolution.py`。测试使用临时账本和模拟报告，覆盖计划跟踪、旧修订冲突、跨目标依赖隔离、总体验收权限、缺失或篡改的证据、知识反馈与实验统计。真实知识复用及真实实验收益须由项目运行证据另行验证。

## 评审评分衔接（v1）

每次 Review 可保存六维评分和证据，协调者通过 `agent/inbox.review_gaps` 读取近期诊断、通过 `score_followups` 读取可核查的归档运行候选。在同一写入事务复核来源与当前评分，只产生待负责人处理的提案；正在修复或已存在同源任务提案时不重复派活。各目标当前验收仍依赖阶段记录与负责人总体验收，分数不修改原状态机。详见 [REVIEW-SCORECARD](REVIEW-SCORECARD.md)。

产品需求覆盖（2027-01-03）：产品文档版本、需求锚点与目标已建立可追溯映射。`POST /api/product/coverage` 返回当前版本每条需求的关联目标、任务完成数、已核验最终证据数和覆盖状态；批准产品 `goal` 提议会自动关联需求，也可用 `POST /api/product/link` 补链。文档删改需求后不自动取消已有工作，过时目标/任务单独列出交由负责人核查。协调者可经 MCP `product_coverage` 只读发现覆盖缺口与过时项，再提交待批准提议。离线验证见 `test_product_coverage.py` 与 `verify_vision.py`；真实项目中的需求覆盖质量和长期演进效果仍须用实际运行证据观察，不应把当前计算视图等同于完整自主架构设计或已验证的全局 ROI 优化。

Coverage integrity: manually linked goals are visible as references only; accepted coverage requires an approved proposal bound to the exact requirement and every planned task's verified final evidence. Retired and stale are separate counts.


Fenced code examples (backtick or tilde fences) are not requirement anchors. An existing anchor that becomes a code example is retired or flagged stale without erasing its previous links. The plain-body/bullet heuristic is not a full Markdown parser.


Legacy coverage migration: existing product revision histories are checked once at startup; valid historical anchors and uniquely approved goal links are added without rewriting existing references. Coverage returns history_status (complete, invalid_history, history_limit, or not_initialized); invalid or oversized lineage cannot certify recovered evidence. Current requirement state still uses verified final run evidence, not the migration alone.

A goal with more than one approved causal product proposal cannot certify any requirement; ambiguous references remain visible. History migration bounds prevent partially recovered rows, and the proposal-result index keeps the uniqueness check linear per project rather than per proposal.
