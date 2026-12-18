const $ = s => document.querySelector(s);
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;" }[c]));
let data = { tools: [], http: [], clis: [], env: { managers: [], runtimes: [] } }, toastTimer = null;

async function api(url, body){
  const opt = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-AIHub": "1" }, body: JSON.stringify(body)
  };
  const res = await fetch(url, opt);
  return await res.json();
}

function toast(msg){
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
}

function timeAgo(ts){
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return s + " 秒前";
  if (s < 3600) return Math.floor(s / 60) + " 分钟前";
  if (s < 86400) return Math.floor(s / 3600) + " 小时前";
  return Math.floor(s / 86400) + " 天前";
}

function claudeCli(){
  return (data.clis || []).find(c => c.id === "claude") || null;
}

function claudeBindRows(){
  const c = claudeCli();
  if (!c) return '<div class="empty-row">加载中…</div>';
  if (c.external) return '<div class="bind-hint">外部管理中，AI Hub 已暂停 Claude Code 全局绑定、验证与恢复。<a href="/agents">管理模式 →</a></div>';
  const b = c.binding;
  const st = c.settings || {};
  const verify = c.verify || {};
  const models = c.models || [];

  let stateTag = '<span class="tag">未绑定</span>';
  if (b){
    if (st.state === "synced") stateTag = '<span class="tag">已同步</span>';
    else if (st.state === "drift") stateTag = '<span class="tag warn">配置被外部修改</span>';
    else if (st.state === "missing") stateTag = '<span class="tag warn">配置缺失</span>';
    else if (st.state === "invalid") stateTag = '<span class="tag warn">配置无法解析</span>';
  }
  const verifyTag = verify.at
    ? '<span class="tag' + (verify.ok ? "" : " warn") + '" title="' + esc(verify.message || "") + '">' +
      (verify.ok ? "已验证" : "验证失败") + " · " + timeAgo(verify.at) + "</span>"
    : '<span class="tag">未验证</span>';

  const opts = models.map(m => {
    const selected = b && b.account === m.account && b.model === m.model;
    return '<option value="' + esc(m.account + "|" + m.model) + '"' + (selected ? " selected" : "") + ">" +
      esc(m.vendor + " · " + m.label + "（" + m.model + "）") + "</option>";
  }).join("");
  const selectHtml = opts
    ? '<select id="claudeModelSel">' + opts + "</select>"
    : '<select id="claudeModelSel" disabled><option value="">模型页里没有可用的 Anthropic 兼容账号</option></select>';
  const keyMode = b ? (b.key_mode === "plain" ? "plain" : "helper") : "helper";
  const keyHtml = '<select id="claudeKeyMode">' +
    '<option value="helper"' + (keyMode === "helper" ? " selected" : "") + ">密钥：钥匙串动态读取</option>" +
    '<option value="plain"' + (keyMode === "plain" ? " selected" : "") + ">密钥：写入配置（兼容性最好）</option>" +
    "</select>";

  let hints = "";
  if (!c.available){
    hints += '<div class="bind-hint warn">没有检测到 claude 命令，安装后刷新即可。</div>';
  }
  if (b){
    hints += '<div class="bind-hint">当前：' + esc((b.vendor || "") + " · " + b.model) +
      '；配置文件：' + esc(c.config_path) + "</div>";
  }else{
    hints += '<div class="bind-hint">还没有绑定模型。选择后会写入 ' + esc(c.config_path) +
      "，终端新开的 claude 会话自动使用该模型。</div>";
  }
  if (st.state === "drift"){
    hints += '<div class="bind-hint warn">' + esc(st.detail || "") + "，点「切换模型」可重新写入。</div>";
  }else if (st.state === "missing" || st.state === "invalid"){
    hints += '<div class="bind-hint bad">' + esc(st.detail || "") + "</div>";
  }
  if (verify.at) hints += '<div class="bind-hint ' + (verify.ok ? "ok" : "bad") + '">最近验证：' + esc(verify.message || "") + "</div>";
  (c.conflicts || []).forEach(x => {
    hints += '<div class="bind-hint warn">' + esc(x.file) + " 里设置了 " + esc(x.keys.join("、")) +
      "，可能覆盖这里的配置。</div>";
  });

  return '<div class="bind-row">' +
      '<span class="dot' + (c.available ? " on" : "") + '"></span>' +
      '<span class="name">Claude Code</span>' +
      '<span class="tag">' + (c.available ? esc(c.version || "已安装") : "未安装") + "</span>" +
      stateTag + verifyTag +
      '<span class="spacer"></span>' +
      '<span class="detail" title="' + esc(c.path || "") + '">' + esc(c.path || "") + "</span>" +
    "</div>" +
    '<div class="bind-row">' + selectHtml + keyHtml +
      '<button class="btn primary" id="bindClaudeBtn"' +
      (c.available && models.length ? "" : " disabled") + ">切换模型</button>" +
    "</div>" + hints;
}

