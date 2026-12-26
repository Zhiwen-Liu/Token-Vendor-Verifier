// The URL describes a view. Per-entry filters belong to the browser tab. Never
// turn URL values into form submissions, credentials or editable object data.
window.TVVNavigation = function ({snapshot, restore, showError}) {
  const modes = ['consistency','eval','perf'];
  const operations = ['record','direct','compare','offline_compare'];
  const taskTabs = ['results','config','reports'];
  const taskId = value => /^[a-f0-9]{32}$/.test(value);
  function parse(hash) {
    const [page,field,detail,extra] = hash.slice(2).split('/');
    if (!hash.startsWith('#/') || extra !== undefined) return null;
    if (page==='objects' && !field && !detail) return {stage:1};
    if (page==='monitor' && !field && !detail) return {stage:5};
    if (page==='config' && modes.includes(field) && (!detail || (field==='consistency' && operations.includes(detail))))
      return {stage:2,mode:field,operation:detail};
    if (page==='tasks' && taskId(field) && (!detail || taskTabs.includes(detail)))
      return {stage:4,id:field,tab:detail||'results'};
    if (page==='history') {
      if (['tasks','compare'].includes(field) && modes.includes(detail))
        return {stage:field==='compare'?7:3,sub:field,mode:detail};
      if (['models','assessment'].includes(field) && !detail) return {stage:3,sub:field};
    }
    if (page==='baselines' && ['interface','eval','perf'].includes(field) &&
        (!detail || (field==='interface'?['cases','versions','plan']:['official','measured']).includes(detail)))
      return {stage:6,tab:field,sub:detail};
    return null;
  }

  let active=false, applying=false, generation=0, lastHash='';
  function write(replace) {
    const {path,...data}=snapshot();
    const hash='#/'+path;
    const entry={tvv:hash,...data};
    lastHash=hash;
    if (hash===location.hash && JSON.stringify(entry)===JSON.stringify(history.state)) return;
    history[replace?'replaceState':'pushState'](entry,'',hash);
  }
  function record({replace=false}={}) {
    if (!active || applying) return;
    generation++;
    write(replace);
  }

  async function read() {
    const ticket=++generation;
    lastHash=location.hash;
    const route=parse(lastHash);
    const entry=history.state?.tvv===lastHash ? history.state : {};
    const current=()=>ticket===generation;
    // Suppress only the programmatic render. New clicks must supersede any
    // network requests that are still loading the previous history entry.
    applying=true;
    let pending;
    try {
      pending=restore(route||{stage:1},entry,current);
    } finally {
      applying=false;
    }
    await pending;
    if (current()) write(true);
  }
  function follow() { read().catch(showError); }
  async function start() {
    active=true;
    window.addEventListener('popstate',follow);
    window.addEventListener('hashchange',()=>{if (location.hash!==lastHash) follow();});
    if (location.hash) await read();
    else write(true);
  }
  return {record,start,initialRoute:()=>parse(location.hash)};
};
