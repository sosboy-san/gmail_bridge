// Initial Gmail draft-read readiness only. Delivery verifies the latest saved MIME separately.
globalThis.GsbDraftSaveStatus=Object.freeze({
 watch({view,root,fingerprint,readSaved,readVersion=null,onState,onDiagnostic=()=>{}}){
  const win=root.ownerDocument.defaultView;let id=null,revision=0,checkSequence=0,disposed=false,timer,last=fingerprint(),saved=null,savedVersion=null,readyId=null,phase='idle';
  const report=(event,extra={})=>onDiagnostic({event,revision,sequence:checkSequence,...extra});
  const emit=value=>{phase=value;onState(value);report('state',{phase:value});};
  const differences=(a,b)=>{try{const x=JSON.parse(a),y=JSON.parse(b);return [...new Set([...Object.keys(x),...Object.keys(y)])].filter(k=>JSON.stringify(x[k])!==JSON.stringify(y[k]));}catch{return ['content'];}};
  const check=async(retries=0,poll=false)=>{
   if(disposed||!id)return;if(readyId===id){emit('saved');return;}const at=revision,sequence=++checkSequence,signature=fingerprint(),draft=id;emit('saving');report('check-start');
   const stale=()=>{const current=fingerprint();if(disposed||revision!==at||sequence!==checkSequence||id!==draft){report('check-stale',{changed:differences(signature,current),newerCheck:sequence!==checkSequence,closed:disposed});if(!disposed&&sequence===checkSequence&&retries>0){win.clearTimeout(timer);timer=win.setTimeout(()=>check(retries-1,true),200);}return true;}return false;};
   try{
    if(await view.getCurrentDraftID()!==draft){report('id-mismatch');return;}
    if(poll&&readVersion&&savedVersion){const version=await readVersion(draft);if(stale())return;if(version===savedVersion){report('version-pending');win.clearTimeout(timer);timer=win.setTimeout(()=>{if(!disposed&&phase==='saving'&&revision===at)check(3,true);},3000);return;}}
    const result=await readSaved(draft),matches=typeof result==='object'?result.matches:result;
    if(stale())return;
    if(await view.getCurrentDraftID()!==draft){report('id-mismatch');return;}
    if(stale())return;report('compared',{matches});
    if(matches){readyId=draft;saved=last=signature;savedVersion=typeof result==='object'?result.version:null;emit('saved');}else{emit('saving');if(retries>0||readVersion){win.clearTimeout(timer);timer=win.setTimeout(()=>{if(!disposed&&revision===at)check(Math.max(0,retries-1),true);},retries>0?600*(4-retries):10000);}}
   }catch{if(!disposed&&revision===at&&sequence===checkSequence)emit(win.navigator.onLine===false?'offline':'error');}
  };
  const changed=()=>{if(disposed)return;if(readyId===id&&id){emit('saved');return;}const current=fingerprint();if(current===last)return;const changed=differences(last,current);last=current;report('edited',{changed});emit(current===saved?'saved':'saving');win.clearTimeout(timer);if(id&&current!==saved)timer=win.setTimeout(()=>check(3,true),2000);};
  const savedEvent=()=>{if(disposed||readyId===id&&id)return;win.clearTimeout(timer);timer=win.setTimeout(()=>check(3,true),150);};
  const offline=()=>{revision++;emit('offline');};const online=()=>{revision++;if(id)check();else emit(phase==='idle'?'idle':'saving');};
  for(const name of ['input','change'])root.addEventListener(name,changed,true);
  for(const name of ['bodyChanged','subjectChanged','recipientsChanged','fromContactChanged'])view.on(name,changed);
  view.on('draftSaved',savedEvent);win.addEventListener('offline',offline);win.addEventListener('online',online);emit('idle');
  return Object.freeze({identity(value){if(disposed)return;if(id!==value){readyId=null;saved=null;savedVersion=null;revision++;}id=value;check();},retry:check,destroy(){disposed=true;checkSequence++;win.clearTimeout(timer);for(const name of ['input','change'])root.removeEventListener(name,changed,true);win.removeEventListener('offline',offline);win.removeEventListener('online',online);},read:()=>phase});
 }
});
// Hide only Gmail-generated quote containers; never put our controls in the body.
globalThis.GsbReplyQuoteFold=Object.freeze({
 mount(view,root){
  if(!view.isReply?.()||view.isForward?.()||!view.getBodyElement)return null;
  const doc=root.ownerDocument,win=doc.defaultView,button=doc.createElement('button');button.type='button';button.className='gsb-quote-toggle';button.hidden=true;let open=false,disposed=false,heldHost=null,hostMinimum=null;
  const restoreHost=()=>{if(heldHost){heldHost.style.setProperty('min-height',hostMinimum[0],hostMinimum[1]);heldHost=null;hostMinimum=null;}};
  const fit=()=>{const body=view.getBodyElement(),host=body?.closest('.aO7');if(!open||!host||win.getComputedStyle(body).position!=='absolute'){restoreHost();return;}if(heldHost!==host){restoreHost();heldHost=host;hostMinimum=[host.style.getPropertyValue('min-height'),host.style.getPropertyPriority('min-height')];}const height=Math.ceil(body.getBoundingClientRect().height)+'px';if(host.style.getPropertyValue('min-height')!==height)host.style.setProperty('min-height',height);};
  const refresh=()=>{
   if(disposed)return;const body=view.getBodyElement();if(!body||!root.contains(body))return;
   const has=!!body.querySelector('.gmail_quote,.gmail_extra');
   const anchor=body.closest('.aO7')||body;
   if(button.parentElement!==anchor.parentElement||button.previousElementSibling!==anchor)anchor.after(button);
   button.hidden=!has;root.dataset.gsbQuoteManaged=String(has);root.dataset.gsbQuoteFold=open?'open':'closed';
   const text=open?'引用文を折りたたむ':'…';if(button.textContent!==text)button.textContent=text;
   button.setAttribute('aria-label',open?'引用文を折りたたむ':'引用文を表示');button.setAttribute('aria-expanded',String(open));button.title=open?'引用文を折りたたむ':'引用文を表示';fit();
  };
  const nativeExpand=e=>{if(e.target.closest?.('.ajR')){open=true;queueMicrotask(refresh);}};
  root.addEventListener('click',nativeExpand,true);button.addEventListener('click',event=>{event.stopPropagation();open=!open;refresh();});
  const observer=new win.MutationObserver(refresh);observer.observe(root,{childList:true,subtree:true});const resize=typeof win.ResizeObserver==='function'?new win.ResizeObserver(fit):null;const initialBody=view.getBodyElement();if(initialBody)resize?.observe(initialBody);refresh();
  return Object.freeze({collapse(){open=false;refresh();},destroy(){disposed=true;observer.disconnect();resize?.disconnect();restoreHost();root.removeEventListener('click',nativeExpand,true);button.remove();delete root.dataset.gsbQuoteManaged;delete root.dataset.gsbQuoteFold;}});
 }
});
const gsbConfidentialToggle='[role="button"][aria-label="情報保護モードを切り替え"],[role="button"][aria-label="Toggle confidential mode" i]';
const gsbConfidentialOff='button[aria-label="情報保護モードをオフ"],button[aria-label="Disable confidential mode" i],button[aria-label="Turn off confidential mode" i]';
const gsbProtectedDraft=root=>!!root.querySelector(gsbConfidentialOff)||[...root.querySelectorAll(gsbConfidentialToggle)].some(icon=>icon.classList.contains('bvi')||icon.getAttribute('aria-pressed')==='true');
globalThis.GsbStableSendControls=Object.freeze({
 protectedDraft:gsbProtectedDraft,
 mount({view,root,onMode,onReview,onMenu,onFault,onConnect,canChangeMode=()=>true,canPrepareDraft=()=>false,available=true,draftReady=true,checkingAvailability=false}){
  const doc=root.ownerDocument,win=doc.defaultView;
  const natives=Array.from(root.querySelectorAll('[role=button]')).filter(n=>/^(送信|Send)(?:\s|$)/.test(n.getAttribute('aria-label')||n.getAttribute('data-tooltip')||''));
  if(natives.length!==1)throw Error('NATIVE_SEND_LAYOUT_UNSUPPORTED');
  const native=natives[0],group=native.parentElement,host=group.parentElement;
  const protectedDraft=()=>gsbProtectedDraft(root);
  const nativeLayout=()=>group.contains(native)&&(protectedDraft()||!!group.querySelector('[role=button][aria-haspopup=true]'));
  if(!nativeLayout())throw Error('NATIVE_SEND_LAYOUT_UNSUPPORTED');
  let maskedIcon=null,maskedFrom=null,protectionActive=false;
  let enabled=false,failed=false,disposed=false,permitted=available===true,working=false,modeLocked=false,held=false,recovering=false,preferencesPending=false,modeKnown=false,savedDraftReady=draftReady===true,serverOff=false;
  const saved={visibility:group.style.getPropertyValue('visibility'),vp:group.style.getPropertyPriority('visibility'),pointer:group.style.getPropertyValue('pointer-events'),pp:group.style.getPropertyPriority('pointer-events'),inert:group.hasAttribute('inert')};
  const previous=group.previousElementSibling;const marker=previous?.dataset.gsbReserved==='true'?previous:doc.createElement('span');delete marker.dataset.gsbReserved;marker.removeAttribute('aria-hidden');marker.className='gsb-mode-control';marker.hidden=false;
  const toggle=doc.createElement('button');toggle.type='button';toggle.className='gsb-mode-switch';toggle.setAttribute('role','switch');toggle.setAttribute('aria-label','GMBモード');toggle.setAttribute('aria-checked','false');toggle.disabled=false;
  const indicator=doc.createElement('button');indicator.type='button';indicator.className='gsb-communication';indicator.setAttribute('aria-label','GMBの下書き取得準備状態');indicator.setAttribute('aria-expanded','false');
  const icon=doc.createElementNS('http://www.w3.org/2000/svg','svg');icon.classList.add('gsb-bridge-mark');icon.setAttribute('viewBox','0 0 24 24');icon.setAttribute('aria-hidden','true');const card=doc.createElementNS('http://www.w3.org/2000/svg','rect');card.setAttribute('x','2');card.setAttribute('y','4');card.setAttribute('width','20');card.setAttribute('height','16');card.setAttribute('rx','3');const flap=doc.createElementNS('http://www.w3.org/2000/svg','path');flap.setAttribute('d','M3 6L12 13L21 6');icon.append(card,flap);indicator.append(icon);
  const detail=doc.createElement('div');detail.className='bAp b8 UC gsb-communication-detail';detail.hidden=true;detail.setAttribute('role','status');const detailText=doc.createElement('span');detailText.className='vh gsb-communication-text';detail.append(detailText);
  let savePhase='idle',identityIssue=false,materialMode=false,directMode=false,recipientState='ready';
  const hasInput=()=>{
   if(typeof view?.getBodyElement!=='function')return true;
   const body=view.getBodyElement();if(!body)return false;
   // Inspect a detached copy only. Gmail-generated history/signatures and
   // automatic reply recipients are not evidence of a typed reply.
   const copy=body.cloneNode(true);for(const quote of copy.querySelectorAll('.gmail_quote,.gmail_extra,.gmail_attr,.gmail_signature'))quote.remove();
   if(copy.textContent.replace(/[\s\u200b\ufeff]/g,'')||copy.querySelector('img,video,audio,object,table,hr'))return true;
   if(root.querySelector('[aria-label^="添付ファイル "],[aria-label^="Attachment "]'))return true;
   if(!view.isReply?.()&&!view.isForward?.())return !!view.getSubject?.()?.trim()||['getToRecipients','getCcRecipients','getBccRecipients'].some(name=>view[name]?.()?.length);
   return false;
  };
  const renderSaveState=()=>{indicator.hidden=directMode;if(directMode){detail.hidden=true;return;}const shown=!enabled?'off':!hasInput()?'idle':identityIssue?'error':savePhase;indicator.dataset.state=shown;const message=materialMode&&enabled?'送信時に自分宛ての確定原稿を作り、外部サーバーから本来の宛先へ送信します。':({off:'GMBはOFFです。Gmailから通常送信します。',idle:'入力待ちです。入力後にGmailの下書きを取得できるか確認します。',saving:'Gmailの下書きを取得できるか確認中です。',saved:'Gmailの下書きを取得できることを確認済みです。最新内容の確認は送信時に行います。',offline:'オフラインです。接続後に保存状況を確認します。',error:'下書きの保存状況を確認できません。接続を確認するか、再度編集して保存を待ってください。'})[shown];indicator.title=message+' クリックで説明を表示';indicator.setAttribute('aria-description',message);detailText.textContent=message;};renderSaveState();
  indicator.addEventListener('click',e=>{e.stopPropagation();detail.hidden=!detail.hidden;indicator.setAttribute('aria-expanded',String(!detail.hidden));});
  const closeDetail=()=>{detail.hidden=true;indicator.setAttribute('aria-expanded','false');};
  indicator.addEventListener('keydown',e=>{if(e.key==='Escape'){e.preventDefault();closeDetail();}});indicator.addEventListener('blur',closeDetail);
  const track=doc.createElement('span');track.className='gsb-mode-track';track.setAttribute('aria-hidden','true');const label=doc.createElement('span');label.className='gsb-mode-label';label.textContent='GMB OFF';toggle.append(track,label);marker.append(indicator,toggle,detail);
  // Unknown startup availability is not a connection warning. Keep the action
  // hidden until a completed check identifies something the user must resolve.
  let connectionReason=null,stoppedByServer=false;
  const connection=doc.createElement('button');connection.type='button';connection.className='gsb-connection-action';connection.hidden=true;
  connection.addEventListener('click',e=>{e.stopPropagation();onConnect?.();});marker.append(connection);
  const slot=doc.createElement('span');slot.className='gsb-send-slot';host.insertBefore(marker,group);host.insertBefore(slot,group);slot.append(group);
  const split=doc.createElement('span');split.className='gsb-send-split';split.hidden=true;
  const main=doc.createElement('button'),arrow=doc.createElement('button');main.type=arrow.type='button';main.className='gsb-send-main';main.textContent=native.textContent.trim()||'送信';main.setAttribute('aria-label','GMBで送信');arrow.className='gsb-send-arrow';arrow.textContent='▾';arrow.setAttribute('aria-label','GMB送信元を選択');split.append(main,arrow);slot.append(split);const mask=doc.createElement('span');mask.className='gsb-send-hold';mask.hidden=true;mask.setAttribute('role','status');slot.append(mask);
  arrow.setAttribute('aria-haspopup','menu');arrow.setAttribute('aria-expanded','false');
  const tip=doc.createElement('div');tip.className='gsb-send-tooltip';tip.setAttribute('role','tooltip');tip.hidden=true;doc.body.append(tip);let tipTimer;
  const hideTip=()=>{clearTimeout(tipTimer);tip.hidden=true;};
  for(const [button,text] of [[main,'送信 (Ctrl+Enter)'],[arrow,'送信元を選択']]){
   const show=()=>{hideTip();if(button.disabled)return;tipTimer=setTimeout(()=>{if(disposed||button.disabled||arrow.getAttribute('aria-expanded')==='true')return;tip.textContent=text;tip.hidden=false;const r=button.getBoundingClientRect(),t=tip.getBoundingClientRect();tip.style.left=Math.max(8,Math.min(r.left+(r.width-t.width)/2,win.innerWidth-t.width-8))+'px';tip.style.top=Math.max(8,r.top-t.height-8)+'px';},350);};
   button.addEventListener('mouseenter',show);button.addEventListener('focus',show);button.addEventListener('mouseleave',hideTip);button.addEventListener('blur',hideTip);button.addEventListener('pointerdown',hideTip);
  }
  win.addEventListener('scroll',hideTip,true);
  const restoreNative=()=>{group.style.setProperty('visibility',saved.visibility,saved.vp);group.style.setProperty('pointer-events',saved.pointer,saved.pp);if(!saved.inert)group.removeAttribute('inert');};
  const effectiveMode=()=>enabled&&!serverOff&&!checkingAvailability;
  const syncNativeFrom=()=>{
   let row=null;
   if(effectiveMode()&&!protectedDraft()){
    const fields=root.querySelectorAll('input[name="from"]');
    const form=fields.length===1?fields[0].form:null;
    const candidate=form&&root.contains(form)?form.querySelector('tr.bzf.zm'):null;
    const label=candidate?.querySelector('label[for]');
    const chooser=candidate?.querySelector('[role="button"][aria-haspopup][id]');
    if(chooser&&label?.htmlFor===chooser.id)row=candidate;
   }
   if(row===maskedFrom)return;
   maskedFrom?.removeAttribute('data-gsb-native-from-masked');
   maskedFrom=row;
   maskedFrom?.setAttribute('data-gsb-native-from-masked','');
  };
  const renderAccess=()=>{
   marker.hidden=protectionActive||serverOff||checkingAvailability;
   split.hidden=!effectiveMode()||checkingAvailability;
   syncNativeFrom();
   mask.hidden=!held||recovering&&!serverOff;
   const awaitingSavedBridge=checkingAvailability&&enabled;
   if(effectiveMode()||awaitingSavedBridge)group.style.setProperty('visibility','hidden','important');
   else group.style.setProperty('visibility',saved.visibility,saved.vp);
   if(effectiveMode()||awaitingSavedBridge||held||modeLocked||preferencesPending&&!serverOff&&!protectedDraft()){
    group.setAttribute('inert','');group.style.setProperty('pointer-events','none','important');
   }else restoreNative();
  };
  const serviceBlocked=()=>stoppedByServer;
  const connectionStatus=()=>({
   AUTH_REQUIRED:'GMBへのログインが必要',
   AUTH_REFRESH_UNAVAILABLE:'GMBのログインを更新できません',
   AUTH_REFRESH_UNCONFIRMED:'GMBのログインを確認できません',
   SEND_ERROR:'GMBの送信サービスが停止中',
   SENDER_UNAVAILABLE:'利用できる送信元がありません',
   PROFILE_CHANGED:'GMBの接続先が変わりました',
  })[connectionReason]||'GMBに接続できません';
  const renderMode=()=>{
   const waiting=preferencesPending&&!modeKnown, blocked=enabled&&(failed||serviceBlocked()||!!connectionReason&&!permitted);
   const blockedMessage=failed?'GMBを利用できません':connectionStatus();
   label.textContent=waiting?'GMB …':blocked?blockedMessage:enabled?'GMB ON':'GMB OFF';
   icon.dataset.mode=blocked?'failed':enabled?'on':'off';track.style.visibility=waiting?'hidden':'';
   marker.toggleAttribute('data-gsb-unavailable',blocked);split.toggleAttribute('data-gsb-unavailable',blocked);
   toggle.setAttribute('aria-busy',String(waiting));toggle.setAttribute('aria-checked',String(enabled));
   toggle.title=waiting?'GMBモードを確認中':blocked?blockedMessage+'。Gmailから送信する場合はGMBをOFFにしてください。':enabled?'GMB ON：外部アドレスから送信':'GMB OFF：Gmailから送信';
   toggle.setAttribute('aria-description',toggle.title);
  };
  const fail=()=>{if(failed||disposed)return;failed=true;main.disabled=arrow.disabled=true;renderMode();onFault?.();};
  const structure=()=>root.contains(slot)&&group.parentElement===slot&&nativeLayout();
  const match=()=>{if(disposed||!root.isConnected)return;
   // Gmail may move the intact toolbar when changing reply presentation.
   // Reattach our slot around those same native controls, never a guessed one.
   if(!structure()&&root.contains(group)&&nativeLayout()&&!group.contains(slot)){
    const parent=group.parentElement;parent.insertBefore(marker,group);parent.insertBefore(slot,group);slot.append(group);
   }
   if(!structure()){fail();return;}const c=win.getComputedStyle(native),r=native.getBoundingClientRect(),g=group.getBoundingClientRect();for(const k of ['fontFamily','fontSize','fontWeight','lineHeight'])split.style[k]=c[k];split.style.borderRadius=c.borderTopLeftRadius||'18px';if(g.width>r.width)arrow.style.width=(g.width-r.width)+'px';};
  const awaitingRecipient=()=>enabled&&!recovering&&recipientState!=='ready';
  const canSend=()=>!awaitingRecipient()&&(savedDraftReady||recovering||canPrepareDraft());
  const renderReadiness=()=>{const pending=!canSend(),empty=!hasInput();const recipientMessage=serviceBlocked()?'GMB 送信停止':awaitingRecipient()?(recipientState==='pending'?'宛先を確認中':'宛先を入力してください'):null;main.textContent=recipientMessage||(pending?(empty?'入力待ち':identityIssue?'保存未確認':'保存確認中'):native.textContent.trim()||'送信');main.classList.toggle('gsb-save-pending',pending);main.title=recipientMessage||(directMode&&!recovering?(pending?'作成画面を準備しています。':'作成画面の内容で送信します。'):recovering?'送信を再試行、または既存の送信状況を確認します':pending?(empty?'メールを入力してください。入力後に下書きの準備を確認します。':identityIssue?'保存確認ができません。通知の再確認、または保存して閉じるを選んでください。':'Gmailの下書き保存を確認しています。確認後に送信できます。'):savedDraftReady?'送信できます':'送信時にGmailの下書き保存を確認します');main.setAttribute('aria-description',main.title);renderSaveState();};
  let retainSenders=false,smtpBusy=false;
  const busy=(value,{lockMode=false}={})=>{working=!!value;if(working)hideTip();modeLocked=working&&lockMode;main.disabled=serverOff||serviceBlocked()||smtpBusy||working||(held&&!recovering)||failed||(!permitted&&!recovering)||!canSend();renderReadiness();if(smtpBusy){main.title="別のメールを送信中です";main.setAttribute("aria-description",main.title);}arrow.disabled=working||held||failed||(!permitted&&!retainSenders);main.classList.toggle('gsb-sending',working);main.setAttribute('aria-busy',String(working));toggle.disabled=serverOff||held||modeLocked||serviceBlocked()&&!enabled;renderAccess();};
  const availability=(value,reason,options)=>{
   const previouslyEffective=effectiveMode();
   permitted=value===true;
   if(reason!==undefined||permitted)retainSenders=options?.retainSenders===true;
   if(permitted||reason&&reason!=='CHECKING')checkingAvailability=false;
   if(reason==='SEND_DISABLED')serverOff=true;
   else if(permitted||reason==='SEND_ERROR'||reason==='SENDER_UNAVAILABLE')serverOff=false;
   if(reason==='SEND_ERROR')stoppedByServer=true;
   if(permitted||reason==='SEND_DISABLED')stoppedByServer=false;
   if(permitted)connectionReason=null;else if(reason)connectionReason=reason==='CHECKING'?null:reason;
   connection.hidden=serverOff||permitted||!connectionReason;
   connection.textContent=connection.hidden?'':connectionStatus();
   connection.title='GMBの接続設定を開く';
   connection.setAttribute('aria-label',connection.hidden?'':connectionStatus()+'。'+connection.title);
   if(previouslyEffective!==effectiveMode())onMode(effectiveMode(),{availabilityChange:true});
   busy(working,{lockMode:modeLocked});renderMode();syncProtection();
  };
  const mode=(value,{restore=false,protect=false}={})=>{
   if(disposed||value&&protectedDraft()||!protect&&(held||modeLocked))return;
   if(value&&(failed||serviceBlocked())&&!restore)return;
   if(!protect&&enabled!==value&&!canChangeMode(value))return;
   modeKnown=true;if(enabled===value){renderMode();return;}
   // Update the window-local controller before any asynchronous MIME work.
   const previouslyEffective=effectiveMode();enabled=value;
   if(previouslyEffective!==effectiveMode())onMode(effectiveMode());
   else onMode(value,{preferenceOnly:true});
   if(effectiveMode())match();
   toggle.setAttribute('aria-checked',String(enabled));availability(permitted);syncProtection();
  };
  const restoreConfidentialIcon=()=>{
   if(!maskedIcon)return;
   maskedIcon.removeAttribute('data-gsb-confidential-masked');
   maskedIcon=null;
  };
  const syncProtection=()=>{
   const active=protectedDraft();
   if(active!==protectionActive){
    protectionActive=active;marker.hidden=active||serverOff||checkingAvailability;
    if(active){closeDetail();hideTip();if(enabled)mode(false,{protect:true});if(!held)restoreNative();}
   }
   const icon=effectiveMode()&&!active?root.querySelector(gsbConfidentialToggle):null;
   if(icon!==maskedIcon){restoreConfidentialIcon();maskedIcon=icon;}
   if(icon&&!icon.hasAttribute('data-gsb-confidential-masked'))icon.setAttribute('data-gsb-confidential-masked','');
  };
  toggle.addEventListener('click',e=>{e.stopPropagation();if(!serverOff)mode(!enabled);});
  for(const n of ['pointerdown','mousedown','dblclick'])toggle.addEventListener(n,e=>e.stopPropagation());
  main.addEventListener('click',()=>{hideTip();if(effectiveMode()&&!protectedDraft()&&canSend()&&(permitted||recovering)&&!serviceBlocked()&&!failed&&!disposed&&!working&&(!held||recovering))onReview();});arrow.addEventListener('click',()=>{hideTip();if(effectiveMode()&&!protectedDraft()&&permitted&&!failed&&!disposed&&!working&&!held)onMenu();});
  const block=e=>{
   if(e.type==='click'&&split.contains(e.target))return;
   const confidentialControl=e.target.closest?.(gsbConfidentialToggle);
   if(effectiveMode()&&confidentialControl&&root.contains(confidentialControl)){
    e.preventDefault();e.stopImmediatePropagation();return;
   }
   if(e.type==='click'&&!e.isTrusted&&globalThis.GsbRecipientRecovery?.nativeAllowed(view))return;
   if(protectedDraft()&&!held)return;
   if(disposed||serverOff&&!held&&!modeLocked||!effectiveMode()&&!(checkingAvailability&&enabled)&&!held&&!modeLocked&&!preferencesPending)return;
   const key=e.type==='keydown'&&(e.ctrlKey||e.metaKey)&&(e.key==='Enter'||e.keyCode===13);
   const target=e.target.closest?.('[role=button]');
   const nativeClick=e.type==='click'&&(group.contains(e.target)||e.target.closest?.('.Uo')
    ||target&&/^(送信|Send)(?:\s|$)/.test(target.getAttribute('aria-label')||target.getAttribute('data-tooltip')||''));
   if(key||nativeClick){e.preventDefault();e.stopImmediatePropagation();if(effectiveMode()&&!preferencesPending&&canSend()&&(!held||recovering)&&!serviceBlocked()&&!failed&&(permitted||recovering))queueMicrotask(()=>{if(effectiveMode()&&!protectedDraft()&&canSend()&&(permitted||recovering)&&!serviceBlocked()&&!failed&&!disposed&&!working&&(!held||recovering))onReview();});}
  };
  root.addEventListener('click',block,true);root.addEventListener('keydown',block,true);
  const mutation=new win.MutationObserver(records=>{if(records.some(record=>record.type==='childList'))match();syncProtection();if(effectiveMode())syncNativeFrom();});mutation.observe(root,{childList:true,subtree:true,attributes:true,attributeFilter:['aria-label','aria-pressed','class']});
  const resize=typeof win.ResizeObserver==='function'?new win.ResizeObserver(match):null;resize?.observe(group);win.addEventListener('resize',match);match();syncProtection();renderMode();busy(false);
  return Object.freeze({toggle,main,arrow,slot,directMode(){directMode=true;busy(working,{lockMode:modeLocked});},recipientState(value){recipientState=value;busy(working,{lockMode:modeLocked});},materialMode(){materialMode=true;renderSaveState();},readinessIssue(value){identityIssue=value===true;renderReadiness();},saveState(value){if(['idle','saving','saved','offline','error'].includes(value)){savePhase=value;renderReadiness();}},enabled:()=>enabled,healthy:()=>!failed&&!disposed,mode,fail,busy,smtpBusy(value){smtpBusy=!!value;busy(working,{lockMode:modeLocked});},availability,draftReady(value){savedDraftReady=value===true;busy(working,{lockMode:modeLocked});},menu(value){hideTip();arrow.setAttribute('aria-expanded',String(!!value));arrow.textContent=value?'▴':'▾';},recovery(){held=true;recovering=true;mask.hidden=true;main.title='送信を再試行、または既存の送信状況を確認します';busy(working,{lockMode:true});},preferencesLoading(value){preferencesPending=!!value;if(!preferencesPending)modeKnown=true;renderMode();mask.hidden=!held||recovering;if(preferencesPending&&!protectedDraft()){group.setAttribute('inert','');group.style.setProperty('pointer-events','none','important');}else if(!enabled)restoreNative();busy(working,{lockMode:modeLocked});},hold(text='送信結果を確認中'){held=true;mask.textContent=text;mask.hidden=false;main.setAttribute('aria-disabled','true');busy(working,{lockMode:modeLocked});},
   releaseRecovery(){if(!recovering)return;recovering=false;held=false;mask.hidden=true;busy(working,{lockMode:false});},
   color(value){if(!/^#[a-f0-9]{6}$/i.test(value))return;for(const n of [marker,split]){n.style.setProperty('--gsb-bridge-color',value);n.style.setProperty('--gsb-bridge-text',GsbDisplayPreferences.contrastText(value));}},
   protectedDraft,
   destroy(){if(disposed)return;disposed=true;hideTip();tip.remove();mutation.disconnect();resize?.disconnect();win.removeEventListener('resize',match);win.removeEventListener('scroll',hideTip,true);root.removeEventListener('click',block,true);root.removeEventListener('keydown',block,true);restoreConfidentialIcon();maskedFrom?.removeAttribute('data-gsb-native-from-masked');restoreNative();slot.parentElement?.insertBefore(group,slot);slot.remove();marker.remove();}
  });
 }
});
