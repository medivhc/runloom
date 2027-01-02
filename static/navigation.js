let decisionType = "all", decisionFocus = null, compactDecision = null;
let decisionMinWait = 0;

function decisionWaitMinutes(d) {
  if (d.goal) return null;
  return waitMinutes(d.created || d.proposal?.created);
}
function decisionWaitMatches(d, minHours) {
  if (!minHours) return true;
  const minutes = decisionWaitMinutes(d);
  return minutes !== null && minutes >= minHours * 60;
}
function changeDecisionWait(value) {
  decisionMinWait = Number(value) || 0;
  render();
}

function changeDecisionType(type) {
  decisionType = type;
  render();
  $("decision-" + type)?.focus({ preventScroll: true });
}

function decisionInbox() {
  // A later approval on the same run is a different decision.
  if (decisionFocus) {
    const summary = state.decision_page;
    const item = summary ? summary.item : D.find(d => d.run && d.id === decisionFocus);
    const back = '<button class=link id=decisionBack onclick="go(3)">← 全部待办</button>';
    const task = summary ? { title: state.review.summary, project: state.review.project }
      : state.tasks.find(t => t.run === item?.run);
    const history = summary ? summary.history : state.runs.find(r => r.id === item?.run)?.history;
    return group(back + " · 决策 " + esc(decisionFocus), item ? [decisionRow(item, task, history)] : [],
      "这条待办已不在待处理列表中") + (item ? "" : removedSubmission(decisionFocus));
  }

  const tasks = new Map(state.tasks.map((task) => [task.run, task]));
  const history = new Map(state.runs.map((run) => [run.id, run.history]));
  const runRow = (d) => decisionRow(d, tasks.get(d.run), history.get(d.run));
  const query = $("search").value.trim().toLowerCase();
  const selected = !owner && decisionType === "checks" ? "all" : decisionType;
  const checking = selected === "checks";
  const remaining = decisionChecks();
  const total = checking ? remaining.size : D.length;
  const matchesQuery = (d, item) => !query || [d.reason, d.id, d.run, d.guard?.actor,
    item?.title, item?.project, item?.id, item?.source, item?.reason].join(" ").toLowerCase().includes(query);
  const counts = { all: 0, run: 0, goal: 0, proposal: 0, checks: 0 };
  const rows = [];
  for (const d of D) {
    const type = d.goal ? "goal" : d.proposal ? "proposal" : "run";
    const check = d.run && remaining.delete(d.id);
    if (!matchesQuery(d, d.goal || d.proposal || tasks.get(d.run))) continue;
    if (!decisionWaitMatches(d, decisionMinWait)) continue;
    counts.all++;
    counts[type]++;
    if (check) counts.checks++;
    if (selected === "all" || type === selected || (checking && check))
      rows.push(d.goal ? goalRow(d.goal) : d.proposal ? ideaRow(d.proposal) : runRow(d));
  }
  // A local receipt may outlive its task. It is never an extra pending decision.
  const removed = [];
  for (const [id, { run }] of remaining) {
    const task = tasks.get(run);
    if (!matchesQuery({ id, run }, task)) continue;
    counts.checks++;
    removed.push(removedSubmission(id, task));
  }
  const labels = { all: "全部", run: "运行", goal: "目标", proposal: "提案" };
  if (owner) labels.checks = "待核实";
  const tabs = Object.entries(labels)
    .map(([type, label]) =>
      `<button id="decision-${type}" aria-label="${type === "all" ? "全部待办" : "仅看" + label}"
        aria-pressed="${selected === type}" onclick="changeDecisionType('${type}')">${label} ${counts[type]}</button>`)
    .join("");
  const reset = query || selected !== "all" || decisionMinWait
    ? '<button class=link onclick="go(3)">清除筛选</button>' : "";
  const waitSelect = `<label class=decisionWait>等待时长
    <select id=decisionWait aria-label="按等待时长筛选" onchange="changeDecisionWait(this.value)">
      ${[[0, "全部"], [24, "≥ 24 小时"], [72, "≥ 72 小时"]]
        .map(([hours, label]) => `<option value="${hours}"${decisionMinWait === hours ? " selected" : ""}>${label}</option>`)
        .join("")}
    </select></label>`;
  const title = checking ? "待核实的提交" : "等待负责人处理";
  const empty = checking ? (total ? "没有匹配的核实项" : "暂无待核实的提交")
    : total ? "没有匹配的待办" : "暂无待处理决策";
  if (checking) rows.push(...removed);
  return `<div class=decisionFilters role=group aria-label="按待办类型筛选">${tabs}${waitSelect}${reset}</div>`
    + group(`${title} <small id=decisionCount role=status>显示 ${rows.length} / ${total} 项</small>`, rows, empty)
    + (selected === "all" ? removed.join("") : "");
}

