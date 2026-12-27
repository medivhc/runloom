# Runloom · 团队研发工作台 0.1

独立项目。当前为单团队试用版本，一个共享队列、一个负责人角色，所有成员可查看全部任务和报告。请只用无敏感内容的测试项目。

## 本机启动

使用 Python 3.12、Git，执行以下命令。

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

浏览器打开 http://127.0.0.1:8000 。首次启动会生成 data/team.json，在本机安全查看对应身份的令牌，粘贴到登录框。不要把文件发给团队。每人单独发一个令牌。可增加 member:姓名、viewer:姓名、worker:机器名、collector:来源 等键，值用独立随机令牌，重启生效。owner 负责排序、决策和恢复，member 可提任务，viewer 只读。浏览器会话内保存登录态，使用后退出。服务默认仅本机访问，跨机器须另配可信内网与 TLS。不要直接暴露公网。

## 接入执行机

在专用低权限环境中安装 Git 和已授权的 Codex CLI。复制 worker.example.json 为 worker.json，权限设为 600。填入执行机独有令牌、项目绝对路径、可用模型 ID。项目须有初始提交和本地 Git 提交身份，分支从 HEAD 创建。规格评审选不同模型。可按阶段配置独立 routes，适配命令从 stdin 读任务，stdout 仅输出含 verdict 和 report 的 JSON。每次调用创建新会话。仅受信任的执行机可用，路由声明的模型身份由执行机保证。不同身份请使用不同目录。执行机无需持有中心服务的 data/。

```sh
python worker.py worker.json
```

启动后将自动领取匹配项目，可能消耗模型额度。仅在授权后启动。先给 core 测试库添加一个 S 级小修改，查看运行记录与证据，核对 git worktree list 和 runs/ 下的差异。M/L 在规格评审后暂停审批。验收归档不会合并或发布。无执行机时任务保持排队。

## 中断与维护

停止执行机前先等在途工作结束。服务端 SQLite 为单一正本，停服后备份 data/，执行机另备份 runs/ 及仓库。若断网或执行机失联，先核查模型服务会话、工作树和阶段报告。确认已停止后，在运行详情撤销旧凭证，再到决策中心批准重跑。重跑沿用工作树，先人工检查未提交改动。超时仅提示，不判死。避免多个进程共用一个 worker 身份。

## 验证与边界

test_system.py 使用临时 Git 仓库、脚本执行器与 API 测试客户端覆盖 S/L 阶段、依赖跳过、手工排序、同步隔离、并发领取、越权、重复提交、异构门禁和恢复。报告内容为测试数据。浏览器冒烟检查覆盖登录、创建表单和五个视图。

未验收真实模型、独立外部评审、多主机故障注入或生产安全性。当前执行器依赖 CLI 沙箱和提示词，不能强制拦截全部高风险命令或验证报告事实。禁止接入生产凭据。甘特图为基础版，未实现阻塞分段、依赖箭头和缩放。未实现完整 TRIAGE、独立裁判、后台会话监测、对话与外部通知、资源成本和自进化双环。当前按人工选级派发。上线前应补充项目权限、受控命令执行、敏感数据过滤与隔离、审批范围校验及独立评审。

历史迁移计划为先从旧系统导出脱敏样本，建立项目、任务、Run 和证据映射，再用只读副本核对数量、时间与引用后导入。现有 ingest 仅保存来源快照，不能替代历史导入。

## OpenCode v2 免费模型连通性测试

在项目根目录运行 npm ci，再运行 python smoke_go.py。按隐藏输入提示提供 Go 密钥。此脚本单独启动 @opencode/cli 2.6.7 的 opencode2，锁定 opencode-go/iceman-contributor-free，先核查目录价格，再发送合成 Python 求值题。该模型可能使用输入改进服务，勿发送业务代码。测试仅覆盖模型连通性，worker.example.json 仍为 Codex 示例。

## Linux 10 人试用部署

在 Linux 主机安装 Docker Compose v2 和 Python 3.12。宿主机执行以下命令。默认使用宿主机 UID/GID 1000，若使用其他映射，请设置 RUNLOOM_UID 和 RUNLOOM_GID 为容器内看到的数据目录所有者。

```sh
python3 init_team.py
docker compose up -d --build --wait
python3 verify_linux.py
```

