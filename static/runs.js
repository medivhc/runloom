function reviewScorecard(x) {
  if (!["contract-review","review","re-verify","product-review"].includes(x.phase)) return "";
  const card=x.review_scores;
  if (!card || card.version!==1) return '<p class="muted">评审评分：'+(x.review_score_status==="invalid"?"格式无效，未计分":"未提交")+'</p>';
  const dimensions={goal:"目标满足度",correctness:"功能正确性",maintainability:"架构维护性",safety:"安全可靠性",performance:"性能资源",evidence:"证据充分性"};
  const basis={measured:"评审引用测量",reviewed:"评审证据判断",not_run:"未验证",not_applicable:"不适用"};
  return '<section class="notice"><b>多维评审 · 标准 v1</b><small>诊断用途，不替代实际验收及门禁'+(x.weak?' · 同模型弱评审':'')+'</small>'+
    Object.entries(dimensions).map(([key,name])=>{
      const item=card.dimensions?.[key];
      if(!item) return "";
      const score=Number.isInteger(item.score)?esc(item.score)+"/4":esc(basis[item.basis]||"未知");
      const metric=item.metric?'<br><small>'+esc(item.metric.value)+' '+esc(item.metric.unit)+' · '+esc(item.metric.source)+'</small>':"";
      return '<p><b>'+esc(name)+' · '+score+'</b> · '+esc(basis[item.basis]||"未知")+'<br>'+esc(item.evidence)+metric+(item.next?'<br><small>下一步：'+esc(item.next)+'</small>':"")+'</p>';
    }).join("")+'</section>';
}
function pipeline(r) {
  const seen = new Map(r.history.map((h) => [h.phase, h]));
  const steps = r.plan
    .filter(
      (p) =>
        !(
          p === "fix" &&
          !seen.has("fix") &&
          r.phase !== "fix" &&
          ["PASS", "APPROVED", "APPROVED_WITH_NOTES"].includes(
            seen.get("review")?.verdict,
          )
        ),
    )
    .filter(
      (p) =>
        r.grade !== "S" ||
        !["fix", "re-verify"].includes(p) ||
        seen.has("fix") ||
        r.phase === "fix" ||
        r.phase === "re-verify" ||
        !seen.has("review"),
    );
  return (
    "<div class=steps>" +
    steps
      .map((p, i) => {
        const record = seen.get(p);
        const focus =
          p === r.phase && ["running", "awaiting_decision"].includes(r.status);
        const pending = focus && r.pending.length;
        const passed = ["PASS", "APPROVED", "APPROVED_WITH_NOTES"].includes(
          record?.verdict,
        );
        const caption = pending
          ? "待复核"
          : focus
            ? r.started
              ? "执行中"
              : r.paused
                ? "已暂停"
                : "待领取"
            : record
              ? esc(record.verdict)
              : r.grade === "S" && ["fix", "re-verify"].includes(p)
                ? "按需"
                : "待执行";
        return `<div class="step ${record?.weak ? "danger" : pending ? "attention" : focus ? "current" : record ? (passed ? "success" : "attention") : ""}"><small>${String(i + 1).padStart(2, "0")}</small><b>${phaseName(p)}</b><small>${caption}</small></div>`;
      })
      .join("") +
    "</div>"
  );
}
let liveId = null,
  liveTimer,
  liveVersion;
