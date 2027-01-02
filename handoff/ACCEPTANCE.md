# 既有验收结果与复核方法

> 历史交接证据，记录原候选当时状况；不替代当前主线的真实验收。最新产品愿景见 [VISION](../VISION.md)，研发状态及新增验证见 [PRODUCT-LOG](../PRODUCT-LOG.md) 和 [REVIEW-SCORECARD](../REVIEW-SCORECARD.md)。

[交接总览](../HANDOFF.md) · [源码对应关系](sources.json) · [48 项证据摘要](evidence.sha256)

本页依据原工作区已有记录编写，采样统计截点为 2026-12-28 23:46 UTC。下列测试在交接前执行。交接只做版本、证据摘要、补丁和公开范围核对。各分支的通过数有重叠，不能相加。原报告没有给出的结论保持未验。

## 原规范 §13 的九项核对

| 项 | 原验收问题 | 已有证据及边界 |
|---|---|---|
| 1 | 队列顺序控制派发 | 原候选的 `test_system.py`、`test_evolution.py::test_pin_web_skip_reason` 及 Chromium 记录覆盖顺序、移动和未授权跳过原因。身份使用临时配置 |
| 2 | 面板、账本和证据一致 | 原试点备份完整性检查通过。候选在临时副本中按两执行机还原 2 次运行、8 份阶段报告和 2 条待决，另测缺件、错根、非法枚举与活跃租约拒绝。完整工作区、凭证与未交卷内容不在恢复范围内 |
| 3 | 甘特图五态与排序联动 | `CAND-ui`、`CAND-gantt` 覆盖历史、进行、阻塞、待决、排队预估、重排与依赖。浏览器和单元数据可复查，缺少全套真实历史的实体设备验收 |
| 4 | 采集停更能看见年龄 | Chromium 与时间边界检查覆盖 1,800 和 7,200 秒及未知时间。心跳监测的连续性另列 |
| 5 | 真实 L 级完整链 | 隔离候选历经 10 个阶段记录，含规格异构评审、首次受阻、盲评要求修改、换人复验、产品评审及 evidence 从 PARTIAL 到 PASS。保留 NOT_RUN。归档仍需负责人决定 |
| 6 | 破坏性批量操作有清单与确认 | `test_evolution.py::test_batch_once` 覆盖权限、依赖、预览、明确确认、失效与重放保护。已有版本切换有清单及负责人确认记录。未在试点执行真实批量放弃 |
| 7 | 项目与模型路由可配置 | 两项目隔离并行有实测。原候选多文件门禁、重启演练使用模型替身。路由测试覆盖 8 阶段 32 个组合，真实评审也有两种模型。服务端独立路由授权仍缺，未证明任意提供商可换 |
| 8 | 项目知识闭环 | 隔离项目已有来源报告、独立复核、晋升及后续任务注入。真实反馈为空。错误反馈降级、缺证据拒绝有隔离测试，未证明真实采纳效果或写回业务库 |
| 9 | 系统流程受控演进 | `test_operator_boundaries_and_goals` 验证禁用评审被拒绝且可审计。模拟轨迹含回滚、保留后撤回及知识反馈。真实流程提案仍待审，仅 1 个已归档基线，0 个已启动实验。不能宣称真实双环已完成 |

## 哪些结果属于哪个版本

