function show(html) {
  $("modal").innerHTML =
    '<button style="float:right" onclick="modal.close()">关闭</button>' + html;
  $("modal").showModal();
}
function projects() {
  const add = owner
    ? '<button class=main onclick="editProject()">＋ 添加项目</button>'
    : "";
  return (
    '<div class=flex style="margin-bottom:16px"><b>派发配置 · ' +
    state.projects.length +
    "</b>" +
    add +
    "</div>" +
    state.projects
      .map((p, i) => {
        const items = state.tasks.filter((t) => t.project === p.name);
        const agents = state.agents.filter(
          (a) =>
            a.projects.includes(p.name) && (!p.worker || p.worker === a.name),
        );
        return `<section><div class=row><span class=symbol>${icon(6)}</span><div class=grow><strong>${esc(p.name)}</strong> <span class="tag ${p.paused ? "warn" : ""}">${p.paused ? "已暂停" : "允许派发"}</span><br><small>${workerLabel(p.worker || "任意匹配执行机")} · ${agents.filter((a) => a.online && !a.paused).length} 台在线且未暂停 · ${items.length} 项任务</small></div>${owner ? `<button onclick="editProject(${i})">派发设置</button>` : ""}</div>${items.map((t) => row(t)).join("")}</section>`;
      })
      .join("") +
    panel("最近一次 Web 回归", projectCheck(), 5, "查看来源")
  );
}
function editProject(i) {
  const p = state.projects[i] || { name: "", version: 0 };
  show(
    `<h3>${p.name ? "派发设置" : "添加项目"}</h3><form id=projectForm>项目标识<input name=name required maxlength=80 ${p.name ? "readonly" : ""} value="${esc(p.name)}">执行机<select name=worker><option value="">任意匹配执行机</option>${state.agents.map((a) => `<option value="${workerValue(a.name)}" ${p.worker === a.name ? "selected" : ""}>${workerLabel(a.name)} · ${agentStatus(a)}</option>`).join("")}</select>派发状态<select name=paused><option value=no>允许派发</option><option value=yes ${p.paused ? "selected" : ""}>暂停新阶段</option></select><p class=muted>项目标识必须与执行机本地配置一致。暂停不会中断在途任务。运行结束前不能改派给其他执行机。</p><button class=main>保存设置</button></form>`,
  );
  $("projectForm").onsubmit = (e) => {
    e.preventDefault();
    const b = Object.fromEntries(new FormData(e.target));
    if (!p.name && state.projects.some((x) => x.name === b.name.trim()))
      return alert("项目已存在，请使用派发设置");
    act("projects/save", {
      name: b.name.trim(),
      worker: b.worker ? JSON.parse(b.worker) : null,
      paused: b.paused === "yes",
      version: p.version,
    });
  };
}
