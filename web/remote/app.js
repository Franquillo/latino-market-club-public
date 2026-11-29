const $ = id => document.getElementById(id);
const moneyFormatter = new Intl.NumberFormat('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const numberFormatter = digits => new Intl.NumberFormat('en-US',{minimumFractionDigits:digits,maximumFractionDigits:digits});
const money = (n, signed=false) => {
  if(n == null || Number.isNaN(Number(n))) return '—';
  const value=Number(n), sign=value<0?'-':(signed&&value>0?'+':'');
  return `${sign}$${moneyFormatter.format(Math.abs(value))}`;
};
const number = (n, digits=2) => n == null || Number.isNaN(Number(n)) ? '—' : numberFormatter(digits).format(Number(n));
const percent = (n, digits=2, signed=false) => n == null || Number.isNaN(Number(n)) ? '—' : `${signed&&Number(n)>0?'+':''}${number(n,digits)}%`;
const age = n => n == null ? '—' : Number(n) < 1000 ? `${Math.round(Number(n))}ms` : duration(Number(n)/1000);
const duration = seconds => { if(seconds == null || Number.isNaN(Number(seconds))) return '—'; seconds=Math.max(0,Math.round(Number(seconds))); const d=Math.floor(seconds/86400); seconds%=86400; const h=Math.floor(seconds/3600); seconds%=3600; const m=Math.floor(seconds/60); const sec=seconds%60; return [[d,'d'],[h,'h'],[m,'m'],[sec,'s']].filter(([v,u])=>v>0||(!d&&!h&&!m&&u==='s')).map(([v,u])=>`${v}${u}`).join(' '); };
const dateTime = value => {
  if(!value) return '—';
  const stamp=new Date(value); if(Number.isNaN(stamp.getTime())) return String(value);
  const parts=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'long',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit',hour12:true}).formatToParts(stamp).filter(p=>p.type!=='literal').map(p=>[p.type,p.value]));
  return `${parts.month} ${parts.day} ${parts.year} · ${parts.hour}:${parts.minute}:${parts.second} ${parts.dayPeriod} ET`;
};
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const tone = n => Number(n) > 0 ? 'good' : Number(n) < 0 ? 'bad' : '';
let latestPayload = null;
let lastEventFingerprint = localStorage.getItem('lmc-last-event') || '';

function setText(id, value){ const node=$(id); if(node) node.textContent=value; }
function setTone(id, className){ const node=$(id); if(!node) return; node.classList.remove('good','bad','warn'); if(className) node.classList.add(className); }

function update(payload){
  latestPayload = payload;
  const state = payload.state || {};
  const engine = state.engine || {};
  const qqq = (state.equities || {}).QQQ || {};
  const health = state.health || {};
  const performance = payload.performance || {};
  const position = payload.position;
  const status = engine.status || 'UNKNOWN';

  setText('version', `v${payload.version || '1.8.12.2'}`);
  setText('qqqPrice', money(qqq.last ?? qqq.mark ?? qqq.bid));
  setText('qqqMeta', `Quote ${age(qqq.age_ms)} old`);
  setText('decision', engine.last_action || '—');
  setText('decisionMeta', engine.last_decision_latency_ms == null ? 'Waiting for evaluation' : `${number(engine.last_decision_latency_ms)}ms evaluation`);
  setText('dataGate', health.ready ? 'READY' : 'BLOCKED');
  setTone('dataGate', health.ready ? 'good' : 'bad');
  setText('dataGateMeta', health.ready ? 'All critical checks pass' : (health.blockers || [])[0] || 'Waiting for data');

  const liveBadge = $('liveBadge');
  liveBadge.className = `pill ${status === 'LIVE' ? 'live' : (status === 'ERROR' || status === 'STALE' ? 'bad' : 'warn')}`;
  liveBadge.querySelector('b').textContent = status;

  const auth = (payload.server_health || {}).schwab_auth || {};
  const authBadge = $('authBadge');
  const authTone = auth.tone === 'green' ? 'live' : (auth.tone === 'red' ? 'bad' : 'warn');
  authBadge.className = `pill ${authTone}`;
  authBadge.querySelector('b').textContent = auth.label || 'AUTH CHECK';

  updatePosition(position, engine);
  updateContract('call', (state.selected_contracts || {}).call, state.options || {}, ((state.selection_diagnostics || {}).call || []));
  updateContract('put', (state.selected_contracts || {}).put, state.options || {}, ((state.selection_diagnostics || {}).put || []));
  updatePerformance(performance);
  updateShadow(payload.shadow_performance || {}, payload.shadow_open_count || 0);
  updateTrades(payload.recent_trades || []);
  updateEvents(payload.recent_events || []);
  updateHealth(payload.server_health || {});
  draw((((state.candles || {}).QQQ || {}).items) || []);
  updateAlert(state, position, auth);
  maybeNotify(payload.recent_events || [], health, status, auth);
  setText('remoteUrl', (payload.remote_access || {}).mobile_url || (payload.remote_access || {}).cockpit_url || location.origin);
}

function updatePosition(position, engine){
  const card = $('positionCard');
  const metrics = $('positionMetrics');
  card.classList.remove('call','put','flat');
  if(!position){
    card.classList.add('flat');
    setText('positionState','FLAT'); setText('positionStateMeta','No open paper trade');
    setText('positionTitle','No open position'); setText('positionSubtitle','The engine is waiting for a qualified setup.');
    setText('positionPnl','$0.00'); setTone('positionPnl','');
    metrics.innerHTML = [['Side','—'],['Contracts','—'],['Entry','—'],['Current bid','—'],['Stop','—'],['R multiple','—'],['Time','—'],['Defense','—']].map(([a,b])=>`<div><span>${a}</span><b>${b}</b></div>`).join('');
    return;
  }
  const side = String(position.side || '').toLowerCase(); card.classList.add(side);
  setText('positionState',`OPEN ${position.side}`); setTone('positionState', side==='call'?'good':'bad');
  setText('positionStateMeta',`${position.quantity} contracts · ${position.setup_name || 'setup'}`);
  setText('positionTitle',`${position.side} · QQQ $${number(position.strike,0)} · ${position.days_to_expiration}DTE`);
  setText('positionSubtitle',`${position.option_symbol} · ${position.regime_name || 'UNCLASSIFIED'} · manager ${engine.last_paper_action || 'ACTIVE'}`);
  setText('positionPnl', money(position.unrealized_pnl,true)); setTone('positionPnl',tone(position.unrealized_pnl));
  const values = [
    ['Side', position.side], ['Contracts', position.quantity], ['Entry', money(position.entry_option_price)],
    ['Current bid', money(position.current_option_bid)], ['Stop', money(position.current_stop_option_price)],
    ['R multiple', position.r_multiple == null ? '—' : `${position.r_multiple >= 0 ? '+' : ''}${number(position.r_multiple)}R`],
    ['Time', duration(position.seconds_open)], ['Defense', `${position.defense_level || '—'} ${number(position.defense_score,0)}/100`]
  ];
  metrics.innerHTML = values.map(([a,b])=>`<div><span>${esc(a)}</span><b>${esc(b)}</b></div>`).join('');
}

function updateContract(side, symbol, options, reasons){
  const quote = symbol ? (options[symbol] || {}) : {};
  setText(`${side}Symbol`, symbol || 'No valid contract');
  setText(`${side}Bid`, money(quote.bid));
  setText(`${side}Ask`, money(quote.ask));
  setText(`${side}Age`, age(quote.age_ms));
  const reasonNode = $(`${side}Reason`);
  if(reasonNode){
    const items = Array.isArray(reasons) ? reasons.filter(Boolean) : [];
    reasonNode.innerHTML = symbol
      ? '<span class="contract-pass">Validated ITM/ATM contract</span>'
      : (items.length ? `<span class="contract-reject">Rejected:</span> ${items.map(esc).join(' · ')}` : 'No contract passed the configured profile.');
  }
}

function updatePerformance(p){
  const mappings = {
    todayPnl: money(p.today_pnl,true), managedToday: `${p.trades_today ?? 0} / 25`, totalPnl: money(p.total_pnl,true), closedTrades: p.closed_trades ?? 0,
    winRate: percent(p.win_rate,1), journalTotalPnl: money(p.total_pnl,true), expectancy: money(p.expectancy,true),
    profitFactor: p.profit_factor == null ? '—' : number(p.profit_factor), maxDrawdown: money(p.max_drawdown,true)
  };
  Object.entries(mappings).forEach(([id,value])=>setText(id,value));
  ['todayPnl','totalPnl','journalTotalPnl','expectancy'].forEach(id=>setTone(id,tone($(id).textContent.replace(/[^0-9.-]/g,''))));
  setTone('maxDrawdown', Number(p.max_drawdown)>0?'bad':'');
}

function updateShadow(p, openCount){
  setText('shadowOpen', openCount ?? 0);
  setText('shadowClosed', p.closed_trades ?? 0);
  setText('shadowPnl', money(p.total_pnl,true));
  setText('shadowWinRate', percent(p.win_rate,1));
  setTone('shadowPnl', tone(p.total_pnl));
}

function updateTrades(trades){
  const list = $('tradeList');
  if(!trades.length){ list.innerHTML='<div class="empty">No paper trades yet.</div>'; return; }
  list.innerHTML = trades.map(t=>{
    const pnl = t.status === 'OPEN' ? null : t.realized_pnl;
    const opened = dateTime(t.opened_at);
    return `<article class="trade-row">
      <div class="trade-side ${String(t.side||'').toLowerCase()}">${esc(t.side)}</div>
      <div><span>Contract</span><b>${esc(t.option_symbol)}</b><small>${esc(t.setup_name || '')}</small></div>
      <div><span>Status</span><b>${esc(t.status)}</b></div>
      <div><span>Opened</span><b>${esc(opened)}</b></div>
      <div><span>Entry / Exit</span><b>${money(t.entry_option_price)} / ${money(t.exit_option_price)}</b></div>
      <div><span>P&amp;L</span><b class="${tone(pnl)}">${pnl == null ? 'OPEN' : money(pnl)}</b></div>
    </article>`;
  }).join('');
}

function groupedEvents(events){
  const groups=[];
  for(const event of events){
    const type=String(event.event_type||'EVENT').toUpperCase();
    const message=String(event.message||'');
    const stamp=event.created_at?new Date(event.created_at):null;
    const previous=groups[groups.length-1];
    const closeInTime=previous && stamp && previous.latest && Math.abs(previous.latest-stamp)<=120000;
    if(previous && previous.type===type && previous.message===message && closeInTime){
      previous.count+=1; previous.earliest=stamp || previous.earliest;
    }else{
      groups.push({type,message,count:1,latest:stamp,earliest:stamp});
    }
  }
  return groups;
}

function updateEvents(events){
  const list = $('eventList');
  if(!events.length){ list.innerHTML='<div class="empty">No engine events yet.</div>'; return; }
  list.innerHTML = groupedEvents(events).map(e=>{
    const time=e.latest?dateTime(e.latest):'—';
    const count=e.count>1?`<em>${e.count} repeats grouped</em>`:'';
    return `<article class="event-row"><i class="event-dot ${e.type.toLowerCase()}"></i><time>${esc(time)}</time><span>${esc(e.type)}</span><div><b>${esc(e.message)}</b>${count}</div></article>`;
  }).join('');
}

function freshnessTone(value, healthy, warning){
  if(value == null) return 'warn';
  if(Number(value) <= healthy) return 'good';
  return Number(value) <= warning ? 'warn' : 'bad';
}

function updateHealth(h){
  const auth=h.schwab_auth||{};
  setText('healthEngine',h.engine_status||'—'); setTone('healthEngine',h.engine_status==='LIVE'?'good':(h.engine_status==='ERROR'||h.engine_status==='STALE'?'bad':'warn'));
  setText('healthEngineMeta',h.engine_last_error || `State file ${h.state_file_age_seconds == null ? '—' : h.state_file_age_seconds+'s'} old`);
  setText('healthAuth',auth.label||'—'); setTone('healthAuth',auth.tone==='green'?'good':(auth.tone==='red'?'bad':'warn'));
  setText('healthAuthMeta',auth.detail||'Token lifecycle unavailable');
  setText('moreAuthTitle',auth.label||'AUTH CHECK'); setTone('moreAuthTitle',auth.tone==='green'?'good':(auth.tone==='red'?'bad':'warn'));
  setText('moreAuthDetail',auth.detail||'Token lifecycle unavailable');
  setText('moreAuthAction',auth.action||'Use REAUTHORIZE_SCHWAB.command on the Mac when requested.');
  setText('healthQuote',age(h.qqq_quote_age_ms)); setTone('healthQuote',freshnessTone(h.qqq_quote_age_ms,3000,8000));
  setText('healthStream',age(h.stream_message_age_ms)); setTone('healthStream',freshnessTone(h.stream_message_age_ms,2500,8000));
  setText('healthChart',age(h.chart_update_age_ms)); setTone('healthChart',freshnessTone(h.chart_update_age_ms,5000,15000));
  setText('healthContext',age(h.context_age_ms)); setTone('healthContext',freshnessTone(h.context_age_ms,120000,360000));
  setText('healthRest',h.rest_refresh_duration_ms == null?'—':`${number(h.rest_refresh_duration_ms,0)}ms`); setTone('healthRest',h.rest_refresh_duration_ms == null?'warn':(h.rest_refresh_duration_ms<8000?'good':h.rest_refresh_duration_ms<20000?'warn':'bad'));
  setText('healthLatency',h.decision_latency_ms == null?'—':`${number(h.decision_latency_ms)}ms`); setTone('healthLatency',h.decision_latency_ms == null?'warn':(h.decision_latency_ms<500?'good':h.decision_latency_ms<1200?'warn':'bad'));
  setText('healthCpu',h.average_cpu_percent == null?'—':percent(h.average_cpu_percent,1)); setTone('healthCpu',h.average_cpu_percent == null?'warn':(h.average_cpu_percent<50?'good':h.average_cpu_percent<80?'warn':'bad'));
  setText('healthUptime',duration(h.server_uptime_seconds));
  setText('healthMemory',h.process_max_rss_mb == null?'—':`${number(h.process_max_rss_mb,1)} MB`);
  setText('blockerTitle',h.data_gate_ready?'READY':'BLOCKED'); setTone('blockerTitle',h.data_gate_ready?'good':'bad');
  const blockers=h.data_gate_blockers||[]; $('blockerList').innerHTML=(blockers.length?blockers:['All critical checks pass']).map(x=>`<div>${esc(x)}</div>`).join('');
}

function updateAlert(state, position, auth){
  const engine=state.engine||{}, health=state.health||{}; const alerts=[];
  if(engine.status!=='LIVE') alerts.push(`Engine status: ${engine.status||'UNKNOWN'}`);
  if(!health.ready) alerts.push((health.blockers||[])[0]||'Data gate is blocked');
  if(position && String(engine.last_paper_action||'').includes('BLOCKED')) alerts.push('Position management is blocked. Check the Mac immediately.');
  if(auth && auth.action_required) alerts.push(`${auth.label}: ${auth.action}`);
  const strip=$('alertStrip');
  if(alerts.length){strip.textContent=alerts.join(' · ');strip.classList.remove('hidden')}else{strip.classList.add('hidden')}
}

function draw(items){
  const c=$('chart'),ctx=c.getContext('2d'),dpr=window.devicePixelRatio||1,w=c.clientWidth,h=c.clientHeight;
  if(c.width!==Math.floor(w*dpr)||c.height!==Math.floor(h*dpr)){c.width=Math.floor(w*dpr);c.height=Math.floor(h*dpr)}
  ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);if(items.length<2)return;
  items=items.slice(-120);let lo=Math.min(...items.map(x=>Number(x.l))),hi=Math.max(...items.map(x=>Number(x.h)));let pad=(hi-lo)*.08||.1;lo-=pad;hi+=pad;
  const L=w<500?44:58,R=12,T=15,B=22,cw=w-L-R,ch=h-T-B;ctx.strokeStyle='#1e2b3c';ctx.lineWidth=1;ctx.fillStyle='#73849a';ctx.font='10px system-ui';
  for(let i=0;i<6;i++){let y=T+ch*i/5,price=hi-(hi-lo)*i/5;ctx.beginPath();ctx.moveTo(L,y);ctx.lineTo(w-R,y);ctx.stroke();ctx.fillText('$'+moneyFormatter.format(price),2,y+4)}
  let step=cw/items.length,body=Math.max(1.5,step*.62);items.forEach((x,i)=>{let xx=L+i*step+step/2,yH=T+(hi-x.h)/(hi-lo)*ch,yL=T+(hi-x.l)/(hi-lo)*ch,yO=T+(hi-x.o)/(hi-lo)*ch,yC=T+(hi-x.c)/(hi-lo)*ch,col=x.c>=x.o?'#36d96f':'#ff625b';ctx.strokeStyle=col;ctx.fillStyle=col;ctx.beginPath();ctx.moveTo(xx,yH);ctx.lineTo(xx,yL);ctx.stroke();ctx.fillRect(xx-body/2,Math.min(yO,yC),body,Math.max(1,Math.abs(yC-yO)))});
  let last=items[items.length-1],y=T+(hi-last.c)/(hi-lo)*ch;ctx.strokeStyle='#59b0ff';ctx.setLineDash([5,5]);ctx.beginPath();ctx.moveTo(L,y);ctx.lineTo(w-R,y);ctx.stroke();ctx.setLineDash([]);ctx.fillStyle='#59b0ff';ctx.fillText('$'+moneyFormatter.format(Number(last.c)),Math.max(L,w-62),y-5);
}