- **已合入的基线**。PR #8 的提交为 `ba7fc7e`。此前试点读回记录为 2026-12-28 22:53 UTC，镜像 `sha256:f20404f623bfdc0be2e7e0038dea239481f8a25074d87152bdef375a01aeecb6`。10 个配置席位共完成 30 次认证读取，不能据此推断 10 人实际协作。证据见 `BASE-*`。
- **早期集成候选**。`7f27c27d942c4426862b49ca9c8b94d90bb9008e` 的 267 项回归与 nexus-next `dbb1984f518b4000b6ceedd4fc2181c64b0690c7` 的 101 项断网 Node 测试重叠 5.36 秒。`705e76c` 的替身执行器验证心跳、暂停、恢复与归档门槛。`7b371ce` 的解析失败回放复用已有 TAP，没有产生新的模型或测试运行。见 `PRIOR-*`。
- **原候选**。`751d288` 的 JUnit 记录为 275 项通过，0 失败、0 错误、0 跳过，22.116 秒。另有 Chromium 模拟、隔离 Docker 故障回滚、真实 HTTP 与执行机重启演练。故障注入后恢复原镜像，保留候选写入后的两条任务。重启和两文件执行使用模型替身。见 `CAND-*`。本 PR 省去提示词增量，未继承原版测试结论。
- **默认监测**。截点前 1,536 条记录全部成功，从 12 月 27 日 22:10:35 至 28 日 23:45:35 UTC，跨版本 25 小时 35 分，间隔均未超过 90 秒。原切换健康回执之后有 1,283 条，约 21 小时 22 分，未满单版本 24 小时。
- **附加自研执行器的监测**。截点前 536 条均成功，前段 181 条。16:00:51 至 17:51:45 UTC 存在中断，后段 355 条约 5 小时 54 分。双执行器连续 24 小时和 72 小时均未获证。摘要取原始文件的固定前缀，默认 364,594 字节，双执行器 207,634 字节。

## 仍在隔离工作区或等待负责人处理

这些提交只用于定位原件，未纳入导出。运行、决策与私有材料的对应关系仅在原环境保存。

| 原件 | 已发生的结果 | 未交付事项 |
|---|---|---|
| L 级账本候选 `3c2c44f5184e53b4e92de81a9b37b9c9eaea0269` | 旧基线 `3a2b560dfac6ed12309278d86055ba950159fc18`。队列位置和依赖环校验覆盖万节点长链。13 项原始用例、两份原脚本输出摘要、独立 27/27 及 2,401 种四节点图均有记录，穷举差异 0。见 `L-*` | 归档和移植均待决。旧版整文件会覆盖新的按执行机核验逻辑 |
| Runloom 自研 `7743b7fd8e30ed85daa409044344f506bc8e8e3a` → `eed6f026dc9d8fc805cc81f01ae687d704c9c679` | 首版误拒普通叙述行。仅修复 `verdicts.py`，异构复验 APPROVED，断网独立核对 142 项和新增 1 项。第 5 阶段只看到脚本摘要，模型给出 PARTIAL。见 `SELF-*` | 试点待 evidence 决策。未获下一轮披露授权，未自动归档、合并或发布。与 N2 触及同一解析函数 |
| nexus-next 测试候选 `bde33bfc6d9ff86768d2cdb8de3aac16030755d0` | 在上述 `dbb1984` 上仅给倒计时新增 1 项测试和 5 个断言，业务文件未变。四轮各有 102 项通过。第 3 轮报告含 NOT_RUN，第 4 轮模型返回 JSON 解析错误，结论 BLOCKED。旧版未保存该失败答案，无法还原确切出错字符。见 `WEB-*` | 隔离的前序样本已归档并晋升知识，后续任务未归档。试点原任务和隔离后续任务有各自待决项，二者不能互相替代 |

上述真实模型记录使用 OpenCode CLI 2.6.7 和 Go 免费路由。自研及 Web 记录的金额为零。历史价格不构成未来调用许可或定价保证。试点的知识及任务提案仍待处理，隔离提案未同步回试点。真实实验需要同项目至少 2 条合格 S 级基线、获得批准后再观察 3 条合格新运行。目前不足以测量改进效果。

## 分支级结果与反例