function decisionChecks() {
  if (!owner) return new Map();
  // Keep local receipt links after completion. Never persist another tab's registrations.
  const checks = new Map(submittingDecisions);
  for (const d of D) {
    if (d.run && d.guard?.actor) checks.set(d.id, d);
  }
  return checks;
}

// Keep this tab’s receipt links even after a decision leaves the server inbox.
const submittingDecisions = new Map();
const receiptTimeoutMs = 10000;
const validGuardVersion = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
const unknownDecision = "提交结果未知，原请求可能仍会生效。请勿重复提交。";

let submissionActor;
const receiptPrefix = actor => "runloom.receipts.v1/" + encodeURIComponent(actor) + "/";

function restoreSubmissions(actor) {
  if (submissionActor === actor) return;
  submittingDecisions.clear();
  submissionActor = actor;
  if (!actor) return;
  const prefix = receiptPrefix(actor);
  const validId = /^[0-9a-f]{12}$/;
  for (const name of Object.keys(sessionStorage)) {
    if (!name.startsWith(prefix)) continue;
    const key = name.slice(prefix.length), run = sessionStorage.getItem(name);
    if (validId.test(key) && validId.test(run))
      submittingDecisions.set(key, { run, actor, outcome: "unknown" });
  }
}

function clearSubmission(key, pending) {
  if (submittingDecisions.get(key) !== pending) return;
  sessionStorage.removeItem(receiptPrefix(pending.actor) + key);
  submittingDecisions.delete(key);
}

function receiptButton(key) {
  return `<button type=button data-key="${esc(key)}" onclick="inspectSubmission(this)">核实结果</button>`;
}

// A refresh can remove the row before the original POST returns.
function removedSubmission(key, task) {
  const pending = submittingDecisions.get(key);
  if (!owner || !pending || pending.actor !== state.actor) return "";
  const title = task ? `<strong>${esc(task.project)} · ${esc(task.title)}</strong><br>` : "";
  return `<div class="row"><span class=grow role=status>${title}运行 ${esc(pending.run)}<br>决策 ${esc(key)} ${pending.outcome === "unknown" ? "提交结果未知" : "仍在等待回执"}</span>${receiptButton(key)}</div>`;
}

function inspectSubmission(button) {
  if (!button.isConnected || !owner) return;
  const key = button.dataset.key, pending = submittingDecisions.get(key);
  if (!pending) {
    const run = button.closest("[data-run]")?.dataset.run;
    if (run) checkDecisionReceipt(key, { run, actor: state.actor }, "请核对登记人和决定。撤销登记不会撤回已生效的决定。");
    return;
  }
  if (pending.actor !== state.actor) return;
  checkDecisionReceipt(key, pending, pending.outcome === "unknown" ? unknownDecision : "仍在等待提交回执，请勿重复提交。");
}

