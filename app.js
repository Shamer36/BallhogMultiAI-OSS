'use strict';

const agents = {
  gpt: {label: 'ChatGPT', service: 'OpenAI'},
  perplexity: {label: 'Perplexity', service: 'Perplexity'},
  gemini: {label: 'Gemini', service: 'Google'},
  claude: {label: 'Claude', service: 'Anthropic'}
};
const productName = 'BallhogMultiAI';
const agentIds = Object.keys(agents);
const handleFor = id => id === 'gpt' ? 'chatgpt' : id;
const agentName = id => agents[id]?.label || id;
const roomTitle = room => room.group ?
  (room.id==='common' && room.title==='общая комната' ? 'Общая комната' : room.title) : agentName(room.members[0]);
const uiError = message => String(message || '').replace(
  /(^|[.!?]\s+)([a-zа-яё])/gi, (_, prefix, first) => prefix + first.toLocaleUpperCase('ru')
).replace(/\b(openai|chatgpt|gemini|perplexity|claude)\b(?![\w-])/gi,
  (name, _match, offset, original) => original[offset-1]==='@' ? name :
    (name.toLowerCase()==='openai' ? 'OpenAI' : agentName(name.toLowerCase()==='chatgpt'?'gpt':name.toLowerCase())));
function mentionedMembers(text) {
  const handles = text.matchAll(/(?:^|[^\p{L}\p{N}_.+-])@(chatgpt|gpt|perplexity|gemini|claude)(?![\p{L}\p{N}_])/giu);
  return Array.from(handles, match => {
    const handle = match[1].toLowerCase();
    return handle === 'chatgpt' ? 'gpt' : handle;
  });
}

const storageKey = 'svyaz.messenger.1';
const icons = {
  brand: '<path d="m8 15 7-7m-5-3 1-1a5 5 0 0 1 7 7l-4 4a5 5 0 0 1-6 1m6 3-1 1a5 5 0 0 1-7-7l4-4a5 5 0 0 1 6-1"/>',
  chats: '<path d="M20 14a3 3 0 0 1-3 3H9l-5 4v-5a3 3 0 0 1-1-2V7a3 3 0 0 1 3-3h11a3 3 0 0 1 3 3z"/><path d="M7.5 9h8m-8 3.5h5"/>',
  agents: '<circle cx="9" cy="8" r="3"/><path d="M3 19v-2a6 6 0 0 1 12 0v2m1-14a3 3 0 0 1 0 6m2 3a5 5 0 0 1 3 5"/>',
  devices: '<rect x="2.5" y="4" width="15" height="11" rx="2"/><path d="M7 20h6m-3-5v5"/><rect x="16" y="10" width="5.5" height="10" rx="1"/>',
  add: '<path d="M12 5v14M5 12h14"/>', search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  chev: '<path d="m9 6 6 6-6 6"/>', forward: '<path d="M6 17 18 5M7 5h11v11"/>',
  back: '<path d="m14 5-7 7 7 7"/>', close: '<path d="m6 6 12 12M6 18 18 6"/>',
  cloud: '<path d="M7 18a5 5 0 0 1-1-9 6 6 0 0 1 11-2 5.5 5.5 0 0 1 0 11z"/>',
  send: '<path d="M12 19V5m-6 6 6-6 6 6"/>',
  at: '<circle cx="11" cy="12" r="3.5"/><path d="M15 8v6a2 2 0 0 0 4 0v-2a8 8 0 1 0-5 7.5"/>',
  reply: '<path d="m9 7-6 5 6 5m-5-5h8a7 7 0 0 1 7 6"/>',
  edit: '<path d="m4 20 4-1 12-12-3-3L5 16z"/>',
  settings: '<path d="M3 7h8m4 0h6M3 17h3m4 0h11"/><circle cx="13" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  phone: '<rect x="6" y="2" width="12" height="20" rx="3"/><path d="M10 18h4"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.25"/>'
};
const initials = {gpt: 'GP', perplexity: 'PX', gemini: 'GE', claude: 'CL'};
function icon(key, extra='') {
  return '<svg class="' + extra + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + icons[key] + '</svg>';
}
function avatar(id) {
  const valid = Object.hasOwn(initials, id);
  const mark = valid ? initials[id] : icon('agents');
  return '<span class="avatar ' + (valid ? id : 'group') + '" aria-hidden="true">' + mark + '</span>';
}
function safe(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
}
const root = document.querySelector('#shell');
const dialog = document.querySelector('#dialog');
const uid = () => crypto.randomUUID();
function chat(id, title, members, group=true) {
  return {id,title,members,group,messages:[],draft:'',selected:[...members],reply:null,target:'chat'};
}
function initial() {
  return {groups:[chat('common','Общая комната',agentIds)],dms:agentIds.map(id=>chat('dm-'+id,agents[id].label,[id],false))};
}
let data = initial();
let account = null;
let storageIssue = false;
let latestWrite = 0;
let latestCheck = 0;
let authMode = 'login';
let invite = null;
const rooms = () => [...data.groups, ...data.dms];
const logoutMarker = 'svyaz.logout.pending';
const accountEvent = 'svyaz.account.changed';
const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel(accountEvent) : null;

