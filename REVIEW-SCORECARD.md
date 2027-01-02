# 多维评审评分与改进反馈（协议 v1）

依据 [产品愿景 v0.4](VISION.md)。评分是诊断信息与优化候选来源，不替代 `verdict`、TRIAGE、模型独立性、证据验收或负责人决策。基础 #82/#83 已合入源码；本协议与项目订阅路由均不表示已部署到试点。

## 评分规范

| 维度键 | 评审对象 |
|---|---|
| goal | 产品目标与需求满足度 |
| correctness | 功能正确性、边界与错误行为 |
| maintainability | 架构、可维护性、复杂度 |
| safety | 安全与可靠性 |
| performance | 性能和资源成本 |
| evidence | 可核验的证据充分性 |

等级 0 为明确不满足，1 为部分满足，2 为基本满足但有证据/完整性缺口，3 为达到验收目标并有独立证据，4 为有证据超过预设目标。不能量化时填写 null 和真实原因。等级是有序尺度；不同维度、阶段、标准版本不直接求平均。

每个维度必须同时提供 score、basis、evidence、next、metric。basis 为 measured、reviewed、not_run、not_applicable；后两种 score 和 metric 为 null。measured 有实际引用的 value、unit、source（并不表示评审模型的陈述已被系统独立认证），其他 metric 为 null。低于 3 或 not_run 必须有下一步建议。禁止写入凭据。详细结构可参照 `review_scorecard.py` 和 `test_review_scorecard.py` 中实际 API 测试及合成的真实模型回执。

## 接入现有流程

- `review_scorecard.prompt()` 为通用命令、OpenCode 只读、已配置订阅评审和 `opencode-project-subscription` 项目评审路由提供同一字段说明。支持 contract-review、review、re-verify、product-review；适配器未返回评分时沿用原报告，而非补造评分。
- `POST /api/result` 可附 `review_scores: {version: 1, dimensions: {...}}`。服务端验证全部六维和证据字段，原报告、评分及其摘要与交卷记录同一事务保存。不合法直接 API 字段拒绝；模型的无效评分标记未计分，保留有效原 verdict。旧客户端可继续交卷。
- 运行详情在已获授权的报告区显示分数、依据、原测量引用和下一步，未报告、无效、未知和不适用分开；弱评审标识保留。历史报告/分数摘要不一致时不提供有问题的评分。
- `agent/inbox.review_gaps` 提供最多 20 条近期有效、按运行和评审阶段定位的低分或未验证线索，含评审者、模型、弱评审、评分标准版本、原报告摘要和具体建议。只读取有限的近期运行，损坏历史不阻塞巡检。
- `agent/inbox.score_followups` 只从已经归档、最新独立且非弱评审、有有效评分和报告摘要的运行中形成待核查提议。优先缺陷或证据缺口，不把低分直接当作真实缺陷。
- 协调者提交 `evolution/propose` 时的 `automatic_score` 明确来源、报告摘要、评分摘要、维度及标准版本；服务端在写事务中重新匹配当前提议，失效/篡改返回 409。既有同源任务提案和项目名额限制防止重复；负责人批准之前不入队，不自动执行模型自由文本建议。
- 旧评分和验收历史保持不变。当前仅为基础六维 v1，项目专属可版本化标准、跨阶段/跨项目实验对照、客观测试量测的自动汇聚和组合级优化排名尚待实现。

## 模型与验收边界

现有 OpenCode Go 免费适配器保留原免费校验。订阅适配器 `opencode-subscription` 指定已登录的 OpenCode CLI、精确 CLI version、服务端已授权的 OpenCode Go model；不传新 API Key、不自动切换模型或购买服务，在临时目录使用 deny 权限并拒绝工具事件。仅限受授权的公开评审材料。新增显式 `opencode-project-subscription` 路由让受控项目开发和独立评审复用同一现成订阅；开发与评审模型必须不同，固定住 CLI/版本/模型指纹，不得在一条运行中回退独立 API。生成候选补丁和独立执行机测试仍走原工作区/文件/容器门禁。评分只纳入四种原评审阶段，不用量化分数代替验收。Codex 通用命令路由保留同一评分协议，实际模型仍由授权路由决定。

真实的合成评审调用：OpenCode Go 订阅 `opencode-go/deepseek-v4.1-flash`（CLI v2.5.1），严格回复 CHANGES_REQUESTED、TRIAGE open=1；目标/正确性 1，证据 2，维护性/安全/性能未知。输出有明确建议、无工具事件。真实回复的结构化内容用于 API 回放（不在 CI 调用模型）。既有真实模型回执与模拟/API/浏览器验证分开，完整 Linux worker 实时链、Codex 实时模型、真实产品改进效果仍待验证。

复验：`python -m pytest -q test_review_scorecard.py test_score_followup.py test_submissions.py`、`ruff check .`，并运行主线独立集成及真实 Chromium 回归。形式有效不等于真实质量达到标准。

已做进一步真实混合 worker 测试：DeepSeek 产生的公开合成项目代码经独立断网容器实测，免费独立评审模型返回 goal/correctness/maintainability/safety 3、evidence 2、performance null；证据阶段即使返回 PASS，服务仍因 NOT_RUN 进入待核查证据状态。保留原验收门禁，详见 [PRODUCT-LOG](PRODUCT-LOG.md)。该试验是 WSL worker/Windows 已登录 CLI 测试桥接，非正式原生 Linux 订阅部署。