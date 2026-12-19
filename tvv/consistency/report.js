(()=>{
 const root=document.getElementById('report'),rows=[...document.querySelectorAll('.case')];
 function height(){if(window.parent!==window)window.parent.postMessage({type:'tvv-report-height',height:Math.ceil(root.getBoundingClientRect().height)+16},'*');}
 document.querySelectorAll('time').forEach(t=>{const date=new Date(t.textContent);if(!Number.isNaN(date.getTime()))t.textContent=date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间';});
 document.addEventListener('toggle',height,true);new ResizeObserver(height).observe(root);height();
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
   root.wireFilter();
 });
 function downloadSelfHtml(){const html='<!doctype html>\n'+document.documentElement.outerHTML;const blob=new Blob([html],{type:'text/html;charset=utf-8'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=(document.title||'interface-report').replace(/[\\/:*?"<>|]/g,'_')+'.html';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
 document.addEventListener('click',e=>{const htmlBtn=e.target.closest('#export-html');if(htmlBtn){if(window.parent!==window){window.parent.postMessage({type:'tvv-report-download'},'*');}else if(location.protocol==='http:'||location.protocol==='https:'){const u=new URL(location.href);u.searchParams.set('download','1');const a=document.createElement('a');a.href=u.toString();a.download='';document.body.appendChild(a);a.click();a.remove();}else{downloadSelfHtml();}return;}const topBtn=e.target.closest('#back-to-top');if(topBtn){window.scrollTo({top:0,behavior:'smooth'});return;}});
 if(window.parent===window){const topBtn=document.getElementById('back-to-top');if(topBtn){const toggleTop=()=>{topBtn.hidden=window.scrollY<=300;};window.addEventListener('scroll',toggleTop,{passive:true});toggleTop();}}
})();