async function submitDecision(button, choice) {
  const row = button.closest(".decisionRow");
  if (!owner || !row?.isConnected) return;
  const { key, run, path, version } = row.dataset, actor = state.actor;
  if (submittingDecisions.has(key)) return;
  // Record identifiers before dispatch. A reload can interrupt the POST itself.
  row.querySelector("[data-storage-error]")?.remove();
  try {
    sessionStorage.setItem(receiptPrefix(actor) + key, run);
  } catch {
    row.querySelector(".actions").insertAdjacentHTML("beforeend",
      '<span role=alert data-storage-error>无法保存核实记录，本次未提交。请检查浏览器的会话存储后重试。</span>');
    return;
  }
  const pending = { run, actor, outcome: "waiting" };
  submittingDecisions.set(key, pending);
  row.querySelectorAll("button").forEach(control => control.disabled = true);
  row.querySelector(".actions").insertAdjacentHTML("beforeend", receiptButton(key));
  let failure;
  try {
    const guard = await api(`decisions/${encodeURIComponent(key)}/reserve`, { run, choice, version });
    if (submittingDecisions.get(key) !== pending) return;
    if (!validGuardVersion(guard?.version) || guard.actor !== actor || guard.choice !== choice || state.actor !== actor)
      throw Error("无法核实登记");
    pending.version = guard.version;
    if (await api(path, { choice, version: guard.version }) !== true) throw Error("无法识别提交回执");
    pending.outcome = "confirmed";
  } catch (error) {
    if (error.decisionRejected) {
      pending.outcome = "rejected";
      failure = "提交已被拒绝 · " + error.message;
    } else if (!pending.version) {
      // No matching registration reply means this client never sent a decision.
      pending.outcome = "unconfirmed";
      failure = "登记结果未知，尚未发送决定。请核实是否需要撤销登记。";
    } else {
      pending.outcome = "unknown";
      failure = unknownDecision;
    }
  }
  // A matching ledger receipt may have settled this submission before its POST returned.
  if (submittingDecisions.get(key) !== pending) return;
  if (pending.outcome !== "unknown") clearSubmission(key, pending);
  if (!owner || state.actor !== actor) return;
  if (pending.refresh?.(failure)) return;
  if (page === 0) return load();
  if (page !== 3 || (decisionFocus && decisionFocus !== key)) return;
  if (failure && !$("modal").open) {
    checkDecisionReceipt(key, pending, failure);
    return;
  }
  await load();
}

