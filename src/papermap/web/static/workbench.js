/* One inbox for local command-line agents. Opening a conversation never starts a model. */
(() => {
  "use strict";
  const $ = (sel, el = document) => el.querySelector(sel);
  const $$ = (sel, el = document) => Array.from(el.querySelectorAll(sel));
  const root = $("#wb");
  if (!root) return;
  const inbox = JSON.parse($("#wb-inbox").textContent);
  const panel = $("#wb_project_panel"), pick = $("#wb_project");
  const log = $("#wb_log"), follower = window.pmFollow(log);
  const composer = $("#wb_composer"), box = $("textarea", composer);
  const sendBtn = $("[data-send]"), stopBtn = $("[data-stop]"), template = $("#wb-template");
  const turnsEl = $("[data-turns]", root), diffEl = $("[data-diff]", root);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const api = async (url, body) => {
    try {
      const r = await fetch(url, body === undefined ? {cache:"no-store"} : {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({csrf:document.body.dataset.csrf,...body})
      });
      if (!r.ok) return {ok:false, message:r.status === 404 ? t("会话不存在。") : t("连接 Taionis Papers 失败")};
      return await r.json();
    } catch { return {ok:false,message:t("连接 Taionis Papers 失败")}; }
  };
  const error = msg => { $("#wb-error").textContent = msg || ""; $("#wb-error").hidden = !msg; };
  const roomDialog = $("#wb-room-dialog"), projectDialog = $("#wb-project-dialog"), agentsDialog = $("#wb-agents-dialog");
  const profileDialog = $("#wb-profile-dialog");
  const modelDialog=$("#wb-model-dialog"), access=$("#wb-access"), chooseModel=$("#wb-choose-model");
  const approvalDialog=$("#wb-approval-dialog");
  const priceDialog=$("#wb-price-dialog");
  const showPricing=window.pmHarnessPricing($("#wb-price"),priceDialog);
  const dialogs = [priceDialog,approvalDialog,modelDialog,roomDialog,projectDialog,agentsDialog,profileDialog];
  for (const d of dialogs) {
    $("[data-dismiss]",d)?.addEventListener("click",()=>d.close());
    $$("[data-dismiss]",d).slice(1).forEach(b=>b.onclick=()=>d.close());
    d.addEventListener("close",()=>{const el=$("[data-err]",d); if(el)el.textContent="";});
  }
  const state = {session:0, project:null, members:[], targets:[], title:"", events:new Map(), turns:[],
    running:false, busy:false, status:{}, rev:0, generation:0, timer:0, options:{}, draftKey:"", viewing:false};
  const drafts = new Map();
  const agent = id => inbox.engines.find(e=>e.id===id);
  const ready = () => inbox.engines.filter(e=>e.ready && !e.hidden && e.transport!=="terminal");
  const label = id => agent(id)?.label || (id?.startsWith("local_")?t("已移除的成员"):id) || "";
  const alias = id => ({codex:"Codex",claude:"Claude",dsh:"DeepSeek",agy:"Antigravity",custom:"ACP"})[id] || label(id);
  const materials=window.pmWorkbenchMaterials({api,esc,state,alias,sync,box,dialogs});
  const projectOf = pid => inbox.projects.find(p=>p.id===Number(pid)) || null;
  const self = () => inbox.sessions.find(s=>s.id===state.session);
  const group = () => state.members.length>1;
  const agentPaths = {
    custom:'<path d="M8 5 2 12l6 7M16 5l6 7-6 7M14 3l-4 18"/>',
    team:'<circle cx="8" cy="8" r="3.3"/><path d="M2 19c0-7.5 12-7.5 12 0M15 5a3.3 3.3 0 1 1 0 6.4M16 14c3 0 6 2 6 5"/>'
  };
  function avatar(key, cls="") {
    const tool=agent(key);
    if(tool?.icon)return `<span aria-hidden="true" class="wb-face wb-brand ${tool.native?"wb-native":""} ${cls}"><img alt="" draggable="false" src="${esc(tool.icon)}"></span>`;
    const k = Object.hasOwn(agentPaths,key) ? key : "custom";
    return `<span aria-hidden="true" class="wb-face wb-${k} ${cls}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">${agentPaths[k]}</svg></span>`;
  }
  const statusText = s => ({running:t("进行中"),queued:t("等待中"),cancelled:t("已停止"),done:t("完成"),
    interrupted:t("中断"),error:t("出错"),skipped:t("已跳过")})[s] || "";
  const roomName = r => r.title || (r.members.length>1 ? r.members.map(alias).join(" · ") : label(r.members[0]));
  const title = () => state.title || (group() ? state.members.map(alias).join(" · ") : label(state.members[0])) || t("工作台");
  const byTime = text => {
    const stamp = new Date(text);
    if (!Number.isFinite(stamp.getTime())) return "";
    return stamp.toDateString()===new Date().toDateString()
      ? stamp.toTimeString().slice(0,5) : `${stamp.getMonth()+1}/${stamp.getDate()}`;
  };
  let inboxVersion = 0, inboxTimer = 0;
  function paintList(){
    recoveryNotice();
    const pending=inbox.sessions.reduce((n,r)=>n+(r.pending||0),0);
    $("#wb-approvals span").textContent=pending?" · "+pending:"";
    const match = $("#wb-search").value.toLocaleLowerCase().trim();
    const fits = s => s.toLocaleLowerCase().includes(match);
    const visible = ready().filter(e=>fits(label(e.id)+" "+e.id));
    $("#wb-count").textContent = t("检测到 {n} 个").replace("{n}",ready().length);
    $("#wb-contacts").innerHTML = visible.map(e=>`<button type="button" class="wb-contact" data-contact="${e.id}" aria-pressed="${!group() && state.members[0]===e.id}">
      ${avatar(e.id)}<span class="wb-contact-name">${esc(label(e.id))}</span><span class="wb-dot ${e.ready?"present":""}" title="${esc(e.ready?t("已安装"):t("未安装"))}"></span>
      </button>`).join("") || `<button type="button" class="wb-link" data-manage>＋ ${esc(t("添加 Agent"))}</button>`;
    const rows = inbox.sessions.filter(r=>fits(roomName(r)+" "+r.members.map(label).join(" ")+" "+(projectOf(r.project_id)?.name || "")));
    $("#wb-rooms").innerHTML = rows.map(r=>{
      const badge = r.pending ? t("等待确认") : r.status==="running" ? t("进行中") :
        ["error","interrupted"].includes(r.last) ? statusText(r.last) : "";
      const subtitle = [r.members.map(alias).join(" · "),projectOf(r.project_id)?.name].filter(Boolean).join(" / ");
      return `<button type="button" class="wb-contact wb-recent-row" data-sid="${r.id}" aria-pressed="${r.id===state.session}">
        ${avatar(r.members.length>1?"team":r.engine,"wb-small")}
        <span class="wb-stack"><strong>${esc(roomName(r))}</strong><small>${esc(subtitle)}</small></span>
        <span class="wb-time ${badge?"wb-live":""}">${esc(badge || byTime(r.updated_at))}</span></button>`;
    }).join("") || `<p class="small muted">${esc(match?t("没有匹配项"):t("还没有任务"))}</p>`;
    $("#wb-total").textContent=inbox.projects.length;
    studio.tasks();
  }
  async function refresh(scan=false){
    const mine=++inboxVersion;
    const r=await api("/api/workbench/inbox"+(scan?"?refresh=true":""));
    if(mine!==inboxVersion || !r.sessions) return false;
    const changed = scan || JSON.stringify(inbox.sessions)!==JSON.stringify(r.sessions) ||
      JSON.stringify(inbox.projects)!==JSON.stringify(r.projects);
    Object.assign(inbox,r);
    if(changed)paintList();
    return true;
  }
  function scheduleInbox(){
    clearTimeout(inboxTimer);
    if(!document.hidden) inboxTimer=setTimeout(async()=>{ await refresh(); scheduleInbox(); },
      inbox.sessions.some(s=>s.status==="running") ? 1900 : 8500);
  }
  $("#wb-search").addEventListener("input",paintList);
  $("#wb-contacts").onclick=e=>{
    const key=e.target.closest("[data-contact]")?.dataset.contact;
    if(!key)return;
    if(!agent(key)?.ready) return manage();
    const recent=inbox.sessions.find(s=>s.engine===key && s.members.length===1 && s.chat_only);
    if(state.project)start([key],state.project.id);
    else if(recent) openRoom(recent); else start([key]);
  };
  $("#wb-rooms").onclick=e=>{
    const sid=Number(e.target.closest("[data-sid]")?.dataset.sid);
    const room=inbox.sessions.find(s=>s.id===sid);
    if(room) openRoom(room);
  };
  const narrow = () => root.clientWidth<760;
  const compact = () => root.clientWidth<1100;
  let infoOpen;
  function panes(){
    const info = infoOpen ?? !compact();
    root.classList.toggle("wb-info-open",info);
    $("#wb-inspect").setAttribute("aria-expanded",String(info));
    if(!narrow())root.classList.remove("wb-nav-open");
    $("[data-shade]").hidden=!(root.classList.contains("wb-nav-open") || (info && compact()));
  }
  $("#wb-inspect").onclick=()=>{infoOpen=!root.classList.contains("wb-info-open");panes();};
  $("[data-close-info]").onclick=()=>{infoOpen=false;panes();};
  $("[data-show-left]").onclick=()=>{infoOpen=false;root.classList.add("wb-nav-open");panes();};
  function collapse(){root.classList.remove("wb-nav-open"); if(compact())infoOpen=false; panes();}
  $("[data-hide-left]").onclick=collapse;
  $("[data-shade]").onclick=collapse;
  new ResizeObserver(panes).observe(root);
  document.addEventListener("keydown",ev=>{
    if(ev.key==="Escape" && !ev.target.closest(".xterm") && !dialogs.some(d=>d.open))collapse();
  });

  // A click is a choice only. Empty drafts live in this window until the first send.
  function remember(){
    if(!state.draftKey)return;
    if(box.value||state.materials)drafts.set(state.draftKey,{text:box.value,targets:state.targets.slice(),materials:state.materials});
    else drafts.delete(state.draftKey);
  }
  function show(r={}){
    if(state.busy)return;
    remember();
    state.generation++;
    state.liveTurn=0;
    access.value="review";
    clearTimeout(state.timer);
    state.session=r.id || 0;
    state.title=r.title || "";
    state.members=r.members || [];
    state.project=projectOf(r.project_id);
    state.targets=group()?[]:state.members.slice();
    state.relay=false;
    state.running=r.status==="running";
    $("#wb-slow").hidden=true;$("#wb-usage").hidden=true;
    state.status={};state.busy=false;state.rev=0;state.options={};
    state.events.clear();state.turns=[];state.viewing=false;
    state.draftKey=r.id?"room:"+r.id:"draft:"+state.members.join(",")+":"+(r.project_id||0);
    const draft=drafts.get(state.draftKey);
    box.value=draft?.text || "";
    state.materials=draft?.materials || null;materials.render();
    hadMention=!!typedTargets().length;
    if(draft)state.targets=draft.targets.filter(k=>state.members.includes(k));
    log.replaceChildren();turnsEl.replaceChildren();turnsEl.dataset.sig="";diffEl.hidden=true;
    $("#wb-history").hidden=true;
    error("");collapse();paintList();header();context();recipients();
    const url=new URL(location.href);
    if(state.session)url.searchParams.set("session",state.session);else url.searchParams.delete("session");
    if(state.project)url.searchParams.set("project",state.project.id);else url.searchParams.delete("project");
    history.replaceState(null,"",url);
    if(state.session) {
      state.viewing=true;
      poll();
    } else {
      welcome();
    }
    sync();
  }
  function start(members, pid=0, title=""){show({members,project_id:pid,title});}
  function openRoom(r){
    if(state.busy)return;
    show(r);
    if(!state.running && r.members.length===1 && agent(r.members[0])?.ready && !agent(r.members[0]).hidden)
      api(`/api/workbench/sessions/${r.id}/warm`,{});
  }
  const recovered=new Set();
  function recoveryNotice(){
    const notice=$("#wb-recover");
    const interrupted=inbox.sessions.filter(r=>r.last==="interrupted" && r.status==="idle" && !recovered.has(r.id));
    const r=interrupted.find(item=>item.id===state.session) || (!state.session && interrupted[0]);
    notice.hidden=!r || state.running;
    if(notice.hidden)return;
    $("span",notice).textContent=t("任务「{name}」上次中断了。要继续吗？请核对已执行的改动并重新选取资料。").replace("{name}",roomName(r));
    $("button",notice).onclick=async()=>{
      if(state.busy || state.running)return;
      const gen=state.generation;
      const data=await api(`/api/workbench/sessions/${r.id}/recovery`);
      if(state.busy || state.running || state.generation!==gen)return;
      if(!data.ok)return error(data.message || t("会话不存在。"));
      if((state.session===r.id?(box.value||state.materials):drafts.has("room:"+r.id)) &&
         !await window.pmConfirm(t("替换该任务现有的草稿和已选资料？")))return;
      if(state.busy || state.running || state.generation!==gen)return;
      recovered.add(r.id);
      show(r);
      state.materials=null;materials.render();
      box.value=data.text;
      state.targets=data.targets.filter(k=>r.members.includes(k));
      recipients();box.focus();
    };
  }
  function currentOption(key,opt){
    const reported = !group() && state.options.config?.find(o=>o.id===opt)?.currentValue;
    const choices = group() ? state.options.members?.[key] : state.options.choices;
    return (state.status.connected && reported) || choices?.[opt] || reported ||
      (state.project?.engine===key ? state.project?.choices?.[opt] : "");
  }
  function header(){
    const single=agent(state.members[0]);
    const connected=state.status.connected;
    $("#wb-avatar").innerHTML=avatar(group()?"team":single?.id,"wb-head-face");
    $("[data-title]").textContent=title();
    const who=group()?t("协作 · {n} 位成员").replace("{n}",state.members.length) :
      [t("执行者"),label(single?.id)].filter(Boolean).join(" · ");
    const activity=state.status.pending?.length?t("等待确认"):state.running?t("进行中"):connected?t("已连接"):
      !group() && single && !single.ready?t("未安装"):"";
    $("[data-engine-state]").textContent=[state.members.length?who:t("Agent 通讯录"),activity,state.project?.name].filter(Boolean).join(" · ");
    $("#wb-members").innerHTML=state.members.map(key=>{
      const a=agent(key);
      const info=!a?.ready?t("未安装"):state.status.active?.includes(key)?t("已连接"):t("已安装");
      const mode=!state.project?(access.value==="off"?t("未关联文件夹"):access.selectedOptions[0].textContent):["codex","claude"].includes(a?.base)?
        (state.project.coding?t("代码工具已开启"):a.base==="codex"&&state.project.auto_approve?t("项目内可写"):t("只读")):t("按项目设置");
      return `<div class="wb-member">${avatar(key)}<span class="wb-stack"><strong>${esc(label(key))}</strong><small>${esc(info)} · ${esc(mode)}</small></span></div>`;
    }).join("") || `<button type="button" class="wb-link" data-manage>${esc(t("管理 Agent"))}</button>`;
    $("#wb-connect").hidden=group() || !single?.ready || single.transport==="cli" || !!connected;
    const cfg=state.options.config || [];
    const modelName=opt=> {
      const current=currentOption(single?.id,opt);
      if(!current)return "";
      const option=cfg.find(o=>o.id===opt)?.options?.flatMap(g=>g.options||[g]).find(x=>x.value===current);
      if(option)return option.name;
      try {const v=JSON.parse(current); if(Array.isArray(v))return String(v.at(-1));}catch{}
      return current==="persistent"?"Persistent":current;
    };
    chooseModel.textContent=(!group() && [modelName("model"),modelName("reasoning_effort") || modelName("thought_level")].filter(Boolean).join(" · ")) || t("模型与推理");
    chooseModel.title=t("模型与推理")+" · "+chooseModel.textContent;
    const key=JSON.stringify(cfg);
    const area=$("[data-options]");
    // The saved Harness menu belongs to the previous ACP process. Never show stale routes.
    area.hidden=single?.base==="dsh" && !connected;
    if(area.dataset.sig!==key){
      area.dataset.sig=key;
      area.innerHTML=cfg.filter(o=>o.type==="select").map(o=>`<label class="small">${esc(o.name)}${optionSelect(o,o.currentValue)}</label>`).join("");
    }
    $("#wb-runtime").textContent=`Taionis Papers · ${inbox.runtime}`;
  }
  function welcome(){
    if(state.events.size)return;
    const available=state.members.some(k=>agent(k)?.ready);
    const welcomeText=!available?t("添加本机 Agent"):group()?t("给成员分派任务"):t("交给 {name} 的任务").replace("{name}",label(state.members[0]));
    const helper=!available?t("先在本机安装 Agent，或配置已有的 ACP 命令。文稿预览可以直接使用。"):
      group()?t("选择下方成员或输入 @，仅选中的成员会收到这条消息。"):
      t("直接查文献、打开页面或整理分组，无需文件项目。");
    log.innerHTML=`<div class="wb-welcome">
      <div class="wb-portrait">${state.members.length?state.members.map(k=>avatar(k,"wb-hero")).join(""):avatar("team","wb-hero")}</div>
      <h3>${esc(welcomeText)}</h3><p>${esc(helper)}</p>
      ${available?"":`<button type="button" data-manage>${esc(t("管理 Agent"))}</button>`}
    </div>`;
    const starters=$("#wb-starters").content.cloneNode(true);
    if(state.project)$("[data-start=project] span",starters).textContent=t("项目文件");
    if(!available)for(const b of $$("[data-start]:not([data-start=project])",starters))b.remove();
    $(".wb-welcome",log).append(starters);
  }
  function applyPlan(mode) {
    if(mode==="project")return state.project?studio.switchTo("project"):projects();
    if(!box.value.trim())insert($(`[data-plan="${mode}"]`,template).value+"\n");
    if(mode==="coding"){
      if(!state.project)projects();else if(!compact())studio.switchTo("project");
    }else materials.open(null,mode);
  }
  const mentionNames = {codex:["codex"],claude:["claude code","claude"],dsh:["deepseek harness","deepseek","dsh"],agy:["antigravity","agy"],custom:["acp","custom"]};
  function typedTargets(){
    if(!group())return [];
    const text=box.value.toLowerCase().split("\n").filter(line=>!line.trimStart().startsWith(">")).join("\n");
    const names=state.members.flatMap(key=>(mentionNames[key] || [label(key),key]).map(name=>[name.toLocaleLowerCase(),key]))
      .sort((a,b)=>b[0].length-a[0].length);
    const targets=new Set();
    for(const found of text.matchAll(/(?:^|[\s，,、（(])@/g)){
      const rest=text.slice(found.index+found[0].length);
      const matches=name=>rest.startsWith(name)&&!/^[a-z0-9_]/i.test(rest.slice(name.length));
      if(["all","所有人","全员","所有成員","alle"].some(matches))return state.members.slice();
      const entry=names.find(([name])=>matches(name));
      if(entry)targets.add(entry[1]);
    }
    return [...targets];
  }
  function recipients(){
    const el=$("#wb-targets");
    el.hidden=!group();
    if(state.targets.length<2)state.relay=false;
    if(group())el.innerHTML=`<span class="small muted">${esc(t("发给"))}</span>`+state.members.map(key=>`<button type="button" data-target="${key}" aria-pressed="${state.targets.includes(key)}" ${!agent(key)?.ready?"disabled":""}>@${esc(alias(key))}</button>`).join("")+
      `<button type="button" data-target="all" aria-pressed="${state.targets.length===state.members.length}" ${state.members.some(k=>!agent(k)?.ready)?"disabled":""}>@${esc(t("所有人"))}</button>`+
      (state.targets.length>=2?`<button type="button" data-relay aria-pressed="${state.relay}">${esc(t("依次接力"))}</button>`:"");
    sync();
  }
  function sync(){
    const busy=state.busy || state.running || state.viewing;
    const allowed=state.targets.length && state.targets.every(k=>agent(k)?.ready);
    access.disabled=busy;
    chooseModel.disabled=busy || !state.members.length;
    access.classList.toggle("wb-elevated",["full","machine"].includes(access.value));
    sendBtn.disabled=busy || !allowed || !box.value.trim();
    sendBtn.hidden=!!state.running;
    stopBtn.hidden=!state.running;
    stopBtn.disabled=state.busy;
    box.readOnly=state.busy;
    for(const btn of $$("#wb-edit,#wb-invite,#wb-connect,#wb-attach,#wb-source-btn,#wb-select-project,#wb-projects,[data-options] select,[data-edit-project],[data-create]"))btn.disabled=busy;
    for(const btn of $$("#wb-new,#wb-group,#wb-contacts button,#wb-rooms button,#wb-template"))btn.disabled=state.busy;
    $$("#wb-targets button").forEach(btn=>{if(state.busy)btn.disabled=true;});
    showPricing(state.targets.filter(key=>agent(key)?.base==="dsh").map(key=>currentOption(key,"model")));
    const names=state.targets.map(alias).join(state.relay?" → ":"、");
    const note=!state.members.length?t("未连接 Agent"):group()&&!state.targets.length?t("先选择收件人"):
      t("发送给 {names}").replace("{names}",names);
    const detail=state.relay?t("后一位会收到前一位的回答。"):group()?t("群内近期消息会随任务分享。"):t("消息会发给所选 Agent 的服务商。");
    $("#wb-disclosure").textContent=[note,access.value==="off"?detail:
      (group()?detail+" ":"")+t("查询结果会发给所选 Agent 的服务商。"),state.materials?t("含已选资料"):""].filter(Boolean).join(" · ");
  }
  let hadMention=false;
  box.oninput=()=>{
    if(group()){
      const keys=typedTargets();
      if(keys.length || hadMention){state.targets=keys;recipients();}
      hadMention=!!keys.length;
    }
    sync();
  };
  $("#wb-targets").onclick=e=>{
    if(e.target.closest("[data-relay]")){state.relay=!state.relay;recipients();return;}
    const key=e.target.closest("[data-target]")?.dataset.target;
    if(!key)return;
    if(typedTargets().length){
      error(t("收件人由正文中的 @ 指定。修改或移除 @ 即可更换收件人。"));box.focus();return;
    }
    error("");
    if(key==="all")state.targets=state.targets.length===state.members.length?[]:state.members.slice();
    else state.targets=state.targets.includes(key)?state.targets.filter(k=>k!==key):[...state.targets,key];
    recipients();box.focus();
  };
  function insert(text){
    if(!text)return;
    box.setRangeText(text,box.selectionStart,box.selectionEnd,"end");box.focus();box.oninput();
  }
  template.onchange=()=>{insert(template.value);template.selectedIndex=0;};
  box.addEventListener("keydown",ev=>{
    if(ev.key==="Enter" && (ev.metaKey || ev.ctrlKey) && !ev.isComposing && !sendBtn.disabled){
      ev.preventDefault();composer.requestSubmit();
    }
  });

  // Rooms remember their member set; a new member only receives history on an explicit send.
  const roomForm=$("#wb-room-form");
  function projectChoices(el,value=0){
    el.innerHTML=`<option value="0">${esc(t("不关联文件夹"))}</option>`+
      inbox.projects.map(p=>`<option value="${p.id}">${esc(p.name)}</option>`).join("");
    el.value=String(projectOf(value)?.id||0);
  }
  function configure(mode){
    const edit=mode==="edit", dm=mode==="direct";
    roomForm.dataset.mode=mode;
    $("#wb-room-title").textContent=edit?t("任务设置"):dm?t("新任务"):t("新建协作组");
    $("#wb-delete-room").hidden=!edit||!state.session;
    $("[data-confirm]",roomForm).textContent=edit?t("保存"):dm?t("创建任务"):t("创建协作组");
    roomForm.elements.namedItem("name").value=edit?state.title:"";
    const ids=edit?state.members:state.members.slice(0,1);
    $("#wb-roster").innerHTML=inbox.engines.filter(a=>!a.hidden && a.transport!=="terminal" && (a.ready||edit&&ids.includes(a.id))).map(a=>
      `<label class="wb-choice">${avatar(a.id,"wb-small")}<span class="wb-stack"><strong>${esc(label(a.id))}</strong><small>${esc(a.ready?t("已安装"):t("未安装"))}</small></span><input name="agent" type="${dm?"radio":"checkbox"}" value="${a.id}" ${ids.includes(a.id)?"checked":""} ${a.ready||edit&&ids.includes(a.id)?"":"disabled"}></label>`).join("");
    $("#wb-member-hint").textContent=dm?t("选择一个本机 Agent。"):t("群成员按 @ 接收任务，下一次收到任务时能看到近期群消息。");
    projectChoices($("#wb-room-project"),state.project?.id);
    $("[data-err]",roomForm).textContent="";
    roomDialog.showModal();
  }
  async function saveRoom({members,title,project},editing=false){
    const sid=editing?state.session:0;
    const resp=await api(sid?`/api/workbench/sessions/${sid}/edit`:"/api/workbench/rooms",{title,members,project});
    if(!resp.ok) return resp.message;
    await refresh();
    const r=inbox.sessions.find(s=>s.id===resp.id) || {id:resp.id,members,project_id:resp.project,title};
    const copy=editing && !sid && (box.value||state.materials);
    if(copy){
      drafts.delete(state.draftKey);
      drafts.set("room:"+r.id,{text:box.value,materials:state.materials,targets:members.length>1?[]:members.slice()});
      box.value="";state.materials=null;
    }
    openRoom(r);
    return "";
  }
  $("#wb-new").onclick=()=>configure("direct");
  $("#wb-group").onclick=()=>configure("group");
  $("#wb-edit").onclick=$("#wb-invite").onclick=()=>configure("edit");
  roomForm.onsubmit=async ev=>{
    ev.preventDefault();
    const mode=roomForm.dataset.mode, err=$("[data-err]",roomForm), btn=$("[data-confirm]",roomForm);
    const members=$$('input[name=agent]:checked',roomForm).map(n=>n.value);
    if(!members.length || mode==="group"&&members.length<2){
      err.textContent=mode==="group"?t("请至少选择两位成员。"):t("请选择有效的 Agent。");return;
    }
    const project=+$("#wb-room-project").value;
    const name=roomForm.elements.namedItem("name").value.trim();
    const title=name || (members.length>1?members.map(alias).join(" · "):"");
    btn.disabled=true;
    const msg=await saveRoom({members,title,project},mode==="edit");
    btn.disabled=false;
    if(msg){err.textContent=msg;return;}
    roomDialog.close();box.focus();
  };
  $("#wb-delete-room").onclick=async()=>{
    const sid=state.session;
    if(!sid || !await window.pmConfirm(t("删除此任务和快照？已改动的文件保持现状。"))) return;
    const r=await api(`/api/workbench/sessions/${sid}/delete`,{});
    if(!r.ok){$("[data-err]",roomForm).textContent=r.message;return;}
    roomDialog.close();await refresh();
    drafts.delete(state.draftKey);box.value="";
    start(ready().slice(0,1).map(a=>a.id));
  };

  const profile=$("#wb-profile"),basePicker=profile.elements.namedItem("base");
  let catalogs={},scanId=0,probing=false;
  const probes=new Map();
  const claudeMode=$("#wb-claude-mode");
  async function sdkStatus(body={}){
    claudeMode.disabled=true;
    const r=await api("/api/workbench/claude",body);
    claudeMode.disabled=false;
    if(r.ok)claudeMode.value=r.mode;
    else if(body.mode)claudeMode.value=body.mode==="cli"?"auto":"cli";
    $("#wb-sdk-state").textContent=!r.ok?r.message:r.mode==="cli"?"CLI":r.installed?"Python SDK":t("未安装 Python SDK，已回退到命令行。");
  }
  claudeMode.onchange=()=>sdkStatus({mode:claudeMode.value});
  async function diagnose(){
    const id=++scanId,status=$("#wb-scanned");
    status.textContent=t("正在检测…");
    const r=await api("/api/workbench/engines/diagnostics",{});
    if(id!==scanId || !agentsDialog.open)return;
    status.textContent=r.ok?t("检测完成"):r.message;
    if(r.ok){catalogs=r.models;afterAgents(r);}
  }
  function modelStatus(r){
    if(!r)return "";
    const problem={
      missing:t("未安装"), login:t("未登录，请在终端登录后刷新。"),
      outdated:t("版本过旧，请升级引擎。")+(r.minimum?" ≥ "+r.minimum:""),
      sdk:t("未安装 Claude Agent SDK。"), node:t("未安装 Node.js。"),
      timeout:t("读取模型超时，请重试。"), empty:t("这个引擎没有可选的模型。"),
      excluded:t("清单中的模型均已排除。"), unsupported:t("此命令不提供模型清单。"),
      command:[t("命令出错"),r.exit!=null?t("退出码 {code}").replace("{code}",r.exit):"",r.detail].filter(Boolean).join(" · ")
    }[r.error];
    const source={session:t("当前会话"),cache:t("使用本机缓存"),aliases:t("未读取账号模型，使用默认别名。"),
      acp:"ACP",live:t("实时清单")}[r.source];
    return [problem,source,r.count?t("{n} 个模型").replace("{n}",r.count):""].filter(Boolean).join(" · ");
  }
  function manage(){
    if(!agentsDialog.open){
      $("#wb-scanned").textContent="";$("#wb-search-agent").value="";agentsDialog.showModal();diagnose();sdkStatus();
    }
    const query=$("#wb-search-agent").value.trim().toLocaleLowerCase();
    const rows=inbox.engines.filter(a=>(a.id!=="custom"||a.ready||a.hidden) &&
      (label(a.id)+" "+a.exe+" "+a.transport).toLocaleLowerCase().includes(query));
    $("#wb-agent-list").innerHTML=rows.map(a=>{
      const state=a.hidden?t("已隐藏"):a.ready?t("已安装"):t("未安装");
      const mode=a.transport==="terminal"?t("交互终端"):a.base==="text"?t("文本命令"):a.transport.toUpperCase();
      const action=(act,title)=>`<button type="button" class="wb-link" data-profile="${act}" data-key="${a.id}">${esc(title)}</button>`;
      const row=a.ready && !a.hidden && catalogs[a.id];
      const login=row?.login===true?t("已登录"):row?.login===false?t("未登录"):t("登录状态未知");
      const summary=row?[mode,row.version || t("版本未知"),login]:[mode,a.exe,state];
      const details=row?[row.path,modelStatus(row) || t("尚未读取模型清单")]:[];
      const health=a.ready && !a.hidden && ["codex","claude","dsh","agy"].includes(a.id)?
        `<small class="wb-diagnostic">${action("health",t("真实健康检查"))} ${esc(probes.get(a.id)||"")}</small>`:"";
      return `<div class="wb-member">${avatar(a.id)}<span class="wb-stack"><strong>${esc(label(a.id))}</strong>
        <small class="wb-diagnostic">${esc(summary.filter(Boolean).join(" · "))}</small>
        ${details.filter(Boolean).map(info=>`<small class="wb-diagnostic">${esc(info)}</small>`).join("")}${health}</span>`+
        (!a.ready && !a.hidden && a.install?.startsWith("https://")?`<a href="${esc(a.install)}" target="_blank" rel="noopener" class="small">${esc(t("安装说明"))} ↗</a>`:
          !a.ready && !a.hidden && a.install?`<code>${esc(a.install)}</code>`:"")+
        (a.ready&&a.transport==="terminal"&&window.pmDesktop?.api?.terminal?action("terminal",t("终端")):
          a.user?action("edit",t("编辑")):a.ready&&a.id!=="custom"&&a.transport!=="terminal"?action("clone",t("添加分工")):"")+
        (a.hidden?action("show",t("恢复")):a.ready||a.user?action("hide",t("隐藏")):"")+
        (a.user||a.id==="custom"?action("remove",t("移除")):"")+"</div>";
    }).join("")||`<p class="muted small">${esc(t("没有匹配项"))}</p>`;
  }
  $("#wb-setup").onclick=manage;
  $("#wb-search-agent").oninput=manage;
  root.addEventListener("click",ev=>{if(ev.target.closest("[data-manage]"))manage();});
  function afterAgents(r){
    inbox.engines=r.engines;paintList();manage();header();recipients();
    if(!state.session && !box.value && !state.members.some(k=>agent(k)?.ready))start(ready().slice(0,1).map(a=>a.id),state.project?.id);
    else if(!state.session)welcome();
  }
  $("#wb-rescan").onclick=diagnose;
  function profileType(){
    const custom=["custom","text"].includes(basePicker.value);
    $("#wb-command-field").hidden=!custom;
    const cmd=profile.elements.namedItem("command");
    cmd.required=custom && !(profile.dataset.key&&basePicker.value===profile.dataset.base);
    cmd.placeholder=cmd.required?t("输入可执行文件路径和参数"):t("留空保留现有命令");
    $("[data-profile-help]",profile).textContent=custom?
      t("仅使用可信的本机程序。自定义命令按你的账户权限运行，请勿在命令中填写密钥。文本命令从标准输入读取任务，向标准输出写回答。"):
      t("同一工具可以有多位成员，各自使用独立的任务记录。账号和额度由原工具提供。");
  }
  async function editAgent(a,editing=false){
    profile.reset();
    profile.dataset.key=editing?a.id:"";profile.dataset.base=a?.base||"";
    $("#wb-profile-title").textContent=editing?t("编辑成员"):t("添加 Agent");
    $("[data-err]",profile).textContent="";
    basePicker.innerHTML=inbox.engines.filter(e=>!e.user && e.transport!=="terminal" && e.id!=="custom" && !e.hidden)
        .map(e=>`<option value="${e.id}" ${e.ready?"":"disabled"}>${esc(e.label)}</option>`).join("")+
      `<option value="custom">${esc(t("自定义 ACP 命令"))}</option><option value="text">${esc(t("文本命令"))}</option>`;
    basePicker.value=a?.base || ready().find(e=>!e.user)?.base || "custom";
    if(!basePicker.value)basePicker.value="custom";
    if(editing){
      const data=await api("/api/workbench/agents/profile",{id:a.id});
      if(!data.ok){$("[data-err]",agentsDialog).textContent=data.message;return;}
      profile.elements.namedItem("label").value=a.label;profile.elements.namedItem("role").value=data.role;
    }
    profileType();profileDialog.showModal();
  }
  basePicker.onchange=profileType;
  $("#wb-add-agent").onclick=()=>editAgent();
  $("#wb-agent-list").onclick=async e=>{
    const button=e.target.closest("[data-profile]");
    if(!button)return;
    const {profile:action,key:id}=button.dataset;
    if(action==="health"){
      if(probing || !await window.pmConfirm(label(id)+" · "+t("发送一次最小请求？会消耗少量额度，不附带项目、文献或任务。")))return;
      probing=true;probes.set(id,t("正在检测…"));manage();
      const r=await api(`/api/workbench/engines/${id}/health`,{confirm:true});
      probing=false;
      probes.set(id,r.ok?"✓ "+(r.elapsed_ms/1000).toFixed(1)+" s":"× "+r.message);
      if(agentsDialog.open)manage();
      return;
    }
    if(action==="terminal"){agentsDialog.close();studio.zcode();return;}
    if(action==="edit"||action==="clone")return editAgent(agent(id),action==="edit");
    if(action==="remove"&&!await window.pmConfirm(t("移除该成员？已有的任务记录会保留。")))return;
    const r=id==="custom"&&action==="remove"?await api("/api/workbench/settings",{custom_command:""}):
      await api("/api/workbench/agents",{id,action});
    if(!r.ok){$("[data-err]",agentsDialog).textContent=r.message;return;}
    afterAgents(r);
  };
  profile.onsubmit=async ev=>{
    ev.preventDefault();
    const f=profile.elements;
    const data={action:"save",id:profile.dataset.key,base:basePicker.value,name:f.namedItem("label").value,
      command:f.namedItem("command").value,role:f.namedItem("role").value};
    const btn=$("button[type=submit]",profile);
    btn.disabled=true;
    const r=await api("/api/workbench/agents",data);
    btn.disabled=false;
    if(!r.ok){$("[data-err]",profile).textContent=r.message;return;}
    profile.reset();profileDialog.close();$("#wb-search-agent").value="";
    afterAgents(r);
    $("#wb-scanned").textContent=t("已保存");
    $("#wb-agent-list").scrollTop=0;
  };
  profileDialog.addEventListener("close",()=>profile.reset());

  const newForm=$("#wb_new");
  let editingProject=0, selectedModels={}, modelSeq=0;
  function context(){
    studio.context();
    const p=state.project;
    $("#wb-attach span").textContent=p?.name || t("文件项目");
    $("#wb-select-project").textContent=p?t("切换"):t("选择");
    const el=$("#wb-context");
    if(p){
      el.innerHTML=`<div class="wb-bar"><strong>${esc(p.name)}</strong><button class="wb-link" data-edit-project type="button">${esc(t("设置"))}</button></div><p class="small muted">${esc(grants(p))}</p>`;
      $("[data-edit-project]",el).onclick=()=>{projects();editProject(p);};
      drawFiles();
    } else {
      el.innerHTML=`<p class="small muted">${esc(t("选择项目后，可以读写文件、运行检查和对比改动。"))}</p><button class="secondary small" data-create type="button">＋ ${esc(t("新建文件项目"))}</button>`;
      $("[data-create]",el).onclick=()=>{projects();editProject();};
      $("[data-files]",panel).replaceChildren();
    }
  }
  function grants(p){
    if(!p)return t("无需文件项目即可操作 Taionis Papers。文件工具按项目单独授权。");
    if(!p.folders.length)return t("项目文件夹不可用，请在项目设置里重新选择。");
    return [t("{n} 个文件夹").replace("{n}",p.folders.length),p.coding?t("代码工具已开启"):"",p.auto_approve?t("允许自动修改"):t("关闭自动批准"),
      p.library_access?t("已启用 ACP 文献查询"):t("未启用文献查询")].filter(Boolean).join(" · ");
  }
  function projectInfo(){
    const p=projectOf(pick.value);
    $("#wb-modify-project").hidden=!p;
    $("#wb-project-grants").textContent=grants(p)+(p?"\n"+p.folders.join("\n"):"");
  }
  function projects(pid=state.project?.id){
    if(state.running || state.viewing || state.busy)return;
    projectChoices(pick,pid);projectInfo();
    $("#wb-picker").hidden=false;newForm.hidden=true;
    $("#wb-project-title").textContent=t("文件项目");
    $("[data-err]",projectDialog).textContent="";
    if(!projectDialog.open)projectDialog.showModal();
  }
  $("#wb-attach").onclick=$("#wb-projects").onclick=$("#wb-select-project").onclick=()=>projects();
  pick.onchange=projectInfo;
  $("#wb-use-project").onclick=async()=>{
    const project=+pick.value;
    if(project!==(state.project?.id||0)){
      if(state.session){
        const msg=await saveRoom({members:state.members,title:state.title,project},true);
        if(msg){$("[data-err]",projectDialog).textContent=msg;return;}
      }else{
        const p=projectOf(project);
        if(p && agent(p.engine)?.ready && !box.value && !state.materials && !group())state.members=[p.engine];
        drafts.delete(state.draftKey);
        state.draftKey="draft:"+state.members.join(",")+":"+project;
        const draft=drafts.get(state.draftKey);
        if(draft && !box.value && !state.materials){
          box.value=draft.text;state.materials=draft.materials;materials.render();
          state.targets=draft.targets.filter(k=>state.members.includes(k));hadMention=!!typedTargets().length;
        }
        state.project=p;context();header();paintList();recipients();welcome();
      }
    }
    projectDialog.close();
    if(project)studio.attached();
  };
  function folderEditor(container, initial) {
    const list = $("[data-folders]", container), input = $("[data-folder-input]", container);
    let folders = [...initial];
    const draw = () => {
      list.innerHTML = folders.map((f, i) => `<li><span title="${esc(f)}">${i === 0 ? "★ " : ""}${esc(f)}</span>` +
        `<button type="button" class="ghost-btn small" data-rm="${i}" aria-label="${esc(t("移除"))}">×</button></li>`).join("") ||
        `<li class="muted small">${esc(t("还没有文件夹"))}</li>`;
    };
    const add = v => { v = (v || "").trim(); if (v && !folders.includes(v)) folders.push(v); input.value = ""; draw(); };
    list.addEventListener("click", e => { const b = e.target.closest("[data-rm]"); if (b) { folders.splice(+b.dataset.rm, 1); draw(); } });
    $("[data-add]", container).addEventListener("click", () => add(input.value));
    input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); add(input.value); } });
    $("[data-pick]", container).addEventListener("click", async () => {
      const p = window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder;
      if (!p) { input.focus(); return; }
      const chosen = await window.pywebview.api.pick_folder();
      if (chosen) add(chosen);
    });
    draw();
    return { get: () => folders, set: v => { folders = [...v]; draw(); } };
  }
  /* ---------------------------------------------------------------- engine model / reasoning */
  function optionSelect(o, value) {
    const opt = x => `<option value="${esc(x.value)}" ${String(x.value) === String(value) ? "selected" : ""}>${esc(x.value==="" && x.name==="Default"?t("默认"):x.name)}</option>`;
    const items = (o.options || []).map(x => x.options
      ? `<optgroup label="${esc(x.name || x.group || "")}">${x.options.map(opt).join("")}</optgroup>` : opt(x)).join("");
    return `<select data-option="${esc(o.id)}">${items}</select>`;
  }
  async function drawFiles() {
    const el = $("[data-files]", panel);
    el.innerHTML = state.project.folders.map((f, i) =>
      `<details data-folder="${i}" ${i === 0 ? "open" : ""}><summary title="${esc(f)}">📁 ${esc(f.split(/[\\/]/).pop() || f)}</summary><div data-dir=""></div></details>`).join("");
    el.querySelectorAll("details[data-folder]").forEach(d => {
      const load = () => fillDir(+d.dataset.folder, "", $("[data-dir]", d));
      if (d.open) load(); else d.addEventListener("toggle", load, { once: true });
    });
  }
  async function fillDir(folder, dir, el) {
    const r = await api(`/api/workbench/projects/${state.project.id}/files?folder=${folder}&dir=${encodeURIComponent(dir)}`);
    if (!r.items) { el.innerHTML = `<span class="muted small">${esc(t("文件夹不存在"))}</span>`; return; }
    el.innerHTML = r.items.map(it => it.dir
      ? `<details><summary data-rel="${esc(it.rel)}">${esc(it.name)}</summary><div data-dir="${esc(it.rel)}"></div></details>`
      : `<div class="wb-file" data-file="${esc(it.rel)}" data-folder="${folder}" title="${esc(t("双击在访达中显示"))}">${/\.(docx|xlsx)$/i.test(it.name) ? `<button type="button" class="wb-link" data-office>${esc(t("预览"))}</button>` : `<button type="button" class="wb-link" data-preview>${esc(t("预览"))}</button>`}${esc(it.name)}</div>`).join("")
      || `<span class="muted small">${esc(t("空文件夹"))}</span>`;
    el.querySelectorAll(":scope > details").forEach(d => d.addEventListener("toggle", () => {
      const inner = $("[data-dir]", d);
      if (d.open && !inner.dataset.loaded) { inner.dataset.loaded = "1"; fillDir(folder, inner.dataset.dir, inner); }
    }));
  }
  $("[data-files]", panel).addEventListener("dblclick", e => {
    const f = e.target.closest("[data-file]");
    if (f && !e.target.closest("button")) api("/api/workbench/reveal", { project: state.project.id, folder: +f.dataset.folder, rel: f.dataset.file });
  });
  $("[data-files]", panel).addEventListener("click", e => {
    const f = e.target.closest("[data-file]");
    if (!f) return;
    if (e.target.closest("[data-preview]")) {
      studio.openFile(+f.dataset.folder,f.dataset.file);
      return;
    }
    if (e.target.closest("[data-office]")) {
      window.pmOffice.fromProject(state.project.id, f.dataset.folder, f.dataset.file);
      return;
    }
    if (box.disabled) return;
    // a click puts the file name into the request, like mentioning it
    insert((box.value && !/\s$/.test(box.value) ? " " : "") + f.dataset.file + " ");
  });

  const CHANGE = { added: "+", modified: "~", deleted: "−" };
  function drawTurns(turns) {
    $("#wb-history").hidden=!turns.some(t=>t.snapshot || t.changes.length);
    const sig = JSON.stringify(turns.map(x => [x.id, x.status, x.changes.length]));
    if (turnsEl.dataset.sig === sig) return;
    turnsEl.dataset.sig = sig;
    turnsEl.innerHTML = turns.slice().reverse().map(x => `<div class="wb-turn" data-turn="${x.id}">` +
      `<div class="small"><strong>${esc(x.prompt.slice(0, 80))}</strong></div>` +
      `<div class="muted small">${esc(byTime(x.started_at))} · ${esc({ running: t("进行中"), done: t("完成"), cancelled: t("已停止"), error: t("出错"), interrupted: t("中断") }[x.status] || x.status)}` +
      `${x.snapshot ? "" : " · " + esc(t("无快照"))}</div>` +
      (x.changes.length ? `<ul class="wb-changes">` + x.changes.map(c =>
        `<li><button type="button" class="linklike" data-diff-of="${c.folder}|${esc(c.rel)}" title="${esc(c.path)}">${CHANGE[c.change] || ""} ${esc(c.rel)}</button>` +
        (x.snapshot && x.status !== "running" ? `<button type="button" class="ghost-btn small" data-undo-file="${c.folder}|${esc(c.rel)}">${esc(t("撤销"))}</button>` : "") + "</li>").join("") + "</ul>"
        : `<div class="muted small">${esc(x.status === "running" ? "" : t("没有改动文件"))}</div>`) +
      (x.changes.length && x.snapshot && x.status !== "running" ? `<button type="button" class="ghost-btn small" data-undo-turn>${esc(t("撤销本轮改动"))}</button>` : "") +
      "</div>").join("") || `<p class="muted small">${esc(t("还没有改动。"))}</p>`;
  }
  turnsEl.addEventListener("click", async e => {
    const turn = e.target.closest("[data-turn]");
    if (!turn) return;
    const tid = +turn.dataset.turn;
    const of = e.target.closest("[data-diff-of]");
    if (of) {
      const [folder, rel] = of.dataset.diffOf.split(/\|(.*)/s);
      const r = await api(`/api/workbench/turns/${tid}/diff?folder=${folder}&rel=${encodeURIComponent(rel)}`);
      if (r.kind === "office") return window.pmOffice.report(r, rel);
      if (r.message) return window.pmAlert(r.message);
      $("[data-diff-name]", diffEl).textContent = rel;
      $("[data-diff-body]", diffEl).innerHTML = r.kind === "text"
        ? (r.diff || t("内容相同")).split("\n").map(l => `<span class="${l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : l.startsWith("@@") ? "hunk" : ""}">${esc(l)}</span>`).join("\n")
        : esc({ binary: t("此文件暂不支持比较。双击项目文件可在访达中显示。"), large: t("文件太大，不显示差异。"), none: t("没有快照。") }[r.kind] || "");
      diffEl.hidden = false;
      return;
    }
    const uf = e.target.closest("[data-undo-file]");
    if (uf) {
      const [folder, rel] = uf.dataset.undoFile.split(/\|(.*)/s);
      if (!await window.pmConfirm(t("把 {f} 恢复到这一轮之前？").replace("{f}", rel))) return;
      const r = await api(`/api/workbench/turns/${tid}/undo`, { files: [[+folder, rel]] });
      if (!r.ok) await window.pmAlert(r.message); else { diffEl.hidden=true; turnsEl.dataset.sig = ""; poll(); if(state.project)drawFiles(); }
      return;
    }
    if (e.target.closest("[data-undo-turn]")) {
      if (!await window.pmConfirm(t("撤销本轮文件改动？后续修改会受到保护，新建的文件会移到快照旁保存。"))) return;
      const r = await api(`/api/workbench/turns/${tid}/undo`, {});
      if (!r.ok) await window.pmAlert(r.message); else { diffEl.hidden=true; turnsEl.dataset.sig = ""; poll(); if(state.project)drawFiles(); }
    }
  });
  $("[data-diff-close]", diffEl).addEventListener("click", () => { diffEl.hidden = true; });


  const folders=folderEditor(newForm,[]);
  const engineSel=newForm.elements.namedItem("engine");
  const modelEl=$("[data-engine-options]",newForm);
  function modelPick(){
    modelSeq++;
    modelEl.innerHTML=agent(engineSel.value)?.transport==="acp" && agent(engineSel.value)?.ready?
      `<button type="button" class="secondary small" id="wb-models">${esc(t("读取模型列表"))}</button>`:"";
  }
  engineSel.onchange=()=>{selectedModels={};modelPick();};
  modelEl.onclick=async ev=>{
    if(!ev.target.closest("#wb-models"))return;
    const seq=++modelSeq;
    modelEl.textContent=t("正在读取模型列表…");
    const r=await api(`/api/workbench/engines/${engineSel.value}/options`,{});
    if(seq!==modelSeq)return;
    if(!r.ok){modelEl.textContent=r.message;return;}
    modelEl.innerHTML=(r.config || []).filter(o=>o.type==="select").map(o=>
      `<label class="small">${esc(o.name)}${optionSelect(o,selectedModels[o.id] || r.defaults?.[o.id] || o.currentValue)}</label>`).join("") || esc(modelStatus(r) || t("这个引擎没有可选的模型。"));
    if(r.error && r.config?.length)modelEl.insertAdjacentHTML("beforeend",`<small>${esc(modelStatus(r))}</small>`);
    selectedModels=Object.fromEntries($$("[data-option]",modelEl).map(el=>[el.dataset.option,el.value]));
  };
  modelEl.onchange=e=>{if(e.target.dataset.option)selectedModels[e.target.dataset.option]=e.target.value;};
  function editProject(p){
    editingProject=p?.id || 0;
    $("#wb-picker").hidden=true;newForm.hidden=false;
    $("#wb-project-title").textContent=p?t("项目设置"):t("新建文件项目");
    newForm.reset();newForm.elements.namedItem("name").value=p?.name || "";
    folders.set(p?.folders||[]);
    engineSel.innerHTML=inbox.engines.filter(a=>!a.hidden&&a.transport!=="terminal").map(a=>`<option value="${a.id}" ${!a.ready?"disabled":""}>${esc(label(a.id))}</option>`).join("");
    engineSel.value=p?.engine || state.members[0] || ready()[0]?.id || "dsh";
    selectedModels={...p?.choices};modelPick();
    newForm.elements.namedItem("checks").value=p?.checks || "";
    newForm.elements.namedItem("coding").checked=!!p?.coding;
    newForm.elements.namedItem("auto_approve").checked=!!p?.auto_approve;
    newForm.elements.namedItem("library_access").checked=!!p?.library_access;
    $("[data-delete]",newForm).hidden=!p;
    $("[data-err]",projectDialog).textContent="";
  }
  $("#wb-create-project").onclick=()=>editProject();
  $("#wb-modify-project").onclick=()=>editProject(projectOf(pick.value));
  $("[data-cancel]",newForm).onclick=()=>projects();
  newForm.onsubmit=async ev=>{
    ev.preventDefault();
    const err=$("[data-err]",projectDialog);
    if($("[data-folder-input]",newForm).value.trim())$("[data-add]",newForm).click();
    const checks=newForm.elements.namedItem("checks").value.trim();
    const previous=projectOf(editingProject);
    if(checks && (checks!==previous?.checks || JSON.stringify(folders.get())!==JSON.stringify(previous?.folders)) &&
       !await window.pmConfirm(t("每次任务成功后，自动在此目录以本机权限运行以下检查？")+"\n"+folders.get()[0]+"\n"+checks))return;
    const r=await api("/api/workbench/projects"+(editingProject?"/"+editingProject:""),{
      checks,folders:folders.get(),name:newForm.elements.namedItem("name").value,engine:engineSel.value,choices:selectedModels,
      coding:newForm.elements.namedItem("coding").checked,
      auto_approve:newForm.elements.namedItem("auto_approve").checked,library_access:newForm.elements.namedItem("library_access").checked
    });
    if(!r.ok){err.textContent=r.message;return;}
    const pid=editingProject || r.id;
    await refresh();
    if(state.project?.id===pid){state.project=projectOf(pid);context();header();poll();}
    projects(pid);
  };
  $("[data-delete]",newForm).onclick=async()=>{
    if(!editingProject || !await window.pmConfirm(t("删除这个项目及其任务和快照？项目文件夹里的文件会保留。")))return;
    const r=await api("/api/workbench/projects/"+editingProject+"/delete",{});
    if(!r.ok){$("[data-err]",projectDialog).textContent=r.message;return;}
    projectDialog.close();await refresh();
    if(state.project?.id===editingProject)start(ready().slice(0,1).map(a=>a.id));
  };

  // Render only the changed turn. Tool activity stays collapsed; a pending grant always stays visible.
  function prose(text){
    return esc(text).replace(/^#{1,4} (.+)$/gm,"<strong>$1</strong>")
      .replace(/\*\*([^*\n]+)\*\*/g,"<strong>$1</strong>").replace(/`([^`\n]+)`/g,"<code>$1</code>");
  }
  function permission(event){
    const d=event.data;
    const details=`<strong>${esc(d.title || t("需要你的许可"))}</strong>`+
      (d.paths?.length?`<div class="small wb-msg">${esc(d.paths.join("\n"))}</div>`:"");
    if(d.pending)return `<div class="wb-perm pending" data-event="${event.id}">${details}${d.command?`<p class="small">${esc(t("此命令可能访问项目外文件。请核对完整命令。"))}</p>`:""}${d.input?`<pre>${esc(typeof d.input==="string"?d.input:JSON.stringify(d.input))}</pre>`:""}<div class="wb-row">`+
      d.options.map(o=>`<button type="button" class="${o.kind.startsWith("allow")?"":"secondary"} small" data-answer="${esc(o.id)}">${esc(o.name || o.kind)}</button>`).join("")+
      (d.remember?`<button type="button" class="secondary small" data-answer="${esc(d.remember)}" data-remember>${esc(t("此项目始终允许此命令"))}</button>`:"")+
      `<button type="button" class="secondary small" data-answer="">${esc(t("取消"))}</button></div></div>`;
    const chosen=d.options.find(o=>o.id===d.decision)?.name;
    return `<div class="wb-perm small">${details}<div class="muted">${esc(d.rule?t("项目规则已允许"):d.auto?t("在项目文件夹内，已自动允许"):d.decision?t("你选择了：")+(chosen || d.decision):t("已拒绝或已停止"))}</div></div>`;
  }
  let approvalTimer,approvalSeq=0;
  async function loadApprovals(body={}){
    const seq=++approvalSeq;
    clearTimeout(approvalTimer);
    const r=await api("/api/workbench/approvals",body);
    if(seq!==approvalSeq || !approvalDialog.open)return;
    const err=$("[data-err]",approvalDialog);
    err.textContent=r.ok?"":r.message;
    if(r.ok){
      const pending=$("#wb-pending-list"),rules=$("#wb-rule-list");
      const entry=e=>{
        const room=inbox.sessions.find(s=>s.id===e.sid),p=projectOf(room?.project_id);
        return `<section data-sid="${e.sid}"><h3>${esc([p?.name,room?.title||"#"+e.sid,label(e.data.member)].filter(Boolean).join(" · "))}</h3>
          <small>${esc(p?.folders?.[0])}</small>${permission(e)}</section>`;
      };
      const a=r.pending.map(entry).join("")||esc(t("暂无待审批请求"));
      const b=r.rules.map(x=>`<section><b>${esc(projectOf(x.project_id)?.name||"#"+x.project_id)} · ${esc(label(x.member))}</b>
        <pre>${esc(x.instruction)}</pre><button type="button" class="wb-link" data-revoke="${x.id}">${esc(t("移除"))}</button></section>`).join("")||esc(t("暂无允许规则"));
      if(pending.dataset.sig!==a){pending.innerHTML=a;pending.dataset.sig=a;}
      if(rules.dataset.sig!==b){rules.innerHTML=b;rules.dataset.sig=b;}
    }
    approvalTimer=setTimeout(loadApprovals,1600);
  }
  $("#wb-approvals").onclick=()=>{approvalDialog.showModal();loadApprovals();};
  approvalDialog.addEventListener("close",()=>{clearTimeout(approvalTimer);++approvalSeq;});
  async function decide(b,sid){
    const card=b.closest("[data-event]"),remember=b.hasAttribute("data-remember");
    if(remember && !await window.pmConfirm(t("今后同一项目的这位成员可不经询问运行下列命令。可在审批栏移除。")+"\n"+$("pre",card).textContent))return;
    $$("button",card).forEach(btn=>btn.disabled=true);
    const r=await api(`/api/workbench/sessions/${sid}/permission`,{event:+card.dataset.event,option:b.dataset.answer,remember});
    if(!r.ok){window.pmToast?.(r.message);$$("button",card).forEach(btn=>btn.disabled=false);}
    if(sid===state.session)poll();
    if(approvalDialog.open)loadApprovals();
    refresh();
  }
  approvalDialog.addEventListener("click",ev=>{
    const button=ev.target.closest("button");if(!button)return;
    if(button.dataset.revoke)loadApprovals({remove:+button.dataset.revoke});
    if(button.dataset.answer!==undefined)decide(button,+button.closest("[data-sid]").dataset.sid);
  });
  function trace(events,key,tid,changes){
    const details=events.filter(e=>e.kind==="tool"||e.kind==="plan"||e.kind==="permission"&&!e.data.pending);
    if(!details.length)return "";
    return `<details class="wb-tool" data-trace="${esc(key)}"><summary>${esc(t("执行记录 · {n} 项").replace("{n}",details.length))}</summary>`+
      details.map(e=>{
        const d=e.data;
        if(e.kind==="permission")return permission(e);
        if(e.kind==="plan")return `<ul class="wb-plan">${d.entries.map(a=>`<li class="${esc(a.status)}">${esc(a.content)}</li>`).join("")}</ul>`;
        const duration=d.elapsed_ms==null?"":d.elapsed_ms<1000?d.elapsed_ms+" ms":(d.elapsed_ms/1000).toFixed(1)+" s";
        const title=d.title||d.kind||t("工具");
        return `<details class="wb-trace-step" data-trace="step-${e.id}"><summary>
          <span>${d.status==="completed"?"✓":d.status==="failed"?"×":"·"} ${esc(title)}</span><time>${duration}</time></summary>
          <div>${esc(title)}</div>`+
          (d.locations?.length?`<div>${esc(d.locations.join(", "))}</div>`:"")+(d.output?`<pre>${esc(d.output)}</pre>`:"")+
          (changes?`<button type="button" class="wb-link" data-changes="${tid}">${esc(t("查看本轮文件差异"))} ↗</button>`:"")+"</details>";
      }).join("")+"</details>";
  }
  function memberBlock(events,tid,key,changes){
    const sent=events.find(e=>e.kind==="delivery")?.data;
    const parts=events.filter(e=>e.kind==="papermap"||e.kind==="agent"||e.kind==="error"||e.kind==="permission"&&e.data.pending);
    const meta=[(()=>{const m=sent?.model;try{const v=JSON.parse(m);if(Array.isArray(v))return v.at(-1);}catch{}return m;})(),statusText(sent?.status),sent?.elapsed_ms!=null?`${(sent.elapsed_ms/1000).toFixed(1)} s`:""].filter(Boolean);
    const last=events.filter(e=>e.kind==="agent").at(-1);
    const busy=["queued","running"].includes(sent?.status);
    if(!parts.length && !sent && !events.length)return "";
    let html=`<article class="wb-response">${avatar(key,"wb-small")}<div class="wb-reply"><div class="wb-who"><strong>${esc(label(key))}</strong><span class="muted small">${esc(meta.join(" · "))}</span></div>${trace(events,key,tid,changes)}`;
    if(busy&&!parts.length)html+='<span class="wb-ellipsis" aria-hidden="true">•••</span>';
    for(const ev of parts){
      const d=ev.data;
      if(ev.kind==="papermap"){
        if(d.query)html+=`<div class="wb-query small muted">${d.failed?"×":"✓"} Taionis Papers · ${esc(d.query)}</div>`;
        else html+=`<div class="wb-operation" data-operation="${ev.id}"></div>`;
      }
      if(ev.kind==="agent")html+=`<div class="wb-msg wb-agent">${prose(d.text)}</div>`;
      if(ev.kind==="permission")html+=permission(ev);
      if(ev.kind==="error")html+=`<div class="wb-notice bad small">${esc(d.message)}${d.detail && d.message!==d.detail?`<pre>${esc(d.detail)}</pre>`:""}</div>`;
    }
    const fail=["error","cancelled","interrupted"].includes(sent?.status);
    if(last && !busy || fail){
      const recipients=state.members.filter(k=>k!==key && agent(k)?.ready);
      html+='<div class="wb-row wb-reply-actions">';
      if(last)html+=`<button type="button" class="wb-link" data-copy="${last.id}">${esc(t("复制"))}</button>`;
      if(last && recipients.length)html+=recipients.map(k=>`<button type="button" class="wb-link" data-handoff="${k}" data-quote="${last.id}">${esc(t("转交"))} @${esc(alias(k))}</button>`).join("");
      if(fail && state.members.includes(key))html+=`<button type="button" class="wb-link" data-retry="${esc(key)}" data-turn-id="${tid}">${esc(t("重新编辑"))}</button>`;
      html+="</div>";
    }
    return html+"</div></article>";
  }
  function paintTurns(ids){
    $(".wb-welcome",log)?.remove();
    const groups=new Map();
    for(const ev of state.events.values()){
      if(!ids.has(ev.turn_id))continue;
      if(!groups.has(ev.turn_id))groups.set(ev.turn_id,[]);
      groups.get(ev.turn_id).push(ev);
    }
    for(const [tid,events] of groups){
      events.sort((a,b)=>a.id-b.id);
      const user=events.find(e=>e.kind==="user");
      let section=$(`[data-round="${tid}"]`,log);
      if(!section){
        section=document.createElement("section");section.className="wb-round";section.dataset.round=tid;
        const next=[...log.children].find(n=>+n.dataset.round>tid);
        log.insertBefore(section,next||null);
      }
      const opened=$$("details[open]",section).map(d=>d.dataset.trace);
      const keys=new Set(user?.data.targets || []);
      for(const ev of events)if(ev.data.member)keys.add(ev.data.member);
      const fallback=user?.data.targets?.[0] || state.members[0];
      if(!keys.size && fallback)keys.add(fallback);
      let html=user?`<div class="wb-outgoing"><div class="wb-msg wb-user">${esc(user.data.text)}</div>${materials.links(user.data.refs)}
        <small>${esc([byTime(user.created_at),Array.from(access.options).find(o=>o.value===user.data.access)?.textContent,(user.data.targets || []).map(k=>"@"+alias(k)).join(user.data.relay?" → ":" · ")].filter(Boolean).join(" · "))}</small></div>`:"";
      for(const key of keys){
        const list=events.filter(e=>(e.data.member||fallback)===key && !["user","notice","turn_end","undo","checking","check","mismatch"].includes(e.kind));
        html+=memberBlock(list,tid,key,events.some(e=>e.kind==="turn_end" && e.data.changes));
      }
      for(const ev of events){
        const d=ev.data;
        if(ev.kind==="mismatch")html+=`<details class="wb-tool" data-trace="claims-${ev.id}"><summary class="bad">${esc(t("请核对回复与快照的差异"))}</summary>
          ${d.untouched?esc(t("回复称未改文件，快照检测到了改动。")):""}
          ${d.missing.length?`<p>${esc(t("提及改动，快照未检测到"))}</p><pre>${esc(d.missing.join("\n"))}</pre>`:""}
          ${d.other.length?`<p>${esc(t("快照中还有这些改动"))}</p><pre>${esc(d.other.join("\n"))}</pre>`:""}</details>`;
        if(ev.kind==="checking" && !events.some(e=>e.kind==="turn_end"))html+=`<p class="muted small">${esc(t("正在运行项目检查…"))}</p>`;
        if(ev.kind==="check"){
          const ok=d.exit===0 && !d.stopped;
          html+=`<details class="wb-tool" data-trace="check-${ev.id}"><summary class="${ok?"":"bad"}">${esc(ok?t("检查通过"):t("检查失败"))} · ${esc(d.command)} · ${(d.elapsed_ms/1000).toFixed(1)} s</summary>
            ${d.exit!=null?esc(t("退出码 {code}").replace("{code}",d.exit)):""}<pre>${d.truncated?"…":""}${esc(d.output)}</pre></details>`;
        }
        if(ev.kind==="notice")html+=`<p class="wb-notice bad small">${esc(d.code==="no_snapshot"?t("快照失败，本轮没有启动 Agent。"):t("无法比较本轮文件，请检查项目文件夹。"))}</p>`;
        if(ev.kind==="turn_end" && d.changes)html+=`<button type="button" class="wb-link wb-to-diff" data-changes="${tid}">${esc(t("改动了 {n} 个文件").replace("{n}",d.changes))} ↗</button>`;
        if(ev.kind==="undo")html+=`<div class="muted small">${esc(t("已撤销："))}${esc(d.files.join(", "))}</div>`;
      }
      // A new chunk in one message must not replace the rest of the conversation.
      const cards=new Map($$("[data-operation]",section).map(el=>[el.dataset.operation,el]));
      section.innerHTML=html;
      for(const div of $$("[data-operation]",section)){
        const id=div.dataset.operation, d=state.events.get(+id)?.data;
        if(cards.has(id)){div.replaceWith(cards.get(id));continue;}
        if(d?.open){
          const o=d.open;
          if(o.client || (typeof o.url==="string" && /^\/(?![\\/])/.test(o.url) && new URL(o.url,location.origin).origin===location.origin)){
            div.append(window.pmAssistant.openLink(o));
            // Follow only a new single-agent destination in the foreground desktop window.
            if(state.liveTurn===tid && !group() && !document.hidden && document.hasFocus() &&
                !o.client && !o.download && window.pmDesktop?.label==="workbench" && window.pmDesktop.api?.open_main &&
                !/^\/workbench/.test(o.url)){
              state.liveTurn=0;
              window.pmDesktop.api.open_main(o.url);
            }
          }
        }
        if(d?.sheet_id){
          api("/api/assistant/sheet/"+d.sheet_id).then(r=>{
            if(r.sheet)div.append(window.pmAssistant.sheet(r.sheet));
            else div.append(document.createTextNode(t("操作单不可用")));
            follower.grew();
          });
        }
      }
      $$("details",section).forEach(d=>{d.open=opened.includes(d.dataset.trace);});
    }
    follower.grew();
  }
  log.addEventListener("click",async ev=>{
    const b=ev.target.closest("button");if(!b)return;
    const d=b.dataset;
    if(d.start){applyPlan(d.start);return;}
    if(d.copy){
      try{await navigator.clipboard.writeText(state.events.get(+d.copy).data.text);b.textContent=t("已复制");}
      catch{window.pmToast?.(t("复制失败，请手动选择文字。"));}
    }
    if(d.changes){
      studio.switchTo("project");$(`[data-turn="${d.changes}"]`,panel)?.scrollIntoView({block:"nearest"});
    }
    if(d.answer!==undefined)return decide(b,state.session);
    if(d.retry || d.handoff){
      if(state.running || state.busy)return;
      if(box.value.trim() && !await window.pmConfirm(t("替换当前未发送的草稿？")))return;
      if(d.retry){
        const item=[...state.events.values()].find(e=>e.turn_id===+d.turnId && e.kind==="user");
        box.value=item?.data.text || "";
        state.targets=[d.retry];
      }else{
        const q=state.events.get(+d.quote);
        box.value=t("请独立复核 {name} 的回答，指出依据、遗漏和不确定之处。").replace("{name}",label(q.data.member))+"\n\n"+
          q.data.text.slice(0,8000).split("\n").map(line=>"> "+line).join("\n");
        state.targets=[d.handoff];
      }
      recipients();box.focus();
    }
  });

  // A stale request must never paint another room or overwrite a newer revision.
  let polling=0;
  async function poll(){
    if(!state.session)return;
    const sid=state.session, gen=state.generation, seq=++polling;
    const after=state.rev;
    clearTimeout(state.timer);
    const r=await api(`/api/workbench/sessions/${sid}?after=${after}`);
    if(seq!==polling || gen!==state.generation || sid!==state.session)return;
    if(!r.session){
      state.viewing=false;
      error(r.message);
      sync();
      state.timer=setTimeout(poll,5000);
      return;
    }
    const switchState=state.running!==r.status.running || state.status.connected!==r.status.connected;
    state.running=r.status.running;state.status=r.status;state.rev=r.rev;state.viewing=!!r.more;
    const slow=r.status.slow || [];
    $("#wb-slow").hidden=!slow.length;
    if(slow.length)$("#wb-slow").textContent=t("{name} 已超过一分钟没有发来首字，可能卡住了。可以继续等待或停止。").replace("{name}",slow.map(alias).join(" · "));
    state.title=r.session.title;
    state.options=r.session.options || {};
    const changed=new Set();
    for(const ev of r.events){state.events.set(ev.id,ev);changed.add(ev.turn_id);}
    if(changed.size)paintTurns(changed);
    if(!state.events.size && !$(".wb-welcome",log))welcome();
    if(!after)follower.bottom();
    if(r.turns){
      state.turns=r.turns;
      drawTurns(r.turns);
      if(state.project && r.events.some(ev=>ev.kind==="turn_end"))drawFiles();
    }
    if(!after || r.events.length || switchState)usageBar();
    if(switchState || r.events.length || after===0 || state.status.connecting)header();
    sync();
    const item=self();
    if(item && (item.status!==r.session.status || item.title!==state.title || switchState)){
      item.status=r.session.status;item.title=state.title;item.pending=state.status.pending.length;
      paintList();refresh();
      window.dispatchEvent(new Event("pm-activity"));
    }
    if(!document.hidden)state.timer=setTimeout(poll,r.more?0:state.running?400:5600);
  }
  function usageBar(){
    const bar=$("#wb-usage"), latest=new Map();
    const events=[...state.events.values()];
    bar.hidden=!state.turns.length;
    if(bar.hidden)return;
    let size=0, high=false;
    for(const {kind,data} of events){
      if(kind==="delivery" && data.status==="done")latest.set(data.member,data.usage);
      if(kind==="agent"||kind==="user"){
        const s=data.text||"", wide=(s.match(/[^\x00-\x7f]/g)||[]).length;
        size+=Math.ceil((s.length-wide)/4)+wide;
      }
    }
    const estimates=t("估算"), rows=[];
    for(const [key,u] of latest){
      if(!u)continue;
      const percent=u.limit?Math.round(100*u.used/u.limit):0;
      if(percent>=80)high=true;
      rows.push((group()?alias(key)+" ":"")+(u.estimated?estimates+" ":"")+u.used.toLocaleString()+
        (u.limit?" / "+u.limit.toLocaleString()+" ("+percent+"%)":"")+" tokens");
    }
    if(!rows.length)rows.push(estimates+" "+size.toLocaleString()+" tokens");
    bar.classList.toggle("high",high);
    $("span",bar).textContent=[high?t("上下文即将用尽"):t("上下文"),...rows].join(" · ");
    $("button",bar).disabled=state.running || state.viewing;
  }
  $("#wb-usage button").onclick=async()=>{
    if(state.busy || state.running || state.viewing)return;
    const events=[...state.events.values()], users=events.filter(e=>e.kind==="user");
    const goals=[...new Set([users[0]?.data.text,users.at(-1)?.data.text].filter(Boolean))];
    const files=[...new Set(state.turns.flatMap(x=>x.changes.map(c=>c.rel)))];
    const replies=state.members.map(key=>events.findLast(e=>e.kind==="agent" && (e.data.member||state.members[0])===key))
      .filter(Boolean).map(e=>alias(e.data.member||state.members[0])+" · "+e.data.text.slice(-1400));
    const draft=[t("任务说明"),goals.map(s=>s.slice(0,2000)).join("\n"),
      files.length?t("历次改动涉及的文件（请核对当前状态）")+"\n"+files.join("\n").slice(0,3000):"",
      replies.length?t("上次答复摘录（仅供参考）")+"\n"+replies.join("\n").slice(0,7000):""].filter(Boolean).join("\n\n");
    state.busy=true;sync();
    const r=await api("/api/workbench/rooms",{title:t("继续任务")+" · "+title(),members:state.members,project:state.project?.id||0});
    state.busy=false;sync();
    if(!r.ok)return error(r.message);
    show({id:r.id,title:t("继续任务")+" · "+title(),members:state.members,project_id:r.project});
    box.value=draft;box.focus();sync();refresh();
  };
  async function ensureSession(){
    if(state.session)return true;
    const r=await api("/api/workbench/rooms",{title:state.title,members:state.members,project:state.project?.id || 0});
    if(!r.ok){error(r.message);return false;}
    state.session=r.id;drafts.delete(state.draftKey);state.draftKey="room:"+r.id;
    const url=new URL(location.href);
    url.searchParams.set("session",r.id);history.replaceState(null,"",url);
    return true;
  }
  async function action(suffix,payload,success){
    if(state.busy || (state.viewing && suffix!=="stop"))return;
    const generation=state.generation;
    error("");state.busy=true;sync();
    try{
      if(!await ensureSession() || generation!==state.generation)return;
      const r=await api(`/api/workbench/sessions/${state.session}/${suffix}`,payload);
      if(generation!==state.generation)return;
      if(!r.ok){error(r.message || t("没有成功，请再试一次"));return;}
      success(r);
      header();poll();refresh();scheduleInbox();
    } finally {
      if(generation===state.generation){state.busy=false;recipients();}
    }
  }
  access.onchange=()=>{sync();header();};
  const memberSelect=$("#wb-model-member"),fields=$("#wb-model-fields"),saveModel=$("#wb-save-model");
  let loadId=0;
  const modelStatusEl=$("#wb-model-status"),refreshButtons=$$("[data-refresh-models]");
  for(const button of refreshButtons)button.onclick=async()=>{
    const picker=button.closest("dialog")===modelDialog;
    const status=picker?modelStatusEl:$("#wb-scanned");
    ++scanId;
    $("#wb-rescan").disabled=true;
    refreshButtons.forEach(b=>b.disabled=true);
    const wasDisabled=saveModel.disabled,previous=status.textContent;
    status.textContent=t("正在读取模型列表…");
    if(picker){++loadId;saveModel.disabled=memberSelect.disabled=true;}
    let refreshed=false;
    try{
      const r=await api("/api/workbench/engines/refresh",{});
      if(!r.ok){status.textContent=picker?previous:r.message;return;}
      refreshed=true;
      catalogs=r.models;
      inbox.engines=r.engines;
      if(state.session && state.members.some(k=>agent(k)?.base==="dsh"))poll();
      paintList();header();
      if(agentsDialog.open){manage();$("#wb-scanned").textContent=t("检测完成");}
    } finally {
      $("#wb-rescan").disabled=memberSelect.disabled=false;
      refreshButtons.forEach(b=>b.disabled=false);
      if(modelDialog.open && refreshed)loadModels();
      else if(picker && modelDialog.open){
        if(wasDisabled)await loadModels();
        else saveModel.disabled=false;
        $("[data-err]",modelDialog).textContent=t("连接 Taionis Papers 失败");
      }
    }
  };
  async function loadModels(){
    const seq=++loadId,key=memberSelect.value;
    const err=$("[data-err]",modelDialog);
    modelStatusEl.textContent=err.textContent="";fields.textContent=t("正在读取模型列表…");saveModel.disabled=true;
    const r=await api("/api/workbench/engines/"+encodeURIComponent(key)+"/options",{session:state.session});
    if(seq!==loadId || !modelDialog.open)return;
    modelStatusEl.textContent=modelStatus(r);
    const opts=(r.config||[]).filter(o=>o.type==="select" && (["model","reasoning_effort"].includes(o.id)||["model","thought_level"].includes(o.category)));
    const chosen={...(state.project?.engine===key?state.project.choices:{}),...(group()?state.options.members?.[key]:state.options.choices)};
    const value=o=>{
      if(r.source==="session")return o.currentValue;
      const model=chosen.model,level=chosen.thought_level;
      if(agent(key)?.base==="agy" && o.id==="model" && model && level &&
         o.options.some(x=>x.value===model+"-"+level))return model+"-"+level;
      return chosen[o.id]??r.defaults?.[o.id]??o.currentValue;
    };
    fields.innerHTML=opts.map(o=>`<label>${esc(o.id==="model"?t("模型"):t("推理强度"))}${optionSelect(o,value(o))}</label>`).join("");
    if(!opts.length){
      if(!r.error)err.textContent=r.message || t("这个引擎没有可选的模型。");
      return;
    }
    const effort=opts.find(o=>o.levels),model=$('[data-option="model"]',fields);
    if(effort && model){
      const update=()=>{
        const select=$('[data-option="reasoning_effort"]',fields), allowed=effort.levels[model.value]||[];
        for(const opt of select.options)opt.disabled=opt.hidden=!!opt.value && !allowed.includes(opt.value);
        if(!allowed.includes(select.value))select.value="";
        select.disabled=!allowed.length;
      };
      model.onchange=update;update();
    }
    saveModel.disabled=false;
  }
  memberSelect.onchange=loadModels;
  chooseModel.onclick=()=>{
    memberSelect.innerHTML=state.members.map(k=>`<option value="${esc(k)}">${esc(label(k))}</option>`).join("");
    modelDialog.showModal();loadModels();
  };
  saveModel.onclick=async()=>{
    saveModel.disabled=true;
    const choices=Object.fromEntries($$("[data-option]",fields).map(el=>[el.dataset.option,el.value]));
    await action("models",{engine:memberSelect.value,choices},r=>{state.options=r.options;modelDialog.close();});
    if(modelDialog.open){$("[data-err]",modelDialog).textContent=$("#wb-error").textContent;saveModel.disabled=false;}
  };
  composer.addEventListener("submit",async ev=>{
    ev.preventDefault();
    if(state.running || sendBtn.disabled)return;
    const mode=access.value, elevated=["full","machine"].includes(mode), gen=state.generation;
    if(elevated){
      const warning=t("本次可直接执行星标、阅读状态、用途和分组等可撤销整理。删除、付费及大批量改动仍需确认。")+
        (mode==="machine"?"\n"+t("同时授权本机文件与命令，可能访问项目外数据且无法撤销。实际能力取决于引擎。"):"");
      if(!await window.pmConfirm(state.targets.map(label).join(" · ")+"\n"+warning) || gen!==state.generation || mode!==access.value)return;
    }
    const attachments=state.materials?{materials:state.materials.refs.map(({kind,id,page})=>({kind,id,page})),digest:state.materials.digest}:{};
    action("send",{text:box.value.trim(),targets:state.targets.slice(),relay:state.relay,access:mode,confirmed:elevated?mode:"",...attachments},response=>{
      state.liveTurn=response.turn;
      if(elevated)access.value="review";
      state.materials=null;materials.render();
      box.value="";drafts.delete(state.draftKey);hadMention=false;
      state.running=true;
      if(group())state.targets=[];
      follower.bottom();
    });
  });
  stopBtn.onclick=()=>action("stop",{},()=>{});
  $("#wb-connect").onclick=()=>action("connect",{},r=>{state.options=r.options || {};});
  $("[data-options]").onchange=ev=>{
    const el=ev.target.closest("[data-option]");
    if(el)action("option",{config_id:el.dataset.option,value:el.value},r=>{state.options=r.options || {};});
  };
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden){clearTimeout(state.timer);clearTimeout(inboxTimer);}
    else {poll();refresh();scheduleInbox();}
  });
  window.addEventListener("pagehide",()=>{clearTimeout(state.timer);clearTimeout(inboxTimer);});
  const studio=window.pmWorkbenchStudio({$, $$, root, state, inbox, api, esc, alias, projects, projectOf,
    openRoom, roomName, statusText, byTime, display:()=>{infoOpen=true;panes();}, collapse, insert});
  const first=inbox.sessions.find(s=>s.id===+root.dataset.session) ||
    inbox.sessions.find(s=>!+root.dataset.project && s.last==="interrupted") ||
    inbox.sessions.find(s=>!+root.dataset.project || s.project_id===+root.dataset.project);
  let destination=0;
  window.pmOpenWorkbench=async url=>{
    if(materials.destination(url))return;
    const id=Number(url.searchParams.get("session")), pid=Number(url.searchParams.get("project"));
    if((!id&&!pid) || id===state.session || state.busy)return;
    const ticket=++destination;
    await refresh();
    if(ticket!==destination || state.busy)return;
    const item=inbox.sessions.find(s=>id?s.id===id:s.project_id===pid);
    if(!item){error(t("会话不存在。"));return;}
    dialogs.forEach(d=>{if(d.open)d.close();});
    openRoom(item);
  };
  const initial=projectOf(root.dataset.project);
  if(first) show(first);
  else start(initial && agent(initial.engine)?.ready?[initial.engine]:ready().slice(0,1).map(a=>a.id),initial?.id);
  materials.destination(new URL(location.href));
  scheduleInbox();
})();