function wireClaudeBind(){
  const btn = $("#bindClaudeBtn");
  if (!btn) return;
  btn.onclick = async () => {
    const raw = $("#claudeModelSel").value || "";
    const cut = raw.indexOf("|");
    if (cut < 0){ toast("请先选择一个模型"); return; }
    if (!confirm("将修改 Claude Code 全局配置。如果使用 CC Switch，请取消并在 Agents 页面选择外部管理。仍要写入吗？")) return;
    btn.disabled = true;
    btn.textContent = "写入中…";
    try{
      const res = await api("/api/clis/bind", {
        cli: "claude",
        account: raw.slice(0, cut),
        model: raw.slice(cut + 1),
        key_mode: $("#claudeKeyMode").value
      });
      toast(res.message || (res.ok ? "已切换" : "切换失败"));
      await refresh();
    }catch(err){
      toast("切换失败：" + err.message);
    }finally{
      btn.disabled = false;
      btn.textContent = "切换模型";
    }
  };
}

function builtinRows(){
  const rows = data.tools.filter(t => t.kind !== "custom");
  return rows.map(t => {
    const caps = t.files ? '<span class="tag">可读代码</span>' : '<span class="tag">仅上下文</span>';
    return '<div class="row" data-id="' + esc(t.id) + '">' +
      '<span class="dot' + (t.available ? " on" : "") + '"></span>' +
      '<span class="name">' + esc(t.label) + "</span>" + caps +
      '<span class="detail" title="' + esc(t.detail) + '">' + esc(t.detail) + "</span>" +
      '<span class="spacer"></span>' +
      '<span class="tag">' + (t.available ? "可用" : "不可用") + "</span>" +
      "</div>";
  }).join("");
}

function envRows(){
  const env = data.env || { managers: [], runtimes: [] };
  const parts = [];
  (env.runtimes || []).forEach(r => {
    if (!r.version) return;
    parts.push('<div class="row">' +
      '<span class="dot on"></span>' +
      '<span class="name">' + esc(r.label) + "</span>" +
      '<span class="tag">' + esc(r.id) + "</span>" +
      '<span class="spacer"></span>' +
      '<span class="tag">' + esc(r.version) + "</span>" +
      "</div>");
  });
  (env.managers || []).forEach(m => {
    let detail = m.detail || "";
    if (m.versions && m.versions.length) detail += " · 已装 " + m.versions.length + " 个版本";
    parts.push('<div class="row">' +
      '<span class="dot' + (m.available ? " on" : "") + '"></span>' +
      '<span class="name">' + esc(m.label) + "</span>" +
      '<span class="tag">' + esc(m.desc) + "</span>" +
      '<span class="detail" title="' + esc(detail) + '">' + esc(detail) + "</span>" +
      '<span class="spacer"></span>' +
      '<span class="tag">' +
        (m.available ? "已装" : "未装") + "</span>" +
      "</div>");
  });
  return parts.length ? parts.join("") :
    '<div class="empty-row">未探测到环境工具</div>';
}

