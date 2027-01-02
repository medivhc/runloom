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
const dependencyReasons = {
  dropped: "上游已放弃",
  failed: "上游失败",
  unknown: "上游状态不明",
};
const dependencyWaits = {
  queued: "上游排队中",
  running: "上游执行中",
  blocked: "上游受阻",
  awaiting_decision: "上游待决策",
};
function dependencyProblem(status) {
  if (status === "done" || Object.hasOwn(dependencyWaits, status)) return "";
  return dependencyReasons[status === "dropped" || status === "failed" ? status : "unknown"];
}
function dependencyAlerts(brief) {
  const counts = brief.dependency_alerts;
  if (!counts) return "";
  const reasons = Object.keys(dependencyReasons);
  if (reasons.some(k => !Number.isSafeInteger(counts[k]) || counts[k] < 0)) return "";
  const total = reasons.reduce((sum, k) => sum + counts[k], 0);
  if (!total || !Number.isSafeInteger(brief.queue) || total > brief.queue) return "";
  const breakdown = reasons.filter(k => counts[k])
    .map(k => `${dependencyReasons[k]} ${counts[k]} 条`).join(" · ");
  return `<div class="dependencyAlerts">
    <b>上次巡检 · ${total} 条排队任务需核对依赖</b>
    <div>${breakdown}</div>
    <small>按直接下游任务计，含暂停项目</small><br>
    <button class=link onclick="showDependencyAlerts()">查看受影响任务 →</button>
  </div>`;
}

function showDependencyAlerts() {
  // The report only stores counts. Resolve IDs against the last full sync on demand.
  const tasks = new Map(state.tasks.map(t => [t.id, t]));
  const paused = new Set(state.projects.filter(p => p.paused).map(p => p.name));
  const items = [];
  for (const t of state.tasks) {
    if (t.status !== "queued" || !t.dep) continue;
    const parent = tasks.get(t.dep);
    const reason = dependencyProblem(parent?.status);
    if (!reason) continue;
    const upstream = parent ? `${esc(parent.project)} · ${esc(parent.title)}` : "未找到上游任务";
    items.push(`<li>
      <span class="tag warn">${reason}</span>
      ${paused.has(t.project) ? '<span class=tag>下游项目已暂停</span>' : ""}
      <div><strong>${esc(t.project)} · ${esc(t.title)}</strong> <code>${esc(t.id)}</code></div>
      <div>直接上游 · ${upstream} <code>${esc(t.dep)}</code></div>
    </li>`);
  }
  show(`<h3>受影响任务 · ${items.length}</h3>
    <small>最近同步 ${fmt(syncTime)} · 队列可能已在上次巡检后变化。</small>
    ${items.length ? `<div class="knowledgeImpact queuePreview"><ol>${items.join("")}</ol></div>`
      : "<p>最近同步的队列中未发现受影响的排队任务。</p>"}`);
}

