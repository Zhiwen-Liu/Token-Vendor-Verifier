(()=>{
 const root=document.getElementById('report'),rows=[...document.querySelectorAll('.case')];
 function height(){if(window.parent!==window)window.parent.postMessage({type:'tvv-report-height',height:Math.ceil(root.getBoundingClientRect().height)+16},'*');}
 function filter(){const query=document.getElementById('search').value.trim().toLowerCase(),status=document.getElementById('status').value,group=document.getElementById('group').value;let n=0;for(const row of rows){row.hidden=!(row.dataset.search.includes(query)&&(!group||row.dataset.group===group)&&(!status||(status==='issues'?row.dataset.issue==='1':row.dataset.status===status)));if(!row.hidden)n++;}document.getElementById('visible-count').textContent=n+' / '+rows.length+' 个用例';document.getElementById('empty').hidden=n>0;height();}
 for(const id of ['search','status','group'])document.getElementById(id).addEventListener('input',filter);
 document.querySelectorAll('time').forEach(t=>{const date=new Date(t.textContent);if(!Number.isNaN(date.getTime()))t.textContent=date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间';});
 document.addEventListener('toggle',height,true);new ResizeObserver(height).observe(root);filter();
})();
