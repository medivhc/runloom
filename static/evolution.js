const kinds = {
  knowledge: "项目知识",
  task: "项目改进",
  experiment: "流程实验",
};
const stages = {
  pending: "待审核",
  active: "已生效",
  queued: "已入队",
  stale: "待复核",
  rejected: "已拒绝",
  retired: "已撤回",
  superseded: "已替代",
  trial: "观察中",
  retained: "已保留",
  reverted: "已回滚",
  open: "待拆解",
  running: "执行中",
  approval: "待总体验收",
  accepted: "已验收",
  waiting: "待运行决策",
  blocked: "受阻",
  paused: "已暂停",
};
const rate = (items) =>
  items.length
    ? Math.round((100 * items.filter((x) => x.bad).length) / items.length) + "%"
    : "暂无样本";
function statusTag(s) {
  return `<span class="tag ${["active", "retained", "accepted"].includes(s) ? "ok" : ["pending", "stale", "open", "waiting", "blocked", "approval"].includes(s) ? "warn" : ""}">${stages[s] || esc(s)}</span>`;
}
function operatorCard() {
  const ops = state.evolution.operators;
  return panel(
    "协调 Agent",
    ops
      .map((op) => {
        const recent = Date.now() - Date.parse(op.seen) < 145000;
        const brief = JSON.parse(op.summary);
        return `<div class=row><span class=symbol>${icon(7)}</span><div class=grow><b>${esc(op.name)}</b> <span class="tag ${recent ? "ok" : "warn"}">${recent ? "巡检中" : "巡检超时"}</span><br><small>${brief.go_project ? "OpenCode Go 已配置 · " + esc(brief.go_project) : "规则规划"} · 最近巡检 ${fmt(op.seen)} · 队列 ${brief.queue} · 执行中 ${brief.running} · 运行决策 ${brief.decisions} · 改进提案 ${brief.suggested}</small>${(brief.escalations || []).map((x) => `<p class="tag warn">${esc(x.project)} · ${phaseName(x.phase)} · ${esc(x.signal)} 已在 ${x.count} 个运行中出现，请人工复核</p>`).join("")}</div></div>`;
      })
      .join("") || "<div class=row>尚未收到协调 Agent 巡检结果</div>",
    page === 8 ? null : 8,
    "查看进化记录",
  );
}
function followup(id) {
  const t = id && task(id);
  if (!t) return "";
  const label = esc(labels[t.status] || t.status);
  return t.run
    ? `<button class=link onclick="details('${t.run}')">${label} ↗</button>`
    : `<span class=tag>${label}</span>`;
}
function trialExclusions(items) {
  if (items == null) return "<small>历史实验未记录排除明细</small><br>";
  if (!items.length) return "";
  return `<details><summary>未计入观察的运行 ${items.length} 个，其中异常 ${items.filter((x) => x.bad).length} 个</summary>${items
    .map(
      (x) =>
        `<div><button class=link onclick="details('${x.run}')">${esc(x.run)} ↗</button> ${x.bad ? "含异常 · " : ""}${x.missing.length ? "缺少有效回执 · " + x.missing.map(phaseName).join("、") : "无阶段记录"}</div>`,
    )
    .join("")}</details>`;
}
function impactSummary(p) {
  const data = p.impact;
  if (!data) return "";
  if (p.kind === "knowledge") {
    if (!data.assigned) return "";
    return `<p><small>已分配 ${data.assigned} 次，已归档 ${data.archived} 次 · 反馈使用 ${data.used} · 未用 ${data.unused} · 有误 ${data.wrong} · 未反馈 ${data.unrated}</small></p>`;
  }
  function line(label, c) {
    if (!c.runs) return `<p>${label}暂无样本</p>`;
    const cost = c.usd == null ? "费用未知" : "已报 $" + c.usd.toFixed(5);
    return `<p>${label} · ${c.runs} 个运行 · 修复 ${c.rework} 次 · 阶段合计 ${c.seconds.toFixed(1)} 秒 · ${cost}${c.missing_cost ? " · 缺 " + c.missing_cost + " 个阶段费用" : ""}</p>`;
  }
  return `<details><summary>比较修复次数、耗时和费用</summary>${line("基线", data.baseline)}${line("观察", data.observed)}<small>两组按各自样本汇总，耗时不含排队和人工等待。</small></details>`;
}
function ideaRow(p, compact = false) {
  const proof = String(p.proof || "").split(":");
  const control =
    owner && p.status === "pending"
      ? `<button onclick="inspectIdea('${p.id}')">核查提案</button>`
      : owner && ["retained", "trial", "active"].includes(p.status)
        ? `<button onclick="handleIdea('${p.id}','revert')">${p.kind === "knowledge" ? "撤回" : "回滚"}</button>`
        : "";
  return `<div class=row><div class=grow><span class=tag>${kinds[p.kind]}</span> ${p.task ? followup(p.task) : statusTag(p.status)} <small>${esc(p.project)}</small><p><b>${esc(p.summary)}</b></p>${impactSummary(p)}${p.kind === "experiment" ? `<p>${esc(p.change)}</p><small>异常运行占比　基线 ${rate(p.baseline)}（${p.baseline.length}） → 观察 ${rate(p.observed)}（${p.observed.length}/3）</small><br>${trialExclusions(p.excluded)}` : ""}<small>${esc(p.author)} · ${proof[1] ? phaseName(proof[1]) : "来源待核查"} · ${fmt(p.created)} ${p.status === "pending" ? decisionWait(p.created) : ""}<br>${esc(p.reason)}${p.category ? " · " + knowledgeLabels[p.category] + " · " + knowledgeLabels[p.confidence] + " · " + esc(p.reviewer) : ""}${p.kind === "knowledge" ? " · 匹配 " + (p.scope === "*" ? "整个项目" : esc(p.scope)) : ""}</small></div><div class=actions><button class=link data-proposal="${esc(p.id)}" onclick="showProposalSource(this)">来源 ↗</button>${control}</div></div>`;
}
async function showProposalSource(button) {
  const p = state.evolution.proposals.find((item) => item.id === button.dataset.proposal);
  if (!p) return;
  show(`<h3>提案来源</h3><b>${esc(p.summary)}</b>
    <p><small>${esc(p.project)} · 来源运行 ${esc(p.source)}</small></p>
    <div id=proposalSource role=status>正在核对引用…</div>
    <button onclick="modal.close()">返回提案</button>`);
  const box = $("proposalSource");
  // A late response must never populate another proposal's dialog.
  const current = () => box.isConnected && $("modal").open;
  const citation = /^([1-9][0-9]*):([a-z-]+):[0-9a-f]{64}$/.exec(p.proof);
  if (!p.source || !citation) {
    box.textContent = "来源引用不完整，无法定位报告";
    return;
  }
  if (state.actor.startsWith("viewer") && !state.viewer_reports) {
    box.textContent = `提案引用第 ${citation[1]} 份报告 · ${phaseName(citation[2])}。报告正文未授权。`;
    return;
  }
  try {
    const result = await api(`runs/${encodeURIComponent(p.source)}/proposals/${encodeURIComponent(p.id)}`);
    if (!current()) return;
    if (result.source !== p.source || result.entry !== p.id ||
        `${result.n}:${result.phase}:${result.digest}` !== p.proof)
      throw Error("引用已变化，请返回提案并同步");
    box.innerHTML = citedReport(result);
  } catch (error) {
    if (current()) box.textContent = "无法读取来源证据 · " + error.message;
  }
}

