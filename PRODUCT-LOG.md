# Runloom 产品迭代记录

以下 P01–P06 是首轮历史记录。该轮目标是让负责人从待办识别项目、核查证据并回到同一条决策。依据 SYSTEM-SPEC §9.1 第 4 项和 §7，在隔离候选上验证，保持现有角色和审批规则。基线为 b994f26。

| 编号 | 优先级 | 状态 | 问题、影响与验收 |
| --- | --- | --- | --- |
| P01 | 高 | 本地验证通过 | 同一项目或跨项目存在多条待办时，在运行详情点击前往决策中心会打开全表，难以确认原项。按决策编号精确返回，已处理时提示并留在空结果，直到主动返回列表。 |
| P02 | 高 | 本地验证通过 | 负责人拿到运行编号后无法搜索待办，运行决策只显示标题、原因和时间。支持按项目、标题、运行及决策编号查找，区分运行、目标和提案，显示最近结论和下一步核查建议。同步后保留筛选，观察者仍只能读取授权摘要。 |
| P03 | 中 | 本地验证通过 | 总览把观察者看到的待办标为“待我决策”，运行行缺少项目上下文。以只读账号和两个项目对照，用团队待办措辞并展示项目、任务和来源，保持权限不变。 |
| P04 | 中 | 本地验证通过 | 总览把目标创建时间当作总体验收等待起点。检查目标结构与拆解审批页面。无可靠起点时明确标为未知，保留创建时间。 |
| P05 | 中 | 本地验证通过（2027-01-02） | 总览中的目标和提案点“核查”仍会打开全表。验证同名目标和多条提案，按类型和编号定位原项，目标版本或待办阶段变化时要求重新核对。实现见 `static/overview.js` 的 `pendingPreview` 与 `static/evolution.js` 的 `inspectProposal`/`inspectGoal`，状态变化后要求重新核查。 |
| P06 | 中 | 本地验证通过（2027-01-02） | 多项目运行决策按新建时间倒序展示，超过 24 小时的旧待办可能不在首页前三项。验证积压场景并评估按等待时长筛选，排除起点未知的记录。实现见 `static/navigation.js` 的 `decisionWaitMinutes`/`decisionWaitMatches`/`decisionWaitSelect`，决策中心提供全部、≥24 小时、≥72 小时筛选；起点未知的目标、损坏时间与缺失 `created` 的记录不命中筛选。`verify_ui.py` 覆盖纯函数与 320/390 视口控件断言。 |

## 首次迭代记录

- 在未改动的 b994f26 运行现有 Chromium 测试通过，追加决策查找测试后在搜索字段不可见处失败。原实现从详情无条件跳转至全表。
- 运行详情返回待决策编号。决策中心精确匹配该编号，保留用户筛选状态，按角色展示原有操作。只读用户仍受报告正文授权限制。未新增任何写接口。
- 540 项 Python 回归通过，有一条既有 Starlette 弃用警告。随后独立新增并通过 1 项离线渲染回归，覆盖同名任务、同一运行后续新决策及阻塞提示。Ruff 通过。
- Chromium 通过 320 和 390 像素移动端、桌面、目标和提案筛选、搜索与同步、旧决策处理、只读摘要、1000 条历史记录和过期响应验证。使用模拟工作负载和临时账本。未做真实用户试用，未合并、未部署。
- 复验命令包括 `python -m pytest -q`、`ruff check .`、`RUNLOOM_TEST_CHROMIUM=/usr/bin/chromium python verify_ui.py` 和 `RUNLOOM_TEST_CHROMIUM=/usr/bin/chromium python verify_history_ui.py`。

## 后续交接

每轮先看 GitHub 基线和未合入候选，核对本地分支，复现问题、实现改动、执行回归并记录结果。未通过或未执行的检查单列。已验证候选与部署状态分别跟踪。

## 2027-01-02 · 与产品愿景 v0.4 对齐

当前产品目标：从初步结果文档开始的自主产品开发、可变动的需求、可核验的独立多维评审、评分驱动改进和项目群整体价值协调。方向说明见 [VISION](VISION.md)，技术协议见 [REVIEW-SCORECARD](REVIEW-SCORECARD.md)。下列是已合入源码及其当时主线真实检查；不是部署清单或自研闭环完成声明。

