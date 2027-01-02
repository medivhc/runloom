function metrics() {
  return (
    "<div class=stats>" +
    ["等待派发", "执行中", "待决策", "已归档"]
      .map(
        (x, i) =>
          `<article role=button tabindex=0 onclick="go(${[1, 1, 3, 4][i]})" onkeydown="if(event.key==='Enter')this.click()"><span class=symbol>${icon([11, 7, 3, 8][i])}</span><small>${x}</small><b>${[Q.length, R.length, D.length, (state.history_page?.totals?.done ?? state.tasks.filter((t) => t.status == "done").length)][i]}</b></article>`,
      )
      .join("") +
    "</div>"
  );
}
const panel = (name, content, to, label = "查看全部") =>
  `<section><div class=panelTitle>${name}${to != null ? `<button class=link onclick="go(${to})">${label} →</button>` : ""}</div>${content}</section>`;
function projectCheck() {
  const s = state.sources.find((x) => x.name === state.web_policy.source);
  if (!s) return "<div class=empty>尚未采集 Web 测试结果</div>";
  const m = /^([a-f0-9]{7,40}) · (PASS|FAIL|PARTIAL) · (\d+)\/(\d+)$/.exec(
    s.summary,
  );
  if (!m || !Number(m[4]) || Number(m[3]) > Number(m[4]))
    return "<div class=row>无法解析采集结果 · " + esc(s.summary) + "</div>";
  const [, sha, status, n, total] = m;
  return `<div class=check><div class=project><span class=symbol>${icon(6)}</span><div class=grow><b>${esc(state.web_policy.project)}</b><br><small>Web 回归测试</small></div><span class="tag ${status === "PASS" ? "ok" : "warn"}"><i class=dot></i>${{ PASS: "全部通过", FAIL: "未通过", PARTIAL: "部分通过" }[status]}</span></div><div class=flex><span><span class=score>${n}</span> <small>/ ${total} 项通过</small></span><b>${+((100 * n) / total).toFixed(1)}%</b></div><div class=bars><div style="width:${(100 * n) / total}%"></div></div><div class=flex><small>提交 <code>${sha}</code></small><small>${sourceAge(s.at)} · 采集于 ${fmt(s.at)}</small></div></div>`;
}
function pendingPreview(d) {
  const item = d.goal || d.proposal || state.tasks.find((t) => t.run === d.run);
  const context = d.run
    ? `${esc(item?.project)} · 运行 <code>${esc(d.run)}</code>`
    : esc(item?.project);
  const age = d.goal ? "<small>待办起始时间未知</small>" : decisionWait(d.created || d.proposal?.created);
  const registered = owner && d.guard?.actor ? ' <span class="tag warn">已登记</span>' : "";
  const action = d.run
    ? `<button onclick="details('${d.run}')">查看证据</button>`
    : d.proposal
      ? `<button onclick="inspectProposal('${esc(d.proposal.id)}')">核查</button>`
      : d.goal
        ? `<button onclick="inspectGoal('${esc(d.goal.id)}','${esc(d.goal.revision ?? "")}')">核查</button>`
        : '<button onclick="go(3)">核查</button>';
  return `<div class=row><div class=grow><small>${context}</small>
    ${d.run ? "<div><strong>" + esc(item?.title) + "</strong></div>" : ""}
    <div>${esc(d.reason)}</div>${age}${registered}</div>${action}</div>`;
}

function decisionRecovery() {
  if (!owner) return "";
  const checks = decisionChecks();
  if (!checks.size) return "";
  const entries = [...checks].slice(0, 3);
  return `<section id=decisionRecovery>
    <div class=panelTitle>待核实的提交 · ${checks.size}
      <button class=link onclick="go(3);changeDecisionType('checks')">查看核实项 →</button></div>
    ${entries.map(([key, { run, guard }]) => {
      const task = state.tasks.find(t => t.run === run);
      const title = task ? `<strong>${esc(task.project)} · ${esc(task.title)}</strong><br>` : "";
      const holder = guard?.actor ? `<small>${esc(guard.actor)} 已登记</small><br>` : "";
      return `<div class=row data-run="${esc(run)}"><div class=grow>${title}${holder}运行 <code>${esc(run)}</code><br>
        决策 <code>${esc(key)}</code></div>${receiptButton(key)}</div>`;
    }).join("")}
    </section>`;
}

function missingFromHeartbeat(agent, project) {
  return Number.isFinite(agent?.age) && agent.age >= 0 &&
    Array.isArray(agent.projects) && !agent.projects.includes(project);
}

