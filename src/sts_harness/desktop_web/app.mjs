import {count,duration,ratio,status,cardName,cardType,cardCost,cardFacts,capabilities,outcome,freshEntries,KINDS,INTENTS} from './ui_model.mjs';

const $=id=>document.getElementById(id);
const fragment=new URLSearchParams(location.hash.slice(1));
const supplied=fragment.get('access');
if(supplied) sessionStorage.setItem('spire-access',supplied);
const access=supplied || sessionStorage.getItem('spire-access') || '';
history.replaceState(null,'',location.pathname);
let current=null,cursor=0,runKey=null,pending=false,online=false,ledger=[],observationHash=null,toastTimer;
const scroll=$('scrollArea');
const text=(id,value)=>{$(id).textContent=String(value??'—');};
function el(tag,className,value){const node=document.createElement(tag);if(className)node.className=className;if(value!==undefined)node.textContent=String(value);return node;}
function toast(message){text('toast',message);$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>{$('toast').hidden=true;},4500);}
function scrollBottom(){scroll.scrollTop=scroll.scrollHeight;$('newMessages').hidden=true;}
function nearBottom(){return scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<90;}
function controls(){
  const caps=capabilities(current),allowed=online&&!pending;
  $('newRun').disabled=!allowed||!caps.start;
  $('heroStart').disabled=!allowed||!caps.start;
  $('confirmStart').disabled=!allowed||!caps.start;
  $('sendMessage').disabled=!allowed||!caps.chat||!$('messageInput').value.trim();
  $('stopRun').disabled=!allowed||!caps.stop;
  $('togglePlay').disabled=!allowed||!(caps.pause||caps.resume);
  const playing=!!current?.ready&&!current.paused;
  const live=current?.runtime_mode==='steam_live';
  $('togglePlay').classList.toggle('pause',playing);
  text('playIcon',playing?'Ⅱ':'▷');text('playLabel',playing?'暂停':live?'模型接管':'继续冒险');
  text('stopRun',live?'交还手动':'结束本局');
  document.querySelector('.mode-tag').textContent=live?'Steam · 正常存档':'人机协作';
  for(const b of document.querySelectorAll('[data-suggestion]'))b.disabled=!caps.chat||!online;
}

async function api(path,{body,timeout=8000}={}){
  const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),timeout);
  try{
    const response=await fetch(path,{method:body?'POST':'GET',cache:'no-store',signal:abort.signal,
      headers:{'X-Spire-Token':access,...(body?{'Content-Type':'application/json'}:{})},
      ...(body?{body:JSON.stringify(body)}:{})});
    const data=await response.json();if(!response.ok)throw new Error(data.error||`请求失败 ${response.status}`);
    return data;
  }finally{clearTimeout(timer);}
}
async function command(action,payload={}){
  if(pending||!current||!online)return false;
  pending=true;controls();
  try{
    await api('/api/command',{body:{instance_id:current.instance_id,run_key:current.run_key,
      request_id:crypto.randomUUID(),action,payload}});
    // Do not retry mutations after a lost acknowledgement; polling resolves state.
    await refresh();return true;
  }catch(error){toast(error.message==='Failed to fetch'?'操作响应未收到，请先核对当前状态，再决定是否重试。':error.message);return false;}
  finally{pending=false;controls();}
}

