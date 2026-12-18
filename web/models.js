const $ = s => document.querySelector(s);
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;" }[c]));

const TEMPLATES = [
  { name:"自定义", vendor:"", base_url:"", unit:"tokens", period:"month" },
  { name:"DeepSeek", vendor:"DeepSeek", base_url:"https://api.deepseek.com/v1", unit:"元", period:"total", bal:"deepseek" },
  { name:"智谱 AI", vendor:"智谱 AI", base_url:"https://open.bigmodel.cn/api/paas/v4", unit:"tokens", period:"month" },
  { name:"讯飞星火", vendor:"讯飞星火", base_url:"https://spark-api-open.xf-yun.com/v1", unit:"tokens", period:"total" },
  { name:"美团 LongCat", vendor:"美团 LongCat", base_url:"https://api.longcat.chat/openai/v1", unit:"tokens", period:"day" },
  { name:"硅基流动", vendor:"硅基流动", base_url:"https://api.siliconflow.cn/v1", unit:"元", period:"total", bal:"siliconflow" },
  { name:"商汤 SenseNova", vendor:"商汤 SenseNova", base_url:"https://api.sensenova.cn/compatible-mode/v1", unit:"次", period:"5h" },
  { name:"魔搭 ModelScope", vendor:"魔搭 ModelScope", base_url:"https://api-inference.modelscope.cn/v1", unit:"请求", period:"day" },
  { name:"阿里百炼", vendor:"阿里百炼", base_url:"https://dashscope.aliyuncs.com/compatible-mode/v1", unit:"tokens", period:"total" },
  { name:"火山方舟", vendor:"火山方舟", base_url:"https://ark.cn-beijing.volces.com/api/v3", unit:"tokens", period:"total" },
  { name:"百度千帆", vendor:"百度千帆", base_url:"https://qianfan.baidubce.com/v2", unit:"tokens", period:"total" },
  { name:"Kimi 开放平台", vendor:"Kimi", base_url:"https://api.moonshot.cn/v1", unit:"元", period:"total", bal:"moonshot" },
  { name:"MiniMax", vendor:"MiniMax", base_url:"https://api.minimax.chat/v1", unit:"元", period:"total" },
  { name:"百川智能", vendor:"百川智能", base_url:"https://api.baichuan-ai.com/v1", unit:"元", period:"total" },
  { name:"OpenRouter", vendor:"OpenRouter", base_url:"https://openrouter.ai/api/v1", unit:"请求", period:"day", bal:"openrouter" },
  { name:"Groq", vendor:"Groq", base_url:"https://api.groq.com/openai/v1", unit:"请求", period:"day" }
];

const BAL_PRESETS = {
  deepseek:    { base:"origin", path:"/user/balance", field:"balance_infos[0].total_balance", unit:"元" },
  moonshot:    { base:"root", path:"/users/me/balance", field:"data.available_balance", unit:"元" },
  siliconflow: { base:"root", path:"/user/info", field:"data.balance", unit:"元" },
  openrouter:  { base:"root", path:"/credits", field:"data.total_credits", field2:"data.total_usage", unit:"美元" }
};

function balPresetOf(cfg){
  if (!cfg) return "none";
  for (const key in BAL_PRESETS){
    const p = BAL_PRESETS[key];
    if (p.path === cfg.path && p.field === cfg.field && (p.field2 || "") === (cfg.field2 || "")) return key;
  }
  return "custom";
}

function syncBalFields(){
  $("#balCustom").hidden = $("#mBalPreset").value !== "custom";
}

const STATUS = {
  ok:      { label:"可用",     cls:"ok" },
  low:     { label:"额度紧张", cls:"low" },
  empty:   { label:"已用尽",   cls:"empty" },
  expired: { label:"已过期",   cls:"expired" },
  off:     { label:"已停用",   cls:"off" }
};
const PERIOD = { day:"每天", month:"每月", "5h":"每 5 小时", total:"一次性", none:"不限" };

let accounts = [], filter = "all", editing = null, toastTimer = null;

