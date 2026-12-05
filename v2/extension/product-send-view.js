// Display reconciliation only. No sending, deleting, count edits or navigation.
// Private native dependency: native-refresh.js and docs/gmail-native-refresh.md.
(()=>{
 if(globalThis.GsbSendView)return;
 let sdk,currentThread,currentThreadRoute,connected=false,lastInput=0,attempting=false,timer,automatic=true,manualButton,manualNotice;
 const composers=new Set(),pending=new Map(),contexts=new Map(),diagnostics=[],completedSignals=new Set();
 const waivedDrafts=new Set(),waivedThreadAttempts=new Map();
 const maxAutomaticAttempts=2;
 const valid=s=>typeof s==='string'&&/^[\w-]{1,160}$/.test(s);
 const route=()=>location.pathname+location.hash.replace(/\?compose=.*$/,'');
 const pause=ms=>new Promise(r=>setTimeout(r,ms));
 const bounded=(task,code,ms=12000)=>new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(Error(code)),ms);
  Promise.resolve(task).then(value=>{clearTimeout(timer);resolve(value);},error=>{clearTimeout(timer);reject(error);});
 });
 const tick=()=>{if(timer||!globalThis.document?.body)return;timer=setTimeout(()=>{timer=null;if(!globalThis.document?.body)return;mountButton();void drain();},400);};
 const request=async(type,extra={})=>{const r=await chrome.runtime.sendMessage({type,profileBinding:GsbProductProfile.profileBinding,...extra});if(!r?.ok)throw Error(r?.error||'REFRESH_UNAVAILABLE');return r.value;};
 function diagnostic(code,extra={}){
  const entry={at:new Date().toISOString(),code,...extra};diagnostics.push(entry);if(diagnostics.length>40)diagnostics.shift();
  document.documentElement.dataset.gsbDisplayDiagnostic=JSON.stringify(entry);
 }
 function sidebarCount(){
  const a=document.querySelector('a[href$="#drafts"]');if(!a)return null;
  const badge=a.closest('.aim')?.querySelector('.bsU');
  const text=badge?.textContent||a.getAttribute('aria-label')||'';
  const m=text.match(/[\d,]+/);return m?Number(m[0].replaceAll(',','')):0;
 }
 function rootOf(view){try{return view.getElement?.();}catch{return null;}}
 function inlineBusy(id){return [...composers].some(item=>!item.view.destroyed&&rootOf(item.view)?.isConnected&&item.view.isInlineReplyForm?.()&&item.id!==id&&!rootOf(item.view).closest('.gsb-completed-source,.gsb-deleted-inline-draft'));}
 function busy(id,manual){return inlineBusy(id)||(sdk.Lists?.getSelectedThreadRowViews?.()||[]).length>0||!manual&&Date.now()-lastInput<1000;}
 function connect(value){
  if(connected)return;connected=true;sdk=value;
  request('PRODUCT_GET_UI_PREFERENCES').then(p=>automatic=p.automaticDisplayRefresh!==false).catch(()=>{});
  sdk.Compose?.registerComposeViewHandler?.(view=>{
   const item={view,id:null};composers.add(item);
   const identify=()=>{try{Promise.resolve(view.getCurrentDraftID?.()).then(id=>{item.id=id;tick();}).catch(()=>{});}catch{}};
   identify();view.on('draftSaved',identify);view.on('destroy',()=>{composers.delete(item);tick();});
  });
  sdk.Conversations?.registerThreadViewHandler?.(view=>{
   currentThread=view;currentThreadRoute=route();
   view.on('destroy',()=>{if(currentThread===view)currentThread=null;});tick();
  });
  sdk.Router?.handleAllRoutes?.(()=>tick());
  chrome.runtime.onMessage?.addListener((m,sender)=>{
   if(sender?.id!==chrome.runtime.id||m?.type!=='PRODUCT_SEND_COMPLETED'||m.profileBinding!==GsbProductProfile.profileBinding||!valid(m.draftId)||! /^[a-f0-9]{32}$/.test(m.operationId||''))return;
   if(m.historyWaived===true){
    refreshWaivedDraft(m.draftId);
    if(!draftListRoute())return;
   }
   // The sending page already owns its notice and reconciliation. Other tabs
   // refresh quietly through the same native adapter, preserving live editors.
   if(pending.has(m.draftId)||m.historyWaived!==true&&contexts.has(m.draftId)||completedSignals.has(m.operationId))return;
   completedSignals.add(m.operationId);if(completedSignals.size>128)completedSignals.delete(completedSignals.values().next().value);
   if(m.historyWaived===true){queueCompletion(m.draftId,{draftListOnly:true});return;}
   completed(m.draftId,()=>request('PRODUCT_API',{draftId:m.draftId,method:'GET',path:'/v1/operations/'+m.operationId+'/view-receipt'}));
  });
  for(const name of ['pointerdown','keydown','input','wheel','touchstart'])document.addEventListener(name,e=>{if(e.isTrusted){lastInput=Date.now();tick();}},{capture:true,passive:true});
  new MutationObserver(records=>{if(records.some(r=>!r.target.closest?.('[data-gsb-closed-tray],[data-gsb-refresh-control]')))tick();}).observe(document.body,{childList:true,subtree:true});
  tick();
 }
 function capture(view,id){
  const host=view.isInlineReplyForm?.()?rootOf(view)?.closest('.gA.gt'):globalThis.GsbComposeSession?.session(view)?.originHost;
  const context={view,thread:currentThread,route:route(),at:Date.now(),inline:!!host?.isConnected,host};contexts.set(id,context);
  if(contexts.size>128)contexts.delete(contexts.keys().next().value);
  // First-load metadata failures are retried; collapsed IDs are not required.
  try{context.ready=Promise.resolve(context.thread?.getThreadIDAsync()).then(id=>context.threadId=id).catch(()=>{});}catch{}
  return context;
 }
 const native=(threadId=null,messageId=null)=>bounded(request('PRODUCT_NATIVE_REFRESH',{url:location.href,threadId,messageId}),'REFRESH_TIMEOUT',20000);
 const shown=id=>[...document.querySelectorAll('[data-legacy-message-id]')].some(e=>e.getAttribute('data-legacy-message-id')===id);
 const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
 const listVisible=()=>[...document.querySelectorAll('[role="main"] [role="grid"], [role="main"] .Cp')].some(visible);
 const sentRowShown=id=>[...document.querySelectorAll('[role="main"] [data-legacy-last-message-id], [role="main"] [data-legacy-last-non-draft-message-id]')]
  .some(row=>visible(row)&&(row.getAttribute('data-legacy-last-message-id')===id||row.getAttribute('data-legacy-last-non-draft-message-id')===id));
 function draftListRoute(){
  const hash=location.hash.split('?')[0];
  if(hash==='#drafts')return true;
  if(!hash.startsWith('#search/')||hash.slice(8).includes('/'))return false;
  try{return /^in:drafts?(?:\s|$)/i.test(decodeURIComponent(hash.slice(8).replaceAll('+',' ')));}catch{return false;}
 }
 function emptyDraftSearch(){
  const hash=location.hash.split('?')[0];
  if(!hash.startsWith('#search/'))return false;
  try{if(!/^in:drafts(?:\s|$)/i.test(decodeURIComponent(hash.slice(8).replaceAll('+',' '))))return false;}catch{return false;}
  return [...document.querySelectorAll('[role="main"] [role="row"], [role="main"] tr')].some(row=>visible(row)&&
   /^(検索条件に一致するメールは見つかりませんでした。|No conversations matched your search\.)/.test(row.textContent.trim()));
 }
 function deferred(item,code){item.code=code;diagnostic(code,{attempts:item.attempts});item.onState?.({state:'pending',code,attempts:item.attempts});return false;}
 function refreshWaivedDraft(id){
  if(!valid(id))return;
  globalThis.GsbDraftProtection?.reconcileWaivedDraft?.(id);
  waivedDrafts.add(id);
  if(waivedDrafts.size>128)waivedDrafts.delete(waivedDrafts.values().next().value);
  tick();
 }
 function staleInline(id){
  return [...document.querySelectorAll('[role="main"]')].some(root=>visible(root)&&globalThis.GsbDraftProtection?.hasDeletedInlineEditor?.(id,root));
 }
 async function refreshWaivedThread(){
  const attemptRoute=route(),thread=currentThreadRoute===attemptRoute?currentThread:null;
  if(!thread||thread.destroyed||draftListRoute())return;
  for(const id of waivedDrafts){
   if(!staleInline(id))continue;
   if(busy(id,false)){if(!inlineBusy(id))setTimeout(tick,1000);continue;}
   const key=attemptRoute+' '+id,previous=waivedThreadAttempts.get(key);
   if(previous?.count>=2||previous?.next>Date.now())continue;
   const count=(previous?.count||0)+1;
   waivedThreadAttempts.set(key,{count,next:Date.now()+5000});
   if(waivedThreadAttempts.size>128)waivedThreadAttempts.delete(waivedThreadAttempts.keys().next().value);
   try{
    const threadId=await bounded(thread.getThreadIDAsync(),'THREAD_ID_TIMEOUT',3000);
    if(!valid(threadId)||route()!==attemptRoute||busy(id,false)||!staleInline(id))return;
    const result=await native(threadId);
    diagnostic(result.thread&&result.editorsPreserved&&!staleInline(id)?'WAIVED_THREAD_REFRESHED':result.code,{attempts:count,scope:'waived-thread'});
   }catch{diagnostic('WAIVED_THREAD_REFRESH_FAILED',{attempts:count});}
   if(count<2&&route()===attemptRoute&&staleInline(id))setTimeout(tick,5000);
   return;
  }
 }
 async function reconcile(item,manual=false){
  if(item.running)return false;item.running=true;
  try{
   if(item.draftListOnly){
    if(!draftListRoute()||route()!==item.route){pending.delete(item.id);contexts.delete(item.id);return false;}
    if(busy(item.id,manual))return deferred(item,'USER_BUSY');
    const before=lastInput,result=await native();
    if(result.code!=='REFRESHED'||!result.list||!result.editorsPreserved)return deferred(item,result.code==='REFRESHED'?'LIST_PENDING':result.code);
    const targetPresent=()=>globalThis.GsbDraftProtection?.hasDraftRow?.(item.id);
    const deadline=Date.now()+2500;
    while(route()===item.route&&lastInput===before&&targetPresent()&&Date.now()<deadline)await pause(100);
    if(route()!==item.route||lastInput!==before)return deferred(item,'CONTEXT_CHANGED');
    if(targetPresent())return deferred(item,'DRAFT_ROW_PENDING');
    pending.delete(item.id);contexts.delete(item.id);diagnostic('DRAFT_LIST_REFRESHED',{attempts:item.attempts});return true;
   }
   const context=contexts.get(item.id),attemptRoute=route();if(!context)return deferred(item,'CONTEXT_UNAVAILABLE');
   if(busy(item.id,manual))return deferred(item,inlineBusy(item.id)?'INLINE_EDITOR':'USER_BUSY');
   await bounded(context.ready,'THREAD_ID_TIMEOUT',3000);
   const proof=await bounded(item.readReceipt(),'RECEIPT_TIMEOUT');item.receipt=proof;
   if(!valid(proof.thread_id)||!valid(proof.history_message_id)||!proof.message_ids?.includes(proof.history_message_id))throw Error('RECEIPT_INVALID');
   let target=null,visibleThreadId=null;const thread=currentThreadRoute===attemptRoute?currentThread:null;
   if(thread&&!thread.destroyed){try{const id=await bounded(thread.getThreadIDAsync(),'THREAD_ID_TIMEOUT',3000);visibleThreadId=id;if(id===proof.thread_id)target=id;else if(context.route!==attemptRoute)return deferred(item,'OTHER_CONVERSATION');}catch{return deferred(item,'THREAD_ID_PENDING');}}
   const moved=context.route!==attemptRoute;
   // A different label may legitimately exclude the sent copy. Refresh only
   // its visible list and counts; never navigate to or reload another thread.
   const emptyDrafts=!visibleThreadId&&emptyDraftSearch();
   if(moved&&!target&&!listVisible()&&!emptyDrafts)return deferred(item,'ROUTE_CHANGED');
   if(attemptRoute!==route()||busy(item.id,manual))return deferred(item,'CONTEXT_CHANGED');
   // A floating new mail can complete while an unrelated reply thread stays
   // open on the same route. Never require its sent copy in that thread/list.
   // Manual refresh acknowledges refreshing the visible view, not copy proof.
   const sentList=!manual&&!visibleThreadId&&location.hash.split('?')[0]==='#sent';
   const shared=sentList||emptyDrafts?[]:[...pending.values()].filter(other=>other!==item&&!other.running&&contexts.get(other.id)?.route===attemptRoute);
   const before=lastInput;
   const alreadyShown=!manual&&(emptyDrafts||sentList&&sentRowShown(proof.history_message_id));
   const result=alreadyShown?{code:'REFRESHED',list:true,editorsPreserved:true}:await native(visibleThreadId,!manual&&(target||sentList)?proof.history_message_id:null);
   if(result.code!=='REFRESHED'){item.code=result.code;diagnostic(result.code);item.onState?.({state:'pending',code:result.code});return false;}
   let viewReady=!target||shown(proof.history_message_id),countReady=!!proof.draft_counts&&proof.draft_counts.messagesTotal===proof.draft_counts.threadsTotal&&sidebarCount()===proof.draft_counts.threadsTotal;const began=Date.now();
   while(!manual&&!sentList&&!emptyDrafts&&Date.now()-began<2500&&attemptRoute===route()){
    viewReady=!target||shown(proof.history_message_id);const counts=proof.draft_counts;
    countReady=!!counts&&counts.messagesTotal===counts.threadsTotal&&sidebarCount()===counts.threadsTotal;
    if(viewReady&&countReady)break;if(lastInput!==before)break;await pause(100);
   }
   if(sentList)viewReady=sentRowShown(proof.history_message_id);
   const done=attemptRoute===route()&&viewReady&&(sentList||emptyDrafts||countReady)&&result.list&&result.editorsPreserved;
   // Explicit manual refresh acknowledges a successfully executed native
   // update, even when cached count/message proof cannot be reconciled.
   // This dismisses the notice, not a claim that every displayed value was
   // independently verified. Automatic completion stays receipt-verified.
   const acknowledged=manual&&attemptRoute===route()&&lastInput===before&&result.list&&result.editorsPreserved;
   const scope=sentList?'sent-list':emptyDrafts?'draft-search':!target?(visibleThreadId?'current-view':'current-list'):'source';
   item.code=done?(scope!=='source'?'VERIFIED_CURRENT_VIEW':'VERIFIED'):acknowledged?'MANUAL_REFRESHED':attemptRoute!==route()?'CONTEXT_CHANGED':!viewReady?(sentList?'LIST_PENDING':'THREAD_PENDING'):!proof.draft_counts?'COUNT_PROOF_UNAVAILABLE':'COUNT_PENDING';
   diagnostic(item.code,{attempts:item.attempts,manual,verified:!!done,thread:target?!!viewReady:null,list:result.list,count:countReady,editorsPreserved:result.editorsPreserved,scope});
   item.onState?.({state:done?'complete':acknowledged?'dismissed':'pending',code:item.code,scope,manual});
   if(done||acknowledged){
    pending.delete(item.id);contexts.delete(item.id);if(manual)manualNotice?.hide();
    // Completions already waiting on this route share this successful refresh.
    // Their sent copies may belong to other threads, so dismiss their display
    // notices without claiming that those hidden copies were verified here.
    for(const other of shared){
     if(other.draftListOnly||pending.get(other.id)!==other||other.running||route()!==attemptRoute||lastInput!==before)continue;
     try{const receipt=await bounded(other.readReceipt(),'RECEIPT_TIMEOUT');if(!valid(receipt.thread_id)||!valid(receipt.history_message_id)||!receipt.message_ids?.includes(receipt.history_message_id))continue;
      if(pending.get(other.id)!==other||other.running||route()!==attemptRoute||lastInput!==before)continue;
      pending.delete(other.id);contexts.delete(other.id);other.code='SHARED_REFRESHED';diagnostic(other.code,{manual,verified:false,scope:'current-view'});other.onState?.({state:'dismissed',code:other.code,manual,scope:'current-view'});
     }catch{}
    }
   }return !!(done||acknowledged);
  }catch(error){item.code=/^[A-Z_]{1,50}$/.test(error.message)?error.message:'REFRESH_FAILED';diagnostic(item.code);item.onState?.({state:'pending',code:item.code});return false;}
  finally{item.running=false;}
 }
 async function drain(){
  if(attempting||!sdk)return;attempting=true;
  try{await refreshWaivedThread();if(!automatic)return;for(const item of pending.values()){
   if(Date.now()-item.at>120000||item.attempts>=maxAutomaticAttempts){if(!item.paused){item.paused=true;const reason=item.code;diagnostic('AUTO_REFRESH_PAUSED',{attempts:item.attempts,reason});item.onState?.({state:'pending',code:'AUTO_REFRESH_PAUSED',reason,attempts:item.attempts});}continue;}
   if(item.next>Date.now())continue;
   if(busy(item.id,false)){const code=inlineBusy(item.id)?'INLINE_EDITOR':'USER_BUSY';if(item.code!==code)deferred(item,code);continue;}
   item.next=Date.now()+5000;item.attempts++;await reconcile(item);
  }}finally{attempting=false;if(automatic&&[...pending.values()].some(i=>!i.paused))setTimeout(tick,1000);}
 }
 function queueCompletion(id,{readReceipt,onState,draftListOnly=false}){
  // The source tab may have closed after durable acceptance. Its in-memory
  // view cannot survive that boundary. Recover only the current list or the
  // exact thread proven by the server receipt; never invent an origin view.
  if(!contexts.has(id))contexts.set(id,{route:null,ready:Promise.resolve(),recovered:true});
  const item={id,readReceipt,onState,draftListOnly,route:route(),at:Date.now(),next:0,attempts:0};pending.set(id,item);
  if(pending.size>32){const old=pending.keys().next().value;pending.delete(old);contexts.delete(old);}
  onState?.({state:'pending',code:automatic?'QUEUED':'AUTO_DISABLED'});tick();return ()=>pending.get(id)!==item?Promise.resolve(true):manualRefresh();
 }
 function completed(id,readReceipt,onState){return queueCompletion(id,{readReceipt,onState});}
 async function manualRefresh(){
  if(attempting)return false;attempting=true;
  try{
   const items=[...pending.values()];
   if(busy(null,true)){diagnostic('EDITOR_OR_SELECTION_BUSY');return false;}
   const attemptRoute=route(),before=lastInput;let result;
   // SDK thread registration and Gmail's hidden list model can lag behind the
   // toolbar on first load. Reacquire the current view for each bounded retry.
   for(let attempt=0;attempt<3;attempt++){
    if(route()!==attemptRoute||lastInput!==before||busy(null,true))return false;
    let id=null;if(currentThreadRoute===attemptRoute&&currentThread&&!currentThread.destroyed)id=await bounded(currentThread.getThreadIDAsync(),'THREAD_ID_TIMEOUT',3000);
    result=await native(id,null);if(result.code!=='LIST_UNAVAILABLE')break;
    if(attempt<2)await pause(250);
   }
   const done=result.code==='REFRESHED'&&route()===attemptRoute&&lastInput===before&&result.editorsPreserved!==false;
   diagnostic(done?'MANUAL_REFRESHED':result.code,{manual:true,verified:false});
   if(done){
    // A manual button requests Gmail's refresh, not a comparison against
    // delivery receipts or cached counts. These are already-sent notices.
    for(const item of items){if(pending.get(item.id)!==item)continue;pending.delete(item.id);contexts.delete(item.id);item.onState?.({state:'dismissed',code:'MANUAL_REFRESHED',manual:true,scope:'current-view'});}
    manualNotice?.hide();
   }else for(const item of items){if(pending.get(item.id)===item)item.onState?.({state:'pending',code:result.code});}
   return done;
  }catch{diagnostic('REFRESH_FAILED');return false;}finally{attempting=false;}
 }
 function mountButton(){
  const support=[...document.querySelectorAll('[role="button"][aria-label="サポート"],[role="button"][aria-label="Support"],[role="button"][aria-label="Help"]')].find(e=>e.getBoundingClientRect().width>0);if(!support)return;
  const anchor=support.parentElement?.matches('[data-tooltip]')?support.parentElement:support;
  if(manualButton?.isConnected){if(manualButton.nextElementSibling!==anchor)anchor.before(manualButton);manualButton.style.color=getComputedStyle(support).color;return;}
  manualButton=document.createElement('button');manualButton.type='button';manualButton.dataset.gsbRefreshControl='true';
  manualButton.title='現在の表示を更新';manualButton.setAttribute('aria-label',manualButton.title);
  manualButton.style.cssText='position:relative;display:inline-flex;align-items:center;justify-content:center;vertical-align:middle;flex-shrink:0;width:40px;height:40px;margin:0 4px 0 0;padding:8px;border:0;border-radius:50%;background:transparent;cursor:pointer';manualButton.style.color=getComputedStyle(support).color;
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('width','24');svg.setAttribute('height','24');svg.setAttribute('fill','currentColor');svg.setAttribute('aria-hidden','true');
  const path=document.createElementNS(svg.namespaceURI,'path');path.setAttribute('d','M17.65 6.35A7.95 7.95 0 0 0 12 4a8 8 0 1 0 7.93 9h-2.02A6 6 0 1 1 12 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4z');svg.append(path);manualButton.append(svg);
  if(!document.querySelector('[data-gsb-refresh-style]')){const style=document.createElement('style');style.dataset.gsbRefreshStyle='true';style.textContent='@keyframes gsb-refresh-spin{to{transform:rotate(360deg)}}[data-gsb-refresh-control]:hover{background:color-mix(in srgb,currentColor 10%,transparent)!important}[data-gsb-refresh-control]:focus-visible{outline:2px solid currentColor;outline-offset:-2px}[data-gsb-refresh-control][aria-busy="true"] svg{animation:gsb-refresh-spin 1s linear infinite}';document.head.append(style);}
  for(const name of ['mousedown','pointerdown'])manualButton.addEventListener(name,e=>e.stopPropagation());
  manualButton.onclick=async e=>{e?.stopPropagation();const button=manualButton;button.disabled=true;button.setAttribute('aria-busy','true');let done=false;try{done=await manualRefresh();}finally{button.disabled=false;button.removeAttribute('aria-busy');}
   if(!manualNotice?.box.isConnected)manualNotice=globalThis.GsbNotices?.create();
   manualNotice?.show(done?'Gmailの表示を更新しました。':'表示更新を完了できません。メールの選択・メニューを解除し、編集中の返信があれば保存して閉じてから再試行してください。改善しない場合は、作成中のメールを保存してGmailを再読み込みしてください。',{kind:done?'success':'warning',autoClose:done?5000:0});
  };anchor.before(manualButton);
 }
 async function reopen(id,readVersion){
  // A native close can recreate the inline reply before our async item.id
  // resolves. Read each live candidate's actual ID before opening a duplicate.
   const identify=async view=>{
    const key=globalThis.GsbRecipientRecovery?.draftKey(view);
    if(key)return key;
    return bounded(Promise.resolve().then(()=>view.getCurrentDraftID()),'REOPEN_ID_PENDING',1000).catch(()=>undefined);
   };
  const context=contexts.get(id),waitInline=context?.inline&&context.host?.isConnected&&context.route===route(),waitingSince=Date.now();
  do{
  const candidates=[...composers].filter(item=>!item.view.destroyed&&rootOf(item.view)?.isConnected&&(!waitInline||item.view.isInlineReplyForm?.()&&context.host.contains(rootOf(item.view))));
   const identified=await Promise.all(candidates.map(async item=>
    ({item,id:await identify(item.view)})));
   for(const {item,id:currentId} of identified){
    if(currentId!==id||item.view.destroyed||!rootOf(item.view)?.isConnected)continue;
   item.id=id;
   item.view.getBodyElement?.()?.focus();return item.view;
  }
   if(!waitInline){
    if(identified.some(({item,id:currentId})=>currentId===undefined&&!item.view.destroyed&&rootOf(item.view)?.isConnected))throw Error('REOPEN_ID_PENDING');
    break;
   }
  if(context.route!==route()||!context.host.isConnected)throw Error('REOPEN_CONTEXT_CHANGED');
  await pause(50);
  }while(Date.now()-waitingSince<8000);
  // Do not open a second native editor while Gmail is still restoring the
  // original inline slot. That would create another popOut/back cycle.
  if(waitInline)throw Error('REOPEN_INLINE_PENDING');
   if(!sdk?.Compose?.openDraftByMessageID)throw Error('REOPEN_UNAVAILABLE');
  const version=await readVersion();if(!valid(version.message_id))throw Error('REOPEN_UNAVAILABLE');
  const view=await sdk.Compose.openDraftByMessageID(version.message_id);
   if(await identify(view)!==id)throw Error('REOPEN_ID_MISMATCH');return view;
 }
 globalThis.GsbSendView=Object.freeze({connect,capture,completed,reopen,manualRefresh,refreshWaivedDraft,diagnostics:()=>diagnostics.map(x=>({...x}))});
})();
