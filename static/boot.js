async function createTask() {
  let taskOptions = state.tasks;
  if (state.history_page) {
    try {
      // Selecting a dependency must still offer all historical tasks.
      taskOptions = (await api("state")).tasks;
    } catch (e) {
      alert("读取前置任务失败 · " + e.message);
      return;
    }
  }
  show(
    `<h3>新建任务</h3><form id=newtask>目标与验收标准<textarea name=title required rows=4 maxlength=2000></textarea>项目标识<input name=project list=projectOptions value="${esc(state.projects[0]?.name || state.web_policy.project)}" required><datalist id=projectOptions>${state.projects.map((p) => `<option value="${esc(p.name)}"></option>`).join("")}</datalist>级别<select name=grade><option>S</option><option selected>M</option><option>L</option></select>预计分钟<input name=eta type=number min=1 max=43200 value=60 required>前置任务<select name=dep><option value="">无</option>${taskOptions.map((t) => `<option value="${esc(t.id)}">${esc(t.title)}</option>`).join("")}</select><button class=main>加入队列</button></form>`,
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
  if (state && !drag && !$("modal").open) load();
}, 10000);