async function api(url, body){
  const opt = body === undefined ? {} : {
    method:"POST", headers:{ "Content-Type":"application/json", "X-AIHub":"1" }, body: JSON.stringify(body)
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

function fmtNum(n){
  n = Number(n) || 0;
  if (n >= 100000000) return (n / 100000000).toFixed(n % 100000000 ? 1 : 0) + " 亿";
  if (n >= 10000) return (n / 10000).toFixed(n % 10000 ? 1 : 0) + " 万";
  return String(Math.round(n));
}

async function refresh(){
  try{
    const data = await api("/api/models");
    accounts = data.accounts || [];
    render();
  }catch(err){
    $("#summary").textContent = "服务未连接";
  }
}

function renderFilters(){
  const count = st => accounts.filter(a => st === "all" || a.status === st).length;
  const items = [["all","全部"],["ok","可用"],["low","额度紧张"],["empty","已用尽"],["expired","已过期"],["off","已停用"]];
  $("#filters").innerHTML = items.map(([k, label]) =>
    '<div class="row ' + (filter === k ? "on" : "") + '" data-f="' + k + '">' +
      '<span class="dot"></span><span class="n">' + label + '</span><span class="m">' + count(k) + '</span></div>'
  ).join("");
  $("#filters").querySelectorAll("[data-f]").forEach(el => {
    el.onclick = () => { filter = el.dataset.f; render(); };
  });
}

function fmtQuota(n, unit){
  n = Number(n) || 0;
  if (unit === "元") return "¥" + (n % 1 ? n.toFixed(2) : String(n));
  if (unit === "美元") return "$" + (n % 1 ? n.toFixed(2) : String(n));
  return fmtNum(n);
}

function quotaCell(a){
  const q = a.quota || {}, limit = Number(q.limit) || 0, used = Number(q.used) || 0;
  const unit = q.unit || "", money = unit === "元" || unit === "美元";
  const hasBal = a.balance !== null && a.balance !== undefined && a.balance !== "";
  const balLine = hasBal
    ? '<div class="qtext">余额 ' + fmtQuota(a.balance, a.balance_unit || unit) +
      (a.balance_at ? ' · ' + esc(String(a.balance_at).slice(5, 16)) : '') + '</div>'
    : "";
  if (!limit) return '<span class="qtext faint">未填写</span>' + balLine;
  const pct = Math.min(100, used / limit * 100);
  const cls = pct >= 100 ? "full" : pct >= 80 ? "warn" : "";
  const tail = money ? "" : " " + esc(unit);
  const period = (money && q.period === "total") ? "" : QPERIOD(q.period);
  return '<div class="bar"><i class="' + cls + '" style="width:' + pct.toFixed(1) + '%"></i></div>' +
    '<div class="qtext">' + fmtQuota(used, unit) + ' / ' + fmtQuota(limit, unit) + tail +
    (period ? ' · ' + period : "") + '</div>' + balLine;
}
function QPERIOD(p){ return PERIOD[p] || ""; }

function capTags(m){
  const c = m.caps;
  if (!c) return "";
  let out = "";
  if (c.vision) out += '<span class="mtag">视觉</span>';
  if (c.tools) out += '<span class="mtag">工具</span>';
  if (c.code === "strong") out += '<span class="mtag">强代码</span>';
  else if (c.code === "weak") out += '<span class="mtag">弱代码</span>';
  if (Number(c.context) > 0) out += '<span class="mtag">' + Number(c.context) + 'K</span>';
  return out;
}

const MODEL_LIMIT = 3;
const expandedChips = new Set();

function row(a){
  const st = STATUS[a.status] || STATUS.ok;
  const models = a.models || [];
  const open = expandedChips.has(a.id);
  const visible = open ? models : models.slice(0, MODEL_LIMIT);
  const chips = models.length
    ? visible.map(m => '<span class="mchip" title="' + esc(m.model_id) + '">' + esc(m.name) + capTags(m) + '</span>').join("") +
      (models.length > MODEL_LIMIT
        ? '<button class="chip-more" data-act="chip-more" data-id="' + esc(a.id) + '">' +
          (open ? "收起" : "+" + (models.length - MODEL_LIMIT)) + '</button>'
        : "")
    : '<span class="faint">未填写</span>';
  return '<tr data-id="' + esc(a.id) + '">' +
    '<td><div class="vendor">' + esc(a.vendor) + '<span class="proto">' + esc(a.protocol || "openai") + '</span></div>' +
      '<div class="url" title="' + esc(a.base_url || "") + '">' + esc(a.base_url || "未填写地址") + '</div></td>' +
    '<td><div class="chips">' + chips + '</div></td>' +
    '<td>' + quotaCell(a) + '</td>' +
    '<td><span class="mono">' + esc(a.key_hint || "未配置") + '</span></td>' +
    '<td class="mono muted">' + (a.expire_at ? esc(a.expire_at) : "长期") + '</td>' +
    '<td><span class="st ' + st.cls + '"><span class="d"></span>' + st.label + '</span></td>' +
    '<td><div class="ops">' +
      '<button class="btn subtle" data-act="copy" data-id="' + esc(a.id) + '">复制 Key</button>' +
      '<button class="btn subtle" data-act="edit" data-id="' + esc(a.id) + '">编辑</button>' +
      '<button class="btn subtle danger" data-act="del" data-id="' + esc(a.id) + '">删除</button>' +
    '</div></td></tr>';
}

function render(){
  const list = filter === "all" ? accounts : accounts.filter(a => a.status === filter);
  const modelCount = accounts.reduce((n, a) => n + (a.models || []).length, 0);
  const warn = accounts.filter(a => a.status === "expired" || a.status === "empty").length;
  $("#summary").textContent = accounts.length
    ? accounts.length + " 个平台 · " + modelCount + " 个模型" + (warn ? " · " + warn + " 个需处理" : "")
    : "暂无记录";
  $("#empty").hidden = accounts.length > 0;
  $("#panel").hidden = accounts.length === 0 || list.length === 0;
  $("#rows").innerHTML = list.map(row).join("");
  if (accounts.length && !list.length){
    $("#rows").innerHTML = '<tr><td colspan="7" class="muted" style="padding:28px;text-align:center">该筛选下没有记录</td></tr>';
    $("#panel").hidden = false;
  }
  renderFilters();
  bindOps();
}

function bindOps(){
  document.querySelectorAll("[data-act]").forEach(btn => {
    btn.onclick = () => {
      const a = accounts.find(x => x.id === btn.dataset.id);
      if (!a) return;
      if (btn.dataset.act === "edit") openEdit(a);
      if (btn.dataset.act === "copy") copyKey(a);
      if (btn.dataset.act === "del") removeAccount(a);
      if (btn.dataset.act === "chip-more"){
        if (expandedChips.has(a.id)) expandedChips.delete(a.id); else expandedChips.add(a.id);
        render();
        return;
      }
    };
  });
}

async function copyKey(a){
  const r = await api("/api/models/copy", { id: a.id });
  toast(r.ok ? "已复制到剪贴板" : (r.message || "复制失败"));
}

function mergeModels(existing, ids){
  const lines = String(existing || "").split("\n").map(s => s.trim()).filter(Boolean);
  const seen = new Set(lines.map(l => (l.includes("|") ? l.split("|")[1] : l).trim()));
  for (const id of ids){
    if (!seen.has(id)){ lines.push(id); seen.add(id); }
  }
  return lines.join("\n");
}

// ---------------- 模型能力标签 ----------------

let capsMap = {};
const DEFAULT_CAPS = { vision:false, tools:false, code:"normal", speed:"normal", price:"normal", context:0 };

function parseModelRows(text){
  return String(text || "").split("\n").map(s => s.trim()).filter(Boolean).map(line => {
    if (!line.includes("|")) return { name:line, model_id:line };
    const parts = line.split("|");
    const mid = (parts[1] || "").trim();
    return { name:(parts[0] || "").trim() || mid, model_id:mid };
  }).filter(m => m.model_id);
}

function capOpts(pairs, cur){
  return pairs.map(([v, t]) => '<option value="' + v + '"' + (v === cur ? " selected" : "") + '>' + t + '</option>').join("");
}

function readCapsRow(row){
  const c = {};
  row.querySelectorAll("[data-k]").forEach(el => {
    c[el.dataset.k] = el.type === "checkbox" ? el.checked
      : el.dataset.k === "context" ? Number(el.value) || 0 : el.value;
  });
  capsMap[row.dataset.mid] = c;
}

function collectCaps(){
  $("#capsBox").querySelectorAll(".caps-row").forEach(readCapsRow);
  return capsMap;
}

function renderCaps(skipCollect){
  const box = $("#capsBox");
  if (!skipCollect && box.querySelector(".caps-row")) collectCaps();
  const rows = parseModelRows($("#mModels").value);
  if (!rows.length){
    box.innerHTML = '<div class="caps-empty">先填写上面的模型列表</div>';
    return;
  }
  box.innerHTML =
    '<div class="caps-head"><span>模型</span><span>视觉</span><span>代码</span><span>上下文</span><span>速度</span><span>价格</span><span>工具</span></div>' +
    rows.map(m => {
      const c = Object.assign({}, DEFAULT_CAPS, capsMap[m.model_id] || {});
      return '<div class="caps-row" data-mid="' + esc(m.model_id) + '">' +
        '<span class="nm" title="' + esc(m.model_id) + '">' + esc(m.name) + '</span>' +
        '<input type="checkbox" data-k="vision"' + (c.vision ? " checked" : "") + '>' +
        '<select data-k="code">' + capOpts([["strong","强"],["normal","中"],["weak","弱"]], c.code) + '</select>' +
        '<input type="number" min="0" max="10000" step="1" data-k="context" value="' + (Number(c.context) || 0) + '">' +
        '<select data-k="speed">' + capOpts([["fast","快"],["normal","中"],["slow","慢"]], c.speed) + '</select>' +
        '<select data-k="price">' + capOpts([["cheap","低"],["normal","中"],["high","高"]], c.price) + '</select>' +
        '<input type="checkbox" data-k="tools"' + (c.tools ? " checked" : "") + '>' +
      '</div>';
    }).join("");
  box.querySelectorAll(".caps-row").forEach(row => {
    row.querySelectorAll("[data-k]").forEach(el => el.addEventListener("change", () => readCapsRow(row)));
  });
}

// 按模型名推测能力，仅作为初始建议，保存前可逐项修改
function guessCaps(mid){
  const id = String(mid || "").toLowerCase();
  const c = Object.assign({}, DEFAULT_CAPS);
  if (/glm-[\d.]+v\b|vision|(^|[-_])vl([-_]|$)|qwen.*vl|llava|omni|claude|gemini|gpt-4o|gpt-4\.1|gpt-5/.test(id)) c.vision = true;
  if (/coder|code|claude|gpt-5|o[34]|deepseek-(v3|r1)|glm-(4\.6|4\.7|5)|kimi-k(2|3)|qwen.*(max|coder)|sonnet|opus/.test(id)) c.code = "strong";
  else if (/flash|air|mini|lite|turbo|small|[1-8]b\b/.test(id)) c.code = "weak";
  if (/flash|air|mini|lite|turbo|highspeed|haiku/.test(id)) c.speed = "fast";
  if (/flash|free|air|lite|mini|turbo/.test(id)) c.price = "cheap";
  if (/claude|gpt|gemini|glm|kimi|qwen|deepseek|mistral|llama/.test(id)) c.tools = true;
  return c;
}

function applyGuessCaps(){
  const rows = parseModelRows($("#mModels").value);
  if (!rows.length){ toast("先填写模型列表"); return; }
  if (!confirm("将按模型名称推测能力，并覆盖当前已填内容，继续？")) return;
  rows.forEach(m => { capsMap[m.model_id] = guessCaps(m.model_id); });
  renderCaps(true);
  toast("已按名称推测，请核对后保存");
}

async function fetchForModal(){
  const btn = $("#fetchBtn");
  btn.disabled = true;
  btn.textContent = "获取中…";
  try{
    const r = await api("/api/models/fetch", {
      id: editing ? editing.id : "",
      base_url: $("#mBaseUrl").value.trim(),
      protocol: $("#mProtocol").value,
      key: $("#mKey").value.trim()
    });
    if (!r.ok){ toast(r.message || "获取失败"); return; }
    $("#mModels").value = mergeModels($("#mModels").value, r.models || []);
    renderCaps();
    toast("获取到 " + r.models.length + " 个模型，保存后生效");
  }catch(err){
    toast("获取失败：" + err.message);
  }finally{
    btn.disabled = false;
    btn.textContent = "从接口获取";
  }
}

async function testKey(){
  const btn = $("#testKeyBtn"), hint = $("#keyHint");
  btn.disabled = true;
  btn.textContent = "测试中…";
  try{
    const r = await api("/api/models/test", {
      id: editing ? editing.id : "",
      base_url: $("#mBaseUrl").value.trim(),
      protocol: $("#mProtocol").value,
      key: $("#mKey").value.trim(),
      models: $("#mModels").value
    });
    hint.className = "hint " + (r.ok ? "ok" : "err");
    hint.textContent = (r.ok ? "✓ " : "✕ ") + r.message + (r.latency ? " · " + r.latency + "ms" : "");
  }catch(err){
    hint.className = "hint err";
    hint.textContent = "✕ 测试失败：" + err.message;
  }finally{
    btn.disabled = false;
    btn.textContent = "测试连接";
  }
}

async function removeAccount(a){
  if (!confirm("删除「" + a.vendor + "」？钥匙串中的 key 也会一并删除。")) return;
  const r = await api("/api/models/delete", { id: a.id });
  toast(r.ok ? "已删除" : (r.message || "删除失败"));
  refresh();
}

async function refreshBalances(){
  const target = accounts.filter(a => a.balance_supported);
  if (!target.length){ toast("当前没有支持自动查余额的平台"); return; }
  const btn = $("#balanceBtn");
  btn.disabled = true;
  btn.textContent = "查询中…";
  let ok = 0, failed = 0, lastMsg = "";
  try{
    for (const a of target){
      const r = await api("/api/models/balance", { id: a.id });
      if (r.ok) ok++; else { failed++; lastMsg = r.message || lastMsg; }
    }
  }catch(err){
    lastMsg = err.message;
  }finally{
    btn.disabled = false;
    btn.textContent = "刷新余额";
  }
  toast(ok ? "已更新 " + ok + " 个平台余额" + (failed ? "，" + failed + " 个失败" : "")
           : ("查询失败：" + (lastMsg || "请检查网络")));
  refresh();
}

function fillTemplates(){
  $("#mTemplate").innerHTML = TEMPLATES.map((t, i) =>
    '<option value="' + i + '">' + esc(t.name) + '</option>').join("");
  $("#mTemplate").onchange = () => {
    const t = TEMPLATES[Number($("#mTemplate").value)] || TEMPLATES[0];
    $("#mVendor").value = t.vendor;
    $("#mBaseUrl").value = t.base_url;
    $("#mQuotaUnit").value = t.unit;
    $("#mQuotaPeriod").value = t.period;
    $("#mBalPreset").value = t.bal || "none";
    syncBalFields();
  };
}

function openEdit(a){
  editing = a || null;
  $("#editTitle").textContent = a ? "编辑平台" : "添加平台";
  $("#mTemplate").value = "0";
  $("#mVendor").value = a ? a.vendor || "" : "";
  $("#mBaseUrl").value = a ? a.base_url || "" : "";
  $("#mProtocol").value = a ? a.protocol || "openai" : "openai";
  $("#mKey").value = "";
  $("#mKey").placeholder = a && a.key_hint && a.key_hint !== "未配置"
    ? "已保存 " + a.key_hint + "，留空则不修改" : "粘贴 key，写入钥匙串";
  $("#keyHint").className = "hint";
  $("#keyHint").textContent = "编辑时留空表示不修改已保存的 key。";
  $("#mModels").value = a ? (a.models || []).map(m => m.name === m.model_id ? m.model_id : m.name + "|" + m.model_id).join("\n") : "";
  $("#capsBox").innerHTML = "";
  capsMap = {};
  (a ? a.models || [] : []).forEach(m => {
    if (m && m.caps) capsMap[m.model_id] = Object.assign({}, m.caps);
  });
  renderCaps();
  const q = a ? a.quota || {} : {};
  $("#mQuotaLimit").value = Number(q.limit) || "";
  $("#mQuotaUsed").value = Number(q.used) || "";
  $("#mQuotaUnit").value = q.unit || "tokens";
  $("#mQuotaPeriod").value = q.period || "month";
  const cfg = a ? a.balance_cfg : null;
  $("#mBalPreset").value = a ? balPresetOf(cfg) : "none";
  $("#mBalPath").value = cfg ? cfg.path || "" : "";
  $("#mBalField").value = cfg ? cfg.field || "" : "";
  $("#mBalField2").value = cfg ? cfg.field2 || "" : "";
  $("#mBalUnit").value = cfg && cfg.unit ? cfg.unit : "元";
  syncBalFields();
  $("#mExpire").value = a ? a.expire_at || "" : "";
  $("#mNote").value = a ? a.note || "" : "";
  $("#mEnabled").checked = a ? a.enabled !== false : true;
  $("#editModal").classList.add("show");
  setTimeout(() => $("#mVendor").focus(), 30);
}

function closeEdit(){ $("#editModal").classList.remove("show"); }

async function save(){
  const rows = parseModelRows($("#mModels").value);
  const caps = collectCaps(), capsOut = {};
  rows.forEach(m => { if (caps[m.model_id]) capsOut[m.model_id] = caps[m.model_id]; });
  const payload = {
    id: editing ? editing.id : "",
    vendor: $("#mVendor").value.trim(),
    base_url: $("#mBaseUrl").value.trim(),
    protocol: $("#mProtocol").value,
    key: $("#mKey").value.trim(),
    models: $("#mModels").value,
    caps: capsOut,
    quota: {
      limit: $("#mQuotaLimit").value || 0,
      used: $("#mQuotaUsed").value || 0,
      unit: $("#mQuotaUnit").value,
      period: $("#mQuotaPeriod").value
    },
    expire_at: $("#mExpire").value,
    note: $("#mNote").value.trim(),
    enabled: $("#mEnabled").checked
  };
  if (!payload.vendor){ toast("请填写平台名称"); return; }
  const bp = $("#mBalPreset").value;
  if (bp === "custom"){
    const path = $("#mBalPath").value.trim(), field = $("#mBalField").value.trim();
    if (!path || !field){ toast("自定义余额接口需要填写路径和字段"); return; }
    payload.balance_cfg = { base:"root", path, field, field2:$("#mBalField2").value.trim(), unit:$("#mBalUnit").value };
  } else {
    payload.balance_cfg = bp === "none" ? null : Object.assign({}, BAL_PRESETS[bp]);
  }
  const btn = $("#saveBtn");
  btn.disabled = true;
  try{
    const r = await api("/api/models/save", payload);
    if (r.ok){ closeEdit(); toast("已保存"); refresh(); }
    else toast(r.message || "保存失败");
  }catch(err){
    toast("保存失败：" + err.message);
  }finally{
    btn.disabled = false;
  }
}

document.querySelectorAll("[data-close]").forEach(el => { el.onclick = closeEdit; });
$("#editModal").addEventListener("click", e => { if (e.target.id === "editModal") closeEdit(); });
document.addEventListener("keydown", e => {
  if (e.key === "Escape") closeEdit();
  if ((e.metaKey || e.ctrlKey) && !e.altKey && ["1", "2", "3", "4"].includes(e.key)){
    e.preventDefault();
    location.href = { "1": "/projects", "2": "/models", "3": "/tools", "4": "/assets" }[e.key];
  }
});
$("#addBtn").onclick = () => openEdit(null);
$("#emptyAdd").onclick = () => openEdit(null);
$("#saveBtn").onclick = save;
$("#fetchBtn").onclick = fetchForModal;
$("#mModels").addEventListener("input", () => renderCaps());
$("#guessCapsBtn").onclick = applyGuessCaps;
$("#balanceBtn").onclick = refreshBalances;
$("#mBalPreset").onchange = syncBalFields;
$("#testKeyBtn").onclick = testKey;

fillTemplates();
refresh();
setInterval(refresh, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
