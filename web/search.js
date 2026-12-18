(() => {
  document.addEventListener("keydown",e=>{
    if ((e.metaKey||e.ctrlKey) && !e.altKey && e.key==="5"){
      e.preventDefault(); location.href="/resources";
    }
  });
  const trigger = document.querySelector("#hub-search");
  const dialog = document.createElement("dialog");
  dialog.id = "hub-dialog";
  dialog.setAttribute("aria-label","全局搜索");
  dialog.innerHTML = '<header><input placeholder="搜项目、端口、模型、工具、资产…" aria-label="搜索资源" autocomplete="off" role="combobox" aria-expanded="true" aria-controls="hub-results"><button>关闭</button></header><div id="hub-results" role="listbox"></div><footer>↑ ↓ 选择　↵ 打开　Esc 关闭</footer>';
  document.body.append(dialog);
  const input = dialog.querySelector("input"), list = dialog.querySelector("#hub-results");
  const pages = ["总览","项目","模型","工具","资产","资源关联","Agent 管理"].map((x,i) =>
    ["页面",x,"",["/","/projects","/models","/tools","/assets","/resources","/agents"][i]]);
  let rows = [], cursor = -1, loading = false, failed = false;
  function select(i){
    if (!list.children.length) return;
    list.children[cursor]?.setAttribute("aria-selected","false");
    cursor = (i + list.children.length) % list.children.length;
    const item = list.children[cursor];
    item.setAttribute("aria-selected","true");
    input.setAttribute("aria-activedescendant",item.id);
    item.scrollIntoView({block:"nearest"});
  }
  function render(){
    const terms = input.value.trim().toLowerCase().split(/\s+/);
    const matches = !terms[0] ? pages : [...pages,...rows].map(row => {
      const [kind,name,detail] = row;
      const text = [kind,name,detail].join(" ").toLowerCase();
      const title = name.toLowerCase();
      const rank = title === terms[0] || title === ":"+terms[0] ? 0 :
        title.startsWith(terms[0]) ? 1 : title.includes(terms[0]) ? 2 : 3;
      return {row,rank,text};
    }).filter(x=>terms.every(t=>x.text.includes(t))).sort((a,b)=>a.rank-b.rank).map(x=>x.row);
    list.replaceChildren();
    input.removeAttribute("aria-activedescendant");
    cursor = -1;
    matches.slice(0,80).forEach(([kind,name,detail,url],i)=>{
      const a=document.createElement("a");
      a.id="hub-hit-"+i; a.href=url; a.tabIndex=-1; a.setAttribute("role","option");
      for(const [tag,text] of [["small",kind],["strong",name],["span",detail]]){
        const node=document.createElement(tag); node.textContent=text; a.append(node);
      }
      a.title = name + " " + detail;
      list.append(a);
    });
    if (!matches.length) list.textContent = loading ? "正在读取资源…" : failed ? "资源读取失败，请重新打开搜索" : "没有匹配的资源";
    dialog.querySelector("footer").textContent = "↑ ↓ 选择　↵ 打开　Esc 关闭　" +
      (loading ? "正在更新…" : failed ? "资源读取失败" : matches.length>80 ? "显示前 80 项，请细化关键词" : matches.length+" 项");
    select(0);
  }
  async function open(){
    if (dialog.open) { input.select(); return; }
    dialog.showModal(); input.value=""; input.focus();
    if (loading) { render(); return; }
    loading=true; failed=false; rows=[]; render();
    try{
      const res = await fetch("/api/search",{cache:"no-store"});
      if (!res.ok) throw Error();
      rows=(await res.json()).rows;
    }catch{ failed=true; }
    finally{ loading=false; if(dialog.open) render(); }
  }
  trigger.onclick=open;
  dialog.querySelector("button").onclick=()=>dialog.close();
  dialog.onclick=e=>{ if(e.target===dialog) dialog.close(); };
  input.oninput=render;
  document.addEventListener("keydown", e=>{
    if(e.isComposing) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase()==="k"){
      e.preventDefault(); e.stopImmediatePropagation(); open(); return;
    }
    if (!dialog.open) return;
    e.stopImmediatePropagation();
    if (e.key==="Escape") dialog.close();
    if (e.target!==input) return;
    if (e.key==="ArrowDown" || e.key==="ArrowUp"){
      e.preventDefault(); select(cursor+(e.key==="ArrowDown"?1:-1));
    } else if(e.key==="Enter" && cursor>=0) list.children[cursor].click();
  },true);
})();

let hubLocated = false;
function hubLocate(selector, key="id"){
  const query=new URLSearchParams(location.search), id=query.get(key);
  if (!id) return;
  const target=[...document.querySelectorAll(selector)].find(el=>el.dataset[key]===id &&
    (key!=="port" || !query.has("pid") || el.dataset.kill===query.get("pid")));
  if(!target) return;
  const row=target.closest("tr") || target;
  row.classList.add("hub-located");
  if(hubLocated) return;
  hubLocated=true;
  const parent=row.closest("details");
  if(parent) parent.open=true;
  row.scrollIntoView({block:"center"});
}