访问 http://127.0.0.1:8080 。有 SSH 权限的团队成员可用 ssh -N -L 8080:127.0.0.1:8080 user@host 后从自己的电脑打开这个地址。远程主机需自行替换。仅通过受信渠道逐人发放 data/team.json 中各自的值。owner 一人、member 和 member:02 至 member:08 共八人、viewer 一人。另有 worker 及 collector:web，禁止当作人员账号使用。初始化保留已有令牌。改动后 docker compose restart。仅部署控制台与 API。未部署通知和自动执行机，未迁移历史数据。

联网构建直接使用 PyPI。若容器无法访问 PyPI，可先在同平台 Python 3.12 主机执行 python3 -m pip download --only-binary=:all: -d wheels fastapi==0.141.1 uvicorn==0.52.1 后重新构建。wheels 不随源码分发。

### nexus-next 真实仓库检查

本机准备 Git、Node.js 和可信的 medivhc/nexus-next 仓库。执行 python3 check_web.py ../nexus-next，在临时独立工作树运行该仓库 HEAD 的 web/*.test.mjs。测试程序在主机执行，工作树只隔离 Git 改动。完整 TAP 在 runs/web-提交号/，摘要使用本地采集账号写入审计日志页。不会触发模型、改动主分支或推送。此项仅验证 Web 回归和采集，不代表自动开发流程通过。

### 配置只读 Go 评审

运行 npm ci。在 worker.json 顶层设置 "public_review_projects": ["nexus-next"]，在 routes 内加入以下条目，保留 default 开发路由。

```json
"review": {"adapter":"go-review","model":"opencode-go/iceman-contributor-free"},
"evidence": {"adapter":"go-review","model":"opencode-go/iceman-contributor-free"}
```

用执行机的密钥管理器向 worker 进程提供 RUNLOOM_GO_KEY。该免费服务可能使用输入改进模型。仅在任务书、报告与全部 diff 均可公开时启用，项目白名单不负责脱敏。默认关闭。每阶段在独立临时目录启动 CLI，禁用工具，不主动读取仓库。支持 review、contract-review、re-verify、evidence。会话标识取自 CLI 事件。模型或价格校验异常、工具调用、跨会话输出、缺少有效报告时阻塞，绝不自动切换付费模型。只读评审依赖提供的材料，不能代替执行测试。

## 工作总览与界面验证

首页区分任务状态与最近采集的 Web 测试快照，显示对应提交和采集时间。快照不会随页面同步自动重跑。项目中心按项目汇总任务。队列与运行记录支持按任务标题、项目和运行编号搜索，运行详情可展开每个阶段的报告。右上角切换深浅模式，偏好保存在本机。

Linux 开发环境安装 Playwright 和 Chromium 后运行 `python verify_ui.py`，它会在临时目录启动独立服务，验证拖拽派发、搜索、报告转义、主题保存和移动端布局。Compose 复用已有部署时可以用 RUNLOOM_DATA 指定宿主机数据目录的绝对路径，默认使用 ./data。

## Agent 中心与派发控制

每台执行机使用独立 worker 身份和工作目录。使用 Docker Compose 时将 worker.json 的 url 改为 http://127.0.0.1:8080 。远端执行机须使用受保护的连接。先升级服务端，再重启执行机。新执行机启动时注册项目标识和阶段模型名，运行中每 10 秒发送心跳。工作台仅展示上报信息，不读取命令、令牌或仓库路径。请勿把敏感内容放入项目或模型名。

- 首次收到心跳前显示未连接。超时阈值为 45 秒，时间由服务端计算。心跳反映 worker 进程连通性，不能证明模型调用仍有进展。失联不会自动撤销阶段凭证。
- 负责人可暂停或恢复某台执行机。暂停状态保存在 SQLite，后续心跳和服务重启均不会重置。暂停阻止领取下一阶段，在途阶段仍可交卷。执行机暂停期间仍会发送心跳。
- 同一身份同一时刻最多持有一个阶段凭证。网络故障时执行机对同一份交卷有限重试，不重复调用模型。若响应丢失后出现冲突，先核查服务端历史记录和工作树，再决定是否重启或人工恢复。请勿同时运行多个同身份进程。
- 运行 python verify_worker.py 检查独立服务、真实 HTTP、临时 Git 仓库和脚本执行器的心跳、暂停、续跑与验收门禁。该测试不消耗模型额度。

### 在公开测试仓库运行 OpenCode V2 回归任务

使用专用执行机和隔离的试点队列。该适配器只支持 S 级 JavaScript 纯函数的输入和输出断言，适用于 web/ 下已存在的同名 .mjs 和 .test.mjs 文件。测试必须已经导入被测函数、test 以及 assert。请先确认项目、任务、测试代码和报告允许发给免费模型。仅用于受信任的公开仓库。执行机需要 Git 提交身份、Node、Python 3.12、Docker 和可读的工作树。无需把 Docker 套接字挂到控制台容器。

1. 在执行机运行 npm ci，然后运行下列命令准备固定版本的测试镜像与配置。
```sh
docker pull node@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f
install -m 600 worker.web.example.json worker.json
```
2. 设置 worker.json 的 token、仓库绝对路径和允许的 module、function。每个执行机只接入配置中的试点项目，使用独立的 worker 身份。请勿覆盖已有配置。通过本机密钥管理器提供 RUNLOOM_GO_KEY。
3. 启动 python worker.py worker.json。仅在该项目确实只有指定的回归任务时启用，执行机会持续消费该项目的队列。它不能处理任意新功能任务。
4. 创建 S 级任务。例如要求 secondsLeft 在 now=0 时对 59499、59500、60000、60500 毫秒逐项校验完整倒计时文案。用同一模型跨会话评审时按弱独立处理。
5. 查看运行记录和决策中心。开发阶段先跑基线，再用模型返回的结构化参数与期望值追加一个测试。修复只替换本次新增测试。每个阶段均使用断网、只读容器跑 Web 测试，验收要求全部通过且比基线多一项。容器默认以 UID/GID 1000 读取 web 目录。门禁失败时阻塞并保留日志。请核查 runs/<运行编号>/ 中的 .tap、.diff 和报告再审批。归档不触发推送、合并或发布。

### 限定单模块的源码修改与修复

`go-web-edit` 适用于可信公开仓库中已有测试的单个 Web 模块。配置见 worker.edit.example.json。仅限 S 级任务，使用与上节相同的 Node 镜像、OpenCode V2 版本、免费价格校验和凭据配置。需要安装 Docker 的独立低权限执行环境。请保留项目别名与正式项目的隔离，执行机将自动领取与别名匹配的任务。现有执行机不会自动启用此模式。

1. 将示例另存为权限 600 的 worker.json。设置执行机令牌、仓库绝对路径和单独的项目别名，确保 HEAD 等于 revision 的完整提交号。module 指向 web 下不带扩展名的模块，须同时存在同名测试文件。function 指向可直接导入的同步纯函数，review_cases 提供独立的验收输入和期望值。模型可能收到模块、测试、报告与任务正文，严禁使用敏感材料。
2. 启动 python worker.py worker.json。开发和修复阶段仅接受 before 与 after 两个字符串，原文必须唯一匹配，单段最多 60 行、4096 字节。模型不能指定路径、测试命令或 Git 操作。仅提交授权模块。固定路径不保证代码本身安全，合并前仍须审查差异。不要在高权限环境或宿主机直接运行生成的 JS。
3. 开发先运行原测试。评审时把独立用例放进临时副本，在只读、断网的容器中另行执行。断言失败即使模型返回 PASS 也会要求修复。修复和复验都重跑两组测试，门禁未通过时停止，写入阶段恢复本轮修改前的源码。若配置发生变化，请先人工核查后新建运行，不要覆盖旧运行的策略摘要。模型评审可能同模型跨会话，按弱独立展示。
4. 运行目录保存阶段 TAP、独立验收脚本、变更差异和阶段报告。最终结果停在负责人审批点，不自动推送目标仓库。

#### 离线故障演练

使用包含示例 revision 的 nexus-next 本地检出，在 Runloom 仓库根目录运行以下命令。请先按上节准备容器镜像。验收包输出到本地忽略目录。

```sh
mkdir -p runs
python verify_edit.py /path/to/nexus-next runs/repair.zip
```

演练在临时仓库和临时账本中使用固定的模型响应，真实执行 Git、API 状态转换和 Docker 测试。故意将 Math.round 改为 Math.floor，并让模拟评审返回 PASS。独立用例必须捕获错误、触发修复、拒绝修复会话自验，随后才进入验收。此命令不会调用远程模型或写入正式队列。