function boundWorkerNotice(project) {
  const name = project?.worker;
  if (!name) return null;
  const agent = state.agents.find(a => a.name === name);
  const signals = [];
  if (!agent) signals.push("状态未知");
  else if (agent.paused) signals.push("已暂停派发");
  else if (!agent.online || agent.run) signals.push(agentStatus(agent));
  if (missingFromHeartbeat(agent, project.name)) signals.push("上次心跳未上报此项目");
  if (!signals.length) return null;
  const tags = signals.map(text => `<span class="tag warn">${text}</span>`).join(" ");
  return {
    known: !!agent,
    html: `绑定执行机 <strong>${workerLabel(name)}</strong> ${tags}`,
  };
}

function candidateWorkerNotice(task) {
  const notice = boundWorkerNotice(state.projects.find(p => p.name === task.project));
  if (!notice) return "";
  const link = notice.known
    ? '<button class=link onclick="go(7)">Agent 中心 →</button>'
    : '<button class=link onclick="go(6)">核对项目绑定 →</button>';
  return `<div class=row><div class=grow>${notice.html}</div>${link}</div>`;
}

function overviewQueue() {
  const active = R.slice(0, 3).map(t => row(t)).join("");
  const empty = (title, desc) =>
    `<div class=empty>${icon(11)}<strong>${title}</strong>${desc}</div>`;
  if (!Q.length) {
    return active + empty("暂无待派发任务", $("add").hidden
      ? "等待团队提交任务" : '<button class=link onclick="createTask()">创建任务 →</button>');
  }

  // Use the same snapshot and hold precedence as the coordinator. Only count
  // rows before the candidate. Worker status never changes queue selection.
  const paused = new Set(state.projects.filter(p => p.paused).map(p => p.name));
  const done = new Set(state.tasks.filter(t => t.status === "done").map(t => t.id));
  let pausedCount = 0, waitingCount = 0;
  const next = Q.find(t => {
    if (paused.has(t.project)) pausedCount++;
    else if (t.dep && !done.has(t.dep)) waitingCount++;
    else return true;
    return false;
  });
  const reasons = [
    pausedCount && `项目暂停 ${pausedCount} 条`,
    waitingCount && `依赖未完成 ${waitingCount} 条`,
  ].filter(Boolean).join(" · ");
  if (!next) return active + empty("暂无符合条件的任务", reasons);
  const hint = reasons ? `前方暂缓 · ${reasons}` : "按项目状态和依赖筛选";
  return active + `<div class=row><strong>下一项候选</strong><small>${hint}</small></div>` +
    row(next) + candidateWorkerNotice(next);
}

function overview() {
  const events = state.events
    .slice(0, 5)
    .map(
      (e) =>
        `<div class=event><i class=dot></i><div>${e.event === state.web_policy.source ? "已采集 " + esc(state.web_policy.project) + " Web 测试结果" : esc(e.event)}<small>${esc(e.actor)} · ${fmt(e.at)}</small></div></div>`,
    )
    .join("");
  return (
    metrics() +
    decisionRecovery() +
    quotaPanel() +
    `<div class=cols><div>${panel("项目测试", projectCheck(), 6, "查看项目")}${panel("任务队列", overviewQueue(), 1, "管理队列")}</div><div>${panel(
      owner ? "待我决策" : "待负责人决策",
      D.length
        ? D.slice(0, 3)
            .map(pendingPreview)
            .join("")
        : '<div class=row><span class="symbol ok">' +
            icon(8) +
            "</span>暂无待处理决策</div>",
      3,
      "决策中心",
    )}${fleetSummary()}${panel("最近活动", events || "<div class=empty>暂无活动</div>", 5, "审计日志")}</div></div>`
  );
}
function toggleAgent(i) {
  const agent = state.agents[i];
  if (
    confirm(
      (agent.paused ? "恢复" : "暂停") +
        "向 " +
        agent.name +
        " 派发新阶段？当前阶段不受影响。",
    )
  )
    act("agents/pause", { name: agent.name, paused: !agent.paused });
}
function agentStatus(a) {
  return a.age === null
    ? "未连接"
    : !a.online
      ? "心跳超时"
      : a.run
        ? "执行中"
        : "在线";
}
function fleetSummary() {
  const all = state.agents,
    online = all.filter((a) => a.online),
    ready = online.filter((a) => !a.paused && !a.run);
  return panel(
    "执行机",
    `<div class=row><span class="symbol">${icon(7)}</span><div class=grow><strong>${online.length} / ${all.length} 在线</strong><br><small>${ready.length} 台空闲可派发 · ${all.filter((a) => a.paused).length} 台已暂停</small></div></div>`,
    page === 7 ? null : 7,
    "Agent 中心",
  );
}
function usagePanel() {
  const models = new Map();
  for (const h of state.runs.flatMap((r) => r.history)) {
    if (!models.has(h.model))
      models.set(h.model, {
        total: 0,
        fail: 0,
        tokens: 0,
        costs: 0,
        input: 0,
        output: 0,
        usd: 0,
      });
    const m = models.get(h.model);
    m.total++;
    if (["BLOCKED", "FAIL", "PARTIAL"].includes(h.verdict)) m.fail++;
    if (!h.usage) continue;
    m.tokens++;
    m.input += h.usage.input;
    m.output += h.usage.output;
    if (h.usage.usd != null) {
      m.usd += h.usage.usd;
      m.costs++;
    }
  }
  return group(
    "执行阶段用量 · 仅统计已上报数据",
    [...models].map(
      ([name, m]) =>
        `<div class=row><div class=grow><b>${esc(name)}</b><p>${m.tokens ? "输入 " + m.input + " · 输出 " + m.output + " tokens（" + m.tokens + "/" + m.total + " 阶段）" : "Token 未上报"} · ${m.costs ? "$" + m.usd.toFixed(6) + "（" + m.costs + "/" + m.total + " 阶段）" : "费用未上报"}</p><small>失败、阻塞或部分完成 ${m.fail}/${m.total}</small></div></div>`,
    ),
  );
}
function agentQueueSummary() {
  // Heartbeat projects describe capabilities, not project assignments.
  const totals = new Map(), bindings = new Map();
  for (const { name, worker } of state.projects) {
    if (!worker) continue;
    if (!totals.has(worker)) totals.set(worker, { projects: [], queued: 0, running: 0 });
    const count = totals.get(worker);
    count.projects.push(name);
    bindings.set(name, count);
  }
  for (const t of state.tasks) {
    const count = bindings.get(t.project);
    if (count && (t.status === "queued" || t.status === "running")) count[t.status]++;
  }
  return totals;
}

