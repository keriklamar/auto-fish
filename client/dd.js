(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const csi = new CSInterface();
  const req = (window.cep_node && window.cep_node.require) || window.require;
  if (!req) return;
  const path = req('path'), fs = req('fs'), proc = req('process'), cp = req('child_process');
  const scripts = path.join(csi.getSystemPath('extension'), 'autodd');
  const base = 'D:\\Dovai_Dogovorimsya';
  const opts = {root:base, dest:path.join(base,'!Programs'), template:path.join(base,'!Programs','DD_Болванка','DD_Болванка.prproj'),
    covers:true, zoom:true, music:true};
  const key = 'autofish.dd.v1';
  try { Object.assign(opts, JSON.parse(localStorage.getItem(key) || '{}')); } catch (_) {}
  const selected = new Set(), flags = ['covers','zoom','music'];
  let rows = [], busy = false, loaded = false, refreshFailed = false;
  function note(text, ok) {
    $('dd-note').hidden = !text;
    $('dd-note').textContent = text;
    $('dd-note').className = ok ? 'ok' : '';
  }
  function paths() {
    for (const id of ['root','template','dest']) {
      const button = $('dd-'+id);
      button.title = opts[id];
      (button.querySelector('span') || button).textContent = opts[id];
    }
    for (const id of flags) $('dd-'+id).checked = opts[id];
  }
  function save() {
    paths();
    try { localStorage.setItem(key,JSON.stringify(opts)); }
    catch (_) { note('Не удалось запомнить настройки'); }
  }
  function choose(id) {
    const file = id === 'template';
    const dialog = file ? 'File.openDialog("Болванка", "*.prproj")' :
      'Folder.selectDialog("'+(id==='root'?'Папка съёмочных дней':'Папка сохранения')+'")';
    csi.evalScript('(function(){var f='+dialog+';return f?f.fsName:"";})()', value => {
      if (!value || busy) return;
      if (!path.isAbsolute(value) || (file && !/\.prproj$/i.test(value))) return note('Проверь выбранный путь');
      opts[id] = value;
      if (id==='root' && path.basename(value).toUpperCase()==='DD_DAY') opts.root=path.dirname(value);
      save();
      reset();
    });
  }
  function python(script, args) {
    const env = Object.assign({},proc.env);
    for (const id of Object.keys(opts)) env['AF_DD_'+id.toUpperCase()] =
      typeof opts[id]==='boolean' ? String(Number(opts[id])) : opts[id];
    const exe = path.join(env.ProgramFiles || 'C:\\Program Files','Python312','python.exe');
    return new Promise((resolve,reject) => {
      cp.execFile(fs.existsSync(exe)?exe:'python.exe',
        ['-X','utf8',path.join(scripts,script+'.py')].concat(args),
        {env,windowsHide:true,encoding:'utf8',maxBuffer:4*1024*1024},
        (err,stdout,stderr) => {
          if (err) {
            let msg = (stderr.trim().split(/\r?\n/).pop() || err.message).replace(/^\w+Error:\s*/,'');
            if (err.code==='ENOENT' || err.code===9009) msg='Установи Python 3.12 и добавь его в PATH';
            if (/^(AssertionError|KeyError|StopIteration|Traceback)/.test(msg)) msg='Проверь болванку и монтаж секвенций';
            reject(new Error(msg));return;
          }
          try {resolve(JSON.parse(stdout.trim().split(/\r?\n/).pop()));}
          catch (_) {reject(new Error('Нет ответа от сборщика'));}
        });
    });
  }
  function reset() {
    for(const row of rows) {delete row.status;delete row.done;delete row.file;}
    note('');render();
  }
  function button() {
    $('dd-run').disabled=busy||!selected.size||refreshFailed;
    $('dd-run').textContent=selected.size?'Собрать · '+selected.size:'Собрать';
  }
  function lock(value) {
    busy=value;
    for(const id of ['refresh','root','template','dest',...flags]) $('dd-'+id).disabled=busy;
    button();
  }
  function element(tag,text) {
    const el=document.createElement(tag);el.textContent=text;return el;
  }
  function render() {
    const list=$('dd-list'), scroll=list.scrollTop, filter=$('dd-search').value.trim().toLowerCase();
    list.textContent='';
    for(const row of rows) {
      if(!('dd_'+row.number+' '+row.ids.join(' ')).includes(filter)) continue;
      const label=element('label',''), title=element('strong',''), box=document.createElement('input');
      box.type='checkbox';box.checked=selected.has(row.number);
      box.disabled=!!row.error||busy||!!row.done;
      label.className='dd-grid'+(row.error?' blocked':'')+(box.checked?' selected':'');
      box.onchange=()=>{
        if(box.checked)selected.add(row.number);else selected.delete(row.number);
        label.classList.toggle('selected',box.checked);button();
      };
      title.append(box,'DD '+row.number);
      label.append(title,element('span',row.ids.join(' · ')),element('small',row.time.replace(/^0:/,'')));
      if(row.error||row.status) {
        const status=element('em',row.error||row.status);
        if(row.done&&!row.offline)status.className='done';
        if(row.offline)status.title=row.offline;
        label.append(status);
      }
      list.append(label);
    }
    if(!list.children.length) {
      const msg=element('div',busy?'Загрузка…':loaded?'Ничего не найдено':'Нет данных');
      msg.className='empty';list.append(msg);
    }
    list.scrollTop=scroll;button();
  }
  async function refresh() {
    if(busy)return;
    lock(true);note('');render();
    try {
      const next = await python('dd_catalog',[]);
      for(const id of selected) {
        const old=rows.find(x=>x.number===id), fresh=next.find(x=>x.number===id);
        if(!fresh||fresh.error||!old||String(old.cases)!==String(fresh.cases))selected.delete(id);
      }
      rows=next;loaded=true;refreshFailed=false;
    } catch(e) {refreshFailed=true;note(e.message);}
    finally {lock(false);render();}
  }
  async function run() {
    if(busy||!selected.size||refreshFailed)return;
    const queue=rows.filter(r=>selected.has(r.number));
    lock(true);note('Сверяю с таблицей…',true);render();
    let done=0,offline=0;
    try {
      const fresh=await python('dd_catalog',[]);
      if(queue.some(r=>!fresh.some(f=>f.number===r.number&&!f.error&&String(f.cases)===String(r.cases)))) {
        rows=fresh;selected.clear();note('Состав изменился. Выбери выпуски заново.');return;
      }
      for(const row of queue) {
        note('Сборка DD '+row.number+'  ·  '+(queue.indexOf(row)+1)+' / '+queue.length,true);
        row.status='';render();
        try {
          const result=await python('build_dd',[row.number,...row.cases]);
          if(!fs.existsSync(result.path))throw new Error('Файл не найден после сборки');
          row.file=result.path;row.done=true;row.offline=result.offline.join('\n');
          row.status=row.offline?'Собрано · нет медиа ('+result.offline.length+')':'Готово';
          if(row.offline)offline++;
          selected.delete(row.number);done++;
        } catch(e){row.status=e.message;}
        render();
      }
      note('Собрано '+done+' из '+queue.length+(offline?' · проверь медиа':''),done===queue.length&&!offline);
    } catch(e) {note(e.message);}
    finally {lock(false);render();}
  }
  function tab(dd) {
    $('steps').hidden=dd;document.querySelector('main').hidden=dd;$('dd').hidden=!dd;
    $('fish-tab').setAttribute('aria-pressed',String(!dd));$('dd-tab').setAttribute('aria-pressed',String(dd));
    if(dd&&!loaded)refresh();
  }
  $('dd-tab').onclick=()=>tab(true);$('fish-tab').onclick=()=>tab(false);
  $('dd-options').onclick=()=>{
    const el=$('dd-settings');el.hidden=!el.hidden;
    $('dd-options').setAttribute('aria-expanded',String(!el.hidden));
  };
  $('dd-refresh').onclick=refresh;$('dd-search').oninput=render;$('dd-run').onclick=run;
  for(const id of ['root','template','dest'])$('dd-'+id).onclick=()=>choose(id);
  for(const id of flags)$('dd-'+id).onchange=e=>{opts[id]=e.target.checked;save();};
  $('dd-folder').onclick=()=>{
    if(!fs.existsSync(opts.dest))return note('Папка ещё не создана');
    cp.execFile('explorer.exe',[opts.dest],{windowsHide:false});
  };
  paths();
})();
