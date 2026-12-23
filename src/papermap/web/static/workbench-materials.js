// An explicit, local preview. Data is only submitted with the next user-sent turn.
"use strict";
window.pmWorkbenchMaterials = function ({api, esc, state, alias, sync, box, dialogs}) {
  const $=s=>document.querySelector(s), dialog=$("#wb-materials"), kind=$("#wb-kind"), input=$("#wb-material-search");
  const results=$("#wb-material-results"), preview=$("#wb-material-body"), note=$("#wb-material-note");
  const picked=$("#wb-material-picked"), apply=$("#wb-material-add"), chips=$("#wb-material-chips");
  const err=dialog.querySelector("[data-err]");
  dialogs.push(dialog);
  dialog.querySelectorAll("[data-dismiss]").forEach(b=>b.onclick=()=>dialog.close());
  let batch=[], result=null, ticket=0, request=0, timer=0, current=[], openedFor="";
  const label=key=>Array.from(kind.options).find(o=>o.value===key)?.textContent || key;
  const same=(a,b)=>a.kind===b.kind && String(a.id)===String(b.id);
  const titleOf=(ref,index)=>ref?.title || batch[index]?.title || "#"+batch[index]?.id;
  function hint(item){
    if(["minutes","discussion","memory"].includes(item.kind) && /^\d{4}-\d\d-\d\dT/.test(item.hint)){
      const date=new Date(item.hint);
      if(Number.isFinite(date.getTime()))return date.toLocaleString(document.documentElement.lang,{dateStyle:"medium",timeStyle:"short"});
    }
    return item.hint;
  }
  function rows(){
    results.innerHTML=current.map((item,i)=>`<button type="button" class="wb-contact" data-source-row="${i}" aria-pressed="${batch.some(s=>same(s,item))}">
      <span class="wb-stack"><strong>${esc(item.title)}</strong><small>${esc(hint(item))}</small></span><b>${batch.some(s=>same(s,item))?"✓":"＋"}</b></button>`).join("") ||
      `<p class="muted small">${esc(t("没有匹配项"))}</p>`;
  }
  async function search(offset=0){
    const seq=++request;
    const r=await api("/api/workbench/materials?"+new URLSearchParams({kind:kind.value,q:input.value,offset}));
    if(!dialog.open || request!==seq)return;
    if(!r.ok){err.textContent=r.message;return;}
    current=offset?current.concat(r.items):r.items;
    rows();
    if(r.next!==null){
      const more=document.createElement("button");more.className="wb-link";more.type="button";more.textContent=t("加载更多");
      more.onclick=()=>search(r.next);results.append(more);
    }
    if(!offset)results.scrollTop=0;
  }
  function titles(refs=[]){
    picked.innerHTML=batch.map((item,i)=>`<div><span class="small" title="${esc(titleOf(refs[i],i))}">S${i+1} · ${esc(label(item.kind))} · ${esc(titleOf(refs[i],i))}</span>`+
      (item.kind==="paper"?`<input type="number" min="1" max="99999" data-page-index="${i}" placeholder="${esc(t("页码"))}" title="${esc(t("留空引用卡片与证据，填写页码仅引用该页文字。"))}" aria-label="${esc(t("页码"))}" value="${esc(item.page||"")}">`:"")+
      `<button type="button" class="wb-icon" data-source-remove="${i}" aria-label="${esc(t("移除"))}">×</button></div>`).join("");
    $("#wb-material-total").textContent=t("已选 {n} 份").replace("{n}",batch.length);
  }
  async function update(rebuild=true){
    const seq=++ticket;
    result=null;apply.disabled=true;err.textContent="";preview.textContent="";
    if(rebuild)titles();
    for(const row of results.querySelectorAll("[data-source-row]")){
      const selected=batch.some(s=>same(s,current[+row.dataset.sourceRow]));
      row.setAttribute("aria-pressed",String(selected));row.querySelector("b").textContent=selected?"✓":"＋";
    }
    if(!batch.length){
      note.textContent=t("勾选多篇论文可对照样本、方法、结果与证据。可混选其他资料。");
      return;
    }
    note.textContent=t("正在读取…");
    const r=await api("/api/workbench/materials/preview",{items:batch});
    if(seq!==ticket || !dialog.open)return;
    if(!r.ok){err.textContent=r.message;note.textContent="";return;}
    result=r;
    if(rebuild)titles(r.refs);
    preview.textContent=r.content;preview.scrollTop=0;
    note.textContent=(r.refs.some(ref=>ref.truncated)?t("较长资料已节选。"):"")+t("仅下方预览文字会随本次任务发送。");
    apply.disabled=false;
  }
  results.onclick=e=>{
    const row=e.target.closest("[data-source-row]");
    if(!row)return;
    const item=current[+row.dataset.sourceRow];
    if(batch.some(s=>same(s,item)))batch=batch.filter(s=>!same(s,item));
    else if(batch.length>=32){err.textContent=t("请选择 1 到 32 份资料。");return;}
    else batch.push({kind:item.kind,id:item.id,title:item.title});
    update();
  };
  picked.onclick=e=>{
    const b=e.target.closest("[data-source-remove]");
    if(b){batch.splice(+b.dataset.sourceRemove,1);update();}
  };
  picked.oninput=e=>{
    if(!e.target.matches("[data-page-index]"))return;
    const ref=batch[+e.target.dataset.pageIndex];
    if(e.target.value)ref.page=e.target.value;else delete ref.page;
    update(false);
  };
  $("#wb-material-clear").onclick=()=>{batch=[];update();};
  kind.onchange=()=>{input.value="";search();};
  input.oninput=()=>{clearTimeout(timer);request++;timer=setTimeout(search,170);};
  function render(){
    const refs=state.materials?.refs || [];
    chips.hidden=!refs.length;
    chips.innerHTML=refs.length?`<button type="button" data-view class="wb-link">${esc(t("已选 {n} 份").replace("{n}",refs.length))} · ${esc(refs[0].title)}</button><button type="button" data-clear class="wb-icon" aria-label="${esc(t("移除"))}">×</button>`:"";
  }
  function open(items,category){
    if(state.busy || state.running && !items)return;
    clearTimeout(timer);
    openedFor=state.draftKey;
    batch=(state.materials?.refs||[]).map(({kind,id,page,title})=>({kind,id,page,title}));
    for(const src of items||[])if(!batch.some(old=>same(src,old)))batch.push(src);
    kind.value=category || items?.[0]?.kind || batch[0]?.kind || "paper";
    $("#wb-material-who").textContent=state.targets.length?t("发送给 {names}").replace("{names}",state.targets.map(alias).join(" · ")):t("先选择收件人");
    input.value="";current=[];results.replaceChildren();
    if(!dialog.open)dialog.showModal();
    search();update();
  }
  dialog.onclose=()=>{if(dialog.open)return;clearTimeout(timer);ticket++;request++;batch=[];result=null;preview.textContent="";picked.replaceChildren();results.replaceChildren();};
  apply.onclick=()=>{
    if(!result || openedFor!==state.draftKey){err.textContent=t("会话已切换，请重新选择资料。");return;}
    state.materials={refs:result.refs,digest:result.digest};
    dialog.close();render();sync();box.focus();
  };
  $("#wb-source-btn").onclick=()=>open();
  chips.onclick=e=>{
    if(state.busy)return;
    if(e.target.closest("[data-clear]")){state.materials=null;render();sync();}
    if(e.target.closest("[data-view]"))open();
  };
  function destination(url){
    const items=[];
    for(const id of (url.searchParams.get("papers")||"").split(",")){
      if(/^[1-9]\d{0,16}$/.test(id))items.push({kind:"paper",id});
    }
    for(const type of ["discussion","minutes"]){
      const id=url.searchParams.get(type);
      if(id&&/^[1-9]\d{0,16}$/.test(id))items.push({kind:type,id});
    }
    if(!items.length)return false;
    const clean=new URL(location.href);
    for(const name of ["discussion","minutes","papers"])clean.searchParams.delete(name);
    history.replaceState(null,"",clean);
    open(items);
    return true;
  }
  function links(refs){
    return (refs || []).map((r,i)=>{
      const text=`S${i+1} · ${label(r.kind)} · ${r.title}${r.page?" · p."+r.page:""}`;
      return r.url && /^\/(?:\?id=|reader\/|meetings\/|memory\b|workbench\?session=)/.test(r.url)?
        `<a class="wb-citation" href="${esc(r.url)}">${esc(text)} ↗</a>`:`<span class="wb-citation">${esc(text)}</span>`;
    }).join("");
  }
  return {render,open,destination,links};
};