function checkDecisionReceipt(key, pending, message) {
  const { run, actor } = pending;
  show(`<div id=decisionReceipt><h3>核实决策结果</h3>
    <small>运行 <code>${esc(run)}</code> · 决策 <code>${esc(key)}</code></small>
    <p data-notice></p>
    <p role=status></p><div class=flex style="flex-wrap:wrap">
    <button class=main type=button>重新核实</button>
    <button type=button data-cancel hidden>撤销登记</button>
    <button type=button onclick="modal.close()">返回并同步</button>
    </div></div>`);
  const dialog = $("modal"), box = $("decisionReceipt");
  const status = box.querySelector("[role=status]"), retry = box.querySelector(".main");
  const notice = box.querySelector("[data-notice]"), cancel = box.querySelector("[data-cancel]");
  const labels = { approve: "批准", drop: "放弃", request_fix: "退回修复" };
  const active = () => dialog.open && box.isConnected && owner && state.actor === actor;
  let reading;
  dialog.addEventListener("close", () => {
    reading?.abort();
    if (pending.refresh === refresh) delete pending.refresh;
    if ((page === 0 || page === 3) && state.actor === actor) load();
  }, { once: true });
  async function read() {
    reading?.abort();
    const controller = new AbortController();
    reading = controller;
    const current = () => active() && reading === controller;
    const timer = setTimeout(() => {
      controller.abort();
      if (!current()) return;
      reading = null;
      retry.disabled = false;
      status.textContent = "核实超时。可重新核实，查询不会重发决定。";
    }, receiptTimeoutMs);
    cancel.hidden = true;
    retry.disabled = true;
    status.textContent = "正在只读核实原决策…";
    try {
      const path = `runs/${encodeURIComponent(run)}/decision-status/${encodeURIComponent(key)}`;
      const data = await api(path, undefined, controller.signal);
      if (!current()) return;
      if (data.actor !== actor || data.id !== key || data.run !== run) {
        status.textContent = "身份或原决策已变化，请返回并同步。";
        return;
      }
      if (data.choice === null && data.guard) {
        const { version, actor: holder, choice } = data.guard;
        if (!validGuardVersion(version)) throw Error();
        if (holder === null && choice === null) {
          if (pending.outcome === "unknown" || pending.version) clearSubmission(key, pending);
          status.textContent = "原登记已撤销，决策仍待处理。请返回并同步。";
          return;
        }
        if (typeof holder !== "string" || holder.split(":")[0] !== "owner"
            || typeof choice !== "string" || !Object.hasOwn(labels, choice)) throw Error();
        const summary = `${holder} 已登记「${labels[choice]}」`;
        status.textContent = `原决策仍待处理。${summary}，尚未生效。`;
        cancel.hidden = false;
        cancel.onclick = async () => {
          if (!active() || cancel.hidden || !confirm(`${summary}。确认撤销决策 ${key} 的登记？撤销成功后，该次迟到的提交将被拒绝。`)) return;
          cancel.hidden = true;
          try {
            const next = await api(`decisions/${encodeURIComponent(key)}/cancel`, { run, version, confirm: true });
            if (!validGuardVersion(next?.version) || next.version === version || next.actor !== null || next.choice !== null)
              throw Error();
            if (active()) notice.textContent = "已撤销这次登记，未改变决策。";
          } catch {
            if (active()) notice.textContent = "未确认撤销成功，请核对最新结果。";
          }
          if (active()) read();
        };
        return;
      }
      if (data.choice === null) {
        status.textContent = pending.outcome === "rejected"
          ? "原决策仍待处理。请返回并同步后再操作。"
          : "原决策仍待处理。原请求可能尚未到达或正在处理，请稍后重新核实。";
        return;
      }
      if (typeof data.choice !== "string" || !Object.hasOwn(labels, data.choice)) throw Error();
      const unconfirmed = pending.outcome === "waiting" || pending.outcome === "unknown";
      if (unconfirmed && submittingDecisions.get(key) === pending) {
        clearSubmission(key, pending);
        notice.textContent = "已核实原决策的处理结果。";
      }
      const by = data.resolved_by ? "操作人 " + data.resolved_by : "无法核实操作人";
      status.textContent = `原决策已处理 · ${labels[data.choice]}。${by}。`
        + (unconfirmed ? "仅凭记录无法判断本次请求是否送达。" : "");
    } catch {
      if (current()) status.textContent = "暂时无法核实，请重试。重新核实只读取原决策。";
    } finally {
      clearTimeout(timer);
      if (current()) {
        reading = null;
        retry.disabled = false;
      }
    }
  }
  // A late submit result invalidates any earlier, still in-flight status read.
  function refresh(detail) {
    if (!active()) return false;
    notice.textContent = detail || "本次提交已收到成功回执。";
    read();
    return true;
  }
  retry.onclick = () => { if (active() && !retry.disabled) read(); };
  pending.refresh = refresh;
  refresh(message);
}

function decisionRow(d, task, history) {
  const path = "decisions/" + encodeURIComponent(d.id) + "/resolve";
  const pending = submittingDecisions.get(d.id);
  const held = owner && d.guard?.actor;
  const progress = pending ? (pending.outcome === "unknown" ? "提交结果未知，请先核实" : "正在提交…")
    : held ? held + " 已登记，等待核实" : "";
  const fix = owner && d.can_request_fix
    ? `<button onclick="if(confirm('将开放项退回原执行机修复，完成后再次复验？'))submitDecision(this,'request_fix')">退回修复</button>`
    : "";
  const last = history?.at(-1);
  const tip = d.can_request_fix
    ? "核对评审开放项。需要改动时可退回原执行机修复。"
    : d.target === "done"
      ? "核对验收范围和未验证项。归档不会合并或发布。"
      : last?.verdict === "BLOCKED"
        ? "先确认阻塞原因已解除，再批准重试。"
        : last?.verdict === "PARTIAL" || last?.verdict === "FAIL"
          ? "核对未完成项和失败记录，再决定是否继续。"
          : "请核对阶段报告和审批范围。";
  return `<div class="row decisionRow" data-key="${esc(d.id)}" data-run="${esc(d.run)}" data-path="${esc(path)}" data-version="${esc(d.guard?.version)}"><div class=grow>
    <small>${esc(task?.project)} · 运行 <code>${esc(d.run)}</code> · 决策 <code>${esc(d.id)}</code></small>
    <p><strong>${esc(task?.title || d.run)}</strong> ${decisionWait(d.created)}</p>
    <div>${esc(d.reason)} ${weakTag(history)}</div>
    <small>${waitMinutes(d.created) === null ? "时间待核查" : fmt(d.created)}${last ? " · 最近报告 " + phaseName(last.phase) + " · " + esc(last.verdict) : ""}</small>
    <p class=decisionTip>${tip}</p></div>
    <div class=actions>
    <button onclick="details('${d.run}')">查看证据</button>
    ${progress ? `<span role=status>${esc(progress)}</span>` : fix}
    ${owner && progress ? receiptButton(d.id) : ""}
    ${owner && !pending && !held ? `<button onclick="if(confirm('确认放弃本次运行？'))submitDecision(this,'drop')">放弃</button>
      <button class=main onclick="submitDecision(this,'approve')">批准 → ${d.target === "done" ? "归档" : phaseName(d.target)}</button>` : ""}</div></div>`;
}