function operatorCard() {
  const ops = state.evolution.operators;
  return panel(
    "协调 Agent",
    ops
      .map((op) => {
        const recent = Date.now() - Date.parse(op.seen) < 145000;
        const brief = JSON.parse(op.summary);
        const go = brief.go_ready === true || !!brief.go_project;
        return `<div class=row><span class=symbol>${icon(7)}</span><div class=grow><b>${esc(op.name)}</b> <span class="tag ${recent ? "ok" : "warn"}">${recent ? "巡检中" : "巡检超时"}</span><br><small>${go ? "OpenCode Go 已配置 · 失败回退规则" : "规则规划"} · 最近巡检 ${fmt(op.seen)} · 队列 ${brief.queue} · 执行中 ${brief.running} · 运行决策 ${brief.decisions} · 改进提案 ${brief.suggested}</small>
          ${dependencyAlerts(brief)}
          ${(brief.escalations || []).map((x) => `<p class="tag warn">${esc(x.project)} · ${phaseName(x.phase)} · ${esc(x.signal)} 已在 ${x.count} 个运行中出现，请人工复核</p>`).join("")}</div></div>`;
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
function knowledgeStatus(item) {
  return item.review_due
    ? '<span class="tag warn">已到期 · 待复核</span>'
    : statusTag(item.status);
}

function ideaRow(p, compact = false) {
  const proof = String(p.proof || "").split(":");
  const knowledge = p.kind === "knowledge";
  const source = knowledge && p.source
    ? `来源运行 <code>${esc(p.source)}</code>` : "来源";
  const reason = p.review_due
    ? "已超过 90 天，新任务不再使用。已有运行保留原记录。"
    : p.reason;
  const record = owner && p.status !== "pending" && p.source
    ? `<button class=link data-decision="${esc(p.id)}" onclick="showProposalDecision(this)">审批记录</button>`
    : "";
  const control =
    owner && p.status === "pending"
      ? `<button data-id="${esc(p.id)}" onclick="inspectIdea(this.dataset.id)">核查提案</button>`
      : owner && !p.review_due && ["retained", "trial", "active"].includes(p.status)
        ? `<button data-id="${esc(p.id)}" onclick="revertIdea(this.dataset.id)">${p.kind === "knowledge" ? "撤回" : "回滚"}</button>`
        : "";
  const experiment = p.kind === "experiment"
    ? `<p>${esc(p.change)}</p><small>异常运行占比　基线 ${rate(p.baseline)}（${p.baseline.length}） → 观察 ${rate(p.observed)}（${p.observed.length}/3）</small><br>${trialExclusions(p.excluded)}`
    : "";
  const classification = p.category
    ? ` · ${knowledgeLabels[p.category]} · ${knowledgeLabels[p.confidence]} · ${esc(p.reviewer)}`
    : "";
  const scope = knowledge ? " · 匹配 " + (p.scope === "*" ? "整个项目" : esc(p.scope)) : "";
  return `<div class="row${knowledge ? " knowledgeProposal" : ""}" data-proposal-row="${esc(p.id)}">
    <div class=grow>
      <span class=tag>${kinds[p.kind]}</span> ${p.task ? followup(p.task) : knowledgeStatus(p)} <small>${esc(p.project)}</small>
      <p><b>${esc(p.summary)}</b></p>${impactSummary(p)}${experiment}
      <small>${esc(p.author)} · ${proof[1] ? phaseName(proof[1]) : "来源待核查"} · ${fmt(p.created)}
        ${p.status === "pending" ? decisionWait(p.created) : ""}<br>${esc(reason)}${classification}${scope}</small>
    </div>
    <div class=actions>
      <button class=link data-proposal="${esc(p.id)}" onclick="showProposalSource(this)">${source} ↗</button>${record}${control}
    </div>
  </div>`;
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
    box.textContent = `${p.review_due ? "已到期 · 待复核。" : ""}提案引用第 ${citation[1]} 份报告 · ${phaseName(citation[2])}。报告正文未授权。`;
    return;
  }
  try {
    const result = await readProposal(p);
    if (!current()) return;
    box.innerHTML = citedReport(result);
  } catch (error) {
    if (current()) box.textContent = "无法读取来源证据 · " + error.message;
  }
}

function proposalPath(p) {
  return `runs/${encodeURIComponent(p.source)}/proposals/${encodeURIComponent(p.id)}`;
}

async function readProposal(p, reviewing = false) {
  const result = await api(proposalPath(p) + (reviewing ? "?review=1" : ""));
  if (reviewing && (!result.review || result.review.id !== p.id ||
      Object.entries(result.review).some(([field, value]) => p[field] !== value)))
    throw Error("待审提案已变化，请同步后重新核查");
  if (reviewing && result.unavailable) return result;
  if (result.source !== p.source || result.entry !== p.id ||
      `${result.n}:${result.phase}:${result.digest}` !== p.proof)
    throw Error("引用已变化，请返回提案并同步");
  return result;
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
  return `<div class=flex>
    <label>类别<select id=knowledgeType>${options(["pattern", "fact", "decision", "anti-pattern", "procedure", "question"])}</select></label>
    <label>置信度<select id=confidence aria-describedby=classificationHint>${options(["observed", "verified", "hypothesized"])}</select></label>
  </div>
  <small id=classificationHint>开放问题须选未验证假设。核对适用范围后再批准。</small>
  <p id=classificationError class="notice danger" role=alert hidden>开放问题只能作为假设记录。请将置信度改为「未验证假设」，或重新选择类别。</p>`;
}
function reviewFailure(box, error, retryRead) {
  if (!box.isConnected || !$("modal").open) return;
  const offline = error instanceof TypeError;
  const message = offline ? "无法连接服务，请检查网络并同步提案状态。" : error.message;
  box.innerHTML = `<p role=alert>${esc(message)}</p>
    <button onclick="modal.close();load()">返回并同步</button>`;
  if (offline && retryRead) {
    const alert = box.querySelector("[role=alert]");
    alert.textContent = "本次未批准。无法读取最新纠错记录。网络恢复后可重新读取，保留本次类别和置信度。";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "main";
    button.textContent = "重新读取核查资料";
    button.onclick = () => {
      if (button.isConnected && $("modal").open) retryRead();
    };
    alert.after(button);
    button.focus();
  }
}

function knowledgeVariants(variants) {
  if (!variants.length) return "";
  return `<details class="knowledgeVariants notice warn" ${variants.length <= 3 ? "open" : ""}>
    <summary>还有 ${variants.length} 条知识匹配相同标题</summary>
    <p>以下关键词仅大小写不同。批准后这些知识仍会生效，可能一起写入任务书。请核对内容是否冲突。</p>
    ${variants.map((v) => `<div><b>「${esc(v.scope)}」</b> ${esc(v.summary)}
      <br><small>条目 ${esc(v.id)} · 来源运行 ${esc(v.source)}</small></div>`).join("")}
  </details>`;
}

function selectionPreview(task) {
  if (task.selected === false)
    return '<span class="tag warn">预计不注入</span> <small>其他知识已占满 5 个名额</small>';
  if (task.selected !== true) return "";
  const lost = task.displaced;
  return '<span class="tag ok">预计注入</span>' + (lost
    ? `<div class=selectionChange>本次预计不选用「${esc(lost.summary)}」<small>（${esc(lost.id)}）</small>。该知识仍然生效。</div>`
    : "");
}

function queuePreview(impact) {
  const { matched, sample, budget_full: full } = impact;
  const due = Number.isSafeInteger(impact.due_count) && impact.due_count;
  const warning = full
    ? '<div class="notice warn" role=alert>项目的生效知识已满。请先核对是否需要撤回旧知识，再打开提案。</div>'
    : due
      ? `<div class="notice ok" role=status>本项目有 ${due} 条知识已超过 90 天，不占用名额。批准后将标为「待复核」，已有运行保留原记录。</div>`
      : "";
  if (!matched) return warning + "<p>当前队列暂无匹配任务。</p>";
  const ready = !full && sample.every((t) => typeof t.selected === "boolean");
  const subset = matched > sample.length ? `前 ${sample.length} 项中` : "";
  const forecast = ready
    ? `${subset}预计注入 ${sample.filter((t) => t.selected).length} 项`
    : matched > sample.length ? `查看前 ${sample.length} 项` : "";
  const changed = ready && sample.some((t) => !t.selected || t.displaced);
  return warning + `<details class=queuePreview ${changed ? "open" : ""}>
    <summary>当前队列匹配 ${matched} 项 <span>${forecast}</span></summary>
    <ol>${sample.map((t) => `<li>${esc(t.title)} <small>${esc(t.id)}</small>
        ${ready ? `<div>${selectionPreview(t)}</div>` : ""}</li>`).join("")}</ol>
  </details>`;
}

function knowledgeImpact(review, impact) {
  const globalScope = review.scope === "*";
  const scope = globalScope ? "整个项目" : `标题包含「${esc(review.scope)}」`;
  const prior = impact.prior;
  const change = prior
    ? `<div class="notice warn"><b>将替代原知识</b><p>${esc(prior.summary)}</p>
        <small>条目 ${esc(prior.id)} · 来源运行 ${esc(prior.source)}</small></div>`
    : globalScope ? "与其他全项目知识并存。" : "没有需要替代的同名关键词知识。";
  return `<div class=knowledgeImpact>
    <small>适用范围 · ${esc(review.project)}</small>
    <p><b>${scope}</b></p>${change}${knowledgeVariants(impact.variants)}${queuePreview(impact)}
    <small>仅预览未绑定知识的排队任务。实际以首次领取为准，重试沿用原记录。每次最多 5 条，关键词优先，同类优先选最新生效的知识。90 天后复核。</small>
  </div>`;
}

function previousUsage(data) {
  if (!data) return "<small>暂无反馈统计</small>";
  if (!data.assigned) return "<small>尚未分配给任何运行</small>";
  const warning = data.wrong
    ? '<p class="notice warn">曾被反馈有误，请核对新证据是否解决了原问题。</p>'
    : "";
  return impactSummary({kind: "knowledge", impact: data}) + warning;
}

function previousApprovals(review, previous) {
  if (!previous?.length) return "";
  return `<div class=previousApprovals>
    <b>对照历史证据</b>
    <small>同项目、同摘要，最多展示最近 3 次批准。收起旧报告后请重新确认本次核查。</small>
    ${previous.map((item) => {
      const scope = item.scope === "*" ? "整个项目" : `标题包含「${esc(item.scope)}」`;
      const changed = item.scope !== review.scope;
      return `<div class=previousApproval>
        <div>${knowledgeStatus(item)} ${changed ? '<span class="tag warn">范围不同</span>' : ""} ${scope}</div>
        <small>${fmt(item.reviewed)} 批准 · 来源运行 <code>${esc(item.source)}</code></small>
        <div class=previousUsage></div>
        <button type=button aria-expanded="false">查看旧报告</button>
        <div class=previousReport hidden>
          <div role=status></div>
          <button type=button>返回本次核查</button>
        </div>
      </div>`;
    }).join("")}
  </div>`;
}

function bindKnowledgeReview(box, report, before) {
  const category = box.querySelector("#knowledgeType");
  const confidence = box.querySelector("#confidence");
  const hint = box.querySelector("#classificationHint");
  const error = box.querySelector("#classificationError");
  const correct = box.querySelector("#correctConfidence");
  const verified = box.querySelector("#verified");
  const approve = box.querySelector("#approveIdea");
  const buttons = box.querySelectorAll(".previousApproval > button");

  function showCorrectionChanges() {
    if (!before) return;
    const counts = correctionCounts(report) || {};
    const links = box.querySelector(".correctionLinks");
    box.querySelector("#correctionNotice").textContent = correctionNotice(before, counts);
    links.replaceChildren();
    buttons.forEach((target, index) => {
      const {id, source} = report.previous[index];
      const was = before[id], now = counts[id];
      if (!Number.isInteger(now) || was === now) return;
      const link = document.createElement("button");
      link.type = "button";
      const change = Number.isInteger(was) ? `有误 ${was} → ${now}` : `新列入对照 · 有误 ${now} 次`;
      link.textContent = `定位 ${source} · ${change}`;
      link.onclick = () => focusField(target);
      links.append(link);
    });
  }

  function updateApproval() {
    const invalid = category.value === "question" && confidence.value !== "hypothesized";
    hint.hidden = invalid;
    error.hidden = correct.hidden = !invalid;
    confidence.setAttribute("aria-invalid", String(invalid));
    confidence.setAttribute("aria-describedby", invalid ? error.id : hint.id);
    verified.disabled = invalid || !!box.querySelector(".previousApproval > button[aria-expanded=true]");
    approve.disabled = verified.disabled || !verified.checked || report.impact.budget_full === true;
  }
  function resetConfirmation() {
    verified.checked = false;
    updateApproval();
  }
  function focusField(field) {
    field.focus({preventScroll: true});
    field.scrollIntoView({block: "center"});
  }
  correct.onclick = () => focusField(confidence);
  category.onchange = confidence.onchange = resetConfirmation;
  verified.onchange = updateApproval;
  updateApproval();

  function closeReports() {
    for (const button of buttons) {
      const panel = button.nextElementSibling;
      panel.hidden = true;
      panel.querySelector("[role=status]").replaceChildren();
      button.setAttribute("aria-expanded", "false");
      button.textContent = "查看旧报告";
    }
    resetConfirmation();
  }
  buttons.forEach((button, index) => {
    const panel = button.nextElementSibling;
    const content = panel.querySelector("[role=status]");
    const usage = button.parentElement.querySelector(".previousUsage");
    usage.innerHTML = previousUsage(report.previous_usage?.[report.previous[index].id]);
    panel.querySelector("button").onclick = () => {
      closeReports();
      focusField(verified.disabled ? confidence : verified);
    };
    button.onclick = async () => {
      const open = button.getAttribute("aria-expanded") !== "true";
      closeReports();
      if (!open) return;
      const ref = report.previous[index];
      button.setAttribute("aria-expanded", "true");
      updateApproval();
      button.textContent = "收起旧报告";
      panel.hidden = false;
      const loading = document.createTextNode("正在核对旧报告…");
      content.append(loading);
      const current = () => loading.isConnected && $("modal").open;
      try {
        const path = proposalPath(report.review) + "?review=1&compare=" + encodeURIComponent(ref.id);
        const result = await api(path);
        if (!current()) return;
        const proof = result.evidence;
        if (Object.keys(report.review).some((k) => result.review?.[k] !== report.review[k]) ||
            Object.keys(ref).some((k) => result.previous?.[k] !== ref[k]) ||
            proof?.entry !== ref.id || proof.source !== ref.source ||
            `${proof.n}:${proof.phase}:${proof.digest}` !== ref.proof)
          throw Error("提案或历史引用已变化，请同步后重新核查");
        if (report.previous_usage) report.previous_usage[ref.id] = result.usage;
        usage.innerHTML = previousUsage(result.usage);
        showCorrectionChanges();
        content.innerHTML = citedReport(proof);
      } catch (error) {
        if (current()) content.textContent = "无法核对旧报告 · " + error.message;
      }
    };
  });
  showCorrectionChanges();
}

function correctionCounts(report) {
  if (!report?.previous_usage) return;
  return Object.fromEntries(report.previous.map(({id}) => [id, report.previous_usage[id]?.wrong]));
}

function correctionNotice(before, after) {
  const ids = Object.keys(before);
  const current = Object.keys(after);
  const added = current.filter((id) => !Object.hasOwn(before, id)).length;
  const removed = ids.filter((id) => !Object.hasOwn(after, id)).length;
  if (added || removed) {
    const changes = [];
    if (added) changes.push(`新列入 ${added} 条`);
    if (removed) changes.push(`移出 ${removed} 条`);
    const changed = current.filter((id) => Object.hasOwn(before, id) && before[id] !== after[id]).length;
    if (changed) changes.push(`另有 ${changed} 条的纠错次数有变化`);
    if (!current.length) changes.push("暂无可对照的历史知识");
    return `本次未批准。对照列表${changes.join("，")}。请重新核查并确认。`;
  }
  const total = (counts) => ids.reduce((n, id) => n + counts[id], 0);
  return `本次未批准。历史知识的有误反馈从 ${total(before)} 次变为 ${total(after)} 次，请重新核查并确认。`;
}

function inspectProposal(id) {
  const p = state.evolution?.proposals.find((x) => x.id === id);
  if (!owner || p?.status !== "pending") {
    alert("待审提案已变化，请刷新后重新核对");
    return;
  }
  go(8);
  if (!document.querySelector(`[data-proposal-row="${CSS.escape(id)}"]`)) {
    alert("提案尚未出现在当前列表，请刷新后重新核对");
    return;
  }
  inspectIdea(id);
}
function inspectGoal(id, revision) {
  const g = state.evolution?.goals.find((x) => x.id === id);
  if (!g || g.status !== "pending") {
    alert("目标已离开待办阶段，请刷新后重新核对");
    return;
  }
  if (revision && String(g.revision ?? g.id) !== String(revision)) {
    alert("目标版本已变化，请刷新后重新核对");
    return;
  }
  go(9);
  const row = document.querySelector(`[data-goal-row="${CSS.escape(id)}"]`);
  if (!row) {
    alert("目标尚未出现在当前列表，请刷新后重新核对");
    return;
  }
  row.scrollIntoView({ block: "center" });
  row.querySelector("button")?.focus();
}
function inspectIdea(id) {
  const p = state.evolution.proposals.find((x) => x.id === id);
  if (!owner || p?.status !== "pending") return;
  show(`<h3>核查${kinds[p.kind]}</h3><b>${esc(p.summary)}</b>
    <div id=proposalReview></div>`);
  return loadReview($("proposalReview"), p);
}

async function loadReview(box, p, retry = null) {
  // After a conflict p is the original review snapshot, not a refreshed list row.
  function checkPending() {
    if (!retry) return;
    const row = state.evolution?.proposals.find((x) => x.id === p.id);
    if (!owner || state.actor !== retry.actor || row?.status !== "pending" ||
        Object.entries(p).some(([key, value]) => row[key] !== value))
      throw Error("待审提案已变化，请同步后重新核查");
  }
  box.innerHTML = '<p role=status>正在核对提案与来源报告…</p>';
  let report;
  try {
    if (!p.source) throw Error("来源引用不完整，无法核查");
    checkPending();
    report = await readProposal(p, true);
    checkPending();
  } catch (error) {
    return reviewFailure(box, error, retry && (() => loadReview(box, p, retry)));
  }
  if (!box.isConnected || !$("modal").open) return;
  if (report.unavailable) {
    box.innerHTML = `<p><small>${esc(p.project)} · 来源运行 ${esc(p.source)}</small></p>
      <div class="notice warn" role=alert><b>无法核实来源证据</b>
        <p>${esc(report.unavailable)}。暂不能批准。可先同步数据，或拒绝这份提案以释放待审名额。</p></div>
      <div class=flex><button onclick="modal.close();load()">返回并同步</button>
      <button id=rejectUnavailable>拒绝此提案</button></div>`;
    $("rejectUnavailable").onclick = () => submitReview(box, report.review, "reject", null, true);
    return;
  }
  if (p.kind === "knowledge" && !Array.isArray(report.impact?.variants))
    return reviewFailure(box, Error("未取得知识适用范围，请同步后重新核查"));
  const effect =
    p.kind === "task"
      ? "<p>批准后在当前项目队尾添加 M 级改进任务，预计 60 分钟。</p>"
      : p.kind === "experiment"
        ? "<p>" + esc(p.change) +
          " 限本项目 S 级，至少 2 个基线样本，观察 3 个新运行。异常比例未降低或出现放弃时回滚。风险是增加上下文成本。</p>"
        : knowledgeImpact(report.review, report.impact);
  box.innerHTML = `${effect}${classify(p)}
    <p><small>${report.previous?.length ? "本次提案 · " : ""}${esc(p.project)} · 来源运行 ${esc(p.source)}</small></p>
    ${citedReport(report)}
    ${retry ? '<p class="notice warn" role=alert tabindex="-1" id=correctionNotice></p><div class=correctionLinks></div>' : ""}
    ${previousApprovals(report.review, report.previous)}
    ${p.kind === "knowledge" ? '<button type=button id=correctConfidence hidden>返回修改置信度</button>' : ""}
    <p><label><input type=checkbox id=verified style="width:auto"> 已独立核对原始证据、隐私及变更范围</label></p>
    <div class=flex><button id=rejectIdea>拒绝</button>
    <button id=approveIdea class=main>批准${kinds[p.kind]}</button></div>`;
  if (retry) {
    $("knowledgeType").value = retry.category;
    $("confidence").value = retry.confidence;
  }
  if (p.kind === "knowledge") bindKnowledgeReview(box, report, retry?.counts);
  if (retry) {
    const notice = $("correctionNotice");
    notice.focus({preventScroll: true});
    notice.scrollIntoView({block: "start"});
  }
  $("approveIdea").onclick = () => submitReview(box, report.review, "approve", report);
  $("rejectIdea").onclick = () => submitReview(box, report.review, "reject");
}

function uncertainReview(box, review, actor) {
  if (!box.isConnected || !$("modal").open) return;
  box.innerHTML = `<p role=alert>未收到提交结果。请先核实或同步提案状态，避免重复提交。</p>
    <small>提案 <code>${esc(review.id)}</code> · 来源运行 <code>${esc(review.source)}</code></small>
    <p role=status></p>
    <div class=flex><button class=main type=button>核实提案状态</button>
    <button onclick="modal.close();load()">返回并同步</button></div>`;
  bindStatusLookup(box, review, actor).focus();
}

function showProposalDecision(button) {
  const p = state.evolution.proposals.find((item) => item.id === button.dataset.decision);
  if (!owner || !p?.source || p.status === "pending") return;
  show(`<h3>审批记录</h3><b>${esc(p.summary)}</b>
    <div id=proposalDecision>
      <small>提案 <code>${esc(p.id)}</code> · 来源运行 <code>${esc(p.source)}</code></small>
      <p role=status></p>
      <div class=flex><button class=main type=button>重新核实</button>
      <button onclick="modal.close()">返回提案</button></div>
    </div>`);
  bindStatusLookup($("proposalDecision"), p, state.actor).click();
}

function followupSummary(item, expectedId) {
  if (!item || (expectedId && expectedId !== item.id) || !Object.hasOwn(labels, item.status))
    return '<p class="notice warn">无法核实关联的改进任务，请返回并同步。</p>';
  let label = labels[item.status];
  if (item.status === "queued") label = item.run ? "重新排队" : "等待领取";
  if (item.status === "running" && !item.claimed) label = "等待领取下一阶段";
  const active = item.status === "running" && item.claimed;
  const stage = ["done", "dropped"].includes(item.status) ? "" : `<br>阶段　${phaseName(item.phase)}`;
  const worker = item.worker
    ? `<br>${active ? "执行机" : "最近执行机"}　${esc(item.worker)}` : "";
  const decision = item.status !== "awaiting_decision" ? "" : item.pending_id
    ? '<br><button type=button class=link data-followup-decision>前往决策中心 →</button>'
    : "<br>无法核实唯一待决策项，请重新核实。";
  const run = item.run
    ? `${stage}${worker}<br>
       <button type=button class=link data-followup-run="${esc(item.run)}">查看运行 ${esc(item.run)} ↗</button>`
    : "";
  return `<div class=learning><b>改进任务</b> <span class=tag>${label}</span>
    <br>任务编号　<code>${esc(item.id)}</code>${run}${decision}</div>`;
}

function decisionSummary(data, expectedId) {
  const tag = data.review_due ? '<span class="tag warn">已到期 · 待复核</span>' : statusTag(data.status);
  const decision = data.decision;
  const action = data.status === "rejected" ? "reject" : "approve";
  const verified = decision?.action === action && decision.actor && Number.isFinite(Date.parse(decision.at));
  const record = verified
    ? `原审批结果　${action === "approve" ? "批准" : "拒绝"}<br>审批人　${esc(decision.actor)}
       <br>审批时间　${fmt(decision.at)}`
    : "无法核实原审批记录。";
  if (data.review.kind === "task" && data.status === "queued")
    return `提案处理　${tag}${followupSummary(data.followup, expectedId)}${record}`;
  return `当前状态　${tag}<br><br>${record}`;
}

function matchesProposal(data, review, actor) {
  // A decision changes updated. Bind to the original proposal, citation and identity.
  const fields = ["id", "source", "proof", "kind", "project", "summary", "scope", "rule", "author"];
  return data.actor === actor && data.review && fields.every(key => data.review[key] === review[key]);
}

function matchesPending(data, target) {
  const task = data.followup, item = data.decision_page?.item;
  return data.status === "queued" && task?.status === "awaiting_decision" &&
    task.id === target.id && task.run === target.run && task.pending_id === target.pending_id &&
    item?.id === target.pending_id && item.run === target.run;
}

function bindStatusLookup(box, review, actor) {
  const lookup = box.querySelector("button.main");
  const result = box.querySelector("[role=status]");
  function current() {
    if (!lookup.isConnected || !$("modal").open) return false;
    if (owner && state.actor === actor) return true;
    reviewFailure(box, Error("当前身份已变化，请返回并同步。"));
    return false;
  }
  lookup.onclick = () => checkStatus();
  async function checkStatus(target) {
    if (!current() || lookup.disabled) return;
    lookup.disabled = true;
    result.textContent = "正在核实当前状态…";
    try {
      const original = state;
      const path = `runs/${encodeURIComponent(review.source)}/proposal-status/${encodeURIComponent(review.id)}`
        + (target ? "?pending=" + encodeURIComponent(target.pending_id) : "");
      const data = await api(path);
      if (!current()) return;
      if (!matchesProposal(data, review, actor)) {
        result.textContent = "无法核实原提案，身份或提案内容已变化。请返回并同步。";
        return;
      }
      const allowed = {
        knowledge: ["active", "stale", "retired", "superseded"],
        task: ["queued"],
        experiment: ["trial", "retained", "reverted"],
      };
      const warning = box.querySelector("[role=alert]");
      if (warning) warning.hidden = true;
      if (data.status === "pending") {
        result.textContent = "当前仍待审核。原请求可能还在处理，请稍后再核实。";
      } else if (data.status === "rejected" || allowed[review.kind]?.includes(data.status)) {
        const item = data.followup;
        if (target) {
          if (state !== original || !matchesPending(data, target)) {
            result.textContent = "待决策项已变化或无法核实，请重新核实。";
            return;
          }
          $("modal").close();
          go(3, target.pending_id, { path, actor, review, target, data });
          return;
        }
        result.innerHTML = decisionSummary(data, review.task);
        const jump = result.querySelector("[data-followup-decision]");
        if (jump) jump.onclick = () => {
          if (jump.isConnected && current()) checkStatus(item);
        };
        const openRun = result.querySelector("[data-followup-run]");
        if (openRun) openRun.onclick = () => {
          if (openRun.isConnected && current()) details(openRun.dataset.followupRun);
        };
      } else {
        result.textContent = "无法核实当前状态，请返回并同步。";
      }
    } catch {
      if (current()) result.textContent = "暂时无法核实，请稍后再试或返回并同步。";
    } finally {
      if (current()) lookup.disabled = false;
    }
  }
  return lookup;
}

async function submitReview(box, review, action, report, unavailable = false) {
  const actor = state.actor;
  const impact = report?.impact;
  const reviewedCorrections = correctionCounts(report);
  if (action === "approve" && !$("verified").checked)
    return alert("请先完成证据核查");
  if (action === "reject" && !confirm(unavailable
    ? "当前无法核实来源证据。确认拒绝这份提案？此操作会记录拒绝原因。"
    : "确认拒绝提案？")) return;
  for (const control of box.querySelectorAll("button, select, #verified")) control.disabled = true;
  try {
    await api("evolution/resolve", {
      id: review.id, action, review, reject_unavailable: unavailable,
      replace: impact?.prior?.id, reviewed_replacement: impact?.prior,
      reviewed_variants: impact?.variants,
      reviewed_corrections: reviewedCorrections,
      category: $("knowledgeType")?.value,
      confidence: $("confidence")?.value,
      verified: action === "approve",
    });
    if (box.isConnected && $("modal").open) {
      $("modal").close();
      await load();
    }
  } catch (error) {
    if (error.conflict === "knowledge-corrections" && review.kind === "knowledge" &&
        action === "approve" && box.isConnected && $("modal").open) {
      return loadReview(box, review, {
        actor,
        counts: reviewedCorrections || {},
        category: box.querySelector("#knowledgeType").value,
        confidence: box.querySelector("#confidence").value,
      });
    }
    if (error instanceof TypeError || error instanceof SyntaxError)
      return uncertainReview(box, review, actor);
    reviewFailure(box, error);
  }
}

function revertIdea(id) {
  if (confirm("确认停止应用此项改进？"))
    act("evolution/resolve", { id, action: "revert" });
}
function goalForm(g) {
  const project = g?.project || state.projects[0]?.name || state.web_policy.project;
  const preset = state.projects.find((x) => x.name === project);
  const goDefault = g ? !!g.external : !!preset?.go_plan;
  show(
    `<h3>${g ? "补充目标" : "交给协调 Agent"}</h3><form id=goalform>项目标识<input name=project required maxlength=80 ${g ? "readonly" : ""} value="${esc(project)}">目标和验收标准<textarea name=goal required maxlength=1000 rows=5 placeholder="例如：先补充倒计时边界回归测试；然后核对移动端倒计时文案">${esc(g?.goal)}</textarea>${owner ? `<label><input type=checkbox id=external style="width:auto" ${goDefault ? "checked" : ""}> 允许将本次公开目标发给 OpenCode Go 规划（可能用于训练，未配置或失败时回退到规则）</label>` : ""}<p class=muted>协调者按明确步骤拆分和估时；项目开启默认 OpenCode Go 规划时，提交后默认发给模型，未配置或失败回退到规则。通常 1 分钟内提交草案，负责人批准后才会入队。请勿填写凭据。</p><button class=main>提交目标</button></form>`,
  );
  const form = $("goalform");
  if (owner && !g)
    form.elements.project.addEventListener("input", () => {
      const item = state.projects.find((x) => x.name === form.elements.project.value.trim());
      $("external").checked = !!item?.go_plan;
    });
  form.onsubmit = (e) => {
    e.preventDefault();
    const b = Object.fromEntries(new FormData(e.target));
    const box = $("external");
    if (box) b.external = box.checked;
    else delete b.external;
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
  return `<div class=row data-goal-row="${esc(g.id)}" data-goal-version="${esc(g.revision ?? g.id)}"><div class=grow>${statusTag(g.progress?.state || g.status)} <small>${esc(g.project)} · ${esc(g.author)} · 创建于 ${fmt(g.created)}</small> ${g.external ? "<small>外部规划已授权</small>" : ""} ${g.status === "pending" || g.progress?.can_accept || g.progress?.can_replan ? "<small>待办起始时间未知</small>" : ""}<p><b>${esc(g.goal)}</b></p>${steps.length ? "<small>" + esc(g.operator) + " · 依次执行</small>" : ""}${steps.map((s, i) => `<p>${i + 1}. ${esc(s.title)} <small>${s.grade} · ${s.eta} 分钟</small> ${followup(s.task)}</p>`).join("")}${progressSummary(g)}</div>${actions}</div>`;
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
    <div>${knowledgeStatus(k)} <small>${classification}</small></div>
    <p><b>${esc(k.summary)}</b></p>
    ${k.source ? `<div class=knowledgeActions><small>来源运行 <code>${esc(k.source)}</code></small>
      <button class=link aria-expanded="false" data-run="${esc(run)}" data-entry="${esc(k.id)}"
        data-source="${esc(k.source)}" onclick="toggleKnowledgeProof(this)">查看来源证据</button>
    </div><div class=knowledgeProof role=status hidden></div>` : "<small>来源运行未记录</small>"}
    ${feedback ? `<div class=knowledgeActions>${feedback}</div>` : ""}
  </div>`;
}

function citedReport(proof) {
  const expiry = proof.review_due
    ? '<p class="notice warn">已到期 · 待复核。新任务不再使用这条知识，以下为原始证据。</p>'
    : "";
  return `${expiry}<b>${esc(proof.title)}</b>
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
      ["有效知识", p.filter((x) => x.kind === "knowledge" && x.status === "active" && !x.review_due).length],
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
