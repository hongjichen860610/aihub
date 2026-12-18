const $ = s => document.querySelector(s);
const esc = value => String(value??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const size = n => {
  let unit=0;
  while(n>=1024 && unit<4){ n/=1024; unit++; }
  return n.toFixed(unit?1:0)+" "+["B","KiB","MiB","GiB","TiB"][unit];
};
const names = {project:"项目",cli:"命令行工具",runtime:"运行环境",dependency:"依赖",model:"模型缓存",container:"容器",service:"服务",other:"其他"};
const icons = [
  "M3 4h18v16H3z M7 9l3 3-3 3m6 0h4",
  "M5 3v6m14-6v6M3 9h18v3a9 9 0 0 1-18 0zM12 21v2",
  "M12 2 2 7l10 5 10-5zM2 12l10 5 10-5M2 17l10 5 10-5",
  "M3 16 6 5h12l3 11v4H3zM3 14h18M7 17h1m3 0h1"
];
function renderOverview(d){
  const a=d.assets, free=d.disk.free, pct=Math.round(free/d.disk.total*100);
  $("#version").textContent="v"+d.version;
  $("#stamp").textContent="更新于 "+new Date(d.updated*1000).toLocaleTimeString("zh-CN",{hour12:false});
  $("#metrics").innerHTML=[
    ["运行中项目",d.projects.filter(p=>p.running).length,"共 "+d.projects.length+" 个项目","/projects"],
    ["监听端口",d.ports,"查看本机监听进程","/projects?ports=all"],
    ["启用账号",d.enabled,d.accounts+" 个账号 · "+d.models+" 个模型","/models"],
    ["磁盘可用",size(free),"剩余 "+pct+"% · 共 "+size(d.disk.total),"/assets"]
  ].map(([title,value,detail,url],i)=>`<a href="${url}" class="metric"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linejoin="round" stroke-width="1.7" aria-hidden="true"><path d="${icons[i]}"/></svg><span>${title}</span><b>${value}</b><small>${detail}</small></a>`).join("");
  $("#services").innerHTML=d.projects.map(p=>{
    const state=p.running?(p.managed?"托管中":"外部运行"):"已停止";
    return `<a class="entry" href="${esc(p.url)}"><div><strong>${esc(p.name)}</strong><small>${p.ports.map(n=>":"+Number(n)).join(" · ") || "无监听端口"}</small></div><small>${p.running?"CPU "+Number(p.cpu)+"% · "+Number(p.mem)+" MiB":""}</small><span class="state ${p.running?"live":""}">${state}</span></a>`;
  }).join("") || '<a href="/projects">还没有项目，前往添加 →</a>';
  $("#count").textContent=d.alerts.length+" 项";
  $("#alerts").innerHTML=d.alerts.map(([name,reason,url])=>`<a class="entry" href="${esc(url)}"><strong>${esc(name)}</strong><small>${esc(reason)} ↗</small></a>`).join("") || '<div class="empty">暂无项目环境、账号额度或磁盘提醒</div>';
  $("#cores").textContent=(d.cores || "—")+" 个逻辑核心";
  $("#loads").innerHTML=d.load.map((n,i)=>`<div><b>${Number(n).toFixed(2)}</b><small>${[1,5,15][i]} 分钟平均</small></div>`).join("");
  const sorted=Object.entries(a.by_category).filter(([,n])=>n>0).sort((x,y)=>y[1]-x[1]);
  const colors=["#159486","#5474c5","#e2a345","#ac7bc1","#6c9bb5","#db776e","#668075","#9099ae"];
  const total=a.total_size;
  const stamp=d.scanned?new Date(d.scanned*1000).toLocaleString("zh-CN",{hour12:false}):"尚未扫描";
  $("#storage").innerHTML=`<div class="subline"><span>整卷已用 ${size(d.disk.total-free)}</span><span>可用 ${size(free)}</span></div>
    <div class="track"><i style="width:${100-pct}%"></i></div><hr>
    <div class="subline"><span>${a.legacy?"旧索引 · 可能重复":"已收录资产"} · ${a.count} 项</span><strong>${size(total)}</strong></div>
    <div class="track">${sorted.map(([,n],i)=>`<i style="width:${100*n/total}%;background:${colors[i%8]}"></i>`).join("")}</div>
    <div class="legend">${sorted.map(([key,n],i)=>`<div class="subline"><span><b style="background:${colors[i%8]}"></b>${esc(names[key]||key)}</span>${size(n)}</div>`).join("")}</div>
    <small>索引更新于 ${stamp} · 按文件逻辑大小统计</small>`;
  $("#top").innerHTML=a.top.slice(0,5).map(i=>`<a class="entry" href="/assets?id=${encodeURIComponent(i.id)}"><b>${esc(i.name)}</b><small>${size(i.size)}</small></a>`).join("") || '<a href="/assets">前往扫描资产 →</a>';
}
const refresh = makeRefresh(async ()=>{
  $("#reload").disabled=true;
  try{
    const res=await fetch("/api/dashboard",{cache:"no-store"});
    if(!res.ok) throw Error();
    renderOverview(await res.json());
  }catch{ $("#stamp").textContent="更新失败，请重试"; }
  finally{ $("#reload").disabled=false; }
},()=>15000);
$("#reload").onclick=refresh;
document.addEventListener("keydown",e=>{
  if((e.metaKey||e.ctrlKey) && ["1","2","3","4"].includes(e.key)){
    e.preventDefault(); location.href=["","/projects","/models","/tools","/assets"][Number(e.key)];
  }
});
refresh();