function queueSearchBanner() {
  if (!queueScope) return "";
  const { textOnly, worker, input } = queueScope;
  const label = textOnly ? "文字搜索" : worker ? "绑定执行机" : "执行机重名，请区分大小写";
  const name = textOnly || !worker ? esc(input.trim()) : workerLabel(worker);
  return `<div class="flex queueScope">
    <span class=grow role=status>${label} · <strong>${name}</strong></span>
    <button id=queueSearchMode class=link onclick="toggleQueueSearch()">${textOnly ? "按绑定执行机筛选" : "按文字搜索"}</button>
  </div>`;
}

function queueView() {
  const matches = queueMatcher();
  const queued = Q.filter(matches);
  const positions = queued.length < Q.length ? new Map(Q.map((t, i) => [t, i + 1])) : null;
  const pending = pendingBatch();
  const reminder = pending ? `<div class="notice">批量放弃结果待核实 · 清单尾号 ${esc(pending.slice(-6))}
    <button onclick="checkBatchReceipt()">核对结果</button></div>` : "";
  const history = owner ? ' <button class=link onclick="showBatchHistory()">查放弃记录</button>' : "";
  const batch = owner && !pending && queued.length
    ? ' <button class=link onclick="chooseBatch()">批量放弃</button>' : "";
  return queueMoveNotice() + reminder + queueSearchBanner() + group("正在执行", R.filter(matches).map(t => row(t)), "无匹配的运行任务") +
    group("待派发队列" + batch + history, queued.map(t => row(t, true, positions?.get(t))), "暂无匹配任务");
}

function render() {
  owner = state.actor.split(":")[0] === "owner";
  restoreSubmissions(owner ? state.actor : null);
  const panel = state.run_page ?? state.audit_page ?? state.decision_page;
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
  $("search").hidden = ![1, 3, 4].includes(page) || !!decisionFocus;
  $("search").placeholder = page === 3
    ? "搜索项目、标题、原因或编号"
    : page === 1 ? "搜索任务编号、执行机全名、标题、项目或运行编号" : "搜索任务、项目或运行编号";
  $("search").setAttribute("aria-label", $("search").placeholder);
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
  if ((state.decision_page && !compactDecision) || (state.history_page && page !== 0) || (state.run_page && page !== 4) ||
      (state.audit_page && page !== 5)) {
    $("body").innerHTML = '<div class=empty role=status>正在读取完整视图…</div>';
    return;
  }
  $("body").innerHTML = [
    overview,
    queueView,
    gantt,
    decisionInbox,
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
  if (page === 1 && $("modal").open && $("queueAgent")) {
    const box = $("queueAgent");
    box.innerHTML = queueAgentCard(box.dataset.taskId, JSON.parse(box.dataset.worker));
  }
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

function waitMinutes(created, now = Date.now()) {
  if (typeof created !== "string" || created.startsWith("0000-") ||
      !/^\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(created))
    return null;
  const start = Date.parse(created);
  if (!Number.isFinite(start) || start > now) return null;
  // Date.parse can silently turn 29 February into 1 March.
  const date = created.slice(0, 10);
  if (!new Date(date).toISOString().startsWith(date)) return null;
  return Math.floor((now - start) / 60000);
}

function decisionWait(created) {
  const minutes = waitMinutes(created);
  if (minutes === null) return '<span class=tag>时长未知</span>';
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