- `GATE-*` 对应 `c5ff451`。19 项离线测试通过。独立断网 Docker 输出 1,048,576 字节时日志摘要一致，多一个字节或持续写 stderr 时拒绝并保留 0 字节。首次检查过早，遇到容器异步销毁，事件记录及后续核对此次容器均已回收。另有合成用例生成 270,105 字节的摘要，超过 262,144 字节交卷上限，收到 413。日志限额没有解决此问题。
- `TRIAGE-*` 对应 `af522c2`。114 项针对性测试通过，独立评审仍为 CHANGES_REQUESTED。四个连字符或带空格星号的 Markdown 分隔线后，下一段的复选框会误算。合法计数与非法重复计数并存时仍可能放行。强调格式、转义表格和缩进代码也有边界差异。
- `QUOTA-mobile` 对应 `2a08ada`。离线 Chromium 触摸模拟覆盖 390×844 负责人、320×844 只读视口，核对费用缺报、五个主入口和排序权限。负责人上下移后刷新顺序保持。实体手机与读屏未运行。
- `ISSUES-suite` 记录抓取和重规划的 17 项针对性回归。Ruff、工作流文件仅本地核查，远端 CI 与所有补丁的组合均未运行。授权披露脚本也有自然语言注入风险，摘要校验只能确认字节。
- `STATE-sizes` 来自原候选的合成数据。1,000 个三阶段历史运行的完整响应为 1,056,723 字节，`limit=10` 也未截取。N3 仍需保持活动任务、决策、全局费用和跨页依赖准确。N1 仍依赖自报路由，发布检查到切换期间仍有新租约竞态。长 API 函数和实验样本量问题保留。

## 在干净副本中复核

以下是接手后可选择的命令。本次未重新运行它们。使用独立 Linux 目录、Git、Python 3.12 和 Node，勿挂载试点数据或注入模型凭据。浏览器验证另需 Playwright 与 Chromium。

```sh
git clone --single-branch --branch handoff/dot-runloom-20261228 https://github.com/medivhc/runloom.git runloom-review
cd runloom-review
umask 077
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt ruff==0.17.8 playwright
python -m playwright install chromium
python -m ruff check .
python -m pytest -q
python verify_ui.py
python verify_worker.py
python verify_evolution.py
review_data="$(mktemp -d)"
printf '%s\n' "$review_data"
DATA="$review_data" python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

启动时请先在本机保留临时 DATA 路径，登录凭据由该目录的 `team.json` 生成，仅在可信终端查看。无需启动试点、协调者或真实模型。停止本地服务后，可逐个检查补丁。以下命令不应用变更。

```sh
python - <<'PY'
import hashlib, json, pathlib, subprocess
for entry in json.loads(pathlib.Path('handoff/sources.json').read_text())['alternatives']:
    path = pathlib.Path(entry['patch'])
    if hashlib.sha256(path.read_bytes()).hexdigest() != entry['patch_sha256']:
        raise SystemExit(f'Unexpected patch digest for {path}')
    subprocess.run(['git', 'apply', '--check', '--index', str(path)], check=True)
PY
```

需要验证某个补丁时，从交接版本另开干净工作区，仅应用所选补丁。对应套件分别为 `test_gate_logs.py`、`test_triage_items.py`、`verify_ui.py`、`test_intake.py` 和 `test_tracking.py`。可用下列命令复查已批准的隔离副本。前两项需要本机已有的可信 Python 镜像，默认使用模型替身。后两项只对获准的离线账本与报告副本操作。

```sh
python verify_project.py --image "$PYTHON_IMAGE_ID"
python verify_self_worker.py --image "$PYTHON_IMAGE_ID"
python ledger.py --db "$DB" --runs "$DEFAULT_RUNS" --worker-runs "worker:runloom=$SELF_RUNS"
python verify_restore.py --db "$DB" --runs "$DEFAULT_RUNS" --worker-runs "worker:runloom=$SELF_RUNS"
```

## 原始证据保管

[evidence.sha256](evidence.sha256) 采用匿名文件代号，提供完整 SHA-256。原环境保管人可通过 `handoff/PRIVATE-INDEX.md` 的本地映射定位原件。索引与原件没有进入 Git。部分临时文件随环境回收可能失效。按授权范围仅交付所需脱敏摘录或在原环境核验。若已获得按代号命名的原件副本，可在该目录运行 `sha256sum -c /path/to/handoff/evidence.sha256 --ignore-missing`，另核对实际提供了哪些条目。摘要可以验证文件一致性，无法单独证明作者身份或授权。
