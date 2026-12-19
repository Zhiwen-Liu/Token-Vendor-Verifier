(()=>{
 const root=document.getElementById('report'),rows=[...document.querySelectorAll('.case')];
 function height(){if(window.parent!==window)window.parent.postMessage({type:'tvv-report-height',height:Math.ceil(root.getBoundingClientRect().height)+16},'*');}
 function filter(){const query=document.getElementById('search').value.trim().toLowerCase(),status=document.getElementById('status').value,group=document.getElementById('group').value,sevEl=document.getElementById('severity'),sev=sevEl?sevEl.value:'';let n=0;for(const row of rows){const sevMatch=!sev||(sev==='AB'?row.dataset.severity==='A'||row.dataset.severity==='B':row.dataset.severity===sev);row.hidden=!(row.dataset.search.includes(query)&&(!group||row.dataset.group===group)&&sevMatch&&(!status||(status==='issues'?row.dataset.issue==='1':row.dataset.status===status)));if(!row.hidden)n++;}document.getElementById('visible-count').textContent=n+' / '+rows.length+' 个用例';document.getElementById('empty').hidden=n>0;height();}
 for(const id of ['search','status','severity','group']){const el=document.getElementById(id);if(el)el.addEventListener('input',filter);}
 document.querySelectorAll('time').forEach(t=>{const date=new Date(t.textContent);if(!Number.isNaN(date.getTime()))t.textContent=date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间';});
 document.addEventListener('toggle',height,true);new ResizeObserver(height).observe(root);filter();
 const printButton=document.getElementById('print-report');
 printButton.hidden=window.parent!==window;
 printButton.addEventListener('click',async()=>{await window.tvvWireReady;window.print();});
 let closed;
 window.addEventListener('beforeprint',()=>{
   if(closed)return;
   closed=[...root.querySelectorAll('details:not([open])')];
   closed.forEach(detail=>{detail.open=true;});
   rows.forEach(row=>{row.hidden=false;});
   document.getElementById('empty').hidden=true;
 });
 window.addEventListener('afterprint',()=>{
   if(!closed)return;
   closed.forEach(detail=>{detail.open=false;});
   closed=null;
   filter();
 });
 function downloadSelfHtml(){const html='<!doctype html>\n'+document.documentElement.outerHTML;const blob=new Blob([html],{type:'text/html;charset=utf-8'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=(document.title||'interface-report').replace(/[\\/:*?"<>|]/g,'_')+'.html';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
 document.addEventListener('click',e=>{const htmlBtn=e.target.closest('#export-html');if(htmlBtn){if(window.parent!==window){window.parent.postMessage({type:'tvv-report-download'},'*');}else if(location.protocol==='http:'||location.protocol==='https:'){const u=new URL(location.href);u.searchParams.set('download','1');const a=document.createElement('a');a.href=u.toString();a.download='';document.body.appendChild(a);a.click();a.remove();}else{downloadSelfHtml();}return;}const topBtn=e.target.closest('#back-to-top');if(topBtn){window.scrollTo({top:0,behavior:'smooth'});return;}const sevBtn=e.target.closest('[data-filter-sev]');if(sevBtn){const sevEl=document.getElementById('severity');if(sevEl){sevEl.value=sevEl.value===sevBtn.dataset.filterSev?'':sevBtn.dataset.filterSev;document.getElementById('status').value='';filter();document.querySelector('.toolbar')?.scrollIntoView({behavior:'smooth',block:'start'});}return;}const link=e.target.closest('a.blocker-case');if(!link)return;e.preventDefault();const id=link.getAttribute('href').slice(1);const target=document.getElementById(id);if(!target)return;document.getElementById('status').value='';document.getElementById('search').value='';document.getElementById('group').value='';const sevEl=document.getElementById('severity');if(sevEl)sevEl.value='';filter();target.classList.remove('highlight');void target.offsetWidth;target.classList.add('highlight');target.scrollIntoView({behavior:'smooth',block:'start'});});
 if(window.parent===window){const topBtn=document.getElementById('back-to-top');if(topBtn){const toggleTop=()=>{topBtn.hidden=window.scrollY<=300;};window.addEventListener('scroll',toggleTop,{passive:true});toggleTop();}}
})();