| PR | 改进及目标关联 | 真实证据与状态 |
| --- | --- | --- |
| [#78](https://github.com/medivhc/runloom/pull/78) | 断开后补交期间续期原租约，避免重复执行 | 主线 d5338af0，872 项和隔离浏览器通过；原凭证失效不会重领或覆盖结果 |
| [#79](https://github.com/medivhc/runloom/pull/79) / [#80](https://github.com/medivhc/runloom/pull/80) | 防止认证请求和本地维护探针经重定向或代理转发凭据 | 主线 cfc14cb8，891 项和隔离浏览器通过；合成令牌测试，无生产凭据 |
| [#81](https://github.com/medivhc/runloom/pull/81) | 任务提交回执丢失后可用原请求编号恢复，避免重复排队 | 主线 0339ab09，902 项和隔离浏览器通过；真实 API 并发 5 次同编号仅一个任务，重启可恢复 |
| [#82](https://github.com/medivhc/runloom/pull/82) | 六维版本化评分、依据、未知与下一步建议，原评审门禁不变 | 主线 c6ec287a；[917 项](https://github.com/medivhc/runloom/actions/runs/53304467956) 与[真实 Chromium](https://github.com/medivhc/runloom/actions/runs/53304467993) 通过；真实 OpenCode Go 评分回执 API 回放通过 |
| [#83](https://github.com/medivhc/runloom/pull/83) | 将已归档、有效、非弱评分的差距转化为可核查改进提案 | 主线 dfc5b9b0；[919 项](https://github.com/medivhc/runloom/actions/runs/53305792960) 与[真实 Chromium](https://github.com/medivhc/runloom/actions/runs/53305792959) 通过；旧证据/伪造提案拒绝、未自动入队 |

真实 OpenCode Go 订阅 `opencode-go/deepseek-v4.1-flash`（CLI v2.5.1）先完成合成代码六维评分，但第一次 verdict 不符合接口枚举；严格协议的第二次调用返回 CHANGES_REQUESTED / TRIAGE open=1，目标和正确性各 1/4、证据 2/4，其余未验证为 null。实际返回评分结构通过校验，模型无工具事件；受限模拟 API 回放与正式 CI 通过。这不是待验收的真实 Codex、完整 Linux worker 订阅链路或实际项目长期使用结果。未新增付费模型 API 或部署。原始模型输出摘要和可复验的合成结果见 #82 及其测试。

下一轮应优先实现产品文档版本和动态需求与现有目标的映射，随后用实际 Runloom 项目完成自主发现评审差距、产生提议、受控开发、独立验收、更新认知的自用闭环；进一步验证跨子项目协调及 ROI 决策。当前上述 PR 是研发基础能力的逐步落地；任务仍由外部 Agent 推进，不把源码合并数量或 CI 单次通过当作系统已接管自身研发的证明。


## 2027-01-02 · 正式版 P0/P1/P2 收尾

在 PR #87 合入后补齐本轮可离线复现的证据，并区分已通过项与仍需现场环境的项目：

- P06 等待时长筛选与 P05 精确核查定位已实现；`verify_ui.py` 增加筛选纯函数和 `#decisionWait` 选项断言，`static/workspace.js` 在切换视图时重置筛选状态；`PRODUCT-LOG.md` 两项状态更新为本地验证通过。
- 新增 `notify.py` 与 `test_notify.py`：可选 `RUNLOOM_NOTIFY_WEBHOOK` 出件箱，决策/额度 80%、95% 阈值去重，禁止内嵌凭据与重定向，不发送令牌或报告正文；由协调者 `agent/report` 巡检触发投递。
- 新增 `verify_fault_recovery.py` 与 `test_fault_recovery.py`：同一服务实例内两个独立 worker 身份的租约隔离、旧凭证 409、故障转交、两次超时升级待决策，以及 SQLite 快照/证据恢复演练；输出 JSON 回执。
- README「验证与边界」增加 P0/P1/P2 对照表，明确仍未现场验收的真实 Codex 路由、真实外部评审模型、真实多主机、生产 TLS/切换/回滚与连续 24/72 小时观测；这些项不以离线模拟结果冒充现场证据。


## 2027-01-02 · VISION v0.4 首版控制面

- 新增 `program.py`：跨子项目共享愿景、子项目契约、依赖 DAG（拒绝环）、共享资源容量/超配、集成证据引用门禁、阻塞传播/瓶颈排序与可修订 ROI 估计；负责人写入，协调者 MCP `program_list`/`program_view` 只读。`test_program.py` 覆盖依赖环拒绝、无证据不得标记 met、超配检测、瓶颈排序、权限与 MCP 工具映射。
- 新增 `self_loop.py`：自研循环绑定产品意图版本，串联缺口、提案、批准、目标与知识；交付关闭时重算目标验收、最终报告 SHA-256 与账本捕获一致性及独立评审门禁，并记录人工干预/返工/耗时/评审/费用缺报指标；`test_self_loop.py` 覆盖缺独立评审时交付关闭失败、未批准提案不能作为决策环节等。
- `verify_vision.py` 在隔离临时数据目录跑通“产品意图 → 项目群依赖/资源/证据 → 独立评审目标 → 闭环交付”全链路并输出 JSON 回执；`Dockerfile`/`.dockerignore` 已纳入新模块。
- 保持现场边界：真实 Codex 路由、真实外部评审模型、真实多主机与生产 TLS/连续 24-72 小时观测仍需现场验收，不以离线演练冒充真实运营效果。

- Self-loop delivery now requires the approved product goal proposal, its exact intent revision and derived goal to match; unrelated accepted goals and ambiguous multiple goals cannot count as delivery. Gap links must include the approved proposal; additional evidence may be linked separately.

## 2027-01-03 · 产品需求覆盖与过时任务视图

- `product_model.py` 增加稳定需求锚点（按归一化内容哈希）、需求-目标关联表与 `product/coverage`：返回当前版本每条需求的覆盖状态、关联目标/任务完成数/已核验最终证据数，以及 `accepted`/`in_progress`/`uncovered`/`stale`/`retired` 汇总和文档变更后遗留的过时目标/任务。
- 批准 `goal` 提议自动关联需求；负责人或成员可用 `product/link` 为已有目标补链。文档修改不自动取消既有任务，过时项留给负责人按现有决策流程核查；协调者 MCP 增加只读 `product_coverage`，可发现缺口后通过 `product_propose` 提议。
- 新增 `test_product_coverage.py` 覆盖需求提取、目标审批自动关联、任务排队、文档修订后过时目标/任务识别与权限；`verify_vision.py` 全链路增加覆盖断言（已验收需求 `verified=1`）。README、VISION、GOAL-TRACKING 同步；真实项目覆盖效果仍需现场运行证据，离线视图不代表自动架构设计或已验证 ROI。


## 2027-01-03 — Recorded real-model evolution regression

Run python -m pytest -q test_model_evolution.py (or python verify_model_evolution.py) to replay six recorded OpenCode Go model responses for a synthetic Pocket Shop project. The fixture exercises proposal, implementation, six actual local checks, multi-dimensional review, independent free-model review, explicit synthetic owner approval, evidence acceptance and the next proposal. It uses sanitized receipt aliases and actual recorded model outputs; no subscription, network or model call is needed in CI. This is a regression test of the end-to-end evidence and policy flow, not proof of unattended production operation, live model availability or model latency. Performance and cost remain unknown when not measured.


## 2027-01-03 · 项目群协调建议的硬约束

- 发现资源已经超配时仍返回项目执行建议；受限视图过滤不可见依赖后也会误报项目就绪。隔离 API 基线的两项回归均实际失败。修复后保留全局 ROI 估计，但先建议解除资源冲突；暂停/归档及受限视图不推荐执行，受限身份不能读取无共同项目的项目群，列表计数仅统计授权项目。
- 候选的 `test_program.py` 与 `test_project_access.py` 共 5 项通过；`verify_vision.py` 在隔离临时账本中确认资源超配优先、完成两个依赖的验收、把资源分配调整至容量后推荐最高估计收益项目，并继续完成独立评审链。未调用外部模型、未部署；这不是实际项目群收益测量。


## 2027-01-03 · 受控项目开发复用 OpenCode Go 订阅

- 旧版多模块 `go-project` 依赖单独 API 凭据；仅只读评分支持现成订阅。新增显式 `opencode-project-subscription`，开发和独立评审模型分开固定，按已批准的版本和文件生成候选补丁，继续使用原断网双套测试与审批。CLI/版本/模型配置的指纹固定到运行；禁止回退 API、跨运行替换后端、工具调用和敏感材料。自研 worker 可通过 `--opencode-subscription` 选择已有登录状态。
- WSL Linux 实际复现两处缺口（CLI 不在命令白名单；订阅文本适配器不存在）。候选原生执行 `test_project_edit.py test_go_review.py test_command_policy.py` 共 81 项通过，新增自研配置测试 1 项通过。已有 WSL 的 FastAPI/Starlette 和 Node 版本不兼容整套 API/浏览器测试，完整验收由固定依赖的正式 CI 执行；Windows 原始 worker 的 POSIX 专属接口也不作为通过依据。
- 已安装 Windows OpenCode CLI v2.5.1 的真实订阅调用（仅公开合成代码，测试专用 Windows 子进程传输适配，非完整 Linux worker）。DeepSeek `opencode-go/deepseek-v4.1-flash` 首次补丁格式错误被拒，正式路径键控协议复验返回合法文件范围候选，回执 SHA-256 `9131e703ccaefc45d7703f4e8d3512513577bd508dffe958865b919c6c76bf61`，输入446/输出48，工具事件0，报告 USD 0；候选 AST 不满足刻意收窄的 smoke 执行白名单，未执行，不能计为真实开发完成。
- 独立模型 `opencode-go/iceman-contributor-free` 审阅固定合成代码的六项真实本地检查（非该模型生成代码）。首次报告格式拒绝，明确原 verdict 枚举后，真实回执 SHA-256 `386653ae992d49cdbc7f61c7bc8eeeebaa4a59336808d027cdeb61a5a5492b18`，APPROVED_WITH_NOTES；goal/correctness/maintainability/evidence 2/4，safety/performance null（证据不足），输入1232/输出881，56.73 秒，工具事件0，报告 USD 0。评分严格验证通过，不擅自视为真实产品质量或验收成功。完整 Linux worker 实时订阅执行仍待现场验收；不部署、不增购额度。

- 首轮正式 CI 候选 #98：991 项通过，镜像依赖清单 1 项失败（公共 command_policy 不应导入 worker 专属 project_edit）；独立 Chromium 通过。将订阅路由校验移入原已打包的 go_review，保持现有镜像清单与门禁，不把 worker 专属模块塞进服务镜像。修复须重新进行精准候选验收。


## 2027-01-03 · 真实 worker 订阅链的验证与边界

- #98 修正镜像依赖后正式候选及主线均 992 项通过、Ruff 与独立 Chromium 通过。随后真实 Linux worker 的命令白名单预检发现 `pathlib.Path` 作为执行参数会被正确拒绝；此前模拟传输掩盖了参数问题。本次只在 OpenCode CLI 入口将已校验路径转换为字符串，不放宽白名单（旧 Go 入口同样规范）。新的真实 Linux 进程/命令策略回归基线失败，修复后项目/模型/命令/镜像闭包共 83 项通过。
- 混合现场验收：实际 WSL Linux worker、真实临时 API 账本、已登录 Windows OpenCode Go CLI v2.5.1 的测试专用受限桥接、固定已有 Python 容器镜像（sha256:e77f21686f0b6267e49062c42fdf37aa9b87006eb07f402ba0acea8bed38ac06）。模型只收到公开合成 invoice 任务；每阶段实际断网只读容器执行独立回归与验收脚本，两个源码文件哈希始终一致。Windows 桥接只是现场测试适配，不代表原生 Linux 订阅部署，不复制凭据。

| 阶段 | 真实订阅模型及结论 | 实测与回执（SHA-256） |
| --- | --- | --- |
| develop | DeepSeek Flash 4.1，PASS | 11.09s，602/144 token，报告 USD0，实际生成代码通过双套测试；报告摘要 0a90d1077807aeeee311452d915b0f608e9e219e43465fddc245b65537c7cb25 |
| review | 免费 iceman-contributor-free，APPROVED | 66.34s，2002/1323 token，报告 USD0；双套测试；goal/correctness/maintainability/safety 3，performance null，evidence 2；报告摘要 47dd93b25b0e4a0420c938e2eabb26d5dbff8e4b88cd39b80f15a49115235263 |
| evidence | 免费 iceman-contributor-free，PASS | 48.69s，3231/1295 token，报告 USD0；再次实际双套测试，报告摘要 3e785537649834615cbad7450b63bfb738c4d3761fcc3cec168740bffe5b3763 |

- 三轮真实 API 交卷均成功，两个文件摘要分别为 f7775ef90704579188829e697ac38e5362475924413f276a657c7beb7e4c835e 与 9ae6daae7d49e20abf0725d7c6b02338f52563ff550554b431efd79fc51e5430；独立回归脚本摘要 6fcf7593b47331134cb54dc6a1d80154e7bb91ef3b6a0f2d8441fb52419e855c、验收脚本摘要 b85bd76331b6cbbc6fafa2a7e7faf5b06fe07641307c30574b162cbdc9222cdf，每次实际日志摘要 77922b2b266b2d0e028c2b742bdae5d44affad57a8ec326e2feb7b76c29a9e81。未收到工具事件，原项目未修改。最终虽模型 PASS，真实服务仍检测到 NOT_RUN 信号（“存在未验证项，要求重新核查”），目标证据阶段待核查，而非 done，测试总断言因此失败；没有强制批准、跳过或改门禁。未保留原报告正文，不推断该 NOT_RUN 为误判。临时目录自动回收，无新增运行中容器。后续明确要求级证据和不足项，保留不合格结果。本次实际证明了订阅/执行/评审/证据链通信和保护边界，不是无人值守产品交付或已证实自主进化。
