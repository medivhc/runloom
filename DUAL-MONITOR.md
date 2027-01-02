# 额外执行器的健康与耐久观测

原探针只检查默认执行器和协调者。在临时账本中让这两个角色的心跳保持新鲜，再把自研执行器的心跳回拨 200 秒，原探针仍会通过。双执行器试点用 `--require-worker worker:runloom=Runloom` 明确扩大检查范围。旧命令与历史日志仍按原范围使用。

## 运行与恢复

以可信主机账户在源码目录执行。D 为本机试点数据目录，P 为容器挂载之外的私有观测目录。采样端的 `RUNLOOM_LEASE_TTL` 和 `RUNLOOM_HEARTBEAT_INTERVAL` 应与 API 一致，默认执行器阈值为 30 秒。一次性检查沿用默认身份发送空项目领取请求，须被拒绝，再以负责人身份读取状态。额外执行器无需提供令牌，不领取任务或调用模型。

```sh
D=/srv/runloom/data
P=/srv/runloom/probes
LOG="$P/pilot-dual.jsonl"
RUNLOOM_DATA="$D" python verify_pilot_health.py --require-worker worker:runloom=Runloom
python verify_endurance.py --db "$D/state.db" --output "$LOG" --require-worker worker:runloom=Runloom --hours 72 --interval 60
python verify_endurance.py --output "$LOG" --require-worker worker:runloom=Runloom --summary
```

耐久采样只读本机静态 HTTP 资源和 SQLite 快照，不读取团队令牌。首次运行请用全新日志。省略 `--hours` 只采一次，持续采样时可在另一终端带相同范围汇总。重启时沿用原路径和参数，文件独占写入，遇到不同范围拒绝追加。保留损坏行并中断计时。更改范围需另开文件。原观测进程和日志无需停止或迁移。

## 判定与证据

- 可重复指定不同的 `worker:NAME=PROJECT`。拒绝重复身份、重复项目、无效文本和错配的自研身份。每个指定执行器都须有新鲜心跳、声明对应项目、已被指派、未暂停，且项目未暂停。自研执行器还需专属项目、已登记的范围和符合各阶段要求的路由。规格评审、独立评审和复验明确使用独立模型，其余阶段使用主模型。逐阶段配置覆盖默认值时按实际有效路由核对。默认执行器暂停仍由单次检查单列显示。
- 查看 JSONL 中的 `required_workers`、`worker_checks`、`worker_ttl` 和 `ok`。额外执行器缺失、离线、被暂停、项目解绑和路由异常均会导致失败。HTTP 或数据库访问异常只记错误类型。此处无法核实磁盘上的实际文件、任务授权、模型实时价格或推理结果。
- 汇总只接受范围完全相同的记录。异范围行计入 `excluded` 并切断连续窗口。无参数汇总只统计旧范围。每次失败、采样间隔或 TTL 改变、目标改变、时间倒退、间距超过 1.5 倍间隔均重置连续时长。60 秒间隔下最新记录超过 90 秒即过期。
- 检查当前状态请读取 `current_ok`、`current_seconds`、`current_passed_24h` 和 `current_passed_72h`。`historical_passed_*` 及兼容字段 `passed_*` 只代表历史最长窗口。真实验收需保存独立原始记录和采样时间，合成时钟测试不计入真实窗口。

## 五面复核

1. **替代方案**　按配置主动列出所需身份，避免把曾经注册、现已停用的执行器误当作必需依赖。
2. **变体**　覆盖旧单执行器、自研双执行器和多个独立项目，测试过期、缺失、暂停、错误路由与错误绑定。
3. **组合**　两个 CLI 共用范围解析和状态判定，复用租约阈值、自研身份、模型路由、现有独占写入与连续窗口统计。
4. **风险**　额外身份或项目配置有误时拒绝通过。历史样本、损坏尾行和停止采样均不得补足新范围的时间。日志含本机路径及项目名称，应限制读取权限。
5. **成本与退出**　每个额外身份增加少量只读查询。停止新增采样即可退出，保留两份原始记录，不改服务、角色、任务和数据库结构。

运行 `python -m pytest -q test_endurance.py test_release_pilot.py test_dual_pilot.py` 可在临时账本复查真实 API 路径、错误拒绝、原日志保护、重启和合成时间窗口。额外探针通过只能证明采样时的心跳和配置符合所选要求。满载、多人协作及真实连续 24/72 小时需各自取证。

## 与评分和订阅评审的关系

探针的在线、多个执行机及模型路由检查不证明当前模型订阅可调用、评审给分正确或完整研发已通过。同团队多执行机也不等于已经实现项目群全局协调。订阅模型与多维评分的协议、真实回执和待验证边界见 [REVIEW-SCORECARD](REVIEW-SCORECARD.md)；项目群架构方向见 [VISION](VISION.md)。