function httpRows(){
  const list = data.http || [];
  if (!list.length){
    return '<div class="empty-row">还没有可用账号。到「模型」页添加 OpenAI / Anthropic 兼容平台，填好 Base URL、Key 和模型后会自动出现在这里。</div>';
  }
  return list.map(a => {
    const names = (a.models || []).map(m => m.model_id).join("、");
    return '<div class="row">' +
      '<span class="dot on"></span>' +
      '<span class="name">' + esc(a.vendor) + "</span>" +
      '<span class="tag">' + (a.protocol === "anthropic" ? "Anthropic" : a.protocol === "responses" ? "Responses" : "OpenAI") + "</span>" +
      '<span class="tag">仅上下文</span>' +
      '<span class="detail" title="' + esc(names) + '">' + esc(names) + "</span>" +
      '<span class="spacer"></span>' +
      '<span class="tag">' + (a.models || []).length + " 个模型</span>" +
      "</div>";
  }).join("");
}

function customRows(){
  const list = data.tools.filter(t => t.kind === "custom");
  if (!list.length){
    return '<div class="empty-row">还没有自定义 CLI。点右上角「添加 CLI」，填一条命令模板即可接入 codex、gemini-cli 等工具。</div>';
  }
  return list.map(t => {
    const mode = t.input === "stdin" ? "stdin" : "arg";
    return '<div class="row" data-id="' + esc(t.id) + '">' +
      '<span class="dot' + (t.available ? " on" : "") + '"></span>' +
      '<span class="name">' + esc(t.label) + "</span>" +
      '<span class="tag">' + mode + "</span>" +
      '<span class="cmd" title="' + esc(t.command) + '">' + esc(t.command) + "</span>" +
      '<span class="spacer"></span>' +
      '<span class="tag' + (t.available ? "" : " warn") + '">' + (t.enabled ? (t.available ? "可用" : "未找到命令") : "已停用") + "</span>" +
      '<span class="ops">' +
        '<button class="btn subtle" data-test="' + esc(t.tool_id) + '">测试</button>' +
        '<button class="btn subtle" data-edit="' + esc(t.tool_id) + '">编辑</button>' +
        '<button class="btn danger" data-del="' + esc(t.tool_id) + '">删除</button>' +
      "</span></div>";
  }).join("");
}

function render(){
  $("#claudeBind").innerHTML = claudeBindRows();
  wireClaudeBind();
  $("#builtinList").innerHTML = builtinRows();
  $("#envList").innerHTML = envRows();
  $("#httpList").innerHTML = httpRows();
  $("#customList").innerHTML = customRows();
  hubLocate(".row[data-id]");
  const avail = data.tools.filter(t => t.available).length;
  const custom = data.tools.filter(t => t.kind === "custom").length;
  const claude = claudeCli();
  const bound = claude && claude.binding ? " · Claude 已绑定 " + claude.binding.model : "";
  $("#restoreClaudeBtn").disabled = !claude || claude.external || !claude.has_backup;
  $("#verifyClaudeBtn").disabled = !claude || claude.external || !claude.binding;
  $("#summary").textContent = avail + " 个可用后端 · " + custom + " 个自定义 CLI · " +
    ((data.http || []).length) + " 个兼容账号" + bound;
  document.querySelectorAll("[data-edit]").forEach(b => b.onclick = () => openEdit(b.dataset.edit));
  document.querySelectorAll("[data-del]").forEach(b => b.onclick = () => delTool(b.dataset.del));
  document.querySelectorAll("[data-test]").forEach(b => b.onclick = () => testTool(b.dataset.test, b));
}

const refresh = makeRefresh(collectPage, () => 30000);

async function collectPage(){
  try{
    const res = await api("/api/ai/tools");
    data = { tools: res.tools || [], http: res.http || [], clis: res.clis || [], env: data.env || { managers: [], runtimes: [] } };
    render();
  }catch(err){
    $("#summary").textContent = "服务未连接";
  }
  try{
    const env = await api("/api/env/status");
    data.env = env;
    render();
  }catch(err){}
}

