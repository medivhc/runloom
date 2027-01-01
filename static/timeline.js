let groupGantt = false;
const hiddenProjects = new Set();
function toggleTimelineProject(i) {
  const name = state.tasks[i].project;
  if (hiddenProjects.has(name)) hiddenProjects.delete(name);
  else hiddenProjects.add(name);
  render();
}
function connectTasks() {
  const svg = $("links");
  if (!svg || page !== 2) return;
  const top = svg.getBoundingClientRect().top;
  const tracks = new Map(
    [...document.querySelectorAll("[data-track]")].map((x) => [
      x.dataset.track,
      x,
    ]),
  );
  const y = (t) =>
    Math.round(t.getBoundingClientRect().top - top + t.clientHeight / 2);
  let arrows = "";
  for (const t of state.tasks) {
    if (!t.dep || !tracks.has(t.dep) || !tracks.has(t.id)) continue;
    const a = y(tracks.get(t.dep)),
      b = y(tracks.get(t.id));
    arrows += `<path fill="none" stroke="currentColor" stroke-width="1.6" d="M22 ${a} H6 V${b} H20 m-5 -4 l5 4 -5 4"/>`;
  }
  svg.innerHTML = arrows;
}
window.addEventListener("resize", connectTasks);
let spanHours = 168;

// Only queued work loses its forecast. Completed and live runs in a paused
// project still provide real history and reserve their actual execution time.
function pauseReasons({ tasks, projects, agents = [] }) {
  const pausedWorkers = new Set(agents.filter(a => a.paused).map(a => a.name));
  const paused = new Map();
  for (const p of projects) {
    if (p.paused) paused.set(p.name, "项目");
    else if (p.worker && pausedWorkers.has(p.worker)) paused.set(p.name, "绑定执行机");
  }
  const reasons = new Map();
  if (!paused.size) return reasons;
  const children = new Map(), causes = new Map();
  for (const t of tasks) {
    if (t.status !== "queued") continue;
    const cause = paused.get(t.project);
    if (cause) {
      causes.set(t.id, cause);
      reasons.set(t.id, `${cause}已暂停，恢复后再预估`);
    } else if (t.dep) {
      if (!children.has(t.dep)) children.set(t.dep, []);
      children.get(t.dep).push(t.id);
    }
  }
  // Map iteration visits newly added descendants, even for reversed queues.
  for (const [id, cause] of causes) {
    for (const child of children.get(id) || []) {
      if (causes.has(child)) continue;
      causes.set(child, cause);
      reasons.set(child, `上游${cause}暂停，开始时间未定`);
    }
  }
  return reasons;
}

/**
 * @param {number} now wall time (ms)
 * @param {object} data summary returned by state
 */