const knowledgeLabels = {
  fact: "事实",
  decision: "决策",
  pattern: "模式",
  "anti-pattern": "反模式",
  procedure: "操作步骤",
  question: "开放问题",
  verified: "已验证",
  observed: "已观察",
  hypothesized: "未验证假设",
};
function classify(p) {
  if (p.kind !== "knowledge") return "";
  const options = (keys) =>
    keys
      .map((k) => `<option value="${k}">${knowledgeLabels[k]}</option>`)
      .join("");
  return `<div class=flex><label>类别<select id=knowledgeType>${options(["pattern", "fact", "decision", "anti-pattern", "procedure", "question"])}</select></label><label>置信度<select id=confidence>${options(["observed", "verified", "hypothesized"])}</select></label></div><small>开放问题须选未验证假设。核对适用范围后再批准。</small>`;
}
async function inspectIdea(id) {
  const p = state.evolution.proposals.find((x) => x.id === id);
  const n = Number(p.proof.split(":")[0]);
  let report;
  try {
    report = (await api("runs/" + p.source)).history[n - 1];
    if (!report || !report.report) throw Error("报告正文不可用");
  } catch (error) {
    return alert("无法核查证据 · " + error.message);
  }
  const prior = state.evolution.proposals.find(
    (x) =>
      x.status === "active" &&
      p.kind === "knowledge" &&
      x.project === p.project &&
      p.scope !== "*" &&
      x.scope === p.scope,
  );
  const effect =
    p.kind === "task"
      ? "批准后在当前项目队尾添加 M 级改进任务，预计 60 分钟。"
      : p.kind === "experiment"
        ? esc(p.change) +
          " 限本项目 S 级，至少 2 个基线样本，观察 3 个新运行。异常比例未降低或出现放弃时回滚。风险是增加上下文成本。"
        : prior
          ? "将替代 " + esc(prior.summary)
          : "将在下次匹配的任务书中注入摘要，90 天后重新核查。";
  show(
    `<h3>核查${kinds[p.kind]}</h3><b>${esc(p.summary)}</b><p>${effect}</p>${classify(p)}<small>${esc(p.project)} / ${p.source} · 第 ${n} 份报告 · ${phaseName(report.phase)}</small><pre>${esc(report.report)}</pre><small>SHA-256 · ${esc(p.proof.split(":")[2])}</small><p><label><input type=checkbox id=verified style="width:auto"> 已独立核对原始证据、隐私及变更范围</label></p><div class=flex><button onclick="handleIdea('${id}','reject')">拒绝</button><button class=main onclick="handleIdea('${id}','approve','${prior?.id || ""}')">批准${kinds[p.kind]}</button></div>`,
  );
}
function handleIdea(id, action, replace) {
  if (action === "approve" && !$("verified").checked)
    return alert("请先完成证据核查");
  if (
    action !== "approve" &&
    !confirm(action === "reject" ? "确认拒绝提案？" : "确认停止应用此项改进？")
  )
    return;
  act("evolution/resolve", {
    id,
    action,
    replace,
    category: $("knowledgeType")?.value,
    confidence: $("confidence")?.value,
    verified: action === "approve",
  });
}
function goalForm(g) {
  show(
    `<h3>${g ? "补充目标" : "交给协调 Agent"}</h3><form id=goalform>项目标识<input name=project required maxlength=80 ${g ? "readonly" : ""} value="${esc(g?.project || state.projects[0]?.name || state.web_policy.project)}">目标和验收标准<textarea name=goal required maxlength=1000 rows=5 placeholder="例如：先补充倒计时边界回归测试；然后核对移动端倒计时文案">${esc(g?.goal)}</textarea>${owner ? '<label><input type=checkbox id=external style="width:auto"> 允许将本次公开目标发给 OpenCode Go 规划（可能用于训练，未配置或失败时回退到规则）</label>' : ""}<p class=muted>内置协调者按明确步骤拆分和估时，通常 1 分钟内提交草案。负责人批准后才会入队。请勿填写凭据。</p><button class=main>提交目标</button></form>`,
  );
  $("goalform").onsubmit = (e) => {
    e.preventDefault();
    const b = Object.fromEntries(new FormData(e.target));
    b.external = $("external")?.checked || false;
    act(
      g ? "goals/resolve" : "goals",
      g
        ? { id: g.id, action: "revise", goal: b.goal, external: b.external }
        : b,
    );
  };
}
function replacementForm(id) {
  const g = state.evolution.goals.find((g) => g.id === id);
  const { suggestion, revision } = g.progress;
  const grades = ["S", "M", "L"];
  const choices = grades.slice(grades.indexOf(suggestion.grade)).map(x => `<option>${x}</option>`).join("");
  show(`<h3>核对替代任务</h3>
    <p>${esc(g.goal)}</p>
    <form id=replacement>目标和验收标准<textarea name=title rows=5 maxlength=1600 required>${esc(suggestion.title)}</textarea>
    级别<select name=grade>${choices}</select>
    预计分钟<input name=eta type=number min=1 max=43200 required value="${suggestion.eta}">
    <p><small>规则建议供核对。批准后新任务进入队尾，执行机可自动领取。原记录保留，仅调整本目标未开始的后续依赖。</small></p>
    <button class=main>批准替代并入队</button></form>`);
  $("replacement").onsubmit = (e) => {
    e.preventDefault();
    const b = Object.fromEntries(new FormData(e.target));
    act("goals/replan", {id,revision,title:b.title,grade:b.grade,eta:Number(b.eta)});
  };
}
function progressSummary(g) {
  const p = g.progress;
  if (!p) return "";
  const changes = p.repairs.map(x => `<p><small>${fmt(x.at)} · ${esc(x.actor)} 批准替代 ${esc(x.old_task)} ${followup(x.old_task)} → ${esc(x.new_task)}</small></p>`).join("");
  const action = !owner ? "" : p.can_replan
    ? `<button class=main onclick="replacementForm('${g.id}')">核对替代任务</button>`
    : p.can_accept
      ? `<button class=main onclick="if(confirm('已逐项核查证据并确认总目标达成？此操作不会合并或发布。'))act('goals/accept',{id:'${g.id}',revision:'${p.revision}'})">确认目标达成</button>`
      : "";
  return `<p><b>${p.done}/${p.total} 已归档 · ${p.percent}%</b>　${esc(p.reason)}</p>${changes}${action}`;
}
function goalRow(g) {
  const steps = JSON.parse(g.plan || "[]");
  const actions =
    owner && ["pending", "open"].includes(g.status)
      ? `<div class=actions><button onclick="goalForm(state.evolution.goals.find(x=>x.id==='${g.id}'))">补充目标</button><button onclick="if(confirm('拒绝此目标？'))act('goals/resolve',{id:'${g.id}',action:'reject'})">拒绝</button>${g.status === "pending" ? `<button class=main onclick="if(confirm('确认按此顺序加入队尾？在线执行机可自动领取。'))act('goals/resolve',{id:'${g.id}',action:'approve'})">批准入队</button>` : ""}</div>`
      : "";
  return `<div class=row><div class=grow>${statusTag(g.progress?.state || g.status)} <small>${esc(g.project)} · ${esc(g.author)} · 创建于 ${fmt(g.created)}</small> ${g.status === "pending" || g.progress?.can_accept || g.progress?.can_replan ? "<small>待办起始时间未知</small>" : ""}<p><b>${esc(g.goal)}</b></p>${steps.length ? "<small>" + esc(g.operator) + " · 依次执行</small>" : ""}${steps.map((s, i) => `<p>${i + 1}. ${esc(s.title)} <small>${s.grade} · ${s.eta} 分钟</small> ${followup(s.task)}</p>`).join("")}${progressSummary(g)}</div>${actions}</div>`;
}
function learning(r) {
  const l = r.learning;
  return `<div class=learning><small>工作流 v${l.version} · 项目知识 ${l.knowledge.length} 条 · 附加检查 ${l.rules.length} 项</small>${l.rules.map((x) => `<p>${esc(x.text)}</p>`).join("")}${l.knowledge.map((k) => knowledgeEntry(r.id, k)).join("")}</div>`;
}

