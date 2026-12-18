const $ = s => document.querySelector(s);
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;" }[c]));

let projects = [], listeners = [], scanResults = [], pending = {};
let logId = null, logTimer = null, toastTimer = null, activeGroup = null;
const highlightId = new URLSearchParams(location.search).get("id") || "";
let didFocusProject = false;

async function api(url, body){
  const opt = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-AIHub": "1" }, body: JSON.stringify(body)
  };
  const res = await fetch(url, opt);
  return await res.json();
}

function fmtUptime(sec){
  sec = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (h) return h + "小时" + m + "分";
  if (m) return m + "分" + s + "秒";
  return s + "秒";
}

function toast(msg){
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
}

const refresh = makeRefresh(collectPage, () => projects.some(p => p.running) ? 4000 : 15000);

async function collectPage(){
  try{
    const data = await api("/api/projects");
    projects = data.projects || [];
    projects.sort((a, b) => (a.group || "").localeCompare(b.group || ""));
    listeners = data.listeners || [];
    render();
    if (diag.id && !$("#diag").hidden){
      const fresh = projects.find(x => x.id === diag.id);
      if (fresh){
        diag.project = fresh;
        renderDiagHead();
        renderDiagCtx();
      }
    }
  }catch(err){
    $("#summary").textContent = "服务未连接";
  }
}

function renderGroups(){
  const counts = new Map();
  for (const p of projects){
    const k = p.group || "";
    counts.set(k, (counts.get(k) || 0) + 1);
  }
  if (activeGroup !== null && !counts.has(activeGroup)) activeGroup = null;
  const row = (key, label, n) =>
    '<div class="row ' + (activeGroup === key ? "on" : "") + '" data-g="' +
      (key === null ? "__all__" : key === "" ? "__none__" : esc(key)) + '" title="' + esc(label) + ' · ' + n + '">' +
      '<span class="dot ' + (activeGroup === key ? "on" : "") + '"></span>' +
      '<span class="n">' + esc(label) + '</span><span class="m">' + n + '</span></div>';
  const html = row(null, "全部", projects.length) +
    [...counts.entries()].map(([k, n]) => row(k, k || "未分组", n)).join("");
  const el = $("#groups");
  el.innerHTML = html;
  el.querySelectorAll("[data-g]").forEach(r => r.onclick = () => {
    const v = r.dataset.g;
    activeGroup = v === "__all__" ? null : v === "__none__" ? "" : v;
    render();
  });
}

function render(){
  const running = projects.filter(p => p.running).length;
  $("#summary").textContent = projects.length
    ? projects.length + " 个项目 · " + running + " 个运行中"
    : "暂无项目";
  $("#empty").hidden = projects.length > 0;
  renderGroups();
  const list = activeGroup === null ? projects : projects.filter(p => (p.group || "") === activeGroup);
  const sections = [];
  for (const p of list){
    const key = p.group || ("#" + p.id);
    let sec = sections[sections.length - 1];
    if (!sec || sec.key !== key){
      sec = { key, items: [] };
      sections.push(sec);
    }
    sec.items.push(p);
  }
  $("#grid").innerHTML = sections.map(sec =>
    '<div class="group-grid">' + sec.items.map(card).join("") + "</div>"
  ).join("");
  bindCards();
  if (!didFocusProject && highlightId){
    const focusEl = $("#grid .card.focused");
    if (focusEl){ didFocusProject = true; focusEl.scrollIntoView({ block:"center" }); }
  }
  renderPorts();
}

function envLine(env){
  const issues = (env && env.issues) || [];
  if (!issues.length) return "";
  return '<div class="env-warn" title="' + esc(issues.join("；")) + '">⚠ ' + esc(issues[0]) +
    (issues.length > 1 ? "（共 " + issues.length + " 项）" : "") + "</div>";
}

function envFixCard(env, p){
  const issues = (env && env.issues) || [];
  if (!issues.length) return "";
  if (env && env.ignored){
    return '<div class="env-ignored">环境提示已忽略 ' +
      '<button class="task-link" data-act="env-restore" data-id="' + esc(p.id) + '">恢复</button></div>';
  }
  const fixes = (env && env.fixes) || [];
  const head = '<div class="env-fix">' +
    '<div class="env-fix-head">⚠ ' + esc(issues[0]) +
      (issues.length > 1 ? '<span class="env-fix-more">（共 ' + issues.length + ' 项）</span>' : "") +
    "</div>";
  if (!fixes.length) return head + "</div>";
  const rows = fixes.map((f, i) => {
    const detected = f.detected
      ? '<div class="env-detected">🔍 检测到本机已装 <b>' + esc(f.detected) + '</b></div>'
      : '<div class="env-detected muted-detect">🔍 未检测到版本管理工具，可选下方方式</div>';
    const opts = (f.options || []).map((o, j) =>
      '<label class="env-opt' + (o.recommended ? " rec" : "") + '" data-fix="' + i + '" data-opt="' + j + '">' +
        '<input type="radio" name="envfix-' + esc(p.id) + '-' + i + '"' +
          (o.recommended ? " checked" : "") +
          ' data-act="env-opt" data-fix="' + i + '" data-opt="' + j + '">' +
        '<span class="env-opt-name">' + esc(o.tool) +
          (o.available ? ' <span class="tag">已装</span>' : ' <span class="tag">未装</span>') +
          (o.recommended ? ' <span class="tag warn">推荐</span>' : "") +
        "</span>" +
        '<code class="env-opt-cmd">' + esc(o.command) + "</code>" +
        '<span class="env-opt-note">' + esc(o.note) + "</span>" +
      "</label>").join("");
    const best = (f.options || []).find(o => o.recommended) || {};
    return '<div class="env-fix-row">' +
        '<div class="env-fix-info"><span class="tag warn">' + esc(f.label) + " " + esc(f.version) + "</span></div>" +
        detected +
        '<div class="env-opts">' + opts + "</div>" +
        '<code class="env-fix-cmd" data-cmd-for="' + i + '">' + esc(best.command || f.command) + "</code>" +
        '<div class="env-fix-btns">' +
          '<button class="btn subtle" data-act="env-copy" data-id="' + esc(p.id) +
            '" data-fix="' + i + '">复制命令</button>' +
          '<button class="btn subtle" data-act="env-bind" data-id="' + esc(p.id) +
            '" data-fix="' + i + '" title="只记录所选方式，不执行命令">记住选择</button>' +
          '<button class="btn subtle primary" data-act="env-auto" data-id="' + esc(p.id) +
            '" data-fix="' + i + '" title="自动执行安装命令并绑定项目">自动安装</button>' +
        "</div>" +
      "</div>";
  }).join("");
  return head + rows +
    '<div class="env-fix-foot">' +
      '<button class="btn subtle" data-act="env-recheck" data-id="' + esc(p.id) + '">重新检测</button>' +
      '<button class="btn subtle" data-act="env-ignore" data-id="' + esc(p.id) + '">忽略</button>' +
    "</div></div>";
}

function envBadges(env){
  const req = (env && env.requirements) || {};
  const labels = { node: "Node", java: "JDK", go: "Go", rust: "Rust", python: "Python" };
  const out = [];
  ["node", "java", "go", "rust", "python"].forEach(k => {
    const spec = req[k] && req[k].spec;
    if (spec) out.push('<span class="chip muted" title="项目声明的 ' + labels[k] + ' 版本">' +
      labels[k] + " " + esc(spec) + "</span>");
  });
  return out.length ? '<div class="env-badges">' + out.join("") + "</div>" : "";
}

