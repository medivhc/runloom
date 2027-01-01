async function createTask() {
  let options = state;
  if (state.history_page || state.run_page || state.audit_page || state.decision_page) {
    try {
      // Selecting a dependency must still offer all historical tasks.
      options = await api("state");
    } catch (e) {
      alert("读取前置任务失败 · " + e.message);
      return;
    }
  }
  show(
    `<h3>新建任务</h3><form id=newtask>目标与验收标准<textarea name=title required rows=4 maxlength=2000></textarea>项目标识<input name=project list=projectOptions value="${esc(options.projects[0]?.name || options.web_policy.project)}" required><datalist id=projectOptions>${options.projects.map((p) => `<option value="${esc(p.name)}"></option>`).join("")}</datalist>级别<select name=grade><option>S</option><option selected>M</option><option>L</option></select>预计分钟<input name=eta type=number min=1 max=43200 value=60 required>前置任务<select name=dep><option value="">无</option>${options.tasks.map((t) => `<option value="${esc(t.id)}">${esc(t.title)}</option>`).join("")}</select><button class=main>加入队列</button></form>`,
  );
  $("newtask").onsubmit = (e) => {
    e.preventDefault();
    let b = Object.fromEntries(new FormData(e.target));
    b.eta = +b.eta;
    act("tasks", b);
  };
}
if (token) load();
setInterval(() => {
  if (state && !runBusy && !drag && !$("modal").open) load(true);
}, 10000);