function knowledgeEntry(run, k) {
  const reviewed = k.category && Object.hasOwn(knowledgeLabels, k.category)
    && Object.hasOwn(knowledgeLabels, k.confidence);
  const classification = reviewed
    ? knowledgeLabels[k.category] + " · " + knowledgeLabels[k.confidence]
    : "分类或置信度未记录";
  const feedback = k.feedback
    ? `<small>${{ used: "已使用", wrong: "已纠错", unused: "未用到" }[k.feedback] || "已反馈"}</small>`
    : state.actor.startsWith("viewer") ? ""
      : [["used", "用到了"], ["unused", "未使用"], ["wrong", "已过时"]]
        .map(([v, label]) => `<button class=link data-run="${esc(run)}" data-entry="${esc(k.id)}"
          onclick="giveFeedback(this.dataset.run,this.dataset.entry,'${v}')">${label}</button>`).join("");
  return `<div class=knowledgeEntry>
    <div>${statusTag(k.status)} <small>${classification}</small></div>
    <p><b>${esc(k.summary)}</b></p>
    ${k.source ? `<div class=knowledgeActions><small>来源运行 <code>${esc(k.source)}</code></small>
      <button class=link aria-expanded="false" data-run="${esc(run)}" data-entry="${esc(k.id)}"
        data-source="${esc(k.source)}" onclick="toggleKnowledgeProof(this)">查看来源证据</button>
    </div><div class=knowledgeProof role=status hidden></div>` : "<small>来源运行未记录</small>"}
    ${feedback ? `<div class=knowledgeActions>${feedback}</div>` : ""}
  </div>`;
}

