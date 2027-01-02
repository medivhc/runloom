const $ = (id) => document.getElementById(id),
  esc = (s) =>
    String(s ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;"),
  fmt = (s) => new Date(s).toLocaleString("zh-CN"),
  pages = [
    "工作总览",
    "任务队列",
    "甘特图",
    "决策中心",
    "运行记录",
    "审计日志",
    "项目中心",
    "Agent 中心",
    "自进化",
    "目标与拆解",
  ],
  labels = {
    queued: "排队",
    running: "执行中",
    awaiting_decision: "等拍板",
    done: "已归档",
    dropped: "已放弃",
  };
let syncTime,
  state,
  loadSerial = 0,
  runLimit = 20,
  runCursor = {},
  runDelay,
  runBusy = false,
  page = 0,
  token = sessionStorage.token,
  drag,
  owner,
  Q,
  R,
  D,
  run = (t) => state.runs.find((r) => r.id === t.run),
  task = (id) => state.tasks.find((t) => t.id === id) ??
    state.run_page?.dependencies.find((t) => t.id === id),
  wait = (t, parent = t.dep && task(t.dep)) => t.dep && parent?.status !== "done";
async function api(path, b, signal, headers = {}) {
  let r = await fetch("/api/" + path, {
      method: b ? "POST" : "GET",
      signal,
      headers: {
        ...headers,
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(b),
    }),
    v = await r.json();
  if (!r.ok) {
    const error = Error(v.detail);
    error.status = r.status;
    error.conflict = r.headers.get("X-Runloom-Conflict");
    error.decisionRejected = r.status === 409 && r.headers.get("X-Runloom-Decision") === "rejected";
    throw error;
  }
  return v;
}
function logout() {
  sessionStorage.clear();
  location.reload();
}
$("auth").onsubmit = (e) => {
  e.preventDefault();
  token = e.target[0].value;
  load();
};
function runLoading() {
  $("err").textContent = "";
  $("body").innerHTML = '<div class=empty role=status>正在查询运行记录…</div>';
}
function turnRuns(direction) {
  const { next, previous } = state.run_page ?? {};
  runCursor = direction === "after" ? { after: next }
    : direction === "before" ? { before: previous } : {};
  load();
  window.scrollTo(0, 0);
}
function searchTasks(event) {
  // Only an input edit leaves an explicit card selection, never a refresh.
  if (page === 1 && queueScope?.fromCard) queueScope = null;
  if (page !== 4) return render();
  // Invalidate immediately, including the interval before the debounce fires.
  ++loadSerial;
  clearTimeout(runDelay);
  runCursor = {};
  runBusy = true;
  runLoading();
  runDelay = event.isComposing ? null : setTimeout(load, 200);
}
// A refresh of the full state is valid across all panels sharing it.
function dataView() {
  if (page === 5) return "audit";
  if (page === 3 && compactDecision) return "decision";
  return page === 0 ? "overview" : page === 4 ? "records" : "full";
}
async function load(background = false) {
  const serial = ++loadSerial, target = dataView();
  if (target === "records") {
    clearTimeout(runDelay);
    runDelay = null;
    runBusy = true;
    if (!background) runLoading();
  }
  try {
    const next = target === "decision" ? await api(compactDecision.path)
      : target === "records"
      ? await api("run-history", { q: $("search").value.trim(), limit: runLimit, ...runCursor })
      : await api(target === "audit" ? "audit" : target === "overview" ? "state?limit=10" : "state");
    // Old requests must never replace the data for a newly selected view.
    if (serial !== loadSerial || target !== dataView()) return;
    if (target === "decision") {
      const { actor, review, target: expected } = compactDecision;
      if (!matchesProposal(next, review, actor) || !next.decision_page)
        throw Error("无法核实待办，请返回全部待办");
      if (!matchesPending(next, expected)) next.decision_page.item = null;
    }
    if (next.run_page?.start === 0 && next.run_page.end === Math.min(runLimit, next.run_page.total)) runCursor = {};
    state = next;
    syncTime = new Date().toISOString();
    sessionStorage.token = token;
    $("login").hidden = true;
    $("shell").hidden = false;
    $("err").textContent = "";
    render();
  } catch (e) {
    if (serial !== loadSerial || target !== dataView()) return;
    $("bad").textContent = $("err").textContent = "同步失败 · " + e.message;
    if (target === "decision") {
      state.decision_page.item = null;
      $("body").innerHTML = '<section class="row"><button onclick="load()">重试</button><button onclick="go(3)">全部待办</button></section>'
        + removedSubmission(decisionFocus);
    }
    if (target === "audit")
      $("body").innerHTML = '<section class="row"><button onclick="load()">重试</button></section>';
    if (target === "records")
      $("body").innerHTML = '<section class="row"><button onclick="load()">重试</button><button onclick="turnRuns()">返回首页</button></section>';
  } finally {
    if (serial === loadSerial) runBusy = false;
  }
}
async function act(p, b = {}) {
  try {
    await api(p, b);
    $("modal").close();
    await load();
  } catch (e) {
    alert(e.message);
  }
}
function group(name, list, empty = "暂无记录") {
  return (
    "<section><h3>" +
    name +
    "</h3>" +
    (list.join("") || "<div class=empty>" + empty + "</div>") +
    "</section>"
  );
}
function showBatchHistory() {
  if (!owner) return;
  const actor = state.actor;
  const original = $("search").value.trim();
  const valid = id => /^[0-9a-f]{12}$/i.test(id);
  show(`<h3>我的放弃记录</h3>
    <form id=batchLookup>
      <label>任务编号<input id=batchTask autocomplete=off placeholder="输入 12 位任务编号"></label>
      <button class=main>查询记录</button>
    </form>
    <p><small>仅查本人记录，任务离队后仍可查。</small></p>
    <div id=batchHistory role=status></div>`);
  const form = $("batchLookup"), input = $("batchTask"), box = $("batchHistory");
  let serial = 0;
  input.oninput = () => {
    serial++;
    box.textContent = "";
  };
  form.onsubmit = async e => {
    e.preventDefault();
    const task = input.value.trim().toLowerCase(), request = ++serial;
    const active = () => request === serial && queueDialogActive(box) && state.actor === actor;
    if (!valid(task)) {
      box.textContent = "请输入完整的 12 位任务编号。";
      return;
    }
    box.textContent = "正在查询…";
    try {
      const data = await api("batch/history?task=" + task, undefined, AbortSignal.timeout(10000));
      if (!active()) return;
      if (data.actor !== actor || data.task !== task || !Array.isArray(data.items)) throw Error();
      if (!data.items.length) {
        box.textContent = "未查到本人包含该任务的批次。请核对编号和登录身份。";
        return;
      }
      const rows = data.items.map(item => {
        const confirmed = item.status === "confirmed" && item.confirmed_at;
        const label = confirmed ? "已确认放弃" : item.status === "expired" ? "已过期，未确认" : "暂未确认";
        const when = confirmed ? "确认于 " + fmt(item.confirmed_at) : "预览于 " + fmt(item.created * 1000);
        return `<div class=row><div class=grow>
          <span class="tag ${confirmed ? "ok" : "warn"}">${label}</span>
          <small>共 ${esc(item.count)} 项</small>
          <br>清单尾号 <code>${esc(item.suffix)}</code>
          <br><small>${esc(when)}</small></div></div>`;
      });
      box.innerHTML = rows.join("") +
        (data.more ? "<p>仅显示 10 条，已确认的批次优先，其余按预览时间倒序。</p>" : "") +
        (data.items.some(item => item.status === "unconfirmed")
          ? "<p>仅预览不会放弃任务。若刚提交确认，请稍后再查，勿重复提交。</p>" : "");
    } catch {
      if (active()) box.textContent = "查询失败，请稍后重试。当前无法确定操作结果。";
    }
  };
  if (!queueScope?.fromCard && valid(original)) {
    input.value = original;
    form.requestSubmit();
  } else input.focus();
}

function chooseBatch() {
  const items = Q.filter(queueMatcher());
  const worker = queueScope && !queueScope.textOnly ? queueScope.worker : undefined;
  const scope = worker ? `<div class="notice">绑定执行机 · ${workerLabel(worker)}</div>` : "";
  show(
    `<h3>选择要放弃的排队任务</h3>${scope}<p>将停止派发并保留账本。预览不会暂停执行机。</p>${items
      .map(
        (t) =>
          `<label class=row><input type=checkbox name=dropItem value="${esc(t.id)}" style="width:auto">${esc(t.project)} · ${esc(t.title)} <code>${esc(t.id)}</code></label>`,
      )
      .join("")}<button id=previewBatchButton>核对清单</button>`,
  );
  const button = $("previewBatchButton");
  button.onclick = () => previewBatch(button, worker, scope);
}

function batchConflict(message) {
  show(`<h3>请重新核对清单</h3><p role=alert>${esc(message)}</p>
    <button class=main onclick="modal.close(); load()">刷新队列</button>`);
}

// All dialogs share one element. A later show() replaces the original button.
function queueDialogActive(button) {
  return button.isConnected && $("modal").open;
}

async function previewBatch(button, worker, scope) {
  if (button.disabled || !queueDialogActive(button)) return;
  const options = Array.from($("modal").querySelectorAll("[name=dropItem]"));
  const ids = options.filter(x => x.checked).map(x => x.value);
  button.disabled = true;
  for (const option of options) option.disabled = true;
  try {
    const reply = await api("batch/preview", { ids, worker });
    if (!queueDialogActive(button)) return;
    if (reply.worker !== worker) return batchConflict("无法核实执行机范围，请刷新后重试。");
    show(
      `<h3>确认放弃 ${reply.items.length} 项任务</h3>${scope}${reply.items.map((t) => `<p>${esc(t.id)} · ${esc(t.project)} · ${esc(t.title)}</p>`).join("")}<p>确认后将从队列移除，清单 5 分钟内有效。</p><button disabled id=confirmBatch>请等待 10 秒</button>`,
    );
    const confirm = $("confirmBatch");
    setTimeout(() => {
      if (!queueDialogActive(confirm)) return;
      confirm.disabled = false;
      confirm.textContent = "确认放弃清单内全部任务";
    }, 10000);
    confirm.onclick = () => confirmBatchDrop(confirm, reply.ticket);
  } catch (err) {
    if (!queueDialogActive(button)) return;
    if (err.conflict === "batch-worker") return batchConflict(err.message);
    button.disabled = false;
    for (const option of options) option.disabled = false;
    alert(err.message);
  }
}

// Persist only the ticket before sending. Closing the dialog or reloading the
// queue must never turn an interrupted confirmation into another write.
const batchKey = actor => "runloom.batch.v1/" + encodeURIComponent(actor);

function pendingBatch() {
  if (!owner || !state.actor) return null;
  const ticket = sessionStorage[batchKey(state.actor)];
  return /^[0-9a-f]{24}$/.test(ticket) ? ticket : null;
}

function clearBatch(actor, ticket) {
  if (state.actor !== actor || pendingBatch() !== ticket) return;
  sessionStorage.removeItem(batchKey(actor));
  if (page === 1) render();
}

async function confirmBatchDrop(button, ticket) {
  if (button.disabled || !queueDialogActive(button) || pendingBatch()) return;
  const actor = state.actor;
  try {
    sessionStorage.setItem(batchKey(actor), ticket);
  } catch {
    return batchConflict("无法保存核对凭据，未发送确认请求。请检查浏览器存储。");
  }
  button.disabled = true;
  button.textContent = "正在确认…";
  render();
  try {
    const ok = await api("batch/confirm", { ticket, confirm: true }, AbortSignal.timeout(15000));
    if (ok !== true) throw Error();
  } catch (err) {
    if (state.actor !== actor || pendingBatch() !== ticket) return;
    if (err.conflict === "batch-worker") {
      clearBatch(actor, ticket);
      if (queueDialogActive(button)) batchConflict(err.message);
    } else if (queueDialogActive(button)) {
      checkBatchReceipt(err.status === 409 ? err.message : "");
    }
    return;
  }
  if (state.actor !== actor) return;
  if (queueDialogActive(button)) {
    clearBatch(actor, ticket);
    $("modal").close();
  }
  await load(true);
}

async function checkBatchReceipt(reason = "") {
  const actor = state.actor, ticket = pendingBatch();
  if (!ticket) return;
  show("<h3>核对批量放弃结果</h3><div id=batchResult role=status>正在查询原清单…</div>");
  const box = $("batchResult");
  const active = () => queueDialogActive(box) && state.actor === actor && pendingBatch() === ticket;
  let message = "无法核实结果，原请求仍可能生效。";
  try {
    const result = await api("batch/status", undefined, AbortSignal.timeout(10000),
      { "X-Runloom-Batch-Ticket": ticket });
    if (!active()) return;
    if (result.actor !== actor || result.ticket !== ticket || !Array.isArray(result.ids) ||
        !result.ids.length || !result.ids.every(id => /^[0-9a-f]{12}$/.test(id))) throw Error();
    const ids = result.ids.map(id => `<code>${esc(id)}</code>`).join(" ");
    if (result.status === "confirmed" && result.confirmed_at) {
      box.innerHTML = `<p>已放弃 ${result.ids.length} 项任务 · ${esc(fmt(result.confirmed_at))}</p>${ids}`;
      clearBatch(actor, ticket);
      await load(true);
      return;
    }
    if (result.status === "expired") {
      box.innerHTML = `<p>该清单已过期，未确认。请刷新队列后重新选择。</p>${ids}`;
      clearBatch(actor, ticket);
      await load(true);
      return;
    }
    if (result.status === "unconfirmed")
      message = reason || "暂未查到确认记录，原请求可能仍在处理。";
  } catch {
    if (!active()) return;
  }
  box.innerHTML = `<p>${esc(message)}请勿重复提交。</p>
    <p>清单尾号 ${esc(ticket.slice(-6))} · 核对只查询结果。</p>
    <button class=main id=retryBatch>重新核对</button>
    <button id=forgetBatch>移除本页提醒</button>`;
  $("retryBatch").onclick = () => checkBatchReceipt(reason);
  $("forgetBatch").onclick = () => {
    if (!active() || !confirm("原请求仍可能生效。移除提醒后将无法在这里核对，确定移除？")) return;
    clearBatch(actor, ticket);
    $("modal").close();
    load(true);
  };
}

function selfGrant(t) {
  if (!owner || !t.self_confirmation || ["done", "dropped"].includes(t.status)) return "";
  if (!t.self_eligible) return "";
  return `<button onclick="toggleSelfGrant('${t.id}','${t.self_confirmation}',${!t.self_granted})">${t.self_granted ? "撤回自研授权" : "授权自研任务"}</button>`;
}
function toggleSelfGrant(id, binding, allow) {
  const t = task(id), scope = state.self_scope;
  if (!scope || t?.self_confirmation !== binding || t.self_granted === allow) return;
  const description = allow
    ? `授权本任务及其后续阶段使用 OpenCode Go。任务、知识、列出的源码、差异和报告可能用于训练。确认资料均可公开？
${t.title}
版本 ${scope.revision}
${scope.files.join("\n")}
策略摘要 ${scope.stamp}`
    : "撤回后将停止后续领取。正在执行的阶段仍可完成，恢复需重新核对授权。";
  if (confirm(description)) act("self/grant", {id, binding, allow});
}
function webGrant(t) {
  if (!owner || (t.status !== "queued" && !t.web_retry) || typeof t.web_granted !== "boolean")
    return "";
  if (t.web_retry)
    return `<button onclick="toggleWebGrant('${t.id}', '${t.web_retry}')">${t.web_granted ? "撤回单次授权" : "授权单次证据复验"}</button>`;
  return `<button onclick="toggleWebGrant('${t.id}')">${t.web_granted ? "撤回测试授权" : "授权公开测试"}</button>`;
}
function toggleWebGrant(id, retry) {
  if (task(id).web_retry !== retry) return;
  const allow = !task(id).web_granted;
  if (
    confirm(
      retry
        ? (allow ? "仅授权本次证据复验。任务、知识、模块、测试、差异及报告将发给 OpenCode Go，可能用于训练。确认均可公开并立即执行？" : "撤回本次证据复验授权？")
        : allow
        ? "授权执行机将本任务、注入的知识、公开模块和测试、差异及报告发送给 OpenCode Go，可能用于训练。仅生成 " +
            state.web_policy.module +
            " 模块的 " +
            state.web_policy.function +
            " 测试，可能立即开始。确认资料均可公开？"
        : "确认撤回此任务的公开测试授权？",
    )
  )
    act("web/grant", { id, allow, retry, policy: state.web_policy.key });
}
function row(t, q = false, position) {
  let r = run(t),
    late =
      r?.started &&
      t.status == "running" &&
      Date.now() - Date.parse(r.started) > t.eta * 60000;
  const parent = t.dep && task(t.dep);
  const waiting = wait(t, parent);
  // Only a full queue snapshot can distinguish a missing parent from a partial read.
  const fullQueue = q && page === 1 && t.status === "queued" &&
    !state.history_page && !state.run_page && !state.decision_page && !state.audit_page;
  const project = fullQueue && state.projects.find(p => p.name === t.project);
  const paused = project?.paused;
  const rank = position ? `<br><small>完整队列第 ${position} 位，共 ${Q.length} 项</small>` : "";
  const worker = project?.worker && boundWorkerNotice(project);
  const inspect = worker?.known
    ? `<button class=link data-task-id="${esc(t.id)}" data-worker="${workerValue(project.worker)}" onclick="inspectQueueAgent(this.dataset)">核对执行机</button>` : "";
  const workerLine = worker ? `<br><small>${worker.html}</small>${inspect}` : "";
  let upstream = "", problem = "", status = late ? "已超预估，需核查" : labels[t.status];
  if (waiting && fullQueue) {
    const source = parent ? `${esc(parent.project)} · ${esc(parent.title)}` : "未找到上游任务";
    upstream = `<br><small>直接上游 · ${source} · ${esc(t.dep)}</small>`;
    problem = dependencyProblem(parent?.status);
    status = problem || dependencyWaits[parent?.status];
  } else if (waiting) {
    status = "🔒 等待 " + esc(parent?.title || t.dep);
  }
  const tone = problem ? "danger" : waiting || t.status === "awaiting_decision" ? "warn" : "";
  const badge = `<span class="tag ${tone}">${status}</span>`;
  const signals = fullQueue && (waiting || paused)
    ? `<div class=queueSignals>${badge}${paused ? '<span class=tag>项目已暂停</span>' : ""}</div>`
    : badge;
  return `<div class="row ${waiting ? "locked" : ""}" ${q && owner ? "draggable=true ondragstart=\"drag='" + t.id + '\'" ondragend="drag=null" ondragover="event.preventDefault()" ondrop="moveTo(\'' + t.id + "')\"" : ""}><span class=tag>${q ? "⠿ " : ""}${t.grade}</span><div class=grow><strong>${esc(t.title)}</strong><br><small>${esc(t.project)}${page === 1 ? ` · 任务 <code>${esc(t.id)}</code>` : ""} · 预计 ${t.eta} 分钟 · ${fmt(t.created)}</small>${rank}${upstream}${workerLine}</div>
    ${signals}
    ${weakTag(r?.history)}${selfGrant(t)}${webGrant(t)}${q ? moveButtons(t) : ""}${r ? `<button onclick="details('${r.id}')">${phaseName(r.phase)} ↗</button>` : owner ? `<button onclick="pinNext('${t.id}')">设为下一个</button>` : ""}</div>`;
}
function pinNext(id) {
  requestQueueMove(Q.findIndex(t => t.id === id), 0, true);
}

function moveTo(id) {
  const from = Q.findIndex(t => t.id === drag);
  drag = null;
  requestQueueMove(from, Q.findIndex(t => t.id === id));
}

// Persist before dispatch: reload can interrupt a request after the server commits.
const queueMoves = new Map();
const orderKey = actor => "runloom.queue-order.v1/" + encodeURIComponent(actor);
const queueId = /^[0-9a-f]{12}$/;
function validQueueComparison(move, actor) {
  if (!move || move.actor !== actor || !Array.isArray(move.before) ||
      !Array.isArray(move.expected) || move.before.length < 2 ||
      move.before.length > 10000 || move.expected.length !== move.before.length ||
      !Number.isSafeInteger(move.to) || move.to < 0 || move.to >= move.before.length)
    return false;
  const { before, expected, to } = move;
  if (!before.every(id => typeof id === "string" && queueId.test(id)) ||
      !expected.every(id => typeof id === "string" && queueId.test(id)) ||
      new Set(before).size !== before.length || new Set(expected).size !== expected.length)
    return false;
  const from = before.indexOf(expected[to]);
  if (from < 0 || from === to) return false;
  const moved = before.slice();
  moved.splice(from, 1);
  moved.splice(to, 0, expected[to]);
  return moved.every((id, i) => id === expected[i]);
}
function activeQueueMove() {
  if (!owner) return;
  const actor = state.actor;
  if (queueMoves.has(actor)) return queueMoves.get(actor);
  let move;
  try {
    const raw = sessionStorage.getItem(orderKey(actor));
    if (raw === null) return;
    // Never restore a path or request body. Restored records are read-only.
    const saved = raw.length <= 400000 ? JSON.parse(raw) : null;
    move = validQueueComparison(saved, actor)
      ? { actor, before: saved.before, expected: saved.expected, to: saved.to, unknown: true }
      : { actor, invalid: true };
  } catch {
    move = { actor, invalid: true };
  }
  queueMoves.set(actor, move);
  return move;
}
function clearQueueMove(move) {
  if (queueMoves.get(move.actor) !== move) return;
  try {
    sessionStorage.removeItem(orderKey(move.actor));
    queueMoves.delete(move.actor);
  } catch {
    // A persisted marker could still be restored by reload. Keep the guard.
    move.unknown = true;
  }
}
function queueMoveNotice() {
  const move = activeQueueMove();
  if (!move) return "";
  if (move.invalid)
    return '<div class=notice role=alert>无法读取排序核对记录。已暂停排序；核实当前队列后可退出并重新登录。</div>';
  return move.unknown
    ? '<div class=notice role=status>排序结果待核对。<button onclick="reviewQueueMove()">核对顺序</button></div>'
    : '<div class=notice role=status>正在提交排序，请等待结果。</div>';
}

function requestQueueMove(from, to, pin = false) {
  if (!owner || activeQueueMove() || !Q[from] || !Q[to] || from === to) return;
  const before = Q.map(t => t.id);
  const path = pin ? "queue/" + before[from] + "/pin-next" : "queue/order";
  const expected = before.slice();
  expected.splice(from, 1);
  expected.splice(to, 0, before[from]);
  const body = pin ? { before } : { before, task_ids: expected };

  // The server always orders the full queue. Warn only if a row hidden by
  // this filter would actually change position, including on drag and pin.
  const matches = page === 1 ? queueMatcher() : () => true;
  const crossed = from < to ? Q.slice(from + 1, to + 1) : Q.slice(to, from);
  const hidden = crossed.filter(t => !matches(t));
  const move = { actor: state.actor, before, expected, to, path, body, origin: page };
  if (!hidden.length) return submitQueueMove(move);

  const describe = t => `${esc(t.project)} · ${esc(t.title)} <code>${esc(t.id)}</code>`;
  const step = from < to ? "前移" : "后移";
  show(`<h3>核对队列顺序</h3>
    <p>${describe(Q[from])}</p>
    <p>完整队列中，第 ${from + 1} 位 → 第 ${to + 1} 位。</p>
    <p class=notice>筛选隐藏了以下 ${hidden.length} 项，确认后会各${step}一位。</p>
    <div class=loglines>${hidden.map(t => `<div>${describe(t)}</div>`).join("")}</div>
    <button id=confirmMove class=main>确认调整顺序</button>`);
  const button = $("confirmMove");
  button.onclick = () => {
    if (button.disabled || !owner || !queueDialogActive(button) ||
        state.actor !== move.actor || activeQueueMove()) return;
    button.disabled = true;
    submitQueueMove(move, button);
  };
}

async function submitQueueMove(move, button) {
  if (!owner || state.actor !== move.actor || activeQueueMove()) return;
  const { actor, path, body, origin, before, expected, to } = move;
  try {
    const record = { actor, before, expected, to };
    if (!validQueueComparison(record, actor)) throw Error();
    sessionStorage.setItem(orderKey(actor), JSON.stringify(record));
  } catch {
    if (button?.isConnected) button.disabled = false;
    const target = button?.isConnected ? button.parentElement : $("body");
    target.querySelector("[data-order-storage-error]")?.remove();
    target.insertAdjacentHTML("afterbegin", '<p role=alert data-order-storage-error>无法保存排序核对记录，本次未提交。</p>');
    return;
  }
  queueMoves.set(actor, move);
  if (page === 1) render();
  const sameOwner = () => owner && state.actor === actor;
  const visible = () => sameOwner() && (button
    ? queueDialogActive(button)
    : page === origin && !$("modal").open);
  try {
    // Keep the reviewed order. A concurrent change must fail the server's before check.
    if (await api(path, body, AbortSignal.timeout(15000)) !== true) throw Error();
    if (visible() && button) $("modal").close();
  } catch (err) {
    if (err.status !== 409) {
      move.unknown = true;
      if (sameOwner() && page === 1) render();
      if (visible()) checkQueueMove(move);
      return;
    }
    // 409 is a definite rejection; never turn a successful read into another POST.
    if (visible()) {
      show(`<h3>请重新核对队列</h3><p role=alert>队列已变化，本次未调整。请刷新后查看最新顺序。</p>
        <button class=main onclick="modal.close(); load()">刷新队列</button>`);
      clearQueueMove(move);
      if (sameOwner() && page === 1) render();
      return;
    }
  }
  if (sameOwner()) await load(true);
  clearQueueMove(move);
  if (sameOwner() && page === 1) render();
}

function reviewQueueMove() {
  const move = activeQueueMove();
  if (move?.unknown) checkQueueMove(move);
}

// This is a live comparison, not a receipt for the lost response. A second
// owner or a worker can change the queue before the snapshot reaches us.
function checkQueueMove(move) {
  const { actor, before, expected, to } = move;
  if (activeQueueMove() !== move || !move.unknown) return;
  const id = expected[to];
  show(`<h3>核对当前顺序</h3>
    <p>任务 <code>${esc(id)}</code> · 目标第 ${to + 1} 位</p>
    <p id=moveStatus role=status></p>
    <button id=readOrder>重新核对</button>
    <p><small>关闭窗口可稍后继续核对；刷新队列将结束本次核对，不会再次提交。</small></p>
    <button id=finishOrder class=main>刷新队列</button>`);
  const box = $("moveStatus"), read = $("readOrder");
  const active = () => queueDialogActive(read) && activeQueueMove() === move;
  $("finishOrder").onclick = async () => {
    if (!active()) return;
    // Keep the guard until the refresh has returned, even if the user dismisses the verdict.
    $("modal").close();
    move.unknown = false;
    if (page === 1) render();
    await load(true);
    clearQueueMove(move);
    if (owner && state.actor === actor && page === 1) render();
  };
  read.onclick = async () => {
    if (read.disabled || !active()) return;
    read.disabled = true;
    box.textContent = "未收到确认，正在只读核对完整队列…";
    try {
      // History pagination retains all queued tasks, even outside the current filter.
      const snapshot = await api("state?readonly=1&limit=1", undefined, AbortSignal.timeout(10000),
        { "Cache-Control": "no-cache" });
      if (!active()) return;
      const totals = snapshot.history_page?.totals;
      if (snapshot.actor !== actor || !Array.isArray(snapshot.tasks) ||
          !Number.isSafeInteger(totals?.queued) || totals.queued < 0) throw Error();
      const ids = snapshot.tasks.filter(t => t.status === "queued").map(t => t.id);
      if (ids.length !== totals.queued || new Set(ids).size !== ids.length ||
          ids.some(key => typeof key !== "string" || !key)) throw Error();
      const matches = list => ids.length === list.length && ids.every((key, i) => key === list[i]);
      const index = ids.indexOf(id);
      if (index < 0) {
        box.textContent = "任务已不在待派发队列中，无法据此判断调整是否生效。";
      } else {
        const description = matches(expected) ? "当前队序与目标一致。"
          : matches(before) ? "队序仍与调整前一致，原请求可能尚在处理。"
          : "队序已发生其他变化，无法确认本次调整结果。";
        box.textContent = `当前第 ${index + 1} 位，共 ${ids.length} 项。${description}`;
      }
    } catch {
      if (active()) box.textContent = "暂时无法核对。请稍后重查，勿重复提交。";
    } finally {
      if (active()) read.disabled = false;
    }
  };
  read.click();
}

const paths = [
  "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  "M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1M3 19h1",
  "M3 3v18h18M7 6h8M10 11h10M7 16h5",
  "M12 3l10 9-10 9L2 12z M9 12l2 2 4-4",
  "M3 11a9 9 0 1 1 2 7M3 5v6h6 M12 7v5l3 2",
  "M5 3h10l4 4v14H5z M9 11h6M9 15h5",
  "M3 5h7l2 3h9v12H3z",
  "M3 12h4l3-8 4 16 3-8h4",
  "M21 12a9 9 0 1 1-9-9M9 11l3 3 9-10",
  "M20 10a8 8 0 1 0-1 7M20 4v6h-6",
  "M21 13a9 9 0 1 1-10-10 8 8 0 0 0 10 10z",
  "M3 13l4-9h10l4 9v7H3z M3 13h6l1 3h4l1-3h6",
  "M5 5v10a4 4 0 0 0 4 4h6 M12 5h6v6 M18 5l-9 9",
];
const icon = (i) =>
  `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[i]}"/></svg>`;
document
  .querySelectorAll(".logo")
  .forEach(
    (e) =>
      (e.innerHTML =
        '<svg viewBox="0 0 36 36"><rect width="36" height="36" rx="10" fill="#6351df"/><path d="M9 14L19 7H27L9 20ZM9 24L27 11V17L9 30ZM20 23L27 19V29Z" fill="white"/></svg>Runloom'),
  );
$("refresh").innerHTML = icon(9);
$("theme").innerHTML = icon(10);
document.documentElement.classList.toggle(
  "dark",
  localStorage.theme === "dark",
);
function toggleTheme() {
  localStorage.theme = document.documentElement.classList.toggle("dark")
    ? "dark"
    : "light";
}
function go(i, focusId = null, snapshot = null) {
  decisionFocus = i === 3 ? focusId : null;
  compactDecision = decisionFocus && snapshot ? snapshot : null;
  if (compactDecision) {
    ++loadSerial;
    state = snapshot.data;
    syncTime = new Date().toISOString();
  }
  decisionType = "all";
  decisionMinWait = 0;
  if ($("extraTabs")) $("extraTabs").hidden = true;
  clearTimeout(runDelay);
  runBusy = false;
  runCursor = {};
  if ([4, 5].includes(page) || [4, 5].includes(i)) {
    ++loadSerial;
    $("err").textContent = "";
  }
  page = i;
  const worker = i === 1 ? focusId : null;
  $("search").value = worker || "";
  queueScope = worker ? { input: worker, worker, textOnly: false, fromCard: true } : null;
  render();
  if (page === 4 || page === 5 || state.run_page || state.audit_page ||
      (state.decision_page && !compactDecision) || (page === 0) !== !!state.history_page)
    load();
  window.scrollTo(0, 0);
}
const phaseName = (p) =>
  ({
    grill: "制定规格",
    "contract-review": "规格评审",
    develop: "开发",
    review: "独立评审",
    fix: "修复",
    "re-verify": "复验",
    "product-review": "产品验收",
    evidence: "证据归档",
    done: "已完成",
    dropped: "已放弃",
  })[p] || esc(p);
// JSON escapes CR, LF and NUL before the HTML parser can normalize them.
// Decode only after reading the DOM value. Presentation never supplies an ID.
function workerValue(name) {
  return esc(JSON.stringify(name));
}

function workerLabel(name) {
  if (name === name.trim() && !/[\x00-\x1f\x7f-\x9f\ufffd]/.test(name)) return esc(name);
  const visible = JSON.stringify(name).replaceAll(" ", "␠")
    .replace(/[\x7f-\x9f\ufffd]/g, c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
  return esc(visible);
}

let queueScope = null;
function toggleQueueSearch() {
  if (!queueScope) return;
  queueScope.textOnly = !queueScope.textOnly;
  render();
  $("queueSearchMode")?.focus?.({ preventScroll: true });
}

function queueMatcher() {
  // A worker identity is opaque. Only manual searches normalize and resolve IDs.
  const fromCard = queueScope?.fromCard;
  const input = (fromCard ? queueScope.input : $("search").value).trim();
  const query = input.toLowerCase();
  if (!fromCard && queueScope && queueScope.input !== input) queueScope = null;
  if (!fromCard && !query) return () => true;
  const exact = !fromCard && state.tasks.find(t => String(t.id).toLowerCase() === query);
  if (exact) {
    queueScope = null;
    return t => t.id === exact.id;
  }

  const projects = state.projects ?? [];
  if (!queueScope) {
    const names = new Set(projects.map(p => p.worker)
      .filter(name => name && name.toLowerCase() === query));
    if (names.size) {
      // Never combine distinct worker identities or guess between case variants.
      const worker = names.has(input) ? input : names.size === 1 ? [...names][0] : null;
      queueScope = { input, worker, textOnly: false };
    }
  }
  // Refresh membership, but never fall back to title matches when a binding
  // disappears while the owner is preparing a batch.
  if (queueScope && !queueScope.textOnly) {
    if (!queueScope.worker) return () => false;
    const bound = new Set(projects.filter(p => p.worker === queueScope.worker).map(p => p.name));
    return t => bound.has(t.project);
  }
  return t => [t.title, t.project, t.run].join(" ").toLowerCase().includes(query);
}

function moveButtons(t) {
  if (!owner) return "";
  const i = Q.indexOf(t);
  if (i < 0) return "";
  return `<span class=moves>
    <button aria-label="上移" ${i ? "" : "disabled"} onclick="shiftTask(${i},-1)">↑</button>
    <button aria-label="下移" ${i + 1 < Q.length ? "" : "disabled"} onclick="shiftTask(${i},1)">↓</button>
  </span>`;
}
function shiftTask(i, offset) {
  requestQueueMove(i, i + offset);
}
function weakTag(history) {
  return history?.some((h) => h.weak)
    ? '<span class="tag danger">同模型评审 · 独立性不足</span>'
    : "";
}