async function notify(title, body){
  if(Notification.permission!=='granted') return;
  try{ const reg=await navigator.serviceWorker.ready; await reg.showNotification(title,{body,icon:'/icon.svg',badge:'/icon.svg',tag:title+'-'+body,renotify:false}); }
  catch{ new Notification(title,{body}); }
}
function maybeNotify(events, health, status, auth){
  if(events.length){
    const newest=events[0]; const fingerprint=`${newest.created_at}|${newest.event_type}|${newest.message}`;
    if(lastEventFingerprint && fingerprint!==lastEventFingerprint){ notify(`LMC ${newest.event_type||'Event'}`,newest.message||'Agent Trader update'); }
    lastEventFingerprint=fingerprint; localStorage.setItem('lmc-last-event',fingerprint);
  }
  if(status==='ERROR') notify('LMC Engine Error','The realtime engine reported an error.');
  if(health && health.ready===false && !sessionStorage.getItem('lmc-health-alerted')){notify('LMC Data Gate Blocked',(health.blockers||[])[0]||'Critical data check failed');sessionStorage.setItem('lmc-health-alerted','1')}
  if(health && health.ready===true) sessionStorage.removeItem('lmc-health-alerted');
  if(auth && auth.action_required && !sessionStorage.getItem('lmc-auth-alerted')){notify(`LMC ${auth.label||'Schwab authorization'}`,auth.action||auth.detail||'Re-authorize Schwab on the Mac.');sessionStorage.setItem('lmc-auth-alerted','1')}
  if(auth && !auth.action_required) sessionStorage.removeItem('lmc-auth-alerted');
}