function card(p){
  const linkFor = n => (p.portUrls && p.portUrls[String(n)]) || ("http://localhost:" + n);
  const baseUrl = p.ports.length ? linkFor(p.ports[0]) : "";
  const ports = p.ports.length
    ? p.ports.map(n => '<a class="chip port" href="' + linkFor(n) + '" target="_blank" rel="noreferrer">:' + n + "</a>").join("")
    : (p.port
        ? '<span class="chip muted" title="配置端口（未运行）">:' + p.port + "</span>"
        : '<span class="chip muted">未检测到端口</span>');
  const status = p.starting ? "启动中…" : (p.running ? (p.managed ? "运行中" : "外部运行") : "已停止");
  const statusCls = p.starting ? "warn" : (p.running ? "ok" : "off");
  const meta = [];
  if (p.pids.length) meta.push("PID " + p.pids.join(","));
  if (p.uptime) meta.push(fmtUptime(p.uptime));
  if (p.running) meta.push("CPU " + p.cpu + "%");
  if (p.running && p.mem) meta.push(p.mem + "MB");
  if (p.commit) meta.push("commit " + p.commit);

  let actions;
  if (p.running){
    actions = (p.managed ?
      '<button class="btn" data-act="stop" data-id="' + p.id + '">停止</button>' +
      '<button class="btn" data-act="restart" data-id="' + p.id + '">重启</button>' : "") +
      (baseUrl ? '<button class="btn" data-act="open" data-url="' + baseUrl + '">打开</button>' : "") +
      (baseUrl && p.admin
        ? '<button class="btn" data-act="open" data-url="' + baseUrl + esc(p.admin) + '">后台</button>'
        : "");
  }else{
    actions = '<button class="btn primary" data-act="start" data-id="' + p.id + '"' +
      (pending[p.id] ? " disabled" : "") + ">" + (pending[p.id] ? "启动中…" : "启动") + "</button>";
  }

  return '<article class="card ' + (p.running ? "live" : "") +
    (highlightId && p.id === highlightId ? " focused" : "") + '">' +
    '<div class="card-top">' +
      '<span class="dot ' + (p.running ? "on" : "") + '"></span>' +
      '<div class="names">' +
        '<div class="name">' +
          (p.group ? '<span class="group">' + esc(p.group) + '</span>' : "") +
          esc(p.name) + (p.type ? "<em>" + esc(p.type) + "</em>" : "") +
        "</div>" +
        '<div class="status ' + statusCls + '">' + status + "</div>" +
        '<a class="task-link" href="/resources?project=' + encodeURIComponent(p.id) + '">关联</a> ' +
        '<button class="task-link" data-act="diag" data-id="' + p.id + '">诊断 →</button>' +
      "</div>" +
      '<div class="ports">' + ports + "</div>" +
    "</div>" +
    '<div class="path" title="' + esc(p.path) + '">' + esc(p.path) + "</div>" +
    '<div class="cmd"><span>启动命令</span><code title="' + esc(p.start || "") + '">' +
      esc(p.start || "未配置") + "</code></div>" +
    envBadges(p.env) +
    envFixCard(p.env, p) +
    (p.envBroken ? '<div class="env-warn">⚠ ' + esc(p.envBroken) + "</div>" : "") +
    (meta.length ? '<div class="meta">' + meta.map(x => "<span>" + esc(x) + "</span>").join("") + "</div>" : "") +
    '<div class="card-actions">' +
      '<div class="acts">' + actions + "</div>" +
      '<div class="more">' +
        '<button class="btn subtle" data-act="log" data-id="' + p.id + '">日志</button>' +
        (p.source ? '<button class="btn subtle" data-act="update" data-id="' + p.id + '">更新</button>' : "") +
        (p.envBroken ? '<button class="btn subtle" data-act="prepare" data-id="' + p.id + '">修复环境</button>' : "") +
        '<button class="btn subtle" data-act="edit" data-id="' + p.id + '">编辑</button>' +
        '<button class="btn subtle danger" data-act="del" data-id="' + p.id + '">删除</button>' +
      "</div>" +
    "</div>" +
  "</article>";
}

function bindCards(){
  document.querySelectorAll("#grid [data-act]").forEach(el => {
    el.onclick = () => {
      const id = el.dataset.id, act = el.dataset.act;
      if (act === "open") return window.open(el.dataset.url, "_blank");
      if (act === "diag") return openDiag(id);
      if (act === "log") return openLog(id);
      if (act === "edit") return openEdit(id);
      if (act === "del") return delProject(id);
      if (act === "update") return projectUpdate(id);
      if (act === "env-opt") return envOptChanged(el);
      if (act === "env-copy") return envCopyCmd(id, el.dataset.fix);
      if (act === "env-bind") return envBind(id, el.dataset.fix);
      if (act === "env-recheck") return envRecheck(id);
      if (act === "env-ignore") return envIgnore(id, true);
      if (act === "env-restore") return envIgnore(id, false);
      if (act === "env-auto") return envAuto(id, el.dataset.fix);
      return doAction(id, act);
    };
  });
}

function copyText(text){
  if (navigator.clipboard && navigator.clipboard.writeText){
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try{ document.execCommand("copy"); resolve(); }
    catch(e){ reject(e); }
    finally{ document.body.removeChild(ta); }
  });
}

function selectedOption(id, fixIndex){
  const p = projects.find(x => x.id === id);
  if (!p) return null;
  const f = (p.env && p.env.fixes || [])[Number(fixIndex)];
  if (!f || !(f.options || []).length) return null;
  // 在页面里找到该项目卡片内、该 fix 下被选中的 radio
  const radios = document.querySelectorAll('input[data-act="env-opt"][data-fix="' + fixIndex + '"]');
  for (const r of radios){
    const root = r.closest('.env-fix');
    const copyBtn = root && root.querySelector('[data-act="env-copy"]');
    if (copyBtn && copyBtn.dataset.id === id && r.checked){
      return (f.options || [])[Number(r.dataset.opt)] || null;
    }
  }
  const rec = (f.options || []).find(o => o.recommended);
  return rec || f.options[0] || null;
}

function envOptChanged(el){
  const fixIndex = el.dataset.fix;
  const root = el.closest('.env-fix');
  if (!root) return;
  const copyBtn = root.querySelector('[data-act="env-copy"]');
  if (!copyBtn) return;
  const p = projects.find(x => x.id === copyBtn.dataset.id);
  if (!p) return;
  const f = (p.env && p.env.fixes || [])[Number(fixIndex)];
  const o = f && (f.options || [])[Number(el.dataset.opt)];
  if (!o) return;
  const codeEl = root.querySelector('[data-cmd-for="' + fixIndex + '"]');
  if (codeEl) codeEl.textContent = o.command;
  root.querySelectorAll('.env-opt[data-fix="' + fixIndex + '"]').forEach(l => l.classList.remove('sel'));
  const label = root.querySelector('.env-opt[data-fix="' + fixIndex + '"][data-opt="' + el.dataset.opt + '"]');
  if (label) label.classList.add('sel');
}

function envCopyCmd(id, fixIndex){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  const o = selectedOption(id, fixIndex);
  const f = (p.env && p.env.fixes || [])[Number(fixIndex)];
  const cmd = (o && o.command) || (f && f.command);
  if (!cmd){ toast("没有可复制的命令"); return; }
  copyText(cmd).then(() => toast("已复制：" + cmd))
    .catch(() => toast("复制失败，请手动选择命令"));
}

async function envBind(id, fixIndex){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  const o = selectedOption(id, fixIndex);
  const f = (p.env && p.env.fixes || [])[Number(fixIndex)];
  if (!f || !o){ toast("请先选择一种方式"); return; }
  try{
    const res = await api("/api/env/switch", {
      path: p.path, kind: f.kind, version: f.version, provider: o.provider || ""
    });
    toast(res.ok ? ("已记住：" + o.tool + "（" + f.label + " " + f.version + "）") : (res.message || "保存失败"));
    await refresh();
  }catch(err){
    toast("保存失败：" + err.message);
  }
}