function encodeBytes(bytes) {
  let binary = '';
  for (let i=0;i<bytes.length;i+=16384) {
    binary += String.fromCharCode(...bytes.subarray(i,i+16384));
  }
  return btoa(binary);
}
const decodeBytes = text => Uint8Array.from(atob(text), char=>char.charCodeAt(0));
function vaultOptions(owner, iv) {
  return {name:'AES-GCM',iv,additionalData:new TextEncoder().encode(owner.storage)};
}
async function loadChats(owner) {
  const raw = localStorage.getItem(owner.storage);
  if (!raw) return initial();
  let json = raw;
  if (owner.key) {
    const {iv,box} = JSON.parse(raw);
    const plain = await crypto.subtle.decrypt(vaultOptions(owner,decodeBytes(iv)),owner.key,decodeBytes(box));
    json = new TextDecoder().decode(plain);
  }
  const saved = JSON.parse(json);
  if (!Array.isArray(saved.groups) || !Array.isArray(saved.dms)) throw Error('Недоступная история');
  for (const room of [...saved.groups,...saved.dms]) {
    for (const msg of room.messages) if (msg.status === 'sending') {
      msg.status = 'unknown';
      msg.error = 'Соединение прервалось. Проверь результат на сервере перед повторной отправкой.';
    }
  }
  return saved;
}
async function persist() {
  const owner=account;
  if (!owner) return;
  const write=++latestWrite;
  try {
    let saved=JSON.stringify(data);
    if (owner.key) {
      const iv=crypto.getRandomValues(new Uint8Array(12));
      const encrypted=await crypto.subtle.encrypt(vaultOptions(owner,iv),owner.key,new TextEncoder().encode(saved));
      saved=JSON.stringify({iv:encodeBytes(iv),box:encodeBytes(new Uint8Array(encrypted))});
    }
    if (write!==latestWrite) return;
    localStorage.setItem(owner.storage,saved);
    if(account===owner) storageIssue=false;
  } catch {
    if(account===owner) {storageIssue=true;toast('Не удалось сохранить чаты на устройстве');}
  }
}
const tabs = {chats:'Чаты', agents:'Агенты', devices:'Устройства'};
let page = 'chats', roomId = null, returnPage = 'chats', toastTimer;
let service = {configured:false,agents:[],devices:[]};
const busy = new Set();
const current = () => rooms().find(r=>r.id===roomId);
function toast(text) {
  clearTimeout(toastTimer);
  const el = document.querySelector('#notice'); el.textContent = uiError(text);
  toastTimer = setTimeout(()=> { el.textContent=''; }, 3600);
}
function action(name, label, content, cls='', value='') {
  return '<button type="button" class="'+cls+'" data-action="'+name+'" data-value="'+safe(value)+'" aria-label="'+safe(label)+'">'+content+'</button>';
}
function badge() {
  return action('status','Состояние подключения','<span class="dot"></span>'+(service.configured ? 'Сервер подключён' : 'Локально'),'status'+(service.configured?' live':''));
}
const brand = '<span class="brand"><span class="brand-mark">'+icon('brand')+'</span>'+productName+'</span>';
function nav() {
  return Object.entries(tabs).map(([id,title])=>action('tab',title,icon(id)+'<span>'+title+'</span>',page===id?'active':'',id)).join('');
}
function navigate(tab, id=null) {
  dialog.close();
  if (id && !roomId) returnPage=page;
  const hash = id ? 'chat/'+encodeURIComponent(id) : tab;
  if (location.hash.slice(1)!==hash) location.hash=hash;
  else route();
}
function route() {
  if (!account) return;
  const hash = location.hash.slice(1);
  let id = '';
  try { id = hash.startsWith('chat/') ? decodeURIComponent(hash.slice(5)) : ''; } catch {}
  roomId = rooms().some(r=>r.id===id) ? id : null;
  page = roomId ? 'chats' : Object.hasOwn(tabs,hash) ? hash : 'chats';
  dialog.close(); render(true);
}
function render(toBottom=false) {
  if (!account) return;
  const prev = root.querySelector('.timeline');
  const scrolled = prev?.scrollTop ?? 0;
  const keepBottom = !prev || prev.scrollHeight-prev.scrollTop-prev.clientHeight < 60;
  const room = current();
  document.title=(room ? roomTitle(room) : tabs[page])+' · '+productName;
  root.innerHTML = '<div class="frame'+(room?' in-thread':'')+'"><aside class="sidebar">'+brand+'<nav class="side-links" aria-label="Разделы">'+nav()+'</nav></aside><main class="workspace"><header class="topbar">'+brand+'<div class="crumb"><strong>'+tabs[page]+'</strong></div>'+badge()+'</header>'+
    (room ? thread(room) : '<div class="page">'+(page==='chats'?home():page==='agents'?agentPage():devicePage())+'</div>')+
    '</main><nav class="mobile-nav" aria-label="Разделы">'+nav()+'</nav></div>';
  const list=root.querySelector('.timeline');
  if (list) list.scrollTop=(toBottom||keepBottom) ? list.scrollHeight : scrolled;
}
function titleRow(title,extra='') { return '<div class="title-row"><h1>'+title+'</h1><div class="actions">'+extra+'</div></div>'; }
function section(title,count) { return '<div class="section-head"><h2>'+title+'</h2><span class="count">'+count+'</span></div>'; }
function roomRow(room, hint) {
  const last = room.messages.at(-1);
  const preview=last ? (last.author==='user' ? 'Ты' : agentName(last.author))+' · '+last.text : hint;
  const title=roomTitle(room);
  return action('open',title,avatar(room.group?'group':room.members[0])+'<span class="row-copy"><strong>'+safe(title)+'</strong><small>'+safe(preview)+'</small></span>'+icon('chev','chev'),'row',room.id);
}
function hero(room) {
  const title=roomTitle(room);
  return action('open','Открыть '+title,'<span class="orbit" aria-hidden="true"></span><span class="stack">'+room.members.map(avatar).join('')+'</span><span class="hero-foot"><span><h2>'+safe(title)+'</h2><p>'+room.members.length+' '+agentWord(room.members.length)+' в группе</p></span><span class="round-arrow">'+icon('forward')+'</span></span>','hero',room.id);
}
function agentWord(n) { return n===1?'агент':'агента'; }
function home() {
  const featured=data.groups[0];
  return titleRow('Чаты',action('search','Поиск чатов',icon('search'),'icon-btn')+action('new','Новая группа',icon('add')+'<span class="btn-caption">Новая группа</span>','new-btn'))+
    (featured?hero(featured):'')+
    (data.groups.length>1 ? section('Другие группы',data.groups.length-1)+'<div class="list">'+data.groups.slice(1).map(r=>roomRow(r,r.members.map(agentName).join(' · '))).join('')+'</div>':'')+
    section('Личные сообщения',data.dms.length)+'<div class="list">'+data.dms.map(r=>roomRow(r,agents[r.members[0]].service)).join('')+'</div>'+
    (storageIssue?'<p class="form-error">Хранилище устройства недоступно</p>':'');
}
function agentPage() {
  return titleRow('Агенты',chatGPTLinkButton('new-btn'))+section('Личные чаты',agentIds.length)+'<div class="list">'+data.dms.map(r=>roomRow(r,agents[r.members[0]].service+' · '+(service.agents.includes(r.members[0])?'Подключён':'Не подключён'))).join('')+'</div>';
}
function deviceRow(glyph,title,desc) {
  return '<div class="device-row"><span class="device-icon">'+icon(glyph)+'</span><span class="row-copy"><strong>'+safe(title)+'</strong><small>'+safe(desc)+'</small></span></div>';
}
function devicePage() {
  return titleRow('Устройства',action('refresh','Проверить подключение',icon('info'),'icon-btn'))+
    '<div class="device-block">'+deviceRow('phone','Это устройство','История и черновики в этом приложении')+
    deviceRow('cloud','Облако',service.cloud_available?'Готово к работе':'Исполнитель ещё не подключён')+
    (service.devices.length?service.devices.map(d=>deviceRow('devices',d.name,'Подключён')).join(''):deviceRow('devices','Компьютеры','Нет подключённых компьютеров'))+'</div>';
}
function targetName(t) {
  if(t==='chat') return 'Без устройства';
  if(t==='cloud') return 'Облако';
  return service.devices.find(d=>d.id===t)?.name || 'Компьютер';
}
function thread(room) {
  const reply=room.messages.find(m=>m.id===room.reply);
  const to=reply ? [reply.author] : room.selected;
  const label = to.length===room.members.length && to.length>1 ? 'Всем в группе' : to.map(id=>'@'+handleFor(id)).join(', ');
  return '<section class="thread"><header class="thread-head">'+action('back','Назад к чатам',icon('back'),'icon-btn')+avatar(room.group?'group':room.members[0])+
    '<div class="thread-title"><strong>'+safe(roomTitle(room))+'</strong><small>'+safe(room.group?room.members.map(agentName).join(' · '):agents[room.members[0]].service)+'</small></div>'+
    action(room.group?'edit':'status',room.group?'Настроить группу':'Состояние подключения',icon(room.group?'agents':'info'),'icon-btn')+'</header><div class="timeline" aria-label="Сообщения">'+
    (room.messages.length ? room.messages.map(m=>bubble(room,m)).join('') : '<div class="empty">'+avatar(room.group?'group':room.members[0])+'<h2>'+safe(roomTitle(room))+'</h2><p>'+(room.group?'Выбери получателей или упомяни агента через @.':'Напиши первое сообщение.')+'</p></div>')+'</div>'+
    '<form class="composer" id="compose" autocomplete="off">'+(reply?'<div class="reply-bar">'+icon('reply')+'Ответ для '+safe(agentName(reply.author))+action('unreply','Отменить ответ',icon('close'))+'</div>':'')+
    '<div class="compose-tools">'+(room.group && !reply ? action('recipients','Выбрать получателей',icon('at')+safe(label),'pill') : '<span class="pill">'+icon('at')+safe(label)+'</span>')+
    action('target','Место выполнения',icon(room.target==='chat'?'chats':room.target==='cloud'?'cloud':'devices')+safe(targetName(room.target)),'pill')+
    action('models','Модель и скорость',icon('settings')+'Модель и скорость','pill')+'</div>'+
    '<div class="entry"><textarea id="draft" rows="1" maxlength="16000" enterkeyhint="send" aria-label="Сообщение" placeholder="Сообщение…">'+safe(room.draft)+'</textarea><button type="submit" class="send-btn" aria-label="Отправить" '+(busy.has(room.id)||!room.draft.trim()?'disabled':'')+'>'+icon('send')+'</button></div>'+
    (!service.configured ? '<p class="draft-status">Без подключения сообщения сохраняются здесь как черновики.</p>' : '')+'</form></section>';
}
function bubble(room,m) {
  const mine=m.author==='user';
  const quoted=room.messages.find(other=>other.id===m.reply_to);
  const statuses={draft:'Черновик · не отправлено',sending:'Отправляется…',sent:'Отправлено',failed:'Ошибка отправки',unknown:'Статус неизвестен'};
  const retry=mine && ['draft','failed','unknown'].includes(m.status) && service.configured && !busy.has(room.id);
  return '<article class="message'+(mine?' mine':'')+'"><span class="by">'+safe(mine?'Ты':agentName(m.author))+'</span>'+
    (quoted?'<div class="quote">'+safe(quoted.author==='user'?'Ты':agentName(quoted.author))+' · '+safe(quoted.text.slice(0,120))+'</div>':'')+
    '<p class="body">'+(mine ? safe(m.text) : linkedText(m.text))+'</p><div class="meta">'+safe(new Date(m.time).toLocaleTimeString('ru',{hour:'2-digit',minute:'2-digit'}))+
    (mine?' · '+safe(statuses[m.status]||'')+' · '+safe(m.recipients.map(agentName).join(', ')):'')+'</div>'+
    (m.error?'<p class="form-error">'+safe(uiError(m.error))+'</p>':'')+
    '<div class="message-actions">'+(!mine && room.members.includes(m.author) ? action('reply','Ответить '+agentName(m.author),icon('reply')+'Ответить','link-btn',m.id) : '')+
    (retry?action('retry','Отправить сообщение',m.status==='draft'?'Отправить':'Повторить','link-btn',m.id):'')+'</div></article>';
}
function linkedText(value) {
  const text=String(value ?? '');
  const links=/\[([^\]\n]{1,160})\]\((https?:\/\/[^\s)<>]+)\)|(https?:\/\/[^\s<>]+[^\s<>.,;!?\])])/gi;
  let position=0, html='';
  for(const match of text.matchAll(links)) {
    const address=match[2] || match[3];
    html+=safe(text.slice(position,match.index));
    try {
      const url=new URL(address);
      if(!['http:','https:'].includes(url.protocol) || url.username || url.password) throw Error();
      html+='<a href="'+safe(url.href)+'" target="_blank" rel="noopener noreferrer">'+safe(match[1] || address)+'</a>';
    } catch {html+=safe(match[0]);}
    position=match.index+match[0].length;
  }
  return html+safe(text.slice(position));
}
function sheet(title,content) {
  dialog.innerHTML='<div class="sheet-inner"><div class="sheet-head"><h2 id="sheet-title">'+safe(title)+'</h2>'+action('close','Закрыть',icon('close'),'icon-btn')+'</div>'+content+'</div>';
  dialog.setAttribute('aria-labelledby','sheet-title');
  if(!dialog.open) dialog.showModal();
}
function choices(ids,selected) {
  return '<div class="choices">'+ids.map(id=>'<label class="choice">'+avatar(id)+'<strong>'+safe(agentName(id))+'</strong><input type="checkbox" name="person" value="'+id+'" '+(selected.includes(id)?'checked':'')+'></label>').join('')+'</div>';
}
function groupForm(edit) {
  const room=edit?current():null;
  sheet(edit?'Настройки группы':'Новая группа','<form class="sheet-inner" id="group-form" data-edit="'+edit+'"><label class="field">Название группы<input name="title" type="text" maxlength="60" placeholder="Название" required value="'+safe(room?.title||'')+'"></label><div class="field">Участники'+choices(agentIds,room?.members||agentIds)+'</div><p class="form-error" aria-live="polite"></p><button class="primary">'+(edit?'Сохранить':'Создать группу')+'</button></form>');
}
function recipientsSheet(room) {
  sheet('Кому написать','<form class="sheet-inner" id="to-form">'+choices(room.members,room.selected)+'<p class="subtle">Упоминание в тексте выбирает адресата. Например, @chatgpt.</p><p class="form-error" aria-live="polite"></p><button class="primary">Применить</button></form>');
}
function targetSheet(room) {
  const entry=(id,label,desc,enabled,glyph)=>'<label class="choice"><span class="device-icon">'+icon(glyph)+'</span><span class="row-copy"><strong>'+safe(label)+'</strong><small>'+safe(desc)+'</small></span><input name="destination" type="radio" value="'+safe(id)+'" '+(room.target===id?'checked ':'')+(enabled?'':'disabled')+'></label>';
  sheet('Место выполнения','<form class="sheet-inner" id="target-form"><div class="choices">'+entry('chat','Только переписка','Ответ в этот чат',true,'chats')+
    entry('cloud','Облако',service.cloud_available?'Готово к работе':'Исполнитель ещё не подключён',service.cloud_available,'cloud')+
    (service.devices.length ? service.devices.map(d=>entry(d.id,d.name,'Подключён',true,'devices')).join('') : entry('none','Компьютеры','Нет подключённых компьютеров',false,'devices'))+'</div><button class="primary">Применить</button></form>');
}
async function modelSheet(room,id) {
  const owner=account;
  if(!room.members.includes(id)) return;
  const saved=room.modelOptions?.[id];
  const selector=room.group ? '<label class="field">агент<select name="agent">'+room.members.map(member=>'<option value="'+safe(member)+'" '+(member===id?'selected':'')+'>'+safe(handleFor(member))+'</option>').join('')+'</select></label>' : '';
  sheet('модель и скорость','<form class="sheet-inner" id="model-form">'+selector+'<div class="model-fields" aria-live="polite"><p class="subtle">загружаем модели…</p></div></form>');
  const form=dialog.querySelector('#model-form');
  const area=form.querySelector('.model-fields');
  const active=()=>account===owner && current()===room && dialog.open && form===dialog.querySelector('#model-form');
  form.elements.agent?.addEventListener('change',ev=>modelSheet(room,ev.target.value));
  function reset() {
    if(!active()) return;
    if(room.modelOptions) delete room.modelOptions[id];
    persist(); dialog.close(); render();
  }
  function showError(text) {
    area.innerHTML='<p class="form-error"></p>'+action('models','Обновить список','Обновить список','auth-switch',id);
    area.querySelector('p').textContent=uiError(text);
    if(saved) {
      const button=document.createElement('button');
      button.type='button'; button.className='auth-switch'; button.textContent='Сбросить выбор для этого агента';
      button.addEventListener('click',reset); area.append(button);
    }
  }
  if(owner.mode!=='accounts') {
    showError('Для выбора модели войди в аккаунт на сервере');
    return;
  }
  try {
    const res=await authRequest('model-options?agent='+encodeURIComponent(id));
    if(!active()) return;
    if(res.status===401) { dialog.close(); return checkSession(); }
    const result=await res.json().catch(()=>({}));
    if(!active()) return;
    if(!res.ok) throw Error(typeof result.error==='string' ? result.error : 'Сервер не вернул список моделей');
    const models=Array.isArray(result.models) ? result.models.filter(m=>typeof m?.id==='string' && m.id && typeof m.label==='string' && Array.isArray(m.speeds) && m.speeds.includes('standard')) : [];
    const fallback=models.find(m=>m.id===result.default_model);
    if(result.agent!==id || !models.length) throw Error('Список моделей недоступен. Обнови его позже');
    const selected=models.find(m=>m.id===saved?.model);
    const stale=Boolean(saved && !selected?.speeds.includes(saved.speed));
    area.innerHTML='<label class="field">Модель<select name="model" required></select></label>'+
      '<label class="field">Скорость<select name="speed" aria-describedby="speed-hint"><option value="standard">Обычная</option><option value="fast">Быстрая</option></select></label>'+
      '<p class="subtle" id="speed-hint"></p><button class="primary">Применить</button>';
    const model=form.elements.model, speed=form.elements.speed, submit=area.querySelector('button');
    // Keep an explicit model distinct from following future changes to the server default.
    const options=[fallback,...models];
    model.add(new Option(fallback ? 'По умолчанию · '+fallback.label : 'По умолчанию','0'));
    models.forEach((m,index)=>model.add(new Option(m.label,String(index+1))));
    if(stale) {
      model.add(new Option('Предыдущий выбор недоступен · выбери модель','',true,true),0);
      model.options[0].disabled=true;
    } else model.value=saved ? String(options.indexOf(selected,1)) : '0';
    function updateSpeed() {
      const item=model.value==='' ? null : options[Number(model.value)];
      const fast=item?.speeds.includes('fast');
      speed.querySelector('[value="fast"]').disabled=!fast;
      if(!fast) speed.value='standard';
      speed.disabled=!item; submit.disabled=model.value==='';
      area.querySelector('#speed-hint').textContent=model.value==='' ? 'Выбери доступную модель, чтобы изменить настройку для новых сообщений.' :
        !item ? 'Ускорение можно включить после выбора модели, которая его поддерживает.' :
        fast ? 'Быстрый режим может стоить дороже или быстрее расходовать лимит подписки.' : 'Для этой модели доступна только обычная скорость.';
    }
    if(!stale && saved) speed.value=saved.speed;
    model.addEventListener('change',updateSpeed); updateSpeed();
    form.addEventListener('submit',ev=>{
      ev.preventDefault();
      if(!active() || model.value==='') return;
      const item=options[Number(model.value)];
      if(model.value==='0' && speed.value==='standard') return reset();
      if(!item?.speeds.includes(speed.value)) return;
      (room.modelOptions ||= {})[id]={model:item.id,speed:speed.value};
      persist(); dialog.close(); render();
    });
  } catch(error) {
    if(active()) showError(error instanceof TypeError || error.name==='TimeoutError' ? 'Не удалось загрузить модели. Проверь подключение' : error.message);
  }
}
function searchSheet() {
  sheet('Поиск чатов','<input type="search" aria-label="Название чата или агента" placeholder="Название чата или агента" id="query"><div id="matches"></div>');
  matches(''); dialog.querySelector('#query').focus();
}
function matches(term) {
  const query=term.trim().toLocaleLowerCase();
  const found=rooms().filter(room=>roomTitle(room).toLocaleLowerCase().includes(query) ||
    !room.group && room.members.some(id=>id.includes(query)));
  dialog.querySelector('#matches').innerHTML= found.length?'<div class="list">'+found.map(r=>roomRow(r,r.group?'Группа':'Личный чат')).join('')+'</div>':'<p class="subtle">Чаты не найдены</p>';
}
function chatGPTLinkButton(cls) {
  if(!service.chatgptDesktopLink) return '';
  const label=service.agents.includes('gpt')?'Переподключить ChatGPT':'Подключить ChatGPT';
  return action('chatgpt-link',label,label,cls);
}
function statusSheet() {
  const profile=account?.mode==='accounts' ? '<div class="profile-row"><span class="row-copy"><small>Аккаунт</small><strong>'+safe(account.email)+'</strong></span>'+action('logout','Выйти из аккаунта','Выйти','pill')+'</div>' : '';
  sheet('Подключения',profile+'<div class="choices">'+agentIds.map(id=>'<div class="choice">'+avatar(id)+'<span class="row-copy"><strong>'+safe(agentName(id))+'</strong><small>'+(service.agents.includes(id)?'Подключён':'Не подключён')+'</small></span></div>').join('')+'</div>'+chatGPTLinkButton('primary')+'<p class="subtle">История этой версии хранится на этом устройстве.</p>'+action('refresh','Обновить состояние','Обновить состояние','primary'));
}
function chatGPTLinkSheet() {
  sheet('Подключение ChatGPT','<p class="subtle">Открой эту страницу на своём ПК и скачай файл. Он действует 15 минут, пока ты в аккаунте на сайте.</p>'+
    '<p class="subtle">В папке загрузок запусти команду через uv. После входа в браузере ChatGPT станет доступен на сайте, в том числе с телефона.</p>'+
    '<p class="subtle"><code>uv run --no-project --python 3.12 --with cryptography python Ballhog-ChatGPT.pyz</code></p>'+
    action('chatgpt-download','Скачать файл подключения','Скачать файл для ПК','primary')+
    '<p class="form-error" role="status" id="chatgpt-link-message"></p>'+
    action('refresh','Проверить подключение','Проверить подключение','pill'));
}
async function downloadChatGPTLink(button) {
  if(!service.chatgptDesktopLink || button.disabled) return;
  const owner=account, message=dialog.querySelector('#chatgpt-link-message');
  button.disabled=true;
  message.textContent='';
  try {
    const res=await authRequest('personal/chatgpt/desktop',{},owner);
    if(!res.ok) throw Error((await res.json().catch(()=>({}))).error || 'Не удалось подготовить файл подключения');
    if(res.headers.get('Content-Type')!=='application/octet-stream') throw Error('Сервер не вернул файл подключения');
    const file=await res.blob();
    if(account!==owner || !dialog.open || !button.isConnected) return;
    const url=URL.createObjectURL(file), download=document.createElement('a');
    download.href=url;
    download.download='Ballhog-ChatGPT.pyz';
    document.body.append(download);
    download.click();
    download.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  } catch(error) {
    if(account===owner && message.isConnected) message.textContent=uiError(error.message);
  } finally { button.disabled=false; }
}
async function updateStatus(fromButton=false) {
  const owner=account;
  if(!owner) return;
  try {
    const res=await fetch('./api/status',{cache:'no-store',signal:AbortSignal.timeout(6000)});
    if(res.status===401 && account===owner) return checkSession();
    if(!res.ok) throw Error();
    const status=await res.json();
    if(account!==owner) return;
    const valid=Array.isArray(status.agents)?status.agents.filter(a=>Object.hasOwn(agents,a)):[];
    service={configured:status.configured===true && valid.length>0,agents:valid,devices:Array.isArray(status.devices)?status.devices.filter(d=>typeof d?.id==='string' && typeof d?.name==='string'):[],cloud_available:status.cloud_available===true,chatgptDesktopLink:status.chatgpt_desktop_link===true};
  } catch { if(account!==owner) return; service={configured:false,agents:[],devices:[]}; }
  if(document.activeElement?.id==='draft' || dialog.open && !fromButton) return;
  render();
  if(fromButton) statusSheet();
}
function onAction(ev) {
  const button=ev.target.closest('button[data-action]');
  if(!button) return;
  const type=button.dataset.action,val=button.dataset.value,room=current();
  if(type==='login-mode'||type==='register-mode') {
    authMode=type==='login-mode'?'login':'register'; return authScreen('form');
  }
  if(type==='auth-retry') return checkSession();
  if(type==='logout') return logout();
  if(!account) return;
  if(type==='tab') return navigate(val);
  if(type==='open') return navigate('chats',val);
  if(type==='back') return navigate(returnPage);
  if(type==='close') return dialog.close();
  if(type==='edit' && busy.has(room?.id)) return toast('Можно изменить участников после ответа');
  if(type==='new'||type==='edit') return groupForm(type==='edit');
  if(type==='search') return searchSheet();
  if(type==='status') return statusSheet();
  if(type==='chatgpt-link') return chatGPTLinkSheet();
  if(type==='chatgpt-download') return downloadChatGPTLink(button);
  if(type==='refresh') return updateStatus(true);
  if(!room) return;
  if(type==='recipients') return recipientsSheet(room);
  if(type==='target') return targetSheet(room);
  if(type==='models') return modelSheet(room,val || room.messages.find(m=>m.id===room.reply)?.author || room.selected[0] || room.members[0]);
  if(type==='retry') {
    const msg=room.messages.find(m=>m.id===val);
    if(msg && ['draft','failed','unknown'].includes(msg.status)) return deliver(room,msg);
  }
  if(type==='reply'||type==='unreply') {
    room.reply=type==='reply'?val:null; persist(); render(); document.querySelector('#draft').focus();
  }
}
function formAction(ev) {
  const form=ev.target,room=current();
  ev.preventDefault();
  if(form.id==='auth-form') return submitAuth(form);
  if(!account) return;
  if(form.id==='model-form') return;
  if(form.id==='compose') return submitMessage(room);
  const fields=new FormData(form);
  if(form.id==='group-form'||form.id==='to-form') {
    const selected=fields.getAll('person').filter(id=>agentIds.includes(id));
    if(!selected.length) { form.querySelector('.form-error').textContent='Выбери хотя бы одного агента'; return; }
    if(form.id==='group-form') {
      const title=String(fields.get('title')).trim();
      if(!title) { form.querySelector('.form-error').textContent='Введи название группы'; return; }
      if(form.dataset.edit==='true') {
        room.title=title; room.members=selected;
        for(const id of Object.keys(room.modelOptions || {})) if(!selected.includes(id)) delete room.modelOptions[id];
        room.selected=room.selected.filter(id=>selected.includes(id));
        if(!room.selected.length) room.selected=[...selected];
        if(!selected.includes(room.messages.find(m=>m.id===room.reply)?.author)) room.reply=null;
      } else {
        const created=chat(uid(),title,selected); data.groups.unshift(created); persist(); return navigate('chats',created.id);
      }
    } else room.selected=selected;
  }
  if(form.id==='target-form') room.target=fields.get('destination')||'chat';
  persist(); dialog.close(); render();
}
function submitMessage(room) {
  if(!room||busy.has(room.id)) return;
  const text=room.draft.trim();
  if(!text) return;
  const reply=room.messages.find(m=>m.id===room.reply && room.members.includes(m.author));
  // A direct reply always wins, including over mentions inside quoted text.
  const tagged=mentionedMembers(text);
  if(!reply && tagged.some(id=>!room.members.includes(id))) return toast('Упомянутый агент не входит в эту группу');
  const recipients=reply ? [reply.author] : tagged.length ? [...new Set(tagged)] : [...room.selected];
  const msg={id:uid(),author:'user',text,time:Date.now(),status:'draft',recipients,reply_to:reply?.id || null,target:room.target};
  const eligible=room.group && !reply ? room.members : recipients;
  const settings=Object.fromEntries(eligible.filter(id=>room.modelOptions?.[id]).map(id=>[id,{...room.modelOptions[id]}]));
  if(Object.keys(settings).length) msg.modelOptions=settings;
  room.messages.push(msg); room.draft=''; room.reply=null; persist(); render(true);
  if(service.configured) deliver(room,msg);
}
function messagePayload(room,msg) {
  const old=room.messages.slice(0,room.messages.indexOf(msg));
  const eligible=old.filter(m=>m.author==='user' ? m.status==='sent' : room.members.includes(m.author));
  const history=[];
  let historyBytes=0;
  // Reserve space for the request and include the quoted message even in long conversations.
  const encoder=new TextEncoder();
  const recent=eligible.filter(m=>m.id!==msg.reply_to).slice(-38).reverse();
  const quoted=eligible.find(m=>m.id===msg.reply_to);
  for (const m of [quoted,...recent].filter(Boolean)) {
    const item={id:m.id,author:m.author,text:m.text.slice(0,16000)};
    const size=encoder.encode(JSON.stringify(item)).length;
    if(historyBytes+size>120000) break;
    historyBytes+=size; history.push(item);
  }
  history.sort((a,b)=>old.findIndex(m=>m.id===a.id)-old.findIndex(m=>m.id===b.id));
  const payload={chat_id:room.id,message_id:msg.id,text:msg.text,members:[...room.members],recipients:[...msg.recipients],reply_to:msg.reply_to,target:msg.target,allow_delegation:room.group && room.members.length>1 && !msg.reply_to,history};
  if(msg.modelOptions) {
    const eligible=payload.allow_delegation ? payload.members : payload.recipients;
    const settings=Object.fromEntries(Object.entries(msg.modelOptions).filter(([id])=>eligible.includes(id)));
    if(Object.keys(settings).length) payload.model_options=settings;
  }
  return payload;
}
async function deliver(room,msg) {
  const owner=account;
  if(!owner || busy.has(room.id)) return;
  const payload=msg.pendingPayload || messagePayload(room,msg);
  if(!payload.members.every(id=>room.members.includes(id)) || !payload.recipients.every(id=>room.members.includes(id))) return toast('Состав группы изменился. Создай новое сообщение');
  if(!payload.recipients.every(id=>service.agents.includes(id))) return toast('Выбранные агенты ещё не все подключены. Сообщение осталось в чате');
  msg.pendingPayload=payload;
  busy.add(room.id); msg.status='sending'; delete msg.error;
  await persist();
  if(account!==owner) return;
  if(current()===room) render(true);
  try {
    const res=await fetch('./api/messages',{method:'POST',credentials:'same-origin',headers:jsonHeaders(owner),body:JSON.stringify(payload),signal:AbortSignal.timeout(300000)});
    if(account!==owner) return;
    if(res.status===401) { void checkSession(); return; }
    const result=await res.json();
    if(account!==owner) return;
    if(!res.ok) {
      msg.status='failed';
      const reason=typeof result.error==='string' ? result.error : 'Сервер отклонил сообщение';
      throw Error(res.status===409 && payload.model_options ? reason+' Чтобы изменить модель или скорость, отправь новое сообщение.' : reason);
    }
    if(!Array.isArray(result.messages)||!result.messages.length) throw Error('Сервер не вернул ответы');
    const accepted=result.messages.map(m=>{
      if(!m || typeof m.id!=='string' || typeof m.text!=='string' || !payload.members.includes(m.author) || !payload.allow_delegation && !msg.recipients.includes(m.author)) {
        throw Error('Ответ сервера не соответствует участникам сообщения');
      }
      return {id:m.id,author:m.author,text:m.text,time:Date.now(),reply_to:typeof m.reply_to==='string'?m.reply_to:msg.id};
    });
    msg.status='sent'; delete msg.pendingPayload;
    const ids=new Set(room.messages.map(m=>m.id));
    for(const m of accepted) if(!ids.has(m.id)) {room.messages.push(m);ids.add(m.id);}
  } catch(err) {
    if(msg.status!=='failed') {msg.status='unknown';msg.error='Результат не подтверждён сервером. Проверь подключение перед повтором.';}
    else msg.error=err.message;
  } finally {if(account===owner){busy.delete(room.id);persist();if(current()===room) render(true);}}
}
function readInvite() {
  const values=new URLSearchParams(location.hash.slice(1));
  if(!values.has('invite')) return false;
  invite={email:values.get('email')||'',token:values.get('invite')||''};
  authMode='register';
  history.replaceState(null,'',location.pathname+location.search);
  return true;
}
function jsonHeaders(owner) {
  const headers={'Content-Type':'application/json'};
  if(owner?.csrf) headers['X-CSRF-Token']=owner.csrf;
  return headers;
}
function clearIdentity() {
  account=null;
  data=initial();
  service={configured:false,agents:[],devices:[]};
  busy.clear();
  roomId=null;page='chats';returnPage='chats';
  dialog.close(); dialog.replaceChildren(); root.replaceChildren();
  document.querySelector('#notice').textContent='';
  document.title='Вход · '+productName;
}
function announceIdentity() {
  channel?.postMessage('changed');
  try {localStorage.setItem(accountEvent,uid());} catch {}
}
function authScreen(view, error='') {
  document.documentElement.classList.remove('auth-covered');
  dialog.close();
  const register=authMode==='register';
  let content='';
  if(view==='form') {
    const title=register?'Регистрация':'Вход';
    content='<h1>'+title+'</h1><p class="auth-hint">'+(register?'Создай аккаунт по персональному приглашению.':'Войди, чтобы открыть свои чаты.')+'</p>'+
      '<form class="auth-form" id="auth-form"><label class="field">Почта<input name="email" type="email" autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="254" inputmode="email" value="'+safe(register?invite?.email:'')+'" required></label>'+
      '<label class="field">Пароль<input name="password" type="password" autocomplete="'+(register?'new-password':'current-password')+'" maxlength="256" '+(register?'minlength="16" placeholder="От 16 символов" ':'')+'required></label>'+
      (register && !invite?.token?'<label class="field">Код приглашения<input name="invite" type="password" autocomplete="off" spellcheck="false" autocapitalize="none" required></label>':'')+
      '<p class="form-error" aria-live="polite">'+safe(uiError(error))+'</p><button class="primary">'+(register?'Создать аккаунт':'Войти')+'</button></form>'+
      action(register?'login-mode':'register-mode',register?'Вернуться ко входу':'Регистрация по приглашению',register?'Уже есть аккаунт? Войти':'Регистрация по приглашению','auth-switch');
  } else if(view==='checking') {
    content='<h2 role="status">Проверяем вход…</h2>';
  } else {
    content='<h2>'+(view==='storage'?'Не удалось открыть историю':'Нет связи с сервером')+'</h2><p class="auth-hint">'+safe(uiError(error) || (view==='storage'?'Проверь доступ к хранилищу браузера.':'Для входа и доступа к личным чатам нужно подключение.'))+'</p>'+action('auth-retry','Повторить','Повторить','primary');
  }
  root.innerHTML='<main class="auth-page"><section class="auth-panel">'+brand+content+'</section></main>';
}
async function authRequest(path, body, owner) {
  return fetch('./api/'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',redirect:'error',
    headers:body===undefined?{}:jsonHeaders(owner),body:body===undefined?undefined:JSON.stringify(body),signal:AbortSignal.timeout(12000)});
}
function storedLogout() { try {return localStorage.getItem(logoutMarker);} catch {return null;} }
function markLogout(id) {if(id)localStorage.setItem(logoutMarker,id);else localStorage.removeItem(logoutMarker);}
async function checkSession() {
  const check=++latestCheck;
  if(account) document.documentElement.classList.add('auth-covered');
  else authScreen('checking');
  try {
    const res=await authRequest('session');
    if(!res.ok) throw Error();
    const session=await res.json();
    if(check!==latestCheck) return;
    if(session.mode!=='accounts' && session.mode!=='preview') throw Error();
    if(session.mode==='accounts' && session.authenticated!==true) {
      clearIdentity();
      if(storedLogout()) markLogout(null);
      authScreen('form');
      return;
    }
    const preview=session.mode==='preview';
    if(!preview && !(typeof session.user?.id==='string' && session.user.id && typeof session.user.email==='string' && session.csrf_token && session.storage_key)) throw Error();
    if(!preview && storedLogout()===session.user.id) {
      clearIdentity();
      const revoked=await authRequest('logout',{}, {csrf:session.csrf_token});
      if(!revoked.ok && revoked.status!==401) throw Error();
      if(check!==latestCheck) return;
      markLogout(null);
      announceIdentity();
      authScreen('form'); return;
    }
    if(!preview && storedLogout()) markLogout(null);
    const same=account?.mode===session.mode && (preview || account.id===session.user.id && account.csrf===session.csrf_token);
    if(!same) {
      clearIdentity();
      const owner={mode:session.mode,storage:storageKey};
      try {
        if(!preview) {
          owner.id=session.user.id; owner.email=session.user.email; owner.csrf=session.csrf_token;
          owner.key=await crypto.subtle.importKey('raw',decodeBytes(session.storage_key),'AES-GCM',false,['encrypt','decrypt']);
          owner.storage='svyaz.private.1.'+owner.id;
        }
        const chats=await loadChats(owner);
        if(check!==latestCheck) return;
        account=owner;data=chats;storageIssue=false;
      } catch {
        if(check===latestCheck) authScreen('storage');
        return;
      }
    }
    document.documentElement.classList.toggle('auth-covered',document.hidden && !preview);
    if(!same) route();
    if(invite && !preview) {
      sheet('Приглашение открыто','<p class="subtle">Сейчас выполнен вход как '+safe(account.email)+'. Для регистрации другого аккаунта выйди из текущего.</p>'+action('logout','Выйти из аккаунта','Выйти','primary'));
    }
    void updateStatus();
  } catch {
    if(check!==latestCheck) return;
    clearIdentity();
    authScreen('offline');
  }
}
async function submitAuth(form) {
  if(form.dataset.busy) return;
  const register=authMode==='register';
  const fields=new FormData(form);
  const post={email:fields.get('email').trim(),password:fields.get('password')};
  if(register) post.invite=invite?.token || fields.get('invite');
  form.dataset.busy='yes';
  form.querySelector('button').disabled=true;
  const message=form.querySelector('.form-error');
  message.textContent='';
  try {
    const res=await authRequest(register?'register':'login',post);
    const result=await res.json();
    if(!res.ok) {message.textContent=typeof result.error==='string'?uiError(result.error):'Не удалось войти';return;}
    if(result.authenticated!==true) throw Error();
    form.reset();invite=null;authMode='login';
    // Confirm the HttpOnly cookie works before exposing or hydrating any history.
    announceIdentity();await checkSession();
  } catch {message.textContent='Не удалось связаться с сервером. Попробуй ещё раз.';}
  finally {delete form.dataset.busy;form.querySelector('button').disabled=false;}
}
async function logout() {
  const owner=account;
  if(owner?.mode!=='accounts') return;
  try {
    markLogout(owner.id);
  } catch {
    // When storage is blocked, revoke the server cookie before dropping the identity.
    try {
      const res=await authRequest('logout',{},owner);
      if(!res.ok && res.status!==401) throw Error();
    } catch {toast('Для выхода подключись к серверу и повтори');return;}
  }
  clearIdentity();
  history.replaceState(null,'',location.pathname+location.search);
  announceIdentity();
  await checkSession();
}

