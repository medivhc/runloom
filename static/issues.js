function issuePanel() {
  if (!state.issues?.length) return "";
  return group("自研 · GitHub Issues", state.issues.map((x, i) => {
    const changed = x.goal && x.revision !== x.approved_revision;
    const open = x.status === "open";
    const title = !open ? "不在开放清单" : changed ? "来源已更新" : x.goal ? "已关联" : "待核对";
    const button = owner && open && (!x.goal || changed)
      ? `<button onclick="issueScope(${i})">${changed ? "核对变化" : "指定研发范围"}</button>` : "";
    return `<div class=row><div class=grow><a href="https://github.com/${esc(x.repo)}/issues/${x.number}" rel="noreferrer" target="_blank">#${x.number} · ${esc(x.title)} ↗</a><br><small>${esc(x.repo)} · ${fmt(x.updated)} · ${title} ${esc(x.goal)}</small></div>${button}</div>`;
  }));
}
function issueScope(i) {
  const x = state.issues[i];
  if (x.goal) {
    if (confirm("已核对 GitHub 上的变化，确认当前目标仍适用？此操作不会自动入队。"))
      act("issues/reconfirm", {goal:x.goal, revision:x.revision, repo:x.repo});
    return;
  }
  show(`<h3>核对 Issue #${x.number}</h3><p>外部描述仅供参考。请确认问题仍可复现，并独立填写任务范围和验收条件。提交后只生成目标，计划另行审批。</p><form id=issueForm><textarea rows=5 maxlength=850 required name=scope></textarea><button class=main>提交目标</button></form>`);
  $("issueForm").onsubmit = e => {
    e.preventDefault();
    act("issues/goal", {repo:x.repo, number:x.number, revision:x.revision, scope:new FormData(e.target).get("scope")});
  };
}
