(() => {
  const box=document.querySelector('#meeting');
  const current=box.dataset.id;
  function attachHandoff(article) {
    if (!article.matches('.them') || !document.querySelector('#work-question') || !document.querySelector('[data-work=child]')) return;
    const button=document.createElement('button');button.type='button';button.className='ghost-btn mr-hand';
    button.textContent=window.t('交给子会议');
    button.onclick=()=>{
      const question=document.querySelector('#work-question');
      window.pmMeetingInfo?.(true);question.closest('details').open=true;question.value=(article.querySelector('.mr-text')?.textContent || '').trim().slice(0,500);question.focus();
    };
    article.querySelector('.mr-who')?.append(button);
  }
  const log=box.querySelector('#meeting-log');
  if(log){
    log.querySelectorAll('article').forEach(attachHandoff);
    new MutationObserver(records=>records.forEach(r=>r.addedNodes.forEach(n=>{if(n.tagName==='ARTICLE')attachHandoff(n)}))).observe(log,{childList:true});
  }
  box.addEventListener('click',async event=>{
    const btn=event.target.closest('[data-work]'); if(!btn) return;
    const rid=btn.dataset.room || current, action=btn.dataset.work;
    const data={csrf:document.body.dataset.csrf};
    if(action==='delete'){
      const value=await window.pmMeetingDeleteChoice(rid);
      if(!['keep','tree'].includes(value))return;data.keep=value==='keep';
    }
    if(action==='policy') for(const input of box.querySelectorAll('[data-limit]')) data[input.dataset.limit]=Number(input.value);
    if(action==='member') data.member=box.querySelector('#join-member').value;
    if(btn.dataset.task) data.task=Number(btn.dataset.task);
    if(action==='submit') data.index=Number(btn.dataset.index);
    if(action==='child' || action==='task'){
      data.text=data.task?box.querySelector('[data-followup="'+data.task+'"]').value:box.querySelector('#work-question').value;
      data.members=[...box.querySelectorAll('[data-child-member]:checked')].map(el=>el.value);
      data.member=box.querySelector('#task-member')?.value;
    }
    btn.disabled=true;
    try{
      const response=await fetch('/api/meetings/'+rid+'/work/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
      const result=await response.json(); if(!response.ok) throw Error(result.detail || '操作失败');
      if(result.url) location.assign(result.url);
      else if(action==='delete' && current) location.assign('/meetings');
      else location.reload();
    }catch(error){window.pmToast(error.message)}finally{btn.disabled=false}
  });
})();