function citedReport(proof) {
  return `<b>${esc(proof.title)}</b>
    <p>第 ${esc(proof.n)} 份报告 · ${phaseName(proof.phase)}</p>
    <pre>${esc(proof.report)}</pre><small>SHA-256 · ${esc(proof.digest)}</small>`;
}

async function toggleKnowledgeProof(button) {
  const { run, entry, source } = button.dataset;
  const box = button.parentElement.nextElementSibling;
  const open = box.hidden;
  box.hidden = !open;
  box.replaceChildren();
  button.setAttribute("aria-expanded", String(open));
  button.textContent = open ? "收起来源证据" : "查看来源证据";
  if (!open) return;

  // A close, reopen or refresh detaches this specific request's placeholder.
  const pending = document.createTextNode("正在核对来源报告…");
  box.append(pending);
  const current = () => pending.isConnected && liveId === run && $("modal").open;
  try {
    const proof = await api(`runs/${encodeURIComponent(run)}/knowledge/${encodeURIComponent(entry)}`);
    if (!current()) return;
    if (proof.run !== run || proof.entry !== entry || proof.source !== source)
      throw Error("来源已变化，请重新打开运行详情");
    box.innerHTML = citedReport(proof);
  } catch (e) {
    if (current()) box.textContent = "无法读取来源证据 · " + e.message;
  }
}

