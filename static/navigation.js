function decisionRow(d) {
  const task = state.tasks.find((t) => t.run === d.run);
  const history = state.runs.find((r) => r.id === d.run)?.history;
  const path = "decisions/" + d.id + "/resolve";
  const fix = owner && d.can_request_fix
    ? `<button onclick="if(confirm('将开放项退回原执行机修复，完成后再次复验？'))act('${path}',{choice:'request_fix'})">退回修复</button>`
    : "";
  return `<div class=row><div class=grow><strong>${esc(task.title)}</strong><br>
    ${esc(d.reason)} · ${fmt(d.created)} ${decisionWait(d.created)} ${weakTag(history)}</div>
    <button onclick="details('${d.run}')">查看证据</button>
    ${fix}
    ${owner ? `<button onclick="if(confirm('确认放弃本次运行？'))act('${path}',{choice:'drop'})">放弃</button>
      <button class=main onclick="act('${path}',{choice:'approve'})">批准 → ${d.target === "done" ? "归档" : phaseName(d.target)}</button>` : ""}</div>`;
}

function render() {
  owner = state.actor.split(":")[0] === "owner";
  const panel = state.run_page ?? state.audit_page;
  Q = (state.tasks ?? []).filter((t) => t.status == "queued");
  R = (state.tasks ?? []).filter((t) => t.status == "running");
  D = panel ? [] : [
    ...state.decisions.filter((d) => !d.choice),
    ...state.evolution.proposals
      .filter((p) => p.status === "pending")
      .map((p) => ({
        proposal: p,
        reason: kinds[p.kind] + " · " + p.summary,
      })),
    ...state.evolution.goals
      .filter((g) => g.status === "pending" || g.progress?.can_accept || g.progress?.can_replan)
      .map((g) => ({
        goal: g,
        reason: (g.progress?.can_accept ? "总体验收" : g.progress?.can_replan ? "核对替代任务" : "目标拆解") + " · " + g.goal,
      })),
  ];
  const pending = panel?.pending_count ?? D.length;
  updateAge();
  mobileTabs();
  $("search").hidden = ![1, 4].includes(page);
  $("user").innerHTML =
    "<i>" +
    esc(state.actor[0].toUpperCase()) +
    "</i><div>" +
    esc(state.actor) +
    "<br><small>" +
    { owner: "负责人", member: "成员", viewer: "只读用户" }[
      state.actor.split(":")[0]
    ] +
    "</small></div>";
  $("add").hidden = !owner && !state.actor.startsWith("member");
  document.querySelector("nav").innerHTML = [0, 1, 2, 3, 6, 4, 5, 9, 8, 7]
    .map(
      (i) =>
        (i === 0
          ? "<small>工作区</small>"
          : i === 6
            ? "<small>项目与记录</small>"
            : "") +
        `<button class="${page === i ? "on" : ""}" onclick="go(${i})">${icon(i)}${pages[i]}${i === 3 && pending ? " (" + pending + ")" : ""}</button>`,
    )
    .join("");
  $("title").textContent = pages[page];
  $("crumb").textContent = "团队工作区   /   " + pages[page];
  $("subtitle").textContent = [
    "查看项目测试、派发顺序和待处理决策",
    "运行中的任务不参与排序",
    "实际耗时与排队预估",
    "由负责人审核每次操作",
    "按阶段核查报告与评审结论",
    "查看数据来源和团队操作",
    "按项目查看测试结果与任务",
    state.heartbeat_ttl
      ? `每 10 秒同步一次，连续 ${state.heartbeat_ttl} 秒未收到心跳时停止派发新阶段`
      : "查看执行机心跳和派发状态",
    "核查项目经验、跟踪改进任务与流程实验",
    "让协调 Agent 拆解目标，批准后按依赖执行",
  ][page];
  // A projected overview is not the full history for other panels.
  // Keep the selected tab visible, but never present truncated history as full.
  if (page === 4 && !state.run_page) return runLoading();
  if (page === 5 && !state.audit_page) {
    $("body").innerHTML = '<div class=empty role=status>正在读取审计日志…</div>';
    return;
  }
  if ((state.history_page && page !== 0) || (state.run_page && page !== 4) ||
      (state.audit_page && page !== 5)) {
    $("body").innerHTML = '<div class=empty role=status>正在读取完整视图…</div>';
    return;
  }
  $("body").innerHTML = [
    overview,
    () =>
      group(
        "正在执行",
        R.filter(matches).map((t) => row(t)),
        "无匹配的运行任务",
      ) +
      group(
        "待派发队列" +
          (owner && Q.length
            ? ' <button class=link onclick="chooseBatch()">批量放弃</button>'
            : ""),
        Q.filter(matches).map((t) => row(t, true)),
        "暂无匹配任务",
      ),
    gantt,
    () =>
      group(
        "等待负责人处理",
        D.map((d) =>
          d.proposal
            ? ideaRow(d.proposal)
            : d.goal
              ? goalRow(d.goal)
              : decisionRow(d),
        ),
      ),
    runRecords,
    () =>
      group(
        "采集时间",
        state.sources.map(
          (s) =>
            "<div class=row>" +
            esc(s.name) +
            " " +
            esc(s.summary) +
            " · " +
            sourceAge(s.at) +
            " · 数据停于 " +
            fmt(s.at) +
            "</div>",
        ),
      ) +
      group(
        "最近 100 条事件",
        state.events.map(
          (e) =>
            `<div class=row><small>${fmt(e.at)}</small><b>${esc(e.actor)}</b>${esc(e.event)} <small>${esc(e.detail)}</small></div>`,
        ),
      ),
    projects,
    agents,
    evolutionView,
    goalsView,
  ][page]();
  if (page === 2) requestAnimationFrame(connectTasks);
}
function ageLabel(value) {
  const ms = Date.now() - Date.parse(value);
  if (!Number.isFinite(ms) || ms < 0) return "时间待核查";
  const n = Math.floor(ms / 1000);
  return `<span class="${"tag " + urgency(n, 1800, 7200)}">数据年龄 ${n < 60 ? n + " 秒" : n < 3600 ? Math.floor(n / 60) + " 分钟" : Math.floor(n / 3600) + " 小时 " + (Math.floor(n / 60) % 60) + " 分钟"}</span>`;
}