function messageNode(entry){
  if(entry.kind==='action'){
    const node=el('div',`action-receipt${entry.verified?'':' invalid'}`);
    node.append(el('span','receipt-icon',entry.verified?'✓':'!'),el('span','',entry.text),el('span','receipt-status',entry.verified?'执行已确认':'未验证'));
    return node;
  }
  if(['notice','error'].includes(entry.kind))return el('div',`notice-row ${entry.kind==='error'?'error':''}`,entry.text);
  if(entry.kind==='result'){
    const node=el('article','result-card'),result=entry.result||{};
    node.append(el('h3','',outcome(result.outcome)),el('p','',entry.text));
    if(result.error&&result.error!=='OPERATOR_STOPPED')node.append(el('p','',result.error));
    if(result.guard_unchanged===true)node.append(el('p','','正常存档未改变。'));
    return node;
  }
  const node=el('article',`message ${entry.kind}`),heading=el('div','message-heading');
  if(entry.kind==='assistant')heading.append(el('span','avatar','D'));
  heading.append(el('span','',entry.kind==='user'?'Master':'DeepSeek'));
  if(entry.kind==='assistant')heading.append(el('span','message-kind',entry.mode==='chat'?'讨论':'决策建议'));
  heading.append(el('time','',entry.time));
  node.append(heading,el('div','message-body',entry.text));
  if(entry.kind==='assistant')node.append(el('div','message-foot',`${duration(entry.wall_ms/1000)} · ${count(entry.usage?.total)} tokens`));
  return node;
}
function renderEntries(entries){
  if(!entries.length)return;
  const stick=nearBottom(),chunk=document.createDocumentFragment();
  for(const entry of entries){ledger.push(entry);chunk.append(messageNode(entry));}
  $('messages').append(chunk);
  while(ledger.length>2000){ledger.shift();$('messages').firstElementChild?.remove();}
  $('emptyState').hidden=ledger.length>0;
  if(stick)scrollBottom();else $('newMessages').hidden=false;
  if($('auditDialog').open)renderAudit();
}
function empty(container,message){$(container).replaceChildren(el('p','quiet-empty',message));}
function renderCards(cards,container,compact=false){
  if(!cards.length){empty(container,container==='hand'?'当前没有手牌。':'开始新局后查看完整牌组。');return;}
  const chunk=document.createDocumentFragment();
  for(const card of cards){
    if(compact){
      const row=el('div','deck-row'),main=el('div','deck-main');
      main.append(el('strong','',cardName(card)),el('small','',cardFacts(card)));
      row.append(el('span','deck-cost',cardCost(card)),main,el('span','deck-type',cardType(card)));chunk.append(row);
    }else{
      const row=el('article',`hand-card ${String(card.type||'').toLowerCase()}`);
      row.append(el('span','card-cost',cardCost(card)),el('h4','card-name',cardName(card)),
        el('p','card-facts',cardFacts(card)),el('div','card-type',cardType(card)));chunk.append(row);
    }
  }
  $(container).replaceChildren(chunk);
}
function renderIntel(obs){
  if(!obs)return;
  const run=obs.run||{},combat=obs.combat||{},player=combat.player||{};
  text('roomKind',KINDS[obs.decision_kind]||obs.decision_kind);
  text('actValue',count(run.act));text('floorValue',count(run.floor));text('turnValue',count(combat.turn));
  text('hpValue',count(run.current_hp));text('maxHpValue',count(run.max_hp));
  const hpRatio=ratio(run.current_hp,run.max_hp);$('hpFill').style.width=`${hpRatio}%`;
  $('hpBar').setAttribute('aria-valuenow',String(Math.round(hpRatio)));
  text('goldValue',count(run.gold));text('energyValue',count(player.energy));text('blockValue',count(player.block));
  const enemies=combat.monsters||[],hand=combat.hand||[],deck=run.deck||[],relics=run.relics||[];
  text('enemyCount',enemies.length?`${enemies.length} 个敌人`:'');text('handCount',hand.length?`${hand.length} 张`:'');
  text('deckCount',deck.length);text('relicCount',relics.length);
  if(enemies.length){
    const chunk=document.createDocumentFragment();
    for(const monster of enemies){
      const node=el('article','enemy'),top=el('div','enemy-top');
      top.append(el('span','enemy-name',monster.name||monster.monster_id||'敌人'),el('span','enemy-intent',INTENTS[monster.intent]||monster.intent||'未知意图'));
      node.append(top,el('div','enemy-hp',`HP ${count(monster.current_hp)} / ${count(monster.max_hp)}`));chunk.append(node);
    }$('enemies').replaceChildren(chunk);
  }else empty('enemies',obs.decision_kind==='combat'?'当前没有可见敌人。':`当前是${KINDS[obs.decision_kind]||'非战斗界面'}，可以和模型讨论下一步。`);
  renderCards(hand,'hand');renderCards(deck,'deck',true);
  if(relics.length){
    const chunk=document.createDocumentFragment();
    for(const relic of relics){const row=el('article','relic-row'),body=el('div');
      body.append(el('strong','',relic.name||relic.relic_id||'遗物'));
      if(relic.description)body.append(el('p','',relic.description));
      if(Number.isFinite(relic.counter)&&relic.counter>=0)body.append(el('p','',`计数 ${relic.counter}`));
      row.append(el('span','relic-glyph','✧'),body);chunk.append(row);
    }$('relics').replaceChildren(chunk);
  }else empty('relics','冒险中获得的遗物将保存在这里。');
}
function clearIntel(){
  for(const id of ['actValue','floorValue','turnValue','hpValue','maxHpValue','goldValue','energyValue','blockValue','deckCount','relicCount'])text(id,'—');
  text('roomKind','等待新局');text('handCount','');text('enemyCount','');$('hpFill').style.width='0%';
  empty('enemies','这里将显示敌人的下一步。');empty('hand','进入战斗后，手牌会出现在这里。');
  empty('deck','开始新局后查看完整牌组。');empty('relics','冒险中获得的遗物将保存在这里。');
}
function renderState(data){
  if(data.run_key!==runKey){runKey=data.run_key;ledger=[];observationHash=null;$('messages').replaceChildren();clearIntel();}
  current=data;
  const [label,style]=status(data);$('stateBadge').className=`status-pill ${style}`;text('stateLabel',label);
  text('elapsed',data.active||data.result?duration(data.elapsed_seconds):'—');
  text('phaseText',data.phase);text('requestTime',data.request_seconds===null?'':duration(data.request_seconds));
  $('thinkingLine').classList.toggle('busy',data.busy);
  text('controlNote',data.status==='pausing'?'旧计划不会执行':data.ready?(data.paused?'暂停中 · 可以安心讨论':'自动进行 · 随时可以暂停'):data.active?'正在准备游戏':data.result?'本局已结束':'游戏尚未开始');
  $('controlDot').classList.toggle('live',data.ready&&!data.paused);
  const tokens=data.usage?.tokens||{};
  text('usageCalls',`${count(data.model_calls)} 次调用`);text('totalTokens',count(tokens.total));
  text('inputTokens',count(tokens.input));text('outputTokens',count(tokens.output));text('cacheTokens',count(tokens.cache_read));text('reasonTokens',count(tokens.reasoning));text('nativeActions',count(data.native_actions));
  $('historyNotice').hidden=!data.history_truncated;
  if(data.observation&&data.observation.observation_hash!==observationHash){observationHash=data.observation.observation_hash;renderIntel(data.observation);}
  renderEntries(data.entries);controls();
}
function renderAudit(){
  text('runPath',current?.run_path||'尚未开始新局');$('copyPath').disabled=!current?.run_path;
  const rows=ledger.filter(e=>['action','notice','error','result'].includes(e.kind));
  if(!rows.length){empty('auditList','开始冒险后，这里会列出实际执行的动作与运行结果。');return;}
  const chunk=document.createDocumentFragment();
  for(const row of rows){const node=el('div','audit-row');node.append(el('time','',row.time),el('div','',`${row.kind==='action'?(row.verified?'✓ ':'! '):''}${row.text}`));chunk.append(node);}
  $('auditList').replaceChildren(chunk);
}
async function refresh(){
  const data=await api(`/api/state?after=${cursor}`);online=true;$('connectionBanner').hidden=true;
  text('connectionLabel','本地工作区已连接');$('connectionDot').className='';
  if(current&&data.revision<current.revision)return;
  renderState({...data,entries:freshEntries(data.entries,cursor)});cursor=Math.max(cursor,data.cursor);
}
async function poll(){
  try{await refresh();}
  catch(error){online=false;controls();$('connectionBanner').hidden=false;
    text('connectionBanner',access?'与本地工作区的连接已中断，正在重新连接。操作不会自动重试。':'窗口授权缺失，请通过 start_gui.ps1 重新打开应用。');
    text('connectionLabel','连接中断');
  }
  setTimeout(poll,online?700:1800);
}