async function giveFeedback(run, entry, feedback) {
  if (feedback === "wrong" && !confirm("此操作会暂停该知识的后续注入，继续？"))
    return;
  try {
    await api("evolution/feedback", { run, entry, feedback });
    clearTimeout(liveTimer);
    if (liveId === run) refreshRun(run);
  } catch (e) {
    alert(e.message);
  }
}
function captureLabel(item) {
  const labels = (item.signals || [item.signal]).map(esc).join(" · ");
  if (item.invalid_report) return labels + " · 报告待核验";
  return item.triage_open ? labels + " · 开放项 " + esc(item.triage_open) : labels;
}

function evolutionView() {
  const e = state.evolution,
    p = e.proposals;
  const knowledge = p.filter((x) => x.kind !== "experiment");
  const flow = p.filter((x) => x.kind === "experiment");
  const total = e.counts.reduce((a, x) => a + x.n, 0);
  const used = e.counts.find((x) => x.feedback === "used")?.n || 0;
  return (
    operatorCard() +
    `<div class=stats>${[
      ["待审核提案", p.filter((x) => x.status === "pending").length],
      ["有效知识", p.filter((x) => x.status === "active").length],
      ["已用 / 已注入", used + " / " + total],
      ["实验观察中", flow.filter((x) => x.status === "trial").length],
    ]
      .map(
        ([k, v]) =>
          `<section style="padding:16px;margin:0"><small>${k}</small><b>${v}</b></section>`,
      )
      .join("")}</div>` +
    "<div class=cols><div>" +
    group(
      "项目知识与改进",
      knowledge.map((x) => ideaRow(x)),
      "暂无项目提案",
    ) +
    group(
      "工作流实验",
      flow.map((x) => ideaRow(x)),
      "同类异常发生在两个不同运行后，协调者会提出实验",
    ) +
    "</div><div>" +
    group(
      "项目诊断 · 按累计耗时排序",
      (e.diagnostics || []).map(
        (d) =>
          `<div class=row><div class=grow><b>${esc(d.project)}</b> · ${d.runs} 次运行 · ${d.stages} 个阶段<p>修复 ${d.fixes} 轮 · 弱评审 ${d.weak} 次 · 含未验证项 ${d.not_run}/${d.stages}</p><small>决策 ${d.decisions} 次 · 待处理 ${d.pending} · 已知等待合计 ${d.wait_s} 秒 · 缺时长 ${d.unknown_waits} 次</small>${d.phases.map((x) => `<p>${phaseName(x.phase)} · ${x.total_s} 秒 <small>中位 ${x.median_s} 秒 / ${x.count} 次</small></p>`).join("")}${d.repeated.map((x) => `<p class="tag warn">${phaseName(x.phase)} · ${esc(x.signal)} · ${x.runs.length} 个运行</p>`).join("")}</div></div>`,
      ),
    ) +
    group(
      "采集的阶段信号",
      e.captures
        .slice(0, 20)
        .map(
          (x) =>
            `<div class=row><div class=grow><b>${esc(x.project)}</b> · ${phaseName(x.phase)}<br><small>${fmt(x.at)}</small><br><button class=link onclick="details('${x.run}')">${captureLabel(x)} ↗</button></div></div>`,
        ),
    ) +
    group(
      "流程版本记录",
      e.versions.map(
        (v) =>
          `<div class=row><div class=grow><b>v${v.id} · ${esc(v.project)}</b> ${statusTag(v.event)}<br><small>${fmt(v.at)}</small></div></div>`,
      ),
      "尚未应用流程变更",
    ) +
    "</div></div>"
  );
}
function goalsView() {
  return (
    issuePanel() +
    operatorCard() +
    (!state.actor.startsWith("viewer")
      ? '<button class=main style="margin-bottom:18px" onclick="goalForm()">＋ 提交目标</button>'
      : "") +
    group(
      "目标与拆解",
      state.evolution.goals.map(goalRow),
      "提交目标，等待协调 Agent 提交执行方案",
    )
  );
}