function mobileTabs() {
  const ids = [0, 1, 2, 3, 8];
  const button = (id, label) =>
    `<button onclick="go(${id})" ${id === page ? "class=on aria-current=page" : ""}>${label}</button>`;
  const extra = [6, 4, 5, 9, 7];
  const open = $("extraTabs") && !$("extraTabs").hidden;
  $("tabs").innerHTML =
    ["总览", "队列", "甘特", "决策", "进化"]
      .map((x, i) => button(ids[i], x))
      .join("") +
    `<button id=moreTabs class="${extra.includes(page) ? "on" : ""}" aria-controls="extraTabs" aria-expanded="${!!open}">更多</button>
     <div id=extraTabs ${open ? "" : "hidden"}>${extra.map((id) => button(id, pages[id])).join("")}</div>`;
  $("moreTabs").onclick = () => {
    $("extraTabs").hidden = !$("extraTabs").hidden;
    $("moreTabs").setAttribute("aria-expanded", String(!$("extraTabs").hidden));
  };
}

function urgency(value, warn, danger) {
  return value >= danger ? "danger" : value >= warn ? "warn" : "";
}

function decisionWait(created) {
  const minutes = Math.max(
    0,
    Math.floor((Date.now() - Date.parse(created)) / 60000),
  );
  if (!Number.isFinite(minutes)) return "";
  const hours = Math.floor(minutes / 60);
  return `<span class="tag ${urgency(hours, 24, 72)}">已等待 ${hours ? hours + " 小时 " : ""}${minutes % 60} 分钟</span>`;
}

function updateAge() {
  if (!syncTime) return;
  $("who").innerHTML = "工作台 · " + ageLabel(syncTime);
  $("who").title = "上次同步 " + fmt(syncTime);
  document.querySelectorAll("[data-source-at]").forEach((el) => {
    el.innerHTML = ageLabel(el.dataset.sourceAt);
  });
}
function sourceAge(timestamp) {
  return `<span data-source-at="${esc(timestamp)}">${ageLabel(timestamp)}</span>`;
}
setInterval(updateAge, 1000);


function runRecords() {
  const { total, start, end, previous, next } = state.run_page;
  const range = end > start ? `第 ${start + 1}–${end} 条 · ` : "";
  const heading = $("search").value.trim() ? "搜索结果" : "全部运行";
  return `<section>
    <div class="panelTitle runPager">
      <span role=status>${heading} · ${range}共 ${total} 条</span>
      <div>
        <button onclick="turnRuns()" ${start ? "" : "disabled"}>首页</button>
        <button onclick="turnRuns('before')" ${previous ? "" : "disabled"}>上一页</button>
        <button onclick="turnRuns('after')" ${next ? "" : "disabled"}>下一页</button>
      </div>
    </div>
    ${state.tasks.map((t) => row(t)).join("") || '<div class=empty>暂无匹配记录</div>'}
  </section>`;
}
