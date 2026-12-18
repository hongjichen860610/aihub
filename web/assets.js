const $ = s => document.querySelector(s);
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const CATS = { project:"项目", cli:"CLI 工具", runtime:"运行时", dependency:"依赖",
  model:"模型缓存", container:"容器", service:"后台服务", other:"其他" };
const STATES = { running:"运行中", available:"已安装", stopped:"已停止", missing:"已失效", unknown:"未知" };
const PAGES = { projects:"项目页", tools:"工具页", models:"模型页" };
let data = { items:[], summary:{}, updated:0, config:{roots:[],exclude:[]} };
let quick = "all", viewMode = "table", limit = 200, current = null;
let jobTimer = null, toastTimer = null;
let snaps = [], diffData = null, diffKind = "all";

async function api(url, body){
  const opt = body === undefined ? {} : {
    method:"POST", headers:{ "Content-Type":"application/json", "X-AIHub":"1" }, body:JSON.stringify(body)
  };
  const res = await fetch(url, opt);
  return await res.json();
}
function fmtSize(b){
  b = Number(b) || 0;
  const units = ["B","KB","MB","GB","TB"];
  let i = 0, v = b;
  while (v >= 1024 && i < units.length - 1){ v /= 1024; i++; }
  return (i === 0 ? Math.round(v) : v.toFixed(v >= 100 ? 0 : 1)) + " " + units[i];
}
function fmtUpdated(ts){
  if (!ts) return "尚无扫描结果";
  try { return new Date(ts * 1000).toLocaleString("zh-CN", { hour12:false }); }
  catch(e){ return "时间未知"; }
}
function toast(msg){
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
}
function fmtDiffSize(b, signed){
  const n = Number(b) || 0;
  const sign = signed && n > 0 ? "+" : (signed && n < 0 ? "−" : "");
  return sign + fmtSize(Math.abs(n));
}
function fmtSnapTime(ts){
  if (!ts) return "时间未知";
  try { return new Date(ts * 1000).toLocaleString("zh-CN", { hour12:false }); }
  catch(e){ return "时间未知"; }
}
function snapLabel(s){
  return fmtSnapTime(s.created) + " · " + (s.count || 0) + " 项";
}
function fillSnapSelects(){
  const bs = $("#diffBase"), ts = $("#diffTarget");
  const oldBase = bs.value, oldTarget = ts.value;
  const opts = snaps.map(s => '<option value="' + esc(s.name) + '">' + esc(snapLabel(s)) + '</option>').join("");
  bs.innerHTML = opts || '<option value="">（暂无快照）</option>';
  ts.innerHTML = opts + '<option value="current">当前清单</option>';
  const hasBase = snaps.some(s => s.name === oldBase);
  bs.value = hasBase ? oldBase : (snaps[0] ? snaps[0].name : "");
  ts.value = (oldTarget === "current" || snaps.some(s => s.name === oldTarget)) ? oldTarget : "current";
}
function renderSnapList(){
  const box = $("#diffSnaps");
  if (!snaps.length){
    box.innerHTML = '<div class="summary">还没有快照。点右上角「保存快照」先留一份基线。</div>';
    return;
  }
  box.innerHTML = snaps.map(s =>
    '<div class="diff-snap"><b>' + esc(s.name.replace(/\.json$/, "")) + '</b>' +
    '<span>' + esc(snapLabel(s)) + '</span><span class="sp">' + fmtSize(s.file_size) + '</span>' +
    '<button type="button" data-name="' + esc(s.name) + '">删除</button></div>').join("");
  box.querySelectorAll("button[data-name]").forEach(btn => {
    btn.onclick = async () => {
      if (!window.confirm("删除快照 " + btn.dataset.name + "？删除后无法恢复。")) return;
      const r = await api("/api/assets/snapshot/delete", { name:btn.dataset.name });
      toast(r.message || (r.ok ? "快照已删除" : "删除失败"));
      await loadSnapshots();
      if (!$("#diffModal").hidden) await runDiff();
    };
  });
}
async function loadSnapshots(){
  try{
    const r = await api("/api/assets/snapshots");
    snaps = r.snapshots || [];
  }catch(e){ snaps = []; }
  fillSnapSelects();
  renderSnapList();
}
function changesHtml(row){
  if (row.kind === "added") return '<b>新出现</b> · ' + fmtSize(row.after && row.after.size);
  if (row.kind === "removed") return '<b>已消失</b> · 原 ' + fmtSize(row.before && row.before.size);
  if (!row.changes || !row.changes.length) return "—";
  return row.changes.map(c => {
    let a = c.before, b = c.after;
    if (c.field === "size"){ a = fmtSize(a); b = fmtSize(b); }
    if (typeof a === "boolean") a = a ? "是" : "否";
    if (typeof b === "boolean") b = b ? "是" : "否";
    return '<div><b>' + esc(c.label) + '</b> ' + esc(a) + ' → ' + esc(b) + '</div>';
  }).join("");
}
function renderDiff(){
  const stats = $("#diffStats"), rowsEl = $("#diffRows"), note = $("#diffNote");
  if (!diffData){
    stats.innerHTML = "";
    rowsEl.innerHTML = '<tr><td colspan="5" class="summary" style="text-align:center;padding:26px">选择对比对象后点「开始对比」</td></tr>';
    note.textContent = "按资产路径匹配；大小变化小于 1KB 视为噪声。快照仅保存在本机。";
    return;
  }
  const s = diffData.summary;
  const cards = [
    ["新增", s.added, fmtSize(s.added_size), "diff-new"],
    ["消失", s.removed, fmtSize(s.removed_size), "diff-gone"],
    ["变大", s.increased, "", "diff-up"],
    ["变小", s.decreased, "", "diff-down"],
    ["属性变化", s.changed, "", ""],
    ["空间净变化", s.size_delta, fmtDiffSize(s.size_delta, true),
      s.size_delta > 0 ? "diff-up" : (s.size_delta < 0 ? "diff-down" : "")],
  ];
  stats.innerHTML = cards.map(c => {
    const sub = c[0] === "空间净变化"
      ? "基准 " + fmtSize(s.total_before) + " → 当前 " + fmtSize(s.total_after)
      : (c[2] ? c[1] + " 项" : "项");
    return '<div class="stat"><div class="stat-label">' + esc(c[0]) + '</div>' +
      '<div class="stat-value ' + c[3] + '">' + esc(c[2] || c[1]) + '</div>' +
      '<div class="stat-sub">' + esc(sub) + '</div></div>';
  }).join("");
  const list = diffData.rows.filter(r => diffKind === "all" || r.kind === diffKind);
  if (!list.length){
    rowsEl.innerHTML = '<tr><td colspan="5" class="summary" style="text-align:center;padding:26px">没有符合条件的差异</td></tr>';
  } else {
    const kindLabel = { added:"新增", removed:"消失", increased:"变大", decreased:"变小", changed:"属性变化" };
    const kindClass = { added:"diff-new", removed:"diff-gone", increased:"diff-up", decreased:"diff-down", changed:"" };
    rowsEl.innerHTML = list.map(r => {
      const kc = kindClass[r.kind] || "";
      let delta = "—";
      if (r.kind === "added") delta = fmtSize(r.after && r.after.size);
      else if (r.kind === "removed") delta = "-" + fmtSize(r.before && r.before.size);
      else if (r.delta) delta = fmtDiffSize(r.delta, true);
      return '<tr><td><div class="' + kc + '">' + esc(r.name) + '</div>' +
        '<div class="path">' + esc(r.path || "—") + '</div></td>' +
        '<td class="num ' + kc + '">' + esc(delta) + '</td>' +
        '<td>' + esc(CATS[r.category] || r.category) + '</td>' +
        '<td class="' + kc + '">' + esc(kindLabel[r.kind] || r.kind) + '</td>' +
        '<td class="change-list">' + changesHtml(r) + '</td></tr>';
    }).join("");
  }
  note.textContent = "基准：" + fmtSnapTime(diffData.base_time) + " · 对比：" + fmtSnapTime(diffData.target_time) +
    " · 按资产路径匹配，小于 1KB 的大小变化视为噪声" +
    (diffData.truncated ? " · 仅展示前 1000 项" : "") + "。快照仅保存在本机。";
}
async function runDiff(){
  const base = $("#diffBase").value, target = $("#diffTarget").value;
  if (!base || !target){ toast("请先保存至少一份快照"); return; }
  $("#diffRun").disabled = true;
  try{
    const r = await api("/api/assets/diff?base=" + encodeURIComponent(base) + "&target=" + encodeURIComponent(target));
    if (!r.ok){
      diffData = null;
      toast(r.message || "对比失败");
    } else {
      diffData = r;
      diffKind = "all";
      document.querySelectorAll("#diffChips .chip").forEach(c => c.classList.toggle("on", c.dataset.kind === "all"));
      toast("对比完成：" + r.rows.length + " 项变化");
    }
    renderDiff();
  }catch(e){ toast("对比请求失败"); }
  finally{ $("#diffRun").disabled = false; }
}
const CONF_LABEL = { high:"高", medium:"中", low:"低", unknown:"未知" };
const RECLAIM_LABEL = { safe:"可回收", caution:"谨慎回收", keep:"不建议回收", unknown:"待确认" };
const AI_LABEL = { yes:"是", unknown:"未知", no:"否" };
function aiLabel(i){
  return AI_LABEL[i.ai_state] || (i.ai_related ? "是" : "否");
}
function evidenceHtml(rec){
  const conf = rec.confidence || "unknown";
  const items = (rec.evidence_items || []).map(e =>
    '<div class="evidence-row"><b>' + esc(e.label) + '</b><span>' + esc(e.value) + '</span></div>').join("");
  return '<div class="evidence-box"><div class="evidence-head"><span>来源证据链</span>' +
    '<span class="conf ' + conf + '">置信度 ' +
    esc(rec.confidence_label || CONF_LABEL[conf] || "未知") + '</span>' +
    '<span class="summary">AI 相关：' + aiLabel(rec) + '</span></div>' +
    (items || '<div class="summary">暂无证据</div>') + '</div>';
}
const EXPORT_FIELDS = [
  ["name","名称"], ["category","类别"], ["path","路径"], ["real_path","真实路径"],
  ["size","去重大小（字节）"], ["allocated_size","已分配（字节）"], ["total_size","总量（字节）"], ["scan_state","扫描状态"], ["exclusive_size","独占大小（字节）"], ["shared_size","共享大小（字节）"],
  ["shared_with","共享引用数"], ["file_count","文件数"], ["source","发现来源"], ["evidence","判定依据"],
  ["confidence_label","置信度"], ["status","状态"], ["created","创建时间"], ["modified","修改时间"],
  ["aihub_page","关联页面"], ["entity_id","关联ID"], ["tags","标签"], ["note","备注"], ["ignored","已忽略"],
  ["reclaimable_size","可回收大小（字节）"], ["reclaim_label","回收建议"], ["reclaim_reason","建议原因"]
];
function exportVal(i, key){
  if (key === "tags") return (i.tags || []).join(", ");
  if (key === "ignored") return i.ignored ? "是" : "否";
  if (key === "category") return CATS[i[key]] || i[key] || "";
  if (key === "status") return STATES[i[key]] || i[key] || "";
  if (key === "aihub_page") return PAGES[i[key]] || i[key] || "";
  return i[key] == null ? "" : i[key];
}
function csvCell(v){
  let s = v == null ? "" : String(v);
  if (/[",\n\r]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}
function downloadText(text, name, mime){
  const blob = new Blob([text], { type:mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
function updateExportNote(){
  const n = $("#exScope").value === "all" ? (data.items || []).length : filtered().length;
  $("#exNote").textContent = "将导出 " + n +
    " 项资产到本机文件，不联网。证据链已脱敏；路径保留完整本机路径，请妥善保管文件。";
}
function runExport(){
  const scope = $("#exScope").value, format = $("#exFormat").value;
  const arr = scope === "all" ? (data.items || []).slice() : filtered();
  const d = new Date(), pad = n => String(n).padStart(2, "0");
  const stamp = d.getFullYear() + "-" + pad(d.getMonth()+1) + "-" + pad(d.getDate()) +
    "-" + pad(d.getHours()) + "-" + pad(d.getMinutes()) + "-" + pad(d.getSeconds());
  if (format === "json"){
    const out = arr.map(i => {
      const o = {};
      EXPORT_FIELDS.forEach(f => { o[f[1]] = exportVal(i, f[0]); });
      o["AI 相关"] = aiLabel(i);
      o["证据链"] = (i.evidence_items || []).map(e => e.label + "：" + e.value).join("；");
      return o;
    });
    downloadText(JSON.stringify(out, null, 2), "aihub-assets-" + stamp + ".json",
      "application/json;charset=utf-8");
  } else {
    const head = EXPORT_FIELDS.map(f => f[1]).concat(["AI 相关", "证据链"]);
    const lines = [head.map(csvCell).join(",")];
    arr.forEach(i => {
      const vals = EXPORT_FIELDS.map(f => csvCell(exportVal(i, f[0])));
      vals.push(csvCell(aiLabel(i)));
      vals.push(csvCell((i.evidence_items || []).map(e => e.label + "：" + e.value).join("；")));
      lines.push(vals.join(","));
    });
    downloadText("\ufeff" + lines.join("\r\n"), "aihub-assets-" + stamp + ".csv",
      "text/csv;charset=utf-8");
  }
  $("#exportModal").hidden = true;
  toast("已导出 " + arr.length + " 项资产");
}
function fillSelect(sel, values, labelMap, firstLabel){
  const cur = sel.value;
  sel.innerHTML = '<option value="">' + firstLabel + '</option>' + values.map(v =>
    '<option value="' + esc(v) + '">' + esc((labelMap && labelMap[v]) || v) + '</option>').join("");
  sel.value = cur;
}
function fillFilters(){
  const cats = [], sources = [], states = [];
  (data.items || []).forEach(i => {
    if (i.category && cats.indexOf(i.category) < 0) cats.push(i.category);
    if (i.source && sources.indexOf(i.source) < 0) sources.push(i.source);
    if (i.status && states.indexOf(i.status) < 0) states.push(i.status);
  });
  fillSelect($("#fCat"), cats, CATS, "全部类别");
  fillSelect($("#fSource"), sources, null, "全部来源");
  fillSelect($("#fStatus"), states, STATES, "全部状态");
}
function filtered(){
  const q = ($("#q").value || "").toLowerCase().trim();
  const cat = $("#fCat").value, src = $("#fSource").value, ai = $("#fAi").value;
  const st = $("#fStatus").value, hub = $("#fHub").value, sort = $("#fSort").value;
  const minGB = Number($("#fMinGB").value || 0), after = $("#fAfter").value;
  const afterTs = after ? new Date(after + "T00:00:00").getTime() / 1000 : 0;
  let arr = (data.items || []).filter(i => {
    if (i.ignored) return false;
    if (q && (i.name + " " + i.path + " " + i.source + " " + i.evidence).toLowerCase().indexOf(q) < 0) return false;
    if (cat && i.category !== cat) return false;
    if (src && i.source !== src) return false;
    if (ai === "ai" && !i.ai_related) return false;
    if (ai === "non" && i.ai_related) return false;
    if (st && i.status !== st) return false;
    if (hub === "in" && !i.in_aihub) return false;
    if (hub === "out" && i.in_aihub) return false;
    if (minGB && (Number(i.size)||0) < minGB * 1024 * 1024 * 1024) return false;
    if (afterTs && (!i.created_ts || Number(i.created_ts) < afterTs)) return false;
    return true;
  });
  if (quick === "ai") arr = arr.filter(i => i.ai_related);
  if (quick === "recent") arr = arr.filter(i => i.created_ts && Date.now() / 1000 - i.created_ts <= 7 * 86400);
  if (quick === "big") arr = arr.filter(i => Number(i.size) >= 1024 * 1024 * 1024);
  if (quick === "reclaim") arr = arr.filter(i => Number(i.reclaimable_size) > 0);
  if (quick === "out") arr = arr.filter(i => !i.in_aihub);
  if (sort === "name") arr.sort((a,b) => String(a.name).localeCompare(String(b.name)));
  else if (sort === "time") arr.sort((a,b) => (b.created_ts||0) - (a.created_ts||0));
  else arr.sort((a,b) => (Number(b.size)||0) - (Number(a.size)||0));
  return arr;
}
function renderStats(){
  const s = data.summary || {};
  const cards = [
    [s.legacy ? "旧索引 · 请重新扫描" : "去重逻辑大小", fmtSize(s.total_size),
      s.legacy ? "旧统计可能重复" : "已分配约 " + fmtSize(s.allocated_size) + " · 不完整 " + s.incomplete + " 项"],
    ["文件总数", String(s.file_count||0), "按扫描结果累计"],
    ["共享占用", fmtSize(s.shared_size), "共享目录只计一次"],
    ["aihub 已收录", String(s.in_aihub_count||0), "项目 / 工具 / 运行时"],
    ["AI 相关", String(s.ai_count||0), "只是一个筛选标签"],
    ["近 7 天新增", String(s.recent_count||0), "按创建时间推测"],
    ["预计可回收（清空废纸篓后）", fmtSize(s.reclaim_size),
      (s.reclaim_count||0) + " 项 · 稳妥 " + fmtSize(s.reclaim_safe_size) +
      " / 谨慎 " + fmtSize(s.reclaim_caution_size)]
  ];
  $("#stats").innerHTML = cards.map(c =>
    '<div class="stat"><div class="stat-label">' + c[0] + '</div><div class="stat-value">' +
    esc(c[1]) + '</div><div class="stat-sub">' + esc(c[2]) + '</div></div>').join("");
  const cats = Object.keys(s.by_category || {}).sort((a,b) =>
    Number(s.by_category[b]||0) - Number(s.by_category[a]||0));
  const catHtml = cats.length ? cats.map(k => {
    const bytes = Number(s.by_category[k])||0;
    const pct = Number(s.total_size) ? Math.round(bytes * 100 / s.total_size) : 0;
    return '<div style="display:flex;justify-content:space-between;gap:12px;padding:3px 0;font-size:12px">' +
      '<span>' + esc(CATS[k] || k) + '</span><span class="num">' +
      fmtSize(bytes) + ' · ' + pct + '%</span></div>';
  }).join("") : '<div class="summary">暂无数据</div>';
  const top = s.top || [];
  $("#topList").innerHTML = '<div style="font-size:12px;color:var(--muted);margin-bottom:8px">分类占比</div>' +
    catHtml +
    '<div style="font-size:12px;color:var(--muted);margin:10px 0 8px">占用 Top 10</div>' +
    (top.length ? top.map((t,idx) =>
      '<div style="display:flex;justify-content:space-between;gap:12px;padding:3px 0;font-size:12px">' +
      '<span>' + (idx+1) + '. ' + esc(t.name) + '</span><span class="num">' + fmtSize(t.size) + '</span></div>').join("")
      : '<div class="summary">暂无数据</div>');
}
function renderTable(items){
  const shown = items.slice(0, limit);
  $("#rows").innerHTML = shown.map(i => {
    const tags = (i.tags || []).map(t => '<span class="tag">' + esc(t) + '</span>').join("");
    const ai = i.ai_related ? '<span class="tag ai">AI</span>' : '';
    const warn = i.truncated ? '<span class="tag warn">大小估算</span>' : '';
    const rl = i.reclaim_level || "unknown";
    const reclaim = (rl === "safe" || rl === "caution")
      ? '<span class="tag ' + rl + '">' + esc(i.reclaim_label || RECLAIM_LABEL[rl]) + '</span>' +
        '<div class="reclaim-reason">' + esc(i.reclaim_reason || "") + '</div>'
      : '<span class="tag keep">' + esc(i.reclaim_label || RECLAIM_LABEL[rl]) + '</span>';
    const desc = i.path || i.evidence || i.note || "";
    return '<tr>' +
      '<td><button class="link" data-id="' + esc(i.id) + '">' + esc(i.name) + '</button>' + ai + tags + warn + '</td>' +
      '<td>' + esc(CATS[i.category] || i.category || "其他") + '</td>' +
      '<td class="num">' + fmtSize(i.size) +
        ((i.shared_with||0) > 1 ? '<div class="reclaim-reason">共享 ' + i.shared_with + ' 处</div>' : '') +
        '</td>' +
      '<td><div class="path" title="' + esc(desc) + '">' + esc(desc) + '</div></td>' +
      '<td>' + esc(i.source || "未知") +
        ((i.confidence === "low" || i.confidence === "unknown")
          ? ' <span class="conf ' + (i.confidence || "unknown") + '">' +
            esc(CONF_LABEL[i.confidence] || "未知") + '</span>' : '') + '</td>' +
      '<td>' + esc(STATES[i.status] || i.status || "未知") + '</td>' +
      '<td>' + reclaim + '</td></tr>';
  }).join("");
  document.querySelectorAll("#rows .link").forEach(btn => {
    btn.onclick = () => openDetail(btn.dataset.id);
  });
  $("#btnMore").hidden = items.length <= limit;
}
function renderTree(items){
  const groups = {};
  items.forEach(i => {
    const key = CATS[i.category] || i.category || "其他";
    if (!groups[key]) groups[key] = [];
    groups[key].push(i);
  });
  $("#treeWrap").innerHTML = Object.keys(groups).map(k =>
    '<details open><summary>' + esc(k) + ' · ' + groups[k].length + ' 项</summary>' +
    groups[k].map(i => '<div class="leaf"><button class="link" data-id="' + esc(i.id) + '">' +
      esc(i.name) + '</button> <span class="num">' + fmtSize(i.size) + '</span>' +
      (Number(i.reclaimable_size) > 0
        ? ' <span class="tag ' + esc(i.reclaim_level || "") + '">' +
          esc(i.reclaim_label || RECLAIM_LABEL[i.reclaim_level] || "") + '</span>' : '') +
      '<div class="path">' + esc(i.path || i.evidence) + '</div></div>').join("") + '</details>').join("");
  document.querySelectorAll("#treeWrap .link").forEach(btn => {
    btn.onclick = () => openDetail(btn.dataset.id);
  });
}
function render(){
  const items = filtered();
  renderStats();
  const hasData = (data.items || []).length > 0;
  $("#empty").hidden = hasData;
  $("#tableWrap").hidden = !hasData || viewMode !== "table";
  $("#treeWrap").hidden = !hasData || viewMode !== "tree";
  $("#btnMore").hidden = viewMode !== "table" || items.length <= limit;
  if (viewMode === "tree") renderTree(items);
  else renderTable(items);
}
function _fmtLogTime(ts){
  const d = new Date((Number(ts)||0) * 1000);
  return d.getFullYear() + "-" + String(d.getMonth()+1).padStart(2,"0") + "-" +
    String(d.getDate()).padStart(2,"0") + " " + String(d.getHours()).padStart(2,"0") + ":" +
    String(d.getMinutes()).padStart(2,"0");
}
function openCleanupModal(items){
  const arr = items.slice(0, 10);
  if (!arr.length) return toast("没有选中可回收资产");
  $("#clNote").textContent = "将清理 " + arr.length + " 项（最多 10 项/批）：";
  $("#clList").innerHTML = arr.map(i =>
    '<div class="cl-item"><b>' + esc(i.name) + '</b> · ' + esc(i.reclaim_label || "") +
    ' · ' + fmtSize(i.reclaimable_size || i.size) +
    '<div class="path">' + esc(i.path || "") + '</div></div>').join("");
  window._cleanupIds = arr.map(i => i.id);
  $("#cleanupModal").hidden = false;
}
async function runCleanup(){
  try {
    const r = await api("/api/assets/cleanup", { ids: window._cleanupIds || [] });
    $("#cleanupModal").hidden = true;
    toast(r.message || (r.ok ? "清理完成" : "清理失败"));
    closeDetail();
    await load();
  } catch(e){ toast("清理请求失败"); }
}
async function openCleanupLog(){
  $("#logModal").hidden = false;
  await loadCleanupLog();
}
async function loadCleanupLog(){
  try {
    const d = await api("/api/assets/cleanup-log");
    const entries = d.entries || [];
    $("#logNote").textContent = "共 " + d.count + " 条本机审计记录，仅保存在本机。";
    $("#logRows").innerHTML = entries.length ? entries.map(e => {
      const ok = e.ok ? '<span style="color:var(--ok,#15803D)">成功</span>'
        : '<span style="color:var(--danger)">失败</span>';
      const undo = e.ok && !e.undone
        ? '<button class="log-undo" data-id="' + esc(e.id) + '">撤销</button>'
        : (e.undone ? "已撤销" : "—");
      return '<tr><td>' + esc(_fmtLogTime(e.time)) + '</td><td>' +
        '<b>' + esc(e.name) + '</b><div class="path">' + esc(e.path) + '</div></td><td class="num">' +
        fmtSize(e.size) + '</td><td>' + ok + (e.message ? '<div class="reclaim-reason">' +
        esc(e.message) + '</div>' : '') + '</td><td>' + undo + '</td></tr>';
    }).join("") : '<tr><td colspan="5" class="summary">暂无清理记录</td></tr>';
    document.querySelectorAll("#logRows .log-undo").forEach(btn => {
      btn.onclick = async () => {
        try {
          const r = await api("/api/assets/undo", { id: btn.dataset.id });
          toast(r.message || (r.ok ? "已撤销" : "撤销失败"));
          await loadCleanupLog();
          await load();
        } catch(e){ toast("撤销请求失败"); }
      };
    });
  } catch(e){ toast("读取清理记录失败"); }
}
function openDetail(id){
  current = (data.items || []).find(x => x.id === id) || null;
  if (!current) return;
  const rows = [
    ["名称", current.name], ["类别", CATS[current.category] || current.category],
    ["大小", fmtSize(current.size) + "（" + (current.file_count||0) + " 个文件" + (current.truncated?"，部分统计":"") + "）"],
    ["目录总量（含子资产）", fmtSize(current.total_size)],
    ["已分配（估算）", fmtSize(current.allocated_size)],
    ["扫描状态", ({complete:"完整",partial:"部分",failed:"失败",virtual:"虚拟"})[current.scan_state] || "旧索引"],
    ["独占大小", fmtSize(current.exclusive_size)],
    ["共享大小", fmtSize(current.shared_size) + ((current.shared_with||0) > 1
      ? "（被 " + current.shared_with + " 个项目引用）" : "")],
    ["路径", current.path || "（无本地路径）"], ["真实路径", current.real_path || "—"],
    ["来源", current.source || "未知"], ["依据", current.evidence || "—"],
    ["AI 相关", aiLabel(current)],
    ["aihub 收录", current.in_aihub ? "已收录" : "未收录"],
    ["状态", STATES[current.status] || current.status || "未知"],
    ["创建 / 修改", (current.created || "未知") + " / " + (current.modified || "未知")],
    ["风险", current.risk || "low"],
    ["可回收大小", current.reclaimable_size ? fmtSize(current.reclaimable_size) : "0 B"],
    ["回收建议", (current.reclaim_label || "待确认") + "：" + (current.reclaim_reason || "暂无说明")]
  ];
  $("#detailKV").innerHTML = rows.map(r => '<dt>' + esc(r[0]) + '</dt><dd>' + esc(r[1]) + '</dd>').join("");
  $("#dEvidence").innerHTML = evidenceHtml(current);
  $("#dTags").value = (current.tags || []).join(", ");
  $("#dNote").value = current.note || "";
  $("#dIgnored").checked = !!current.ignored;
  const canClean = (current.reclaim_level === "safe" || current.reclaim_level === "caution")
    && Number(current.reclaimable_size) > 0;
  $("#dCleanup").hidden = !canClean;
  const page = current.aihub_page || "";
  const href = (page.charAt(0) === "/" ? page : "/" + page) +
    (current.entity_id ? "?id=" + encodeURIComponent(current.entity_id) : "");
  $("#dLinks").innerHTML = (current.in_aihub && page
    ? '<a href="' + esc(href) + '">打开「' + esc(PAGES[page] || page) +
      '」</a> · 关联 ID：' + esc(current.entity_id || "—")
    : "该资产尚未在 aihub 中登记") +
    (canClean ? '<div class="summary" style="margin-top:6px">该项可清理：只会移入系统废纸篓，需二次确认，可在清理记录里撤销。</div>'
              : '<div class="summary" style="margin-top:6px">该项不建议回收，不提供清理按钮。</div>');
  if (current.category === "dependency" && current.real_path) {
    const relation = document.createElement("a");
    relation.href = "/resources?resource=" + encodeURIComponent("dep:" + current.real_path);
    relation.textContent = "查看关联项目 →";
    $("#dLinks").append(relation);
  }
  $("#detail").hidden = false;
}
function closeDetail(){ $("#detail").hidden = true; current = null; }
function pollJob(id){
  clearInterval(jobTimer);
  jobTimer = setInterval(async () => {
    if (document.hidden) return;
    try {
      const j = await api("/api/assets/job?id=" + encodeURIComponent(id || ""));
      $("#prog").hidden = false;
      $("#jobText").textContent = j.step || "";
      if (j.status === "done" || j.status === "error"){
        clearInterval(jobTimer);
        $("#prog").hidden = true;
        toast(j.message || "扫描结束");
        await load();
      }
    } catch(e){ clearInterval(jobTimer); $("#prog").hidden = true; }
  }, 1500);
}
async function renderHistory(){
  if (!$("#history").open) return;
  const panel = $("#historyRows");
  try {
    const {history} = await api("/api/assets/history");
    if (!history.length) { panel.textContent = "完成扫描后会在这里保留统计摘要。"; return; }
    const rows = history.map(({updated, summary:s}) => {
      const state = s.legacy === false ? (s.incomplete ? s.incomplete + " 项不完整" : "完整") : "旧口径";
      return "<tr>" + [fmtUpdated(updated), s.count, fmtSize(s.total_size),
        s.allocated_size == null ? "—" : fmtSize(s.allocated_size), state]
        .map(value => "<td>" + esc(value) + "</td>").join("") + "</tr>";
    });
    panel.innerHTML = "<table><thead><tr><th>扫描时间</th><th>资产数</th><th>逻辑大小</th>" +
      "<th>分配空间估算</th><th>状态</th></tr></thead><tbody>" + rows.join("") + "</tbody></table>";
  } catch(e) { panel.textContent = "无法读取扫描记录"; }
}
$("#history").addEventListener("toggle", renderHistory);

async function load(){
  try {
    const d = await api("/api/assets");
    data = d;
    $("#scanInfo").textContent = "索引更新：" + fmtUpdated(d.updated);
    fillFilters();
    render();
    renderHistory();
    const requested = new URLSearchParams(location.search).get("id");
    if (requested && !hubLocated) {
      hubLocated = true;
      openDetail(requested);
      if (!current) toast("该资产已不在当前索引中");
    }
  } catch(e){ toast("读取资产索引失败"); }
}
$("#q").oninput = render;
["fCat","fSource","fAi","fStatus","fHub","fSort","fMinGB","fAfter"].forEach(id => {
  $("#" + id).onchange = render;
});
document.querySelectorAll("#quick .chip").forEach(chip => {
  chip.onclick = () => {
    document.querySelectorAll("#quick .chip").forEach(c => c.classList.remove("on"));
    chip.classList.add("on");
    quick = chip.dataset.view;
    limit = 200;
    render();
  };
});
$("#btnView").onclick = () => {
  viewMode = viewMode === "table" ? "tree" : "table";
  $("#btnView").textContent = viewMode === "table" ? "目录树视图" : "表格视图";
  render();
};
$("#btnMore").onclick = () => { limit += 200; render(); };
$("#btnScan").onclick = async () => {
  try {
    const r = await api("/api/assets/scan", {});
    toast(r.message || "已触发扫描");
    pollJob(r.id);
  } catch(e){ toast("启动扫描失败"); }
};
$("#btnConfig").onclick = () => {
  const cfg = data.config || { roots:[], exclude:[] };
  $("#cfgRoots").value = (cfg.roots || []).join("\n");
  $("#cfgExclude").value = (cfg.exclude || []).join("\n");
  $("#cfgModal").hidden = false;
};
$("#cfgClose").onclick = $("#cfgCloseX").onclick = () => { $("#cfgModal").hidden = true; };
$("#cfgSave").onclick = async () => {
  const r = await api("/api/assets/config", {
    roots: $("#cfgRoots").value.split("\n"),
    exclude: $("#cfgExclude").value.split("\n")
  });
  $("#cfgModal").hidden = true;
  toast(r.ok ? "配置已保存，请重新扫描" : "保存失败");
  await load();
};
$("#btnSnapshot").onclick = async () => {
  const r = await api("/api/assets/snapshot", {});
  toast(r.message || (r.ok ? "快照已保存" : "保存失败"));
  if (r.ok && !$("#diffModal").hidden) await loadSnapshots();
};
$("#btnDiff").onclick = async () => {
  $("#diffModal").hidden = false;
  diffData = null;
  diffKind = "all";
  document.querySelectorAll("#diffChips .chip").forEach(c => c.classList.toggle("on", c.dataset.kind === "all"));
  renderDiff();
  await loadSnapshots();
  if (snaps.length) await runDiff();
};
$("#diffRun").onclick = runDiff;
$("#diffRefresh").onclick = async () => { await loadSnapshots(); toast("快照列表已刷新"); };
$("#diffClose").onclick = $("#diffCloseX").onclick = () => { $("#diffModal").hidden = true; };
$("#btnExport").onclick = () => {
  $("#exScope").value = "filtered";
  $("#exFormat").value = "csv";
  updateExportNote();
  $("#exportModal").hidden = false;
};
$("#exScope").onchange = updateExportNote;
$("#exRun").onclick = runExport;
$("#exClose").onclick = $("#exCloseX").onclick = () => { $("#exportModal").hidden = true; };
document.querySelectorAll("#diffChips .chip").forEach(chip => {
  chip.onclick = () => {
    diffKind = chip.dataset.kind;
    document.querySelectorAll("#diffChips .chip").forEach(c => c.classList.remove("on"));
    chip.classList.add("on");
    renderDiff();
  };
});
$("#dClose").onclick = $("#dCloseX").onclick = closeDetail;
$("#dCleanup").onclick = () => {
  if (!current) return;
  openCleanupModal([current]);
};
$("#clRun").onclick = runCleanup;
$("#clClose").onclick = $("#clCloseX").onclick = () => { $("#cleanupModal").hidden = true; };
$("#btnCleanupLog").onclick = openCleanupLog;
$("#logClose").onclick = $("#logCloseX").onclick = () => { $("#logModal").hidden = true; };
$("#dCopy").onclick = async () => {
  if (!current || !current.path) return toast("该项没有本地路径");
  try { await navigator.clipboard.writeText(current.path); toast("路径已复制"); }
  catch(e){ toast("复制失败，请手动选择路径"); }
};
$("#dSave").onclick = async () => {
  if (!current) return;
  const id = current.id;
  await api("/api/assets/ignore", { id:id, ignored:$("#dIgnored").checked });
  await api("/api/assets/tag", { id:id, tags:$("#dTags").value });
  await api("/api/assets/note", { id:id, note:$("#dNote").value });
  closeDetail();
  toast("标记已保存");
  await load();
};
document.addEventListener("keydown", e => {
  if (e.key === "Escape"){
    closeDetail();
    $("#cfgModal").hidden = true;
    $("#diffModal").hidden = true;
    $("#exportModal").hidden = true;
    $("#cleanupModal").hidden = true;
    $("#logModal").hidden = true;
  }
  if ((e.metaKey || e.ctrlKey) && !e.altKey && ["1", "2", "3", "4"].includes(e.key)){
    e.preventDefault();
    location.href = { "1": "/projects", "2": "/models", "3": "/tools", "4": "/assets" }[e.key];
  }
});
load();
api("/api/assets/job").then(j => { if (j && j.status === "running") pollJob(j.id); }).catch(() => {});