async function envAuto(id, fixIndex){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  const o = selectedOption(id, fixIndex);
  const f = (p.env && p.env.fixes || [])[Number(fixIndex)];
  if (!f || !o){ toast("请先选择一种安装方式"); return; }
  if (!confirm("自动执行：" + o.command + "\n\n安装并绑定 " + f.label + " " + f.version +
               " 到该项目，可能需要几分钟。继续？")) return;
  try{
    const res = await api("/api/env/auto-install", {
      path: p.path, kind: f.kind, tool: o.tool
    });
    if (!res.ok){ toast(res.message || "启动安装失败"); return; }
    toast("已开始安装：" + o.tool + " · " + f.label + " " + f.version);
    pollEnvJob(res.job, id);
  }catch(err){
    toast("启动失败：" + err.message);
  }
}

function pollEnvJob(jobId, projectId){
  const timer = setInterval(async () => {
    try{
      const res = await api("/api/github/job?id=" + encodeURIComponent(jobId));
      if (!res.ok || res.status === "running") return;
      clearInterval(timer);
      if (res.status === "done"){
        toast((res.result && res.result.message) || "安装完成");
        await refresh();
        await envRecheck(projectId);
      }else{
        toast("安装失败：" + (res.message || "未知错误"));
        await refresh();
      }
    }catch(err){
      // 网络抖动不中止轮询，下次继续
    }
  }, 1500);
}

async function envRecheck(id){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  try{
    const res = await api("/api/env/detect", { path: p.path });
    toast(res.ok ? (res.issues && res.issues.length ? "仍有 " + res.issues.length + " 项待处理" : "环境已就绪") : (res.message || "检测失败"));
    await refresh();
  }catch(err){
    toast("检测失败：" + err.message);
  }
}

async function envIgnore(id, ignored){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  try{
    const res = await api("/api/env/ignore", { path: p.path, ignored: ignored });
    toast(res.message || "已更新");
    await refresh();
  }catch(err){
    toast("操作失败：" + err.message);
  }
}

async function doAction(id, action){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  if (action === "prepare"){
    try{
      const res = await api("/api/projects/action", { id, action });
      toast(res.message || "");
      if (res.job) watchJobQuiet(res.job);
    }catch(err){
      toast("请求失败：" + err.message);
    }
    return;
  }
  if (action === "start"){ pending[id] = true; render(); }
  if (action === "stop" || action === "restart"){
    if (!confirm("停止「" + p.name + "」？\n若进程是在终端里启动的，将终止该目录下正在监听的进程。")) return;
  }
  try{
    const res = await api("/api/projects/action", { id, action });
    toast(res.message || (res.ok ? "完成" : "操作失败"));
    setTimeout(refresh, 900);
  }catch(err){
    toast("请求失败：" + err.message);
  }finally{
    if (action === "start"){
      setTimeout(() => { delete pending[id]; render(); }, 2500);
    }
  }
}

async function projectUpdate(id){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  toast("正在检查更新…");
  let res;
  try{ res = await api("/api/github/check-update", { id }); }
  catch(err){ return toast("检查失败：" + err.message); }
  if (!res.ok) return toast(res.message || "检查失败");
  if (!res.behind){
    return toast("已是最新（" + (res.branch || "") + " " + res.head + "）");
  }
  const lines = [
    "「" + p.name + "」远端有新提交",
    res.head + " → " + res.remote + "（" + res.branch + "）",
  ];
  if (res.dirty > 0) lines.push("注意：本地有 " + res.dirty + " 个未提交改动，更新会中止");
  lines.push("", "更新会用远端代码覆盖本地，依赖有变化时自动重装。继续？");
  if (!confirm(lines.join("\n"))) return;
  try{
    const r = await api("/api/github/update", { id });
    if (!r.ok) return toast(r.message || "更新失败");
    toast("开始更新…");
    watchJobQuiet(r.id);
  }catch(err){
    toast("更新失败：" + err.message);
  }
}

async function delProject(id){
  const p = projects.find(x => x.id === id);
  if (!p || !confirm("从列表移除「" + p.name + "」？\n不会删除磁盘文件，也不会终止正在运行的进程。")) return;
  const res = await api("/api/projects/delete", { id });
  toast(res.message || "已删除");
  refresh();
}

async function killListener(btn){
  const pid = Number(btn.dataset.kill);
  const name = btn.dataset.name || ("PID " + pid);
  const port = btn.dataset.port;
  if (!confirm("结束进程「" + name + "」 (PID " + pid + ")？\n端口 :" + port + " 将释放。")) return;
  btn.disabled = true;
  btn.textContent = "结束中…";
  try{
    const res = await api("/api/ports/kill", { pid, stamp: btn.dataset.stamp, port: Number(port) });
    toast(res.message || (res.ok ? "已结束" : "结束失败"));
  }catch(err){
    toast("请求失败：" + err.message);
  }finally{
    setTimeout(refresh, 600);
  }
}

function renderPorts(){
  const rows = listeners.map(l =>
    '<tr><td class="mono">:' + l.port + "</td><td>" + esc(l.command) +
    '</td><td class="mono">' + l.pid + "</td><td>" +
    (l.project ? esc(l.project) : '<span class="muted">—</span>') +
    '</td><td class="mono pathcell">' + (l.cwd ? esc(l.cwd) : '<span class="muted">—</span>') +
    '</td><td><button class="btn subtle danger tiny" data-stamp="' + esc(l.stamp || "") + '" data-kill="' + l.pid +
    '" data-name="' + esc(l.command) + '" data-port="' + l.port + '">结束</button></td></tr>').join("");
  $("#portsTable").innerHTML =
    "<thead><tr><th>端口</th><th>进程</th><th>PID</th><th>项目</th><th>工作目录</th><th>操作</th></tr></thead><tbody>" +
    (rows || '<tr><td colspan="6" class="muted">暂无监听端口</td></tr>') + "</tbody>";
  $("#portsTable").querySelectorAll("[data-kill]").forEach(b => b.onclick = () => killListener(b));
  if (!hubLocated && new URLSearchParams(location.search).get("ports")==="all"){
    hubLocated=true;
    $("#portsBox").open=true;
    $("#portsBox").scrollIntoView({block:"center"});
  }
  hubLocate("#portsTable [data-port]", "port");
  $("#portCount").textContent = listeners.length ? "（" + listeners.length + "）" : "";
}

function openModal(id){ $("#" + id).classList.add("show"); }
function closeModal(id){
  $("#" + id).classList.remove("show");
  if (id === "logModal" && logTimer){ clearInterval(logTimer); logTimer = null; logId = null; }
  if (id === "ghModal" && ghTimer){ clearInterval(ghTimer); ghTimer = null; }
}

let aiTools = null;

async function ensureAiTools(){
  if (aiTools) return aiTools;
  try{ aiTools = await api("/api/ai/tools"); }
  catch(err){ aiTools = { tools: [] }; }
  if (!Array.isArray(aiTools.tools)) aiTools.tools = [];
  return aiTools;
}

function aiToolAvailable(){
  return ((aiTools && aiTools.tools) || []).filter(t => t.available);
}

function updateAiHint(){
  const avail = aiToolAvailable();
  const http = (aiTools && aiTools.http) || [];
  const btn = $("#aiBtn");
  if (!avail.length && !http.length){
    $("#aiStatus").textContent = "未检测到 AI 工具，将用规则识别，可选试运行（不需要安装 AI）";
    btn.textContent = "✦ 规则识别";
    return;
  }
  const names = avail.map(t => t.label).concat(http.map(a => a.vendor + "（兼容）"));
  $("#aiStatus").textContent = "可用：" + names.join(" / ") + "；试运行确认后再保存";
  btn.textContent = "✦ AI 识别";
}