function schedule(now, data) {
  const projects = new Map(data.projects.map((p) => [p.name, p.worker]));
  const runs = new Map(data.runs.map((r) => [r.id, r]));
  const completed = new Map(
    data.decisions
      .filter(
        (d) => d.target === "done" && d.choice === "approve" && d.resolved,
      )
      .sort((a, b) => Date.parse(a.resolved) - Date.parse(b.resolved))
      .map((d) => [d.run, d.resolved]),
  );
  const lanes = new Map(),
    ends = new Map(),
    forecast = new Map();
  function lane(t) {
    const worker = projects.get(t.project);
    return worker ? "执行机 " + worker : "项目 " + t.project;
  }
  let cursor = now;
  function reserve(t, end) {
    const key = lane(t);
    lanes.set(key, Math.max(lanes.get(key) || now, end));
    ends.set(t.id, end);
    cursor = Math.max(cursor, end);
  }
  const holds = pauseReasons(data);
  const pending = [];
  for (const t of data.tasks) {
    const r = runs.get(t.run);
    if (t.status === "done") {
      const finished = completed.get(t.run) || r?.history.at(-1)?.at;
      ends.set(t.id, finished ? Date.parse(finished) : now);
    }
    if (t.status === "running") {
      const start = r?.started ? Date.parse(r.started) : now;
      const end = Math.max(now, start + t.eta * 60000);
      reserve(t, end);
      if (r?.worker) {
        const key = "执行机 " + r.worker;
        lanes.set(key, Math.max(lanes.get(key) || now, end));
      }
    }
    if (t.status === "queued" && !holds.has(t.id)) pending.push(t);
  }
  while (pending.length) {
    const i = pending.findIndex((t) => !t.dep || ends.has(t.dep));
    if (i < 0) break;
    const t = pending.splice(i, 1)[0],
      key = lane(t);
    const start = Math.max(lanes.get(key) || now, ends.get(t.dep) || now);
    const end = start + t.eta * 60000;
    reserve(t, end);
    forecast.set(t.id, [start, end]);
  }
  return { forecast, ends, cursor, lane, holds };
}
function gantt() {
  const now = Date.now(),
    start = now - spanHours * 3600000;
  const { cursor, forecast, lane, holds } = schedule(now, state);
  const scale = 100 / (cursor - start),
    pos = (t) => Math.max(0, Math.min(100, (t - start) * scale));
  const colors = {
    grill: "#5472b9",
    "contract-review": "#9578bd",
    develop: "#237b83",
    review: "#725ac1",
    fix: "#cf6941",
    "re-verify": "#478054",
    "product-review": "#bf659d",
    evidence: "#2456a2",
  };
  const rows = state.tasks.map((t) => {
    const r = run(t),
      bars = [];
    function bar(a, b, label, cls = "", color = "") {
      if (!Number.isFinite(a + b) || b < start || a > cursor || b < a) return;
      const title = esc(
        label +
          " · " +
          fmt(a) +
          " — " +
          fmt(b) +
          " · " +
          Math.ceil((b - a) / 60000) +
          " 分钟",
      );
      bars.push(
        `<span class="${cls}" title="${title}" style="left:${pos(a)}%;width:${pos(b) - pos(a)}%;${color ? "background:" + color : ""}"></span>`,
      );
    }
    for (const h of r?.history || [])
      bar(
        Date.parse(h.started),
        Date.parse(h.at),
        phaseName(h.phase) + " · " + (h.by || r.worker) + " · " + h.verdict,
        "past",
        colors[h.phase],
      );
    if (r?.started && t.status === "running")
      bar(
        Date.parse(r.started),
        now,
        phaseName(r.phase) +
          " · " +
          r.worker +
          " · 预计剩余 " +
          Math.max(
            0,
            Math.ceil(t.eta - (now - Date.parse(r.started)) / 60000),
          ) +
          " 分钟",
        "live",
      );
    let reason = "";
    for (const d of state.decisions.filter((d) => d.run === t.run && t.run)) {
      const a = Date.parse(d.created),
        b = d.choice ? Date.parse(d.resolved) : now;
      const blocked = /受阻|BLOCKED|中止/.test(d.reason);
      bar(a, b, d.reason, blocked ? "blocked" : "waiting");
      if (!d.choice)
        reason =
          esc(d.reason) +
          " · 已等待 " +
          Math.max(0, Math.floor((now - a) / 60000)) +
          " 分钟";
      else if (b >= start && b <= now)
        bars.push(
          `<i class=milestone style="left:${pos(b)}%" title="决策 · ${esc(d.choice)} · ${fmt(b)}"></i>`,
        );
    }
    if (forecast.has(t.id))
      bar(...forecast.get(t.id), "预估 · " + lane(t), "future");
    const dep = t.dep
      ? `<small>↳ 依赖 ${esc(task(t.dep)?.title || t.dep)} → ${esc(t.title)}</small>`
      : "";
    return (
      row(t, t.status === "queued") +
      dep +
      (reason ? `<small>${reason}</small>` : "") +
      (t.status === "queued" && !forecast.has(t.id)
        ? `<div><small>${holds.get(t.id) || "前置任务完成时间未定"}</small></div>`
        : "") +
      `<div class=track data-track="${esc(t.id)}" ${r ? `role="button" tabindex="0" onclick="details('${r.id}')" onkeydown="if(event.key==='Enter')this.click()"` : ""}>${bars.join("")}<i style="position:absolute;left:calc(${pos(now)}% - 1px);height:100%;border-left:2px solid coral;pointer-events:none"></i></div>`
    );
  });
  const groups = new Map();
  for (const [i, t] of state.tasks.entries()) {
    if (!groups.has(t.project)) groups.set(t.project, []);
    groups.get(t.project).push(i);
  }
  const content = groupGantt
    ? [...groups]
        .map(
          ([project, indices]) =>
            `<button class=link onclick="toggleTimelineProject(${indices[0]})">${hiddenProjects.has(project) ? "▸" : "▾"} ${esc(project)} · ${indices.length}</button>` +
            (hiddenProjects.has(project)
              ? ""
              : indices.map((i) => rows[i]).join("")),
        )
        .join("")
    : rows.join("");
  return (
    `<div class=flex><button onclick="groupGantt=!groupGantt;render()">${groupGantt ? "按队列排列" : "按项目分组"}</button>${[
      [1, "时"],
      [24, "日"],
      [168, "周"],
    ]
      .map(
        ([n, l]) =>
          `<button class="${n === spanHours ? "main" : ""}" onclick="spanHours=${n};render()">${l}</button>`,
      )
      .join("")}<small>${fmt(start)} — ${fmt(cursor)}</small></div>` +
    group(
      "执行斜纹 · 红色阻塞 · 黄色待决策 · ◆ 已决策 · 虚线预估",
      content
        ? [
            `<div class=chartBody><svg id=links aria-hidden=true></svg>${content}</div>`,
          ]
        : [],
    )
  );
}