function openNewRun(){
  text('newRunError',current?.runtime_mode==='steam_live'?'当前连接 Steam 游戏，请在游戏内开始或继续冒险。':current?.active?'本局仍在进行。新局设置会在结束本局后可用。':'');
  if(current){$('characterInput').value=current.character_id??'IRONCLAD';$('ascensionInput').value=current.ascension??0;$('seedInput').value=current.seed;$('callsInput').value=current.limits.model_calls;
    $('actionsInput').value=current.limits.native_actions;$('timeInput').value=Math.max(1,Math.round(current.limits.seconds/60));}
  controls();$('newRunDialog').showModal();
}
for(const id of ['newRun','heroStart','navSettings'])$(id).addEventListener('click',openNewRun);
$('navChat').addEventListener('click',()=>$('messageInput').focus());
$('navAudit').addEventListener('click',()=>{renderAudit();$('auditDialog').showModal();});
for(const button of document.querySelectorAll('[data-close]'))button.addEventListener('click',()=>$(button.dataset.close).close());
$('newRunForm').addEventListener('submit',async event=>{
  event.preventDefault();if(!$('newRunForm').reportValidity())return;
  const payload={character_id:$('characterInput').value,ascension:Number($('ascensionInput').value),seed:$('seedInput').value.trim(),limits:{model_calls:Number($('callsInput').value),native_actions:Number($('actionsInput').value),seconds:Number($('timeInput').value)*60}};
  if(await command('start',payload))$('newRunDialog').close();
});
$('chatForm').addEventListener('submit',async event=>{
  event.preventDefault();const message=$('messageInput').value.trim();if(!message||!capabilities(current).chat)return;
  if(new TextEncoder().encode(message).length>8192){toast('消息过长，请控制在 8192 字节内。');return;}
  if(await command('chat',{message})){
    if($('messageInput').value.trim()===message){$('messageInput').value='';$('messageInput').style.height='';}
    controls();
  }
});
$('messageInput').addEventListener('input',()=>{controls();const node=$('messageInput');node.style.height='auto';node.style.height=`${Math.min(150,node.scrollHeight)}px`;});
$('messageInput').addEventListener('keydown',event=>{if(event.ctrlKey&&event.key==='Enter'){event.preventDefault();$('chatForm').requestSubmit();}});
for(const b of document.querySelectorAll('[data-suggestion]'))b.addEventListener('click',()=>{$('messageInput').value=b.dataset.suggestion;$('messageInput').dispatchEvent(new Event('input'));$('messageInput').focus();});
$('togglePlay').addEventListener('click',()=>command(current?.paused?'resume':'pause'));
$('stopRun').addEventListener('click',()=>command('stop'));
$('newMessages').addEventListener('click',scrollBottom);scroll.addEventListener('scroll',()=>{if(nearBottom())$('newMessages').hidden=true;});
function selectTab(name){for(const button of document.querySelectorAll('[data-tab]')){const selected=button.dataset.tab===name;button.setAttribute('aria-selected',String(selected));button.tabIndex=selected?0:-1;$(button.getAttribute('aria-controls')).hidden=!selected;}}
for(const button of document.querySelectorAll('[data-tab]')){
  button.addEventListener('click',()=>selectTab(button.dataset.tab));
  button.addEventListener('keydown',event=>{if(!['ArrowLeft','ArrowRight'].includes(event.key))return;event.preventDefault();const tabs=[...document.querySelectorAll('[data-tab]')];const target=tabs[(tabs.indexOf(button)+(event.key==='ArrowRight'?1:2))%3];selectTab(target.dataset.tab);target.focus();});
}
$('copyPath').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(current.run_path);toast('记录路径已复制。');}catch{toast('复制未成功，可以直接选中记录路径手动复制。');}});
clearIntel();selectTab('battle');poll();