$("modal").addEventListener("close", () => {
  if (liveId) {
    liveId = null;
    clearTimeout(liveTimer);
    $("modal").classList.remove("wide");
    load();
  }
});
function details(id) {
  if (state.actor.startsWith("viewer") && !state.viewer_reports) {
    const r = state.runs.find((r) => r.id === id);
    const rows = (r?.history || []).map(
      (h) =>
        `<p>${phaseName(h.phase)} · ${esc(h.verdict)} · ${fmt(h.at)} · ${Number(h.report_chars)} 字 ${weakTag([h])}</p>`,
    );
    return show(
      "<h3>运行摘要</h3><small>当前仅可查看摘要，报告正文未授权。</small>" +
        rows.join(""),
    );
  }
  liveId = id;
  liveVersion = null;
  $("modal").classList.add("wide");
  show(
    "<h3>运行详情 · " +
      esc(id) +
      "</h3><small id=lastUpdate>正在获取运行记录…</small><div id=runView></div>",
  );
  refreshRun(id);
}
async function refreshRun(id) {
  try {
    const r = await api("runs/" + id);
    if (id !== liveId || !$("runView")) return;
    const key = JSON.stringify(r);
    if (key !== liveVersion) {
      const target = $("runView"),
        pos = $("modal").scrollTop;
      const unfolded = new Set(
        [...target.querySelectorAll("details[open]")].map((d) => d.dataset.n),
      );
      const previous = target.querySelectorAll("details").length;
      const wait = r.pending[0];
      target.innerHTML = `<h4>${esc(r.title)}</h4><div class=flex><small>${esc(r.project)} · ${r.grade} 级 · ${esc(r.worker)}</small><span class="tag ${wait ? "warn" : ""}">${labels[r.status] || esc(r.status)}</span></div>
${pipeline(r)}${learning(r)}
${wait ? `<div class="notice warn"><b>${esc(wait.reason)}</b> · 批准后${wait.target === "done" ? "归档" : "进入" + phaseName(wait.target)}<button class=link data-id="${esc(wait.id)}" onclick="modal.close();go(3,this.dataset.id)">前往决策中心 →</button></div>` : ""}
${r.paused && r.status === "running" ? '<p class="tag warn">后续派发已暂停</p>' : ""}
<div class=rungrid><div><b>阶段报告</b><div class=timeline>${r.history.map((x, i) => `<details data-n="${i}" ${unfolded.has(String(i)) || (i >= previous && i === r.history.length - 1) ? "open" : ""}><summary><b>${phaseName(x.phase)}</b> <span class="tag ${x.weak ? "danger" : ["PASS", "APPROVED", "APPROVED_WITH_NOTES"].includes(x.verdict) ? "ok" : "warn"}">${esc(x.verdict)}</span> ${weakTag([x])}<small>${esc(x.model)} · ${fmt(x.at)} · ${Math.max(0, Math.round((Date.parse(x.at) - Date.parse(x.started)) / 1000))} 秒</small></summary><small style="overflow-wrap:anywhere">${esc(x.artifact)} · ${esc(x.signal)} · SHA-256 ${esc(x.digest)}</small>${reviewScorecard(x)}<pre>${esc(x.report)}</pre></details>`).join("") || "<small>等待首份报告</small>"}</div></div>
<div><b>执行日志</b><div class=loglines>${r.events.map((e) => `<div><small>${fmt(e.at)} · ${esc(e.actor)}</small><br>${esc(e.event)}</div>`).join("") || "暂无记录"}</div></div></div>
${owner && r.started && r.status === "running" ? `<button id=recover>确认已停机，转入恢复审批</button>` : ""}`;
      if ($("recover"))
        $("recover").onclick = () => {
          if (confirm("确认原执行已停止？此操作仅撤销领取凭证。"))
            act("recover", { id, started: r.started, confirmed: true });
        };
      $("modal").scrollTop = pos;
      liveVersion = key;
    }
    $("lastUpdate").textContent =
      "更新于 " +
      new Date().toLocaleTimeString() +
      (["done", "dropped"].includes(r.status)
        ? " · 运行已结束"
        : " · 每 3 秒刷新");
    if (["done", "dropped"].includes(r.status)) return;
  } catch (e) {
    if (id !== liveId) return;
    $("lastUpdate").textContent = "同步失败，保留上次记录 · " + e.message;
  }
  if (liveId === id) liveTimer = setTimeout(() => refreshRun(id), 3000);
}