function agentQueueLink(agent, summary, readOnly = false) {
  if (!summary) return "<div class=row><small>暂无绑定项目</small></div>";
  const { projects, queued, running } = summary;
  const items = projects.map((name) => {
    const missing = missingFromHeartbeat(agent, name);
    return `<li class="tag${missing ? " warn" : ""}">${esc(name)}${missing ? " · 上次未上报" : ""}</li>`;
  });
  return `<div class="row flex"><div class="agentQueueInfo">
    <small>绑定 ${projects.length} 个项目 · 排队 ${queued} · 执行中 ${running}</small>
    <ul aria-label="绑定项目">${items.join("")}</ul></div>
    ${readOnly ? "" : `<button class=link data-worker="${workerValue(agent.name)}" onclick="go(1, JSON.parse(this.dataset.worker))">查看绑定任务 →</button>`}</div>`;
}

function agentHeading(a, i = null) {
  const status = `<span class="tag ${a.online ? "ok" : "warn"}"><i class=dot></i>${agentStatus(a)}</span>`;
  return `<div class=row><span class=symbol>${icon(7)}</span><div class=grow><strong>${workerLabel(a.name)}</strong>　${status} ${a.paused ? '<span class="tag warn">已暂停派发</span>' : ""}<br><small>${a.age === null ? "暂无有效执行机心跳" : "上次心跳距同步时 " + a.age + " 秒"} · ${a.projects.length ? "上报项目 " + esc(a.projects.join(" / ")) : "暂无项目上报"}</small></div>${owner && i !== null ? `<button onclick="toggleAgent(${i})">${a.paused ? "恢复派发" : "暂停派发"}</button>` : ""}</div>`;
}

function queueAgentCard(id, name) {
  const item = state.tasks.find(t => t.id === id && t.status === "queued");
  if (!item) return "任务已不在队列中，请返回查看最新状态。";
  const project = state.projects.find(p => p.name === item.project);
  if (project?.worker !== name) return "项目绑定已变化，请返回队列重新核对。";
  const agent = state.agents.find(a => a.name === name);
  if (!agent) return "找不到原执行机，请核对项目绑定。";
  return `<p>${esc(item.project)} · 任务 <code>${esc(id)}</code></p>` +
    agentHeading(agent) + agentQueueLink(agent, agentQueueSummary().get(name), true);
}

function inspectQueueAgent({ taskId, worker }) {
  show(`<h3>核对执行机</h3><div id="queueAgent" role="status"></div>
    <button class=link onclick="refreshQueueAgent()">刷新绑定</button>`);
  const box = $("queueAgent");
  box.dataset.taskId = taskId;
  box.dataset.worker = worker;
  box.innerHTML = queueAgentCard(taskId, JSON.parse(worker));
}

async function refreshQueueAgent() {
  const box = $("queueAgent");
  box.textContent = "正在核对绑定…";
  await load(true);
  if (box.isConnected && $("err").textContent) box.textContent = "同步失败，请重新刷新绑定。";
}

