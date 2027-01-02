# 单机试点的候选发布与耐久观测

## 使用边界

本流程用于同一 Linux 主机、同一份可信 Compose 配置、项目名 runloom、服务名 runloom、单个 API 实例和 127.0.0.1:8080。发布的是已审查的 API 镜像。执行机、协调者和模型路由应按独立的主机版本管理。操作系统管理员和 Docker 权限持有人属于受信任边界。仓库负责人的令牌只能在本机私有终端输入。

只发布向后兼容现有账本的版本。候选预检使用临时空数据库，不会验证生产数据迁移。若包含破坏性迁移或不兼容的执行机协议，请另做离线恢复与版本演练。单实例切换会短暂中断服务。发布目录必须独立于挂载给容器的 data/，权限限于运维账户。禁止上传目录中的数据库、凭据、工作目录或原始日志。

## 候选预检

在已审查的源码目录执行以下命令。D 应指向稳定实例使用的数据目录，R 为全新的私有目录。先保留稳定版镜像及仓库，不执行清理。

```sh
export D=/srv/runloom/data
export R=/srv/runloom/releases/rc-001
docker build -t runloom-rc:001 .
ID=$(docker image inspect --format '{{.Id}}' runloom-rc:001)
python release_pilot.py stage --release "$R" --data "$D" --image "$ID"
```

预检以完整镜像 ID 启动临时实例，断网、只读、无宿主数据卷，检查首页、样式、入口脚本和临时身份的 API 查询。退出删除临时容器。保存 manifest.json 与 events.jsonl。若使用当前运行的镜像作基准演练，可以预检，但不能重复晋升同一镜像。

## 负责人切换

核对待发布提交、镜像来源、独立评审、测试报告及 manifest.json 中的旧镜像、新镜像、数据目录和配置摘要。将核准的 64 位预检摘要填入 APPROVED。不要将预检输出自动传给批准命令。确认所有执行机无在途工作，然后停止监督进程，暂停外部写入。新版本使用 SQLite 持久派发门禁：在同一写事务检查零活动租约并关闭领取，API 的普通及 Web 领取在建立租约前检查同一记录。此闭锁跨容器切换和重启保留；只有当前发布对应的健康新/旧实例通过实际 API 门禁核验后才开放。保留单机部署所需的 UID、GID、项目范围和续租设置，与稳定实例保持一致。

```sh
python release_pilot.py promote --release "$R" --data "$D" --approve "$APPROVED"
```

切换前核对 owner 身份、24 小时有效期、当前镜像、Compose 配置、原监督进程锁及活动租约。工具生成私有 before.db 并验证完整性，随后使用本地标签、Compose 覆盖文件及禁止构建和拉取的选项切换，只操作目标服务。等待 Docker 健康状态，核对镜像 ID，再连续检查三次 HTTP。失败即切回原镜像并重新检查，命令仍返回失败。查看 events.jsonl 区分 rolled_back 与 rollback_failed。发生掉电或进程被强制终止后，门禁不自动到期。核查容器、日志与持久账本后，可用同一 digest 的 `rollback`（如果需要回滚）或 `recover-admission`（已确认当前目标健康且数据正确，只恢复领取）。失败的回滚保留关闭状态。不得删除门禁记录或绕过检查。旧 API 即使数据库存在门禁表也不能被假定遵守门禁；首次迁移到支持门禁的版本必须采用原先的人工停派发及停写维护窗口，经单独批准，两个镜像都支持门禁后才使用本自动切换工具。

```sh
python release_pilot.py rollback --release "$R" --data "$D" --approve "$APPROVED"
```

回滚会保留新写入数据。before.db 仅供必要时离线恢复，不会自动覆盖正本。若回滚失败，请保留维护窗口和两个镜像，排查 Docker、磁盘及数据库。成功后保留当前镜像对应的覆盖文件，后续 Compose 操作需继续带上它，避免意外重建。确认主机端版本兼容后恢复监督进程并运行 `RUNLOOM_DATA="$D" python verify_pilot_health.py`。此项验证与 24/72 小时观测分开记录。

## 24/72 小时观测

```sh
python verify_endurance.py --db "$D/state.db" --output /srv/runloom/probes/pilot.jsonl --hours 72 --interval 60
python verify_endurance.py --output /srv/runloom/probes/pilot.jsonl --summary
```

预建私有日志父目录，交由系统服务管理进程。每次采样直接请求回环地址，不跟随重定向，不带令牌，通过只读 SQLite 检查 quick_check、worker 和 coordinator 心跳、在途及待决策数。试点阈值为执行机 30 秒，协调者 145 秒。单进程独占写入，每行刷新到磁盘。未指定时长只采一次。重启可追加到原文件，跨目标、时钟倒退、采样间距超过间隔 1.5 倍、失败或损坏的行均会中断连续记录。通过条件取实际连续健康采样的最长区间。查看 failures、gaps 和 last_streak_seconds 判断最近状况。观测期间没有任务时只能验证服务存活，不能证明满载研发可靠性或真人协作。合成时间测试只验证统计逻辑。

`python -m pytest -q test_release_pilot.py` 在临时目录模拟镜像切换、回滚及中断。真实环境验收还需负责人核准的版本、真实切换及持续采样。

## 离线回滚演练

在支持 Docker 的 Linux 测试机上使用两个已经核查过、均支持派发门禁的本地镜像。运行前为 Docker 文件系统预留空间。演练使用非 root 主机 UID/GID 运行容器，主机临时数据目录仅该用户可写；生产仍按受信任 Compose 配置的 UID/GID。演练不开放端口，也不挂载团队数据。

```sh
python verify_rollback.py --previous "$OLD_IMAGE_ID" --candidate "$NEW_IMAGE_ID"
```

脚本串行预检候选、启动基线容器、创建首条临时任务并备份账本。切到候选后写入第二条任务，再注入切换后探针故障。实际执行发布控制器的失败处理，验证旧镜像恢复、切换时实际 worker 领取被拒绝、回滚后重新领取、备份仅含首条任务、当前账本包含两条任务。演练使用临时身份输入和独立 Docker 容器替代生产 Compose 路由。日志中的 approved 属于演练，不能用于生产审批。真实 Compose 切换、网络路由与高负载回滚仍需单独验证。

## 区分历史与当前可用性

监测进程应配置与 API 相同的 RUNLOOM_HEARTBEAT_INTERVAL 和 RUNLOOM_LEASE_TTL。旧日志沿用默认 30 秒。阈值变化会断开连续观测区间。当前状态使用 current_ok 和 current_seconds，超过 1.5 个采样间隔没有新样本会标为 stale。当前验收看 current_passed_24h 和 current_passed_72h。historical_passed_24h、historical_passed_72h 与旧版 passed_24h、passed_72h 表示历史上曾达到的最长连续时长，无法说明此刻仍在采样。

## 产品评审与订阅模型的发布边界

[多维评审评分](REVIEW-SCORECARD.md) 和评分产生的改进提案不授予发布、部署或扩大模型权限。未评分的旧执行机兼容原报告协议；新增订阅评审路由依其明确配置及公开输入授权运行，模型和 CLI 版本须单独核对。源码合并、CI 通过、真实模型合成测试与试点切换是不同验收对象；最新源码进度见 [PRODUCT-LOG](PRODUCT-LOG.md)。未完成真实运行验收不得标记已部署。