function openEdit(id){
  const tool = (data.tools || []).find(t => t.kind === "custom" && t.tool_id === id);
  $("#toolTitle").textContent = tool ? "编辑 CLI 工具" : "添加 CLI 工具";
  $("#tID").value = tool ? tool.tool_id : "";
  $("#tLabel").value = tool ? tool.label : "";
  $("#tCommand").value = tool ? tool.command : "";
  $("#tInput").value = tool ? (tool.input || "arg") : "arg";
  $("#tTimeout").value = tool ? tool.timeout : 300;
  $("#tEnabled").checked = tool ? tool.enabled !== false : true;
  $("#toolModal").classList.add("show");
  setTimeout(() => $("#tLabel").focus(), 40);
}

function closeEdit(){ $("#toolModal").classList.remove("show"); }

async function saveTool(){
  const payload = {
    id: $("#tID").value,
    label: $("#tLabel").value.trim(),
    command: $("#tCommand").value.trim(),
    input: $("#tInput").value,
    timeout: $("#tTimeout").value || 300,
    enabled: $("#tEnabled").checked
  };
  if (!payload.command){ toast("请填写命令模板"); return; }
  const btn = $("#saveBtn");
  btn.disabled = true;
  try{
    const res = await api("/api/ai/tools/save", payload);
    if (!res.ok){ toast(res.message || "保存失败"); return; }
    $("#tID").value = res.tool.id;
    toast(res.message || "已保存");
    await refresh();
    testTool(res.tool.id);
  }catch(err){
    toast("保存失败：" + err.message);
  }finally{
    btn.disabled = false;
  }
}

async function delTool(id){
  const tool = (data.tools || []).find(t => t.kind === "custom" && t.tool_id === id);
  if (!confirm("删除自定义工具「" + (tool ? tool.label : id) + "」？")) return;
  const res = await api("/api/ai/tools/delete", { id });
  if (res.ok){ toast("已删除"); refresh(); }
  else toast(res.message || "删除失败");
}

async function testTool(id, btn){
  if (btn){ btn.disabled = true; btn.textContent = "测试中…"; }
  try{
    const res = await api("/api/ai/tools/test", { id });
    toast(res.message || (res.ok ? "命令可用" : "测试失败"));
    if (res.ok && res.output) $("#summary").textContent = "测试输出：" + res.output.slice(0, 80);
  }catch(err){
    toast("测试失败：" + err.message);
  }finally{
    if (btn){ btn.disabled = false; btn.textContent = "测试"; }
  }
}

document.querySelectorAll("[data-close]").forEach(el => el.onclick = closeEdit);
$("#toolModal").addEventListener("click", e => { if (e.target.id === "toolModal") closeEdit(); });
document.addEventListener("keydown", e => {
  if (e.key === "Escape") closeEdit();
  if ((e.metaKey || e.ctrlKey) && !e.altKey && ["1", "2", "3", "4"].includes(e.key)){
    e.preventDefault();
    location.href = { "1": "/projects", "2": "/models", "3": "/tools", "4": "/assets" }[e.key];
  }
});
$("#addBtn").onclick = () => openEdit("");
$("#addBtn2").onclick = () => openEdit("");
$("#saveBtn").onclick = saveTool;
$("#refreshBtn").onclick = refresh;

$("#verifyClaudeBtn").onclick = async () => {
  const btn = $("#verifyClaudeBtn");
  btn.disabled = true;
  btn.textContent = "验证中…";
  try{
    const res = await api("/api/clis/verify", { cli: "claude", deep: true });
    toast(res.message || (res.ok ? "验证通过" : "验证失败"));
    await refresh();
  }catch(err){
    toast("验证失败：" + err.message);
  }finally{
    btn.disabled = !!claudeCli()?.external || !claudeCli()?.binding;
    btn.textContent = "验证";
  }
};

$("#restoreClaudeBtn").onclick = async () => {
  if (!confirm("恢复切换前的 Claude Code 配置？当前模型绑定会被清除，备份之后由 CC Switch 或手动写入的设置可能被覆盖。")) return;
  const res = await api("/api/clis/restore", { cli: "claude" });
  toast(res.message || (res.ok ? "已恢复" : "恢复失败"));
  if (res.ok) refresh();
};

refresh();