async function loadAiTools(){
  await ensureAiTools();
  const sel = $("#aiProvider");
  const avail = aiToolAvailable();
  const http = (aiTools && aiTools.http) || [];
  const prev = localStorage.getItem("aihub.aiProvider") || "auto";
  let html = "";
  if (avail.length || http.length) html += '<option value="auto">自动（优先本地）</option>';
  avail.forEach(t => { html += '<option value="' + esc(t.id) + '">' + esc(t.label) + "</option>"; });
  http.forEach(a => {
    html += '<option value="http:' + esc(a.account) + '" title="兼容账号：只能读取注入的项目上下文">' +
      esc(a.vendor) + "（兼容账号）</option>";
  });
  html += '<option value="rules">仅规则识别（无需 AI）</option>';
  sel.innerHTML = html;
  sel.value = Array.from(sel.options).some(o => o.value === prev)
    ? prev
    : (avail.length || http.length ? "auto" : "rules");
  updateAiHint();
}

function openEdit(id){
  const p = id ? projects.find(x => x.id === id) : null;
  $("#editTitle").textContent = p ? "编辑项目" : "新增项目";
  $("#pID").value = p ? p.id : "";
  $("#pName").value = p ? p.name : "";
  $("#pPath").value = p ? p.path : "";
  $("#pStart").value = p ? p.start : "";
  $("#pPort").value = p && p.port ? p.port : "";
  $("#pAdmin").value = p && p.admin ? p.admin : "";
  updateAiHint();
  openModal("editModal");
  setTimeout(() => $("#pPath").focus(), 60);
}

async function aiFill(){
  const path = $("#pPath").value.trim();
  if (!path){ $("#aiStatus").textContent = "请先填写项目目录"; return; }
  const btn = $("#aiBtn");
  const verify = $("#autoVerify").checked;
  btn.disabled = true;
  const provider = $("#aiProvider").value;
  const rulesOnly = provider === "rules";
  $("#aiStatus").textContent = rulesOnly
    ? (verify ? "规则识别并自动试运行，可能需要 1 分钟…" : "规则识别中…")
    : (verify ? "AI 识别并自动试运行，可能需要 1-2 分钟…" : "AI 识别中，可能需要几十秒…");
  try{
    const res = await api("/api/projects/analyze", {
      path, provider, verify
    });
    if (!res.ok){
      $("#aiStatus").textContent = res.message || "识别失败";
      return;
    }
    const list = res.services && res.services.length
      ? res.services
      : [{ name: res.name, path, start: res.start, port: res.port, type: "",
           verified: false, verifyMessage: "" }];
    closeModal("editModal");
    scanResults = list;
    $("#scanTitle").textContent = "AI 识别结果";
    $("#scanRoots").closest(".field").hidden = true;
    $("#scanRun").hidden = true;
    const passed = list.filter(c => c.verified).length;
    $("#scanStatus").textContent = "识别到 " + list.length + " 个服务（" + res.source + "）" +
      (verify ? "，" + passed + " 个通过试运行" : "，未自动验证") +
      "；可手动试运行后勾选添加";
    renderScan();
    openModal("scanModal");
    toast(verify && passed === list.length ? "识别完成，已全部通过试运行" : "识别完成，请检查后添加");
  }catch(err){
    $("#aiStatus").textContent = "识别失败：" + err.message;
  }finally{
    btn.disabled = false;
  }
}

async function verifyEdit(){
  const path = $("#pPath").value.trim();
  const start = $("#pStart").value.trim();
  if (!path){ $("#aiStatus").textContent = "请先填写项目目录"; return; }
  if (!start){ $("#aiStatus").textContent = "请先填写启动命令"; return; }
  const btn = $("#verifyBtn");
  btn.disabled = true;
  $("#aiStatus").textContent = "试运行中（最多 25 秒），成功后会自动停止…";
  try{
    const res = await api("/api/projects/verify", {
      path, start, port: $("#pPort").value, admin: $("#pAdmin").value
    });
    if (res.ok){
      if (res.ports && res.ports.length) $("#pPort").value = res.ports[0];
      $("#aiStatus").textContent = "✓ " + (res.message || "试运行成功");
      toast("试运行成功，可保存");
    }else{
      $("#aiStatus").textContent = "✗ " + (res.message || "试运行失败");
      if (res.log && res.log.length) showLogText("试运行日志", res.log, res.logPath || "");
    }
  }catch(err){
    $("#aiStatus").textContent = "✗ 试运行失败：" + err.message;
  }finally{
    btn.disabled = false;
  }
}

function showLogText(title, lines, path){
  if (logTimer){ clearInterval(logTimer); logTimer = null; }
  logId = null;
  $("#logTitle").textContent = title;
  $("#logBody").textContent = (lines && lines.length) ? lines.join("\n") : "(暂无输出)";
  $("#logPath").textContent = path || "";
  openModal("logModal");
  setTimeout(() => {
    const box = $("#logBody");
    box.scrollTop = box.scrollHeight;
  }, 30);
}

async function saveProject(){
  const res = await api("/api/projects/save", { project: {
    id: $("#pID").value || undefined,
    name: $("#pName").value,
    path: $("#pPath").value,
    start: $("#pStart").value,
    port: $("#pPort").value,
    admin: $("#pAdmin").value
  }});
  toast(res.message || "");
  if (res.ok){ closeModal("editModal"); refresh(); }
}

function openScan(){
  $("#scanTitle").textContent = "扫描项目";
  $("#scanRoots").closest(".field").hidden = false;
  $("#scanRun").hidden = false;
  if (!$("#scanRoots").value) $("#scanRoots").value = "~/code\n~/Projects\n~/workspace";
  openModal("scanModal");
}

async function runScan(){
  const roots = $("#scanRoots").value.split("\n").map(s => s.trim()).filter(Boolean);
  $("#scanStatus").textContent = "扫描中，请稍候…";
  $("#scanList").innerHTML = "";
  try{
    const res = await api("/api/projects/scan", { roots, depth: 3 });
    scanResults = res.projects || [];
    $("#scanStatus").textContent = scanResults.length
      ? "发现 " + scanResults.length + " 个可识别项目"
      : "未发现项目，可调整扫描目录";
    renderScan();
  }catch(err){
    $("#scanStatus").textContent = "扫描失败：" + err.message;
  }
}

function renderScan(){
  if (!scanResults.length){
    $("#scanList").innerHTML = '<div class="hint">没有发现带 package.json / pom.xml / manage.py / go.mod 等标记的目录。</div>';
    return;
  }
  $("#scanList").innerHTML = scanResults.map((c, i) =>
    '<div class="cand' + (c.exists ? " exists" : "") + '">' +
      '<input type="checkbox" data-i="' + i + '"' + (c.exists ? " disabled" : "") + ">" +
      '<div class="cand-main">' +
        '<div class="cand-name">' + esc(c.name) +
          (c.type ? "<em>" + esc(c.type) + "</em>" : "") +
          (c.exists ? ' <span class="chip muted">已添加</span>' : "") +
        "</div>" +
        '<div class="cand-path">' + esc(c.path) + "</div>" +
        '<div class="cand-cmd"><code>' + esc(c.start || "未识别启动命令") + "</code>" +
          (c.port ? '<span class="chip">:' + c.port + "</span>" : "") +
          (c.admin ? '<span class="chip muted">后台 ' + esc(c.admin) + "</span>" : "") +
          (c.verified ? ' <span class="chip muted">已验证</span>' : "") +
          (c.suggested ? ' <span class="chip muted">AI 建议</span>' : "") + "</div>" +
        envLine(c.env) +
        '<div class="cand-status ' + (c.verified ? "ok" : (c.verifyMessage ? "err" : "")) + '">' +
          (c.verifyMessage ? (c.verified ? "✓ " : "✗ ") + esc(c.verifyMessage) : "") + "</div>" +
      "</div>" +
      '<div class="cand-ops">' +
        '<button class="btn subtle aimini" data-ai="' + i + '" title="用 AI 复核启动命令和端口">AI</button>' +
        '<button class="btn subtle aimini" data-verify="' + i + '" title="实际启动一次，成功后再添加">试运行</button>' +
      "</div>" +
    "</div>").join("");
  document.querySelectorAll("#scanList [data-ai]").forEach(btn => {
    btn.onclick = () => refineCandidate(+btn.dataset.ai, btn);
  });
  document.querySelectorAll("#scanList [data-verify]").forEach(btn => {
    btn.onclick = () => verifyCandidate(+btn.dataset.verify, btn);
  });
  document.querySelectorAll("#scanList .cand-main").forEach(el => {
    el.style.cursor = "pointer";
    el.onclick = () => {
      const box = el.parentElement.querySelector("input");
      if (box && !box.disabled) box.checked = !box.checked;
    };
  });
}

