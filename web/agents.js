const $=s=>document.querySelector(s);
const esc=v=>String(v??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const found=a=>!!(a.app||a.cli);
const running=a=>a.pids===null?"进程未知":a.pids.length?"PID "+a.pids.join(", "):"未检测到进程";
let snapshot, filter="all", timer;
function notify(text){
  clearTimeout(timer); $("#notice").textContent=text; $("#notice").hidden=false;
  timer=setTimeout(()=>$("#notice").hidden=true,3500);
}
function renderCards(){
  if(!snapshot) return;
  const q=$("#query").value.toLowerCase().trim();
  const list=snapshot.agents.filter(a=>{
    const match=[a.name,a.cli,a.app,a.config].join(" ").toLowerCase().includes(q);
    return match && (filter==="all" || (filter==="installed" && found(a)) ||
      (filter==="running" && a.pids?.length) || (filter==="missing" && !found(a)));
  });
  $("#cards").innerHTML=list.map(a=>{
    const rows=[
      ["版本",a.version || (found(a)?"无可用版本信息":"—")],
      ["应用",a.app],["命令行",a.cli],
      ["CLI 大小",a.binary_bytes===null?"":(a.binary_bytes/1048576).toFixed(2)+" MiB"],
      ["进程",running(a)],["配置位置",a.config],
      ["配置状态",a.config_state+(a.modified?" · "+new Date(a.modified*1000).toLocaleString("zh-CN"):"")]
    ];
    return `<article data-id="${esc(a.id)}"><div class="line"><h2>${esc(a.name)}</h2>
      <span class="badge ${found(a)?"found":""}">${found(a)?"已发现":a.modified?"仅发现配置":"未找到"}</span></div>
      <dl>${rows.filter(([,v])=>v).map(([k,v])=>"<dt>"+k+"</dt><dd>"+esc(v)+"</dd>").join("")}</dl>
      <div class="refs"><small>关联项目 · ${a.projects.length}</small>
      ${a.projects.map(p=>'<a href="/resources?project='+encodeURIComponent(p.id)+'">'+esc(p.name)+'</a>').join("")}
      <a href="/resources">登记关联 →</a></div></article>`;
  }).join("")||"<p>没有匹配的 Agent</p>";
  hubLocate("article[data-id],#switch");
}
function render(){
  const {agents,switch:cc,external,drift,conflicts,updated}=snapshot;
  $("#updated").textContent="更新于 "+new Date(updated*1000).toLocaleTimeString("zh-CN");
  $("#summary").textContent="已发现 "+agents.filter(found).length+" / "+agents.length+" 个 Agent · "+
    (agents.some(a=>a.pids===null)?"进程信息不可用":agents.filter(a=>a.pids.length).length+" 个检测到进程");
  $("#launch").disabled=!cc.app;
  $("#cc").textContent=[cc.app||"未找到应用",cc.version,running(cc)].filter(Boolean).join(" · ");
  $("#hint").textContent=external?"外部管理中。AI Hub 已暂停全局绑定，不写入或恢复 Claude Code 配置。":
    "AI Hub 允许写入。若用 CC Switch 切换 Claude Code 供应商，建议开启外部管理。";
  $("#owner").textContent=external?"允许 AI Hub 管理":"开启外部管理";
  $("#owner").disabled=false;
  const warnings=[];
  if(!external && cc.pids?.length) warnings.push("检测到 CC Switch 进程。两边同时切换可能覆盖配置。");
  if(drift.state==="drift") warnings.push("与 AI Hub 上次写入不同："+drift.keys.join("、"));
  if(["missing","invalid"].includes(drift.state)) warnings.push("Claude Code 设置缺失或无法解析。");
  for(const hit of conflicts) warnings.push(hit.file+" 中存在可能覆盖配置的变量："+hit.keys.join("、"));
  $("#warnings").innerHTML=warnings.map(x=>"<p>"+esc(x)+"</p>").join("");
  renderCards();
}
const refresh=makeRefresh(async()=>{
  $("#reload").disabled=true;
  try{
    const r=await fetch("/api/agents",{cache:"no-store"});
    if(!r.ok) throw Error();
    snapshot=await r.json(); render();
  }catch{ $("#updated").textContent="读取失败，请重新检测"; }
  finally{$("#reload").disabled=false;}
},()=>60000);
async function post(action,body){
  const r=await fetch("/api/agents/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-AIHub":"1"},body:JSON.stringify(body)});
  const result=await r.json();
  if(!result.ok) throw Error(result.message||"操作失败");
  return result;
}
$("#owner").onclick=async()=>{
  const mode=snapshot.external?"aihub":"external";
  if(!confirm(mode==="external"?"暂停 AI Hub 对 Claude Code 的全局绑定？现有配置文件不会改变。":"允许 AI Hub 再次管理 Claude Code？已有绑定将恢复供内部调用，磁盘配置保持不变。")) return;
  $("#owner").disabled=true;
  try{await post("management",{mode}); await refresh();notify("管理模式已保存");}
  catch(e){notify(e.message);}
  finally{$("#owner").disabled=false;}
};
$("#launch").onclick=async()=>{
  try{notify((await post("open-switch",{})).message);setTimeout(refresh,1500);}
  catch(e){notify(e.message);}
};
$("#filters").onclick=e=>{
  if(!e.target.dataset.show) return;
  filter=e.target.dataset.show;
  document.querySelectorAll("[data-show]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.show===filter)));
  renderCards();
};
$("#query").oninput=renderCards;
$("#reload").onclick=refresh;
refresh();
