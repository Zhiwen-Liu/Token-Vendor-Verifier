(()=>{
 const root=document.getElementById('report'),rows=[...document.querySelectorAll('.case')];
 function height(){if(window.parent!==window)window.parent.postMessage({type:'tvv-report-height',height:Math.ceil(root.getBoundingClientRect().height)+16},'*');}
 document.querySelectorAll('time').forEach(t=>{const date=new Date(t.textContent);if(!Number.isNaN(date.getTime()))t.textContent=date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间';});
 document.addEventListener('toggle',height,true);new ResizeObserver(height).observe(root);height();
 const printButton=document.getElementById('print-report');
 printButton.hidden=window.parent!==window;
 printButton.addEventListener('click',async()=>{await window.tvvWireReady;window.print();});
 const htmlButton=document.getElementById('export-html');
 if(window.parent!==window){
   const save=document.getElementById('save-archive'),menu=document.getElementById('qa-task-export');
   const retest=document.getElementById('retest-task');
   htmlButton.hidden=true;
   window.addEventListener('message',e=>{
     if(e.source!==window.parent)return;
     if(e.data?.type==='tvv-report-controls'){
       save.hidden=menu.hidden=false;
       retest.hidden=!e.data.canRetest;
       save.disabled=!!e.data.unavailable;
       if(save.disabled)save.textContent=e.data.unavailable;
     }else if(e.data?.type==='tvv-report-export-finished')menu.disabled=false;
   });
   save.addEventListener('click',()=>window.parent.postMessage({type:'tvv-report-archive'},'*'));
   retest.addEventListener('click',()=>window.parent.postMessage({type:'tvv-report-retest'},'*'));
   menu.addEventListener('change',()=>{
     const format=menu.value;
     menu.value='';
     menu.disabled=true;
     window.parent.postMessage({type:'tvv-report-export',format},'*');
   });
   window.parent.postMessage({type:'tvv-report-ready'},'*');
 }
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
   root.wireFilter();
 });
 function downloadSelfHtml(){const html='<!doctype html>\n'+document.documentElement.outerHTML;const blob=new Blob([html],{type:'text/html;charset=utf-8'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=(document.title||'interface-report').replace(/[\\/:*?"<>|]/g,'_')+'.html';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
 htmlButton.addEventListener('click',()=>{
   if(!['http:','https:'].includes(location.protocol))return downloadSelfHtml();
   const u=new URL(location.href);u.searchParams.set('download','1');
   const a=document.createElement('a');a.href=u.toString();a.download='';
   document.body.appendChild(a);a.click();a.remove();
 });
 document.getElementById('back-to-top')?.addEventListener('click',()=>window.scrollTo({top:0,behavior:'smooth'}));
 if(window.parent===window){const topBtn=document.getElementById('back-to-top');if(topBtn){const toggleTop=()=>{topBtn.hidden=window.scrollY<=300;};window.addEventListener('scroll',toggleTop,{passive:true});toggleTop();}}
})();