function updateEnvLine(row, env){
  const old = row.querySelector(".env-warn");
  if (old) old.remove();
  const html = envLine(env);
  if (html) row.querySelector(".cand-status").insertAdjacentHTML("beforebegin", html);
}

async function refineCandidate(i, btn){
  const c = scanResults[i];
  if (!c) return;
  btn.disabled = true;
  btn.textContent = "…";
  try{
    const res = await api("/api/projects/analyze", {
      path: c.path, provider: $("#aiProvider").value, verify: $("#autoVerify").checked
    });
    if (!res.ok) return toast(res.message || "AI 识别失败");
    const svc = (res.services && res.services[0]) || res;
    if (svc.name) c.name = svc.name;
    if (svc.start) c.start = svc.start;
    if (svc.port) c.port = svc.port;
    c.verified = !!svc.verified;
    c.verifyMessage = svc.verifyMessage || "";
    c.suggested = !!svc.suggested;
    if (svc.env) c.env = svc.env;
    const row = btn.closest(".cand");
    row.querySelector(".cand-name").innerHTML =
      esc(c.name) + (c.type ? "<em>" + esc(c.type) + "</em>" : "") +
      (c.exists ? ' <span class="chip muted">已添加</span>' : "");
    row.querySelector(".cand-cmd").innerHTML =
      "<code>" + esc(c.start || "未识别启动命令") + "</code>" +
      (c.port ? '<span class="chip">:' + c.port + "</span>" : "") +
      (c.verified ? ' <span class="chip muted">已验证</span>' : "");
    const status = row.querySelector(".cand-status");
    status.className = "cand-status " + (c.verified ? "ok" : (c.verifyMessage ? "err" : ""));
    status.textContent = c.verifyMessage ? (c.verified ? "✓ " : "✗ ") + c.verifyMessage : "";
    updateEnvLine(row, c.env);
    toast(c.verified ? "AI 识别并试运行成功" : "已更新建议，请试运行确认");
  }catch(err){
    toast("识别失败：" + err.message);
  }finally{
    btn.disabled = false;
    btn.textContent = "AI";
  }
}

async function verifyCandidate(i, btn){
  const c = scanResults[i];
  if (!c) return;
  const row = btn.closest(".cand");
  const status = row.querySelector(".cand-status");
  if (!c.start) return toast("该服务没有可用的启动命令");
  btn.disabled = true;
  btn.textContent = "…";
  status.className = "cand-status";
  status.textContent = "试运行中（最多 25 秒），成功后自动停止…";
  try{
    const res = await api("/api/projects/verify", {
      path: c.path, start: c.start, port: c.port, admin: c.admin || ""
    });
    if (res.env) c.env = res.env;
    updateEnvLine(row, c.env);
    if (res.ok){
      if (res.adminOk === false) c.admin = "";
      if (res.ports && res.ports.length) c.port = res.ports[0];
      c.verified = true;
      status.className = "cand-status ok";
      status.textContent = "✓ " + (res.message || "试运行成功");
      row.querySelector(".cand-cmd").innerHTML =
        "<code>" + esc(c.start) + "</code>" +
        (c.port ? '<span class="chip">:' + c.port + "</span>" : "") +
        ' <span class="chip muted">已验证</span>';
      toast(c.name + " 试运行成功");
    }else{
      c.verified = false;
      status.className = "cand-status err";
      status.textContent = "✗ " + (res.message || "试运行失败");
      if (res.log && res.log.length) showLogText("试运行日志 · " + c.name, res.log, res.logPath || "");
    }
  }catch(err){
    c.verified = false;
    status.className = "cand-status err";
    status.textContent = "✗ " + err.message;
  }finally{
    btn.disabled = false;
    btn.textContent = "试运行";
  }
}

async function importSelected(){
  const items = [...document.querySelectorAll("#scanList input:checked")]
    .map(el => scanResults[+el.dataset.i]);
  if (!items.length) return toast("请先勾选要添加的项目");
  const res = await api("/api/projects/import", { items });
  toast(res.message || "");
  closeModal("scanModal");
  refresh();
}

/* ---------------- 从 GitHub 导入 ---------------- */

let ghPlan = null, ghTimer = null;

function openGithub(){
  clearInterval(ghTimer);
  ghTimer = null;
  ghPlan = null;
  $("#ghUrl").value = "";
  $("#ghStatus").textContent = "只读取 README 与配置文件，不下载代码";
  $("#ghPlan").hidden = true;
  $("#ghFlow").innerHTML = "";
  $("#ghRepo").innerHTML = "";
  $("#ghWarn").innerHTML = "";
  $("#ghReadmeBox").hidden = true;
  $("#ghLog").hidden = true;
  $("#ghLog").textContent = "";
  $("#ghImport").disabled = true;
  $("#ghImport").textContent = "克隆并准备环境";
  openModal("ghModal");
  resumeGithubJob();
}

async function resumeGithubJob(){
  let res;
  try{ res = await api("/api/github/job"); }
  catch(err){ return; }
  if (!res.ok || res.status !== "running") return;
  $("#ghPlan").hidden = true;
  $("#ghLog").hidden = false;
  $("#ghLog").textContent = (res.log || []).join("\n") || "任务进行中…";
  $("#ghStatus").textContent = "已有导入任务在进行";
  $("#ghImport").disabled = true;
  $("#ghImport").textContent = "导入中…";
  watchGithubJob(res.id);
}

function ghChip(text, muted){
  return '<span class="chip' + (muted ? " muted" : "") + '">' + esc(text) + "</span>";
}

function renderGithubPlan(res){
  const p = res.plan, r = res.repo || {};
  const top = [
    '<span class="slug">' + esc(r.slug || p.slug) + "</span>",
    r.language ? ghChip(r.language, true) : "",
    r.stars ? ghChip("★ " + r.stars, true) : "",
    r.license ? ghChip(r.license, true) : "",
    r.archived ? ghChip("已归档") : "",
    p.ref ? ghChip("分支 " + p.ref, true) : ""
  ].filter(Boolean).join("");
  $("#ghRepo").innerHTML =
    '<div class="top">' + top + "</div>" +
    (r.description ? '<div class="desc">' + esc(r.description) + "</div>" : "") +
    '<div class="desc">依据：' + esc((p.files || []).join(" · ") || "仅 README") + "</div>";

  const rows = [], py = p.python || {}, node = p.node || {};
  if (py.spec || (py.pick && py.pick.version)){
    const judge = py.spec
      ? (py.ok === false ? "不满足" : (py.ok === true ? "已满足" : "未校验"))
      : "";
    rows.push(["Python", "<code>" + esc(py.spec || "未声明") + "</code>" +
      (py.pick ? "<span>本机 " + esc(py.pick.version) + (judge ? "（" + judge + "）" : "") + "</span>" : "")]);
  }
  if (node.spec || node.current){
    rows.push(["Node", "<code>" + esc(node.spec || "未声明") + "</code>" +
      (node.current ? "<span>本机 " + esc(node.current) + "</span>" : "")]);
  }
  const step = (label, list) => {
    if (!list || !list.length) return;
    rows.push([label, list.map(c => "<code>" + esc(c) + "</code>").join("")]);
  };
  step("准备", p.setup);
  step("初始化", p.init);
  step("启动", p.start ? [p.start] : []);
  if (p.port) rows.push(["端口", "<code>:" + p.port + "</code><span>从 README 推测，启动后以实际监听为准</span>"]);

  $("#ghFlow").innerHTML = rows.map(([k, v]) =>
    '<div class="row"><div class="k">' + esc(k) + '</div><div class="v">' + v + "</div></div>").join("");

  const warns = [...(p.warnings || []), ...(p.notes || [])];
  $("#ghWarn").innerHTML = warns.length
    ? '<div class="gh-warn">⚠ ' + warns.map(esc).join("<br>") + "</div>" : "";

  if (p.readme){
    $("#ghReadmeBox").hidden = false;
    $("#ghReadme").textContent = p.readme;
  }
  $("#ghDir").value = p.dir || "";
  $("#ghPlan").hidden = false;
  $("#ghImport").disabled = false;
}