document.addEventListener('click',onAction);
document.addEventListener('submit',formAction);
document.addEventListener('input',ev=>{
  if(ev.target.id==='query') matches(ev.target.value);
  if(ev.target.id==='draft' && current()) {
    current().draft=ev.target.value; persist();
    root.querySelector('.send-btn').disabled=busy.has(roomId)||!current().draft.trim();
  }
});
document.addEventListener('keydown',ev=>{
  if(ev.target.id!=='draft' || ev.key!=='Enter' || ev.shiftKey || ev.isComposing || ev.keyCode===229) return;
  ev.preventDefault();
  if(!ev.repeat) submitMessage(current());
});
dialog.addEventListener('click',ev=>{
  if(ev.target===dialog) {
    const r=dialog.getBoundingClientRect();
    if(ev.clientX<r.left||ev.clientX>r.right||ev.clientY<r.top||ev.clientY>r.bottom) dialog.close();
  }
});
window.addEventListener('hashchange',()=>{
  if(readInvite()) { void checkSession(); return; }
  route();
});
window.addEventListener('online',()=>checkSession());
window.addEventListener('offline',()=>{ if(account?.mode==='accounts') { ++latestCheck; clearIdentity(); authScreen('offline'); } });
window.addEventListener('pagehide',()=>{ document.documentElement.classList.add('auth-covered'); });
window.addEventListener('pageshow',ev=>{ if(ev.persisted) void checkSession(); });
document.addEventListener('visibilitychange',()=>{
  if(account?.mode==='accounts') {
    if(document.hidden) document.documentElement.classList.add('auth-covered');
    else void checkSession();
  }
});
window.addEventListener('storage',ev=>{ if(ev.key===accountEvent) void checkSession(); });
if(channel) channel.onmessage=()=>checkSession();
readInvite(); checkSession();
if('serviceWorker' in navigator) navigator.serviceWorker.register('./sw.js').catch(()=>{});