function switchView(name){
  document.querySelectorAll('.view').forEach(v=>v.classList.toggle('active',v.dataset.view===name));
  document.querySelectorAll('.nav-button').forEach(b=>b.classList.toggle('active',b.dataset.target===name));
  window.scrollTo({top:0,behavior:'instant'});
}
document.querySelectorAll('.nav-button').forEach(b=>b.addEventListener('click',()=>switchView(b.dataset.target)));
$('chartToggle').addEventListener('click',()=>{const wrap=$('chartWrap');wrap.classList.toggle('collapsed');$('chartToggle').textContent=wrap.classList.contains('collapsed')?'Show':'Hide';});
$('enableNotifications').addEventListener('click',async()=>{
  if(!('Notification' in window)){setText('notificationStatus','This browser does not support notifications.');return;}
  const permission=await Notification.requestPermission();
  setText('notificationStatus',permission==='granted'?'Alerts enabled for trade and health events.':'Notification permission was not granted.');
  if(permission==='granted') notify('LMC alerts enabled','This iPhone can now show Agent Trader alerts while the web app is active.');
});
if('Notification' in window && Notification.permission==='granted') setText('notificationStatus','Alerts are enabled.');
if('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(console.error);

const source=new EventSource('/events');
source.onmessage=e=>{try{update(JSON.parse(e.data))}catch(err){console.error(err)}};
source.onerror=()=>{const badge=$('liveBadge');badge.className='pill bad';badge.querySelector('b').textContent='DISCONNECTED';};
fetch('/api/console').then(r=>r.json()).then(update).catch(()=>{});
window.addEventListener('resize',()=>{if(latestPayload) draw(((((latestPayload.state||{}).candles||{}).QQQ||{}).items)||[])});