async function inspectGithub(){
  const url = $("#ghUrl").value.trim();
  if (!url) return toast("请填写仓库地址");
  $("#ghInspect").disabled = true;
  $("#ghPlan").hidden = true;
  $("#ghStatus").textContent = "分析中，需要访问 GitHub…";
  try{
    const res = await api("/api/github/inspect", { url });
    if (!res.ok){
      $("#ghStatus").textContent = res.message || "分析失败";
      return;
    }
    ghPlan = res.plan;
    renderGithubPlan(res);
    $("#ghStatus").textContent = "分析完成，确认后开始下载并准备环境";
  }catch(err){
    $("#ghStatus").textContent = "分析失败：" + err.message;
  }finally{
    $("#ghInspect").disabled = false;
  }
}

async function startGithubImport(){
  if (!ghPlan) return;
  const url = $("#ghUrl").value.trim(), dir = $("#ghDir").value.trim();
  $("#ghImport").disabled = true;
  $("#ghImport").textContent = "准备中…";
  $("#ghLog").hidden = false;
  $("#ghLog").textContent = "等待任务开始…";
  try{
    const res = await api("/api/github/import", { url, dir });
    if (!res.ok){
      toast(res.message || "无法开始导入");
      $("#ghLog").hidden = false;
      $("#ghLog").textContent = res.message || "无法开始导入";
      $("#ghImport").disabled = false;
      $("#ghImport").textContent = "克隆并准备环境";
      resumeGithubJob();
      return;
    }
    $("#ghStatus").textContent = "正在导入…";
    watchGithubJob(res.job);
  }catch(err){
    toast("请求失败：" + err.message);
    $("#ghImport").disabled = false;
    $("#ghImport").textContent = "克隆并准备环境";
  }
}

function watchGithubJob(id){
  clearInterval(ghTimer);
  ghTimer = setInterval(async () => {
    let res;
    try{ res = await api("/api/github/job?id=" + encodeURIComponent(id)); }
    catch(err){ return; }
    if (!res.ok) return;
    const box = $("#ghLog");
    const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
    box.textContent = (res.log || []).join("\n") || "…";
    if (stick) box.scrollTop = box.scrollHeight;
    if (res.status === "running"){
      $("#ghStatus").textContent = res.step + "…";
      return;
    }
    clearInterval(ghTimer);
    ghTimer = null;
    refresh();
    if (res.status === "done"){
      $("#ghStatus").textContent = "已完成";
      $("#ghImport").textContent = "已导入";
      toast((res.result && res.result.message) || "导入完成");
    }else{
      $("#ghStatus").textContent = "失败：" + (res.message || "查看日志");
      $("#ghImport").disabled = false;
      $("#ghImport").textContent = "重试准备";
      toast("导入失败：" + (res.message || "查看日志"));
    }
  }, 1200);
}

function watchJobQuiet(id){
  const timer = setInterval(async () => {
    let res;
    try{ res = await api("/api/github/job?id=" + encodeURIComponent(id)); }
    catch(err){ clearInterval(timer); return; }
    if (!res.ok || res.status === "running") return;
    clearInterval(timer);
    toast(res.status === "done"
      ? ((res.result && res.result.message) || "环境已就绪")
      : ("环境准备失败：" + (res.message || "")));
    refresh();
  }, 1500);
}

async function pickFolder(inputSel, title){
  const input = $(inputSel);
  try{
    const res = await api("/api/system/pick-folder", { title, default: input.value.trim() });
    if (res.ok && res.path){ input.value = res.path; return res; }
    if (!res.canceled) toast(res.message || "选择失败");
  }catch(err){
    toast("打开选择窗口失败：" + err.message);
  }
  return null;
}

function openLog(id){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  logId = id;
  $("#logTitle").textContent = "日志 · " + p.name;
  logRevision = "";
  $("#logBody").textContent = "加载中…";
  openModal("logModal");
  loadLog();
  if (logTimer) clearInterval(logTimer);
  logTimer = setInterval(() => { if (!document.hidden) loadLog(); }, 2000);
}

let logRevision = "", logRequest = null;
async function loadLog(){
  if (!logId || logRequest === logId) return;
  const id = logRequest = logId;
  try{
    const res = await api("/api/projects/log?id=" + encodeURIComponent(id) + "&previous=" + encodeURIComponent(logRevision));
    if (id !== logId || res.unchanged) return;
    logRevision = res.revision || "";
    const box = $("#logBody");
    const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
    box.textContent = (res.lines && res.lines.length) ? res.lines.join("\n") : "(暂无日志)";
    $("#logPath").textContent = res.path || "";
    if (stick) box.scrollTop = box.scrollHeight;
  }catch(err){ /* 日志读取失败时保留当前内容 */ }
  finally { if (logRequest === id) logRequest = null; }
}