function agents() {
  const totals = agentQueueSummary();
  return (
    viewerAccess() +
    operatorCard() +
    fleetSummary() +
    usagePanel() +
    state.agents
      .map((a, i) => {
        const r = state.runs.find((r) => r.id === a.run);
        const t = state.tasks.find((t) => t.run === a.run && a.run);
        const current = r
          ? `<div class=row><div class=grow><b>${esc(t?.title)}</b><br><small>${phaseName(r.phase)} · ${fmt(r.started)} 开始 · ${a.online ? "等待交卷" : "执行状态待核查"}</small></div><button onclick="details('${r.id}')">运行详情 ↗</button></div>`
          : "";
        const routes = Object.entries(a.routes)
          .map(
            ([k, v]) =>
              `<div class=row><span class=tag>${k === "default" ? "默认模型" : phaseName(k)}</span><code class=grow>${esc(v)}</code></div>`,
          )
          .join("");
        return (
          "<section>" +
          agentHeading(a, i) +
          agentQueueLink(a, totals.get(a.name)) +
          (a.metrics
            ? `<div class=row><small>上次采样 · 磁盘可用 ${(a.metrics.disk_free_mb / 1024).toFixed(1)} / ${(a.metrics.disk_total_mb / 1024).toFixed(1)} GiB · 每核一分钟负载 ${a.metrics.load_pct}%</small>${a.metrics.disk_free_mb * 10 < a.metrics.disk_total_mb ? '<span class="tag warn">磁盘不足 10%</span>' : ""}</div>`
            : "") +
          (state.watches || [])
            .filter((w) => w.run === a.run)
            .map(
              (w) =>
                `<div class="notice warn">${esc(w.issue)} · ${fmt(w.since * 1000)}</div>`,
            )
            .join("") +
          current +
          (routes
            ? "<h3>上次上报的模型路由</h3>" + routes
            : "<div class=empty>启动 worker.py 后显示项目与模型路由</div>") +
          "</section>"
        );
      })
      .join("")
  );
}

function quotaPanel() {
  const q = state.quota;
  const edit = owner
    ? '<button class=link onclick="editQuota()">设置额度</button>'
    : "";
  if (!q)
    return owner
      ? `<section><div class=row><b>模型额度</b><small class=grow>尚未设置计费窗口</small>${edit}</div></section>`
      : "";
  const severity = urgency(q.percent, 80, 95);
  const label = q.expired
    ? "窗口已结束"
    : q.percent >= 100
      ? "已用尽"
      : severity === "danger"
        ? "额度即将用尽"
        : severity
          ? "额度预警"
          : "已使用";
  return `<section><div class=row><div class=grow><b>模型额度</b>
      <span class="tag ${severity}">${label} ${Number(q.percent).toFixed(1)}%</span>
      <p>$${Number(q.used).toFixed(6)} / $${Number(q.limit)}</p>
      ${q.missing > 0 ? `<p id=quotaMissing class="notice warn" role=note><strong>${Number(q.missing)} 个阶段未上报费用</strong>，实际费用可能更高。</p>` : ""}
      <small>${fmt(q.start)} 起 · ${fmt(q.reset)} 重置 · 仅统计已上报费用</small>
    </div>${edit}</div></section>`;
}

function editQuota() {
  show(`<h3>设置额度窗口</h3><p>保存后从当前时刻开始新的统计窗口。</p><form id=quotaForm>
    上限（美元）<input name=limit type=number min=0.000001 step=any value="${esc(state.quota?.limit)}" required>
    重置时间（本地）<input type=datetime-local name=reset required>
    <button class=main>保存额度</button></form>`);
  $("quotaForm").onsubmit = (e) => {
    e.preventDefault();
    const { limit, reset } = Object.fromEntries(new FormData(e.target));
    const deadline = new Date(reset);
    if (!(deadline > new Date())) return alert("重置时间必须在未来");
    act("quota", { limit: Number(limit), reset: deadline.toISOString() });
  };
}

function viewerAccess() {
  if (!owner) return "";
  return `<section><div class=row><div class=grow><b>只读用户权限</b><br><small>${state.viewer_reports ? "可查看全部运行报告" : "仅可查看摘要"}</small></div>
    <button onclick="changeAccess()">${state.viewer_reports ? "关闭正文访问" : "开放报告正文"}</button></div></section>`;
}
function changeAccess() {
  const allow = !state.viewer_reports;
  if (
    confirm(
      allow
        ? "允许所有只读用户查看全部运行报告及日志？"
        : "关闭所有只读用户的报告正文访问？",
    )
  )
    act("viewer-access", { allow });
}
