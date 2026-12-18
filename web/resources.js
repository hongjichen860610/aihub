const $ = s => document.querySelector(s);
const esc = v => String(v??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const encode = encodeURIComponent;
const kinds = ["环境","依赖","进程","工具"];
let data, groups, reverse, selected, timer, draftId;
function readLocation(){
  const qs = new URLSearchParams(location.search);
  reverse = qs.has("resource");
  selected = qs.get(reverse ? "resource" : "project");
}
readLocation();
function notify(text){
  clearTimeout(timer);
  ($("#edit").open ? $("#edit") : $("main")).append($("#notice"));
  $("#notice").textContent=text;
  $("#notice").hidden=false;
  timer=setTimeout(()=>$("#notice").hidden=true,3200);
}
function navigate(backwards,id){
  reverse=backwards; selected=id;
  const params = new URLSearchParams({[reverse?"resource":"project"]:id||""});
  history.pushState(null,"","/resources?"+params);
  reset();
}
function reset(){
  $("#query").value=""; $("#filter").value="";
  draw();
  $("#items").scrollTop=0;
  $("#items [aria-current=true]")?.scrollIntoView({block:"nearest"});
}
window.onpopstate=()=>{readLocation();reset();};
function indexData(){
  groups=new Map();
  for(const project of data.projects){
    for(const edge of project.links){
      if(!groups.has(edge.id)) groups.set(edge.id,{...edge,refs:[]});
      groups.get(edge.id).refs.push({project,edge});
    }
  }
  const shared=[...groups.values()].filter(g=>g.kind==="依赖" && g.refs.length>1);
  const stamp=data.scanned?new Date(data.scanned*1000).toLocaleString("zh-CN",{hour12:false}):"尚未扫描";
  $("#summary").textContent=data.projects.length+" 个项目　·　"+groups.size+" 项关联资源　·　"+shared.length+" 个多项目引用的依赖目录　·　大小来自资产索引 "+stamp;
  $("#updated").textContent="更新于 "+new Date(data.updated*1000).toLocaleTimeString("zh-CN",{hour12:false});
}
function jump(id,title){
  return '<button class="jump" data-jump="'+esc(id)+'">'+esc(title)+' →</button>';
}
function evidence(e){
  if(e.kind==="环境"){
    const info=["声明 "+(e.spec||"未指定"),"本机默认 "+(e.local||"未探测到"),"项目绑定 "+(e.binding||"未指定"),e.path,e.source];
    const status=!e.spec?"无版本约束":!e.local?"未探测到":e.matches==null?"待核对":e.matches?"默认版本匹配":"默认版本不匹配";
    return '<p>'+esc(info.filter(Boolean).join(" · "))+'</p></div><span class="pill '+(e.matches===false?"warn":e.matches?"ok":"")+'">'+status+'</span>';
  }
  if(e.kind==="依赖"){
    const refs=groups.get(e.id).refs.length;
    const size=e.size==null?"无索引大小":(e.partial?"部分统计 ":"")+(e.size/1048576).toFixed(1)+" MiB";
    return '<p>'+esc(e.path)+'</p><p>'+e.source+' · '+size+' · '+refs+' 个项目</p></div>'+
      (e.asset?'<a href="/assets?id='+encode(e.asset)+'">资产详情 ↗</a>':'<a href="/assets">查看索引 ↗</a>');
  }
  if(e.kind==="进程"){
    return '<p>'+e.source+'</p></div>'+(e.ports.map(n=>'<a href="/projects?port='+Number(n)+'&pid='+Number(e.pid)+'">:'+Number(n)+' ↗</a>').join(" ") || '<small>无监听端口</small>');
  }
  return '<p>'+e.source+'</p></div>'+(Object.hasOwnProperty.call(data.tools,e.tool)?'<a href="'+(e.tool.startsWith("custom:")?"/tools":"/agents")+'?id='+encode(e.tool)+'">查看工具 ↗</a>':"")+
    (!reverse?'<button data-remove="'+esc(e.tool)+'">解除关联</button>':"");
}
function row(label,edge){
  return '<div class="row"><div>'+label+evidence(edge)+'</div>';
}
function projectView(p){
  return '<div class="line"><h2>'+esc(p.name)+'</h2><a href="/projects?id='+encode(p.id)+'">管理项目 ↗</a></div><p>'+esc(p.path)+'</p>'+
    kinds.map(kind=>{
      const links=p.links.filter(e=>e.kind===kind);
      const title={环境:"开发环境",依赖:"依赖与构建目录",进程:"进程与端口",工具:"AI 工具"}[kind];
      const empty={环境:"未发现运行时声明或绑定",依赖:"未发现常用依赖或构建目录",进程:"未发现相关进程",工具:"尚未登记工具"}[kind];
      return '<section><div class="line"><h3>'+title+' · '+links.length+'</h3>'+
        (kind==="工具"?'<button id="add">＋ 登记工具</button>':"")+'</div>'+
        (links.map(e=>row(jump(e.id,e.name),e)).join("")||'<p class="empty">'+empty+'</p>')+'</section>';
    }).join("");
}
function resourceView(g){
  const hint={环境:"按运行时类型汇总。不同项目可能使用不同版本，本机默认版本不代表运行中的版本。",
    依赖:"按真实路径归并。移动该目录可能影响以下项目。",进程:"进程组或工作目录提供关联线索，不代表进程归属。",
    工具:"仅显示手动登记的关系，未登记的项目也可能使用此工具。"}[g.kind];
  return '<div class="line"><h2>'+esc(g.name)+'</h2><span class="pill">'+g.kind+'</span></div><p>'+hint+'</p>'+
    '<section><h3>关联项目 · '+g.refs.length+'</h3>'+g.refs.map(({project:p,edge})=>row(jump(p.id,p.name),edge)).join("")+'</section>';
}
function draw(){
  if(!data) return;
  $("#forward").setAttribute("aria-pressed",String(!reverse));
  $("#reverse").setAttribute("aria-pressed",String(reverse));
  $("#filter").hidden=!reverse;
  const type=$("#filter").value;
  const terms=$("#query").value.trim().toLowerCase().split(/\s+/);
  const all=reverse?[...groups.values()]:data.projects;
  const list=all.filter(x=>{
    if(reverse && type && (type==="shared"?x.refs.length<2:x.kind!==type)) return false;
    const links=reverse?x.refs.map(r=>r.edge):x.links;
    const hay=[x.name,x.path,...links.flatMap(e=>[e.kind,e.name,e.path,e.local,e.binding,e.spec,...(e.ports||[])])].join(" ").toLowerCase();
    return terms.every(t=>hay.includes(t));
  });
  if(!selected && list.length) selected=list[0].id;
  const current=list.find(x=>x.id===selected);
  $("#items").innerHTML=list.map(x=>{
    const sub=reverse?x.kind+" · "+x.refs.length+" 个项目"+(x.kind==="依赖"?" · "+x.path:""):
      (x.running?"运行中":"已停止")+" · "+x.links.length+" 项关联";
    return '<button aria-current="'+(selected===x.id)+'" data-pick="'+esc(x.id)+'"><b>'+esc(x.name)+'</b><small>'+esc(sub)+'</small></button>';
  }).join("")||'<p class="empty">没有匹配项</p>';
  $("#detail").innerHTML=current?(reverse?resourceView(current):projectView(current)):
    '<p>未找到对应关系。请检查筛选条件或刷新后重新选择。</p>';
}
const refresh=makeRefresh(async()=>{
  if($("#edit").open) return;
  $("#reload").disabled=true;
  try{
    const response=await fetch("/api/resources",{cache:"no-store"});
    if(!response.ok) throw Error();
    data=await response.json();
    indexData(); draw();
  }catch{ $("#updated").textContent="读取失败，请刷新重试"; }
  finally{ $("#reload").disabled=false; }
},()=>30000);
async function save(project,tool,enabled){
  $("#save").disabled=true;
  try{
    const result=await fetch("/api/resources/tool",{method:"POST",headers:{"Content-Type":"application/json","X-AIHub":"1"},
      body:JSON.stringify({project,tool,enabled})}).then(r=>r.json());
    if(!result.ok){notify(result.message);return;}
    if($("#edit").open) $("#edit").close();
    notify(enabled?"已登记工具":"已解除关联");
    await refresh();
  }catch{notify("保存失败，请刷新核对");}
  finally{$("#save").disabled=false;}
}
$("#binding").onsubmit=e=>{e.preventDefault();save(draftId,$("#tools").value,true);};
$("#cancel").onclick=()=>$("#edit").close();
$("#forward").onclick=()=>navigate(false,"");
$("#reverse").onclick=()=>navigate(true,"");
$("#reload").onclick=refresh;
$("#query").oninput=$("#filter").onchange=()=>{selected=null;draw();};
$("#items").onclick=e=>{
  const item=e.target.closest("[data-pick]");
  if(!item) return;
  selected=item.dataset.pick;
  history.replaceState(null,"","/resources?"+new URLSearchParams({[reverse?"resource":"project"]:selected}));
  draw();
};
$("#detail").onclick=e=>{
  const b=e.target.closest("button");
  if(!b) return;
  if(b.dataset.jump) navigate(!reverse,b.dataset.jump);
  if(b.dataset.remove && confirm("只解除该项目的工具关联，工具和配置都会保留。确认解除？")) save(selected,b.dataset.remove,false);
  if(b.id==="add"){
    draftId=selected;
    const used=data.projects.find(p=>p.id===selected).links.map(e=>e.tool);
    const choices=Object.entries(data.tools).filter(([key])=>!used.includes(key));
    if(!choices.length){notify("没有其他可登记的工具");return;}
    $("#tools").replaceChildren(...choices.map(([id,label])=>new Option(label,id)));
    $("#edit").showModal();
  }
};
refresh();