/* ---------------- 项目诊断面板 ---------------- */
const DIAG_PROVIDERS = {
  claude: { label: "Claude Code", model: "" },
  ollama: { label: "Ollama", model: "qwen3:8b" }
};
// 各后端的来源图标：内联 SVG，颜色由 .tool-ico.* 控制，跟随明暗模式
const TOOL_ICONS = {
  ollama: { name: "Ollama", svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M7.4 9.6V5.4M16.6 9.6V5.4"/><path d="M6.6 12.7a5.4 5.4 0 0 1 10.8 0v3.5a3.8 3.8 0 0 1-3.8 3.8h-3.2a3.8 3.8 0 0 1-3.8-3.8z"/><circle cx="9.8" cy="12.9" r=".95" fill="currentColor" stroke="none"/><circle cx="14.2" cy="12.9" r=".95" fill="currentColor" stroke="none"/></svg>' },
  claude: { name: "Claude Code", svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 3.4v17.2M4.6 7.7l14.8 8.6M19.4 7.7L4.6 16.3"/></svg>' },
  openclaw: { name: "OpenClaw", svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><path d="M7.6 4.4c1.4 4.4 1.4 10.6 0 15.2"/><path d="M12 3.8c1.4 4.6 1.4 11 0 15.8"/><path d="M16.4 4.4c1.4 4.4 1.4 10.6 0 15.2"/></svg>' },
  http: { name: "兼容账号", svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="8.2"/><path d="M3.8 12h16.4M12 3.8c3.1 3.6 3.1 12.8 0 16.4M12 3.8c-3.1 3.6-3.1 12.8 0 16.4"/></svg>' },
  custom: { name: "自定义工具", svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3.6" y="5" width="16.8" height="14" rx="2.4"/><path d="M8 9.6l2.6 2.4L8 14.4"/><path d="M13.4 14.8h3"/></svg>' },
  default: { name: "AI", svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3.6l1.9 5.3 5.3 1.9-5.3 1.9L12 18l-1.9-5.3L4.8 10.8l5.3-1.9z"/></svg>' }
};
let diag = { id: null, project: null, messages: [], session: "", busy: false, streamId: null };
let diagModels = null;

function diagStore(id){
  try{ return JSON.parse(localStorage.getItem("aihub.diag." + id) || "null") || {}; }
  catch(err){ return {}; }
}

function diagPersist(){
  if (!diag.id) return;
  const keep = diag.messages
    .filter(m => m.role === "user" || m.role === "assistant")
    .slice(-40);
  localStorage.setItem("aihub.diag." + diag.id, JSON.stringify({
    messages: keep,
    session: diag.session,
    provider: $("#diagProvider").value,
    model: $("#diagModel").value
  }));
}

function shortPath(p){
  const parts = String(p || "").split("/").filter(Boolean);
  return parts.length > 3 ? "…/" + parts.slice(-2).join("/") : String(p || "");
}

function renderDiagHead(){
  const p = diag.project;
  if (!p) return;
  $("#diagName").textContent = p.name;
  const bits = [];
  if (p.type) bits.push(p.type);
  bits.push(p.running ? (p.pids.length ? "PID " + p.pids.join(",") : "运行中") : "已停止");
  if (p.ports.length) bits.push(":" + p.ports.join(" :"));
  $("#diagSub").textContent = bits.join(" · ");
  $("#diagDot").className = "dot" + (p.running ? " on" : "");
}

function renderDiagCtx(){
  const p = diag.project;
  if (!p) return;
  const ctx = ['<span class="dchip" title="' + esc(p.path) + '">' + esc(shortPath(p.path)) + "</span>"];
  if (p.start) ctx.push('<span class="dchip" title="' + esc(p.start) + '">' + esc(p.start) + "</span>");
  const issues = (p.env && p.env.issues) || [];
  issues.slice(0, 2).forEach(x =>
    ctx.push('<span class="dchip warn" title="' + esc(x) + '">⚠ ' + esc(x) + "</span>"));
  $("#diagCtx").innerHTML = ctx.join("");
}

/* 消息实际使用的后端：优先用记录下来的，旧记录回退到当前选择 */
function diagBackend(m){
  if (m && m.backend) return m.backend;
  const sel = $("#diagProvider");
  const opt = sel && sel.selectedOptions[0];
  return { id: sel ? sel.value : "", label: opt ? opt.textContent : "" };
}

function toolIcon(id){
  const key = !id ? "default" : (String(id).indexOf("custom:") === 0 ? "custom" : String(id));
  const ico = TOOL_ICONS[key] || TOOL_ICONS.default;
  return '<span class="tool-ico ' + key + '" title="' + esc(ico.name) + '">' + ico.svg + "</span>";
}

function renderDiagLog(){
  const box = $("#diagLog");
  if (!diag.messages.length){
    box.innerHTML = '<div class="msg"><div class="msg-role">诊断</div>' +
      '<div class="msg-body muted">上下文会自动带上这个项目的启动命令、端口、环境依赖和最近日志。</div></div>';
    return;
  }
  box.innerHTML = diag.messages.map((m, i) => {
    const backend = m.role === "assistant" ? diagBackend(m) : null;
    const role = m.role === "user" ? "你"
      : m.role === "error" ? "错误"
      : "AI Hub" + (backend && backend.label ? " · " + esc(backend.label) : "");
    return '<div class="msg ' + m.role + '" data-i="' + i + '">' +
      '<div class="msg-role">' + (backend ? toolIcon(backend.id) : "") + role + "</div>" +
      '<div class="msg-body">' + esc(m.text) + "</div></div>";
  }).join("");
  box.scrollTop = box.scrollHeight;
}

function updateDiagMsg(i, text){
  const node = document.querySelector("#diagLog .msg[data-i='" + i + "'] .msg-body");
  if (!node) return;
  node.textContent = text;
  const box = $("#diagLog");
  box.scrollTop = box.scrollHeight;
}

function httpAccount(accountId){
  return ((aiTools && aiTools.http) || []).find(a => a.account === accountId) || null;
}

function fillDiagModels(){
  const provider = $("#diagProvider").value;
  const sel = $("#diagModel");
  let opts;
  if (provider === "claude"){
    const list = (diagModels && diagModels.claude) || [];
    opts = list.length
      ? list.map(m => ({ v: m.model, a: m.account, l: m.vendor + " · " + m.label }))
      : [{ v: "", a: "", l: "未配置 Anthropic 兼容账号（去「模型」页添加）" }];
  }else if (provider.indexOf("http:") === 0){
    const acc = httpAccount(provider.slice(5));
    opts = ((acc && acc.models) || []).map(m => ({ v: m.model_id, a: "", l: m.name + " · " + m.model_id }));
    if (!opts.length) opts = [{ v: "", a: "", l: "该账号没有可用模型" }];
  }else if (provider === "ollama"){
    const saved = localStorage.getItem("aihub.diag.ollama") || DIAG_PROVIDERS.ollama.model;
    opts = [{ v: saved, a: "", l: saved + " · 本地" }];
  }else{
    // OpenClaw / 自定义 CLI 不需要选模型
    sel.innerHTML = "";
    sel.hidden = true;
    return;
  }
  sel.hidden = false;
  sel.innerHTML = opts.map(o =>
    '<option value="' + esc(o.v) + '" data-account="' + esc(o.a) + '">' + esc(o.l) + "</option>").join("");
  const saved = localStorage.getItem("aihub.diag.model." + provider);
  if (saved && opts.some(o => o.v === saved)) sel.value = saved;
  else if (provider === "claude" && diagModels.binding){
    // 没有手动选过模型时，跟随「工具」页的全局绑定
    const target = diagModels.binding;
    const hit = [...sel.options].findIndex(o => o.dataset.account === target.account && o.value === target.model);
    if (hit >= 0) sel.selectedIndex = hit;
  }
}

async function loadDiagModels(){
  if (diagModels) return;
  diagModels = { claude: [], binding: null };
  try{
    const res = await api("/api/claude/models");
    diagModels.claude = (res && res.models) || [];
    diagModels.binding = (res && res.binding) || null;
  }catch(err){ diagModels.claude = []; }
}

function diagProviderOptions(){
  const out = aiToolAvailable().map(t => ({ v: t.id, l: t.label }));
  ((aiTools && aiTools.http) || []).forEach(a => {
    out.push({ v: "http:" + a.account, l: a.vendor + "（兼容账号）" });
  });
  return out;
}

function fillDiagProviders(preferred){
  const sel = $("#diagProvider");
  const opts = diagProviderOptions();
  if (!opts.length){
    sel.innerHTML = '<option value="">无可用 AI 工具</option>';
    sel.disabled = true;
    $("#diagInput").disabled = true;
    $("#diagInput").placeholder = "未检测到 AI 工具，可在「工具」页添加自定义 CLI";
    $("#diagSend").disabled = true;
    $("#diagStatus").textContent =
      "没有可用后端：装 Claude Code / OpenClaw、启动 Ollama，或在「工具」页添加 CLI";
    return;
  }
  sel.disabled = false;
  $("#diagInput").disabled = false;
  $("#diagSend").disabled = false;
  $("#diagInput").placeholder = "问这个项目的问题，⌘ + Enter 发送";
  sel.innerHTML = opts.map(o =>
    '<option value="' + esc(o.v) + '">' + esc(o.l) + "</option>").join("");
  sel.value = opts.some(o => o.v === preferred) ? preferred : opts[0].v;
}

async function openDiag(id){
  const p = projects.find(x => x.id === id);
  if (!p) return;
  diag.id = id;
  diag.project = p;
  const saved = diagStore(id);
  diag.messages = Array.isArray(saved.messages) ? saved.messages : [];
  diag.session = saved.session || "";
  const provider = saved.provider || localStorage.getItem("aihub.diag.provider") || "claude";
  renderDiagHead();
  renderDiagCtx();
  renderDiagLog();
  $("#diagStatus").textContent = "";
  $("#diagInput").value = "";
  $("#diag").hidden = false;
  await ensureAiTools();
  fillDiagProviders(provider);
  await loadDiagModels();
  fillDiagModels();
  if (saved.model){
    const opt = [...$("#diagModel").options].find(o => o.value === saved.model);
    if (opt) $("#diagModel").value = saved.model;
  }
  setTimeout(() => $("#diagInput").focus(), 80);
}

function closeDiag(){
  diagPersist();
  $("#diag").hidden = true;
}

async function readDiagStream(res, onEvent){
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true){
    const step = await reader.read();
    if (step.done) break;
    buf += decoder.decode(step.value, { stream: true });
    let cut;
    while ((cut = buf.indexOf("\n\n")) >= 0){
      const chunk = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      let event = "message", data = "";
      chunk.split("\n").forEach(line => {
        if (line.indexOf("event:") === 0) event = line.slice(6).trim();
        else if (line.indexOf("data:") === 0) data += line.slice(5).trim();
      });
      if (!data) continue;
      try{ onEvent(event, JSON.parse(data)); }catch(err){ /* 忽略坏事件 */ }
    }
  }
}

async function sendDiag(e){
  if (e) e.preventDefault();
  if (diag.busy || !diag.id) return;
  const text = $("#diagInput").value.trim();
  if (!text) return;
  const selected = $("#diagProvider").value;
  if (!selected) return toast("没有可用的 AI 后端，先到「工具」页添加");
  let provider = selected, account = "";
  if (selected.indexOf("http:") === 0){
    provider = "http";
    account = selected.slice(5);
  }
  const opt = $("#diagModel").selectedOptions[0];
  const model = opt ? opt.value : "";
  if (provider === "claude") account = opt ? (opt.dataset.account || "") : "";
  const needModel = provider === "claude" || provider === "ollama" || provider === "http";
  if (needModel && !model){
    return toast(provider === "claude"
      ? "先在「模型」页配置一个 Anthropic 兼容账号"
      : "该后端还没有可用模型");
  }
  const target = diag.project || {};
  const streamId = diag.id;
  const history = diag.messages
    .filter(m => m.role === "user" || m.role === "assistant")
    .map(m => ({ role: m.role, content: m.text }));

  const psel = $("#diagProvider").selectedOptions[0];
  const backend = { id: provider, label: psel ? psel.textContent : provider };
  diag.messages.push({ role: "user", text: text });
  diag.messages.push({ role: "assistant", text: "", backend: backend });
  const idx = diag.messages.length - 1;
  renderDiagLog();
  diag.busy = true;
  diag.streamId = streamId;
  $("#diagSend").disabled = true;
  $("#diagSend").textContent = "思考中…";
  $("#diagStatus").textContent = "正在读取项目上下文…";

  try{
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-AIHub": "1" },
      body: JSON.stringify({
        provider, model, message: text, multi: true,
        history: (provider === "ollama" || provider === "http") ? history : [],
        session: diag.session,
        project: diag.id,
        workspace: target.workspace_id || target.id || diag.id,
        account: account,
        claudeAccount: provider === "claude" ? account : ""
      })
    });
    if (!res.ok || !res.body) throw new Error("服务返回 " + res.status);
    await readDiagStream(res, (event, data) => {
      if (diag.streamId !== streamId) return;
      if (event === "delta"){
        diag.messages[idx].text += data.text || "";
        updateDiagMsg(idx, diag.messages[idx].text);
        $("#diagStatus").textContent = "";
      }else if (event === "meta"){
        // 服务端回报实际调用的后端，覆盖发送时的预估
        if (data.backend) diag.messages[idx].backend = data.backend;
        renderDiagLog();
      }else if (event === "tool"){
        $("#diagStatus").textContent = "调用工具：" + (data.name || "工具");
      }else if (event === "error"){
        diag.messages[idx] = { role: "error", text: data.message || "执行失败" };
        renderDiagLog();
      }else if (event === "done"){
        if (data.session) diag.session = data.session;
        if (!diag.messages[idx].text){
          diag.messages[idx].text = "（没有返回内容）";
          updateDiagMsg(idx, diag.messages[idx].text);
        }
      }
    });
  }catch(err){
    diag.messages[idx] = { role: "error", text: "请求失败：" + err.message };
    renderDiagLog();
  }finally{
    if (diag.streamId === streamId){
      diag.busy = false;
      diag.streamId = null;
      $("#diagSend").disabled = false;
      $("#diagSend").textContent = "发送";
      $("#diagStatus").textContent = "";
      diagPersist();
    }
  }
}

$("#diagClose").onclick = closeDiag;
$("#diagMask").onclick = closeDiag;
$("#diagForm").onsubmit = sendDiag;
$("#diagProvider").onchange = () => {
  localStorage.setItem("aihub.diag.provider", $("#diagProvider").value);
  fillDiagModels();
};
$("#diagModel").onchange = () => {
  localStorage.setItem("aihub.diag.model." + $("#diagProvider").value, $("#diagModel").value);
};
document.querySelectorAll("#diagQuick .dq").forEach(b => {
  b.onclick = () => { $("#diagInput").value = b.dataset.q || ""; sendDiag(); };
});
$("#diagInput").addEventListener("keydown", e => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter"){ e.preventDefault(); sendDiag(); }
});

document.querySelectorAll("[data-close]").forEach(el => {
  el.onclick = () => closeModal(el.dataset.close);
});
document.querySelectorAll(".modal").forEach(m => {
  m.addEventListener("click", e => { if (e.target === m) closeModal(m.id); });
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape"){
    if (!$("#diag").hidden) closeDiag();
    document.querySelectorAll(".modal.show").forEach(m => closeModal(m.id));
  }
  if ((e.metaKey || e.ctrlKey) && !e.altKey && ["1", "2", "3", "4"].includes(e.key)){
    e.preventDefault();
    location.href = { "1": "/projects", "2": "/models", "3": "/tools", "4": "/assets" }[e.key];
  }
});

$("#addBtn").onclick = () => openEdit();
$("#emptyAdd").onclick = () => openEdit();
$("#scanBtn").onclick = openScan;
$("#emptyScan").onclick = openScan;
$("#saveBtn").onclick = saveProject;
$("#aiBtn").onclick = aiFill;
$("#verifyBtn").onclick = verifyEdit;
const aiProviderSel = $("#aiProvider");
aiProviderSel.onchange = () => localStorage.setItem("aihub.aiProvider", aiProviderSel.value);
loadAiTools();
const autoVerifyBox = $("#autoVerify");
autoVerifyBox.checked = localStorage.getItem("aihub.autoVerify") === "1";
autoVerifyBox.onchange = () => localStorage.setItem("aihub.autoVerify", autoVerifyBox.checked ? "1" : "0");
$("#scanRun").onclick = runScan;
$("#scanImport").onclick = importSelected;
$("#ghBtn").onclick = openGithub;
$("#ghInspect").onclick = inspectGithub;
$("#ghImport").onclick = startGithubImport;
$("#ghUrl").addEventListener("keydown", e => {
  if (e.key === "Enter"){ e.preventDefault(); inspectGithub(); }
});
$("#ghDir").addEventListener("keydown", e => {
  if (e.key === "Enter"){ e.preventDefault(); startGithubImport(); }
});
$("#pPathPick").onclick = () => pickFolder("#pPath", "选择项目目录");
$("#ghDirPick").onclick = async () => {
  const res = await pickFolder("#ghDir", "选择安装目录");
  if (!res || !res.path) return;
  if (!res.empty && ghPlan){
    const name = String(ghPlan.slug || "").replace("/", "__");
    if (name){
      $("#ghDir").value = res.path.replace(/\/+$/, "") + "/" + name;
      toast("该目录非空，已改为在其中新建 " + name);
    }
  }
};
$("#logRefresh").onclick = loadLog;
$("#scanAll").onchange = e => {
  document.querySelectorAll("#scanList input[type=checkbox]:not(:disabled)")
    .forEach(el => el.checked = e.target.checked);
};
$("#scanRoots").value = "~/code\n~/Projects\n~/workspace";

refresh();
