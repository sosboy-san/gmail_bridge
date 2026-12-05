// In-memory preferences before Gmail allocates a saved draft ID. Never a send ID.
(()=>{
 const entries=new WeakMap(),messages=new Set(),movedKeys=new Map(),live=new Map(),staged=new WeakMap(),draftOrigins=new Map();let transfer=null,nativeTransfer=null,observing=false;
 const restoreStaged=items=>{for(const [el,value,priority,pointer,pointerPriority] of items){el.style.setProperty('opacity',value,priority);el.style.setProperty('pointer-events',pointer||'',pointerPriority||'');}};
 function concealTarget(root,pending){
  if(!root||!pending?.conceal||!pending.key||pending.existingDialogs?.has(root))return;
  const key=root.querySelector('input[name="rm"]')?.value.replace(/^#/,'');
  if(key?key!==pending.key:!root.classList.contains('Hd')&&!root.querySelector('.M9'))return;
  // Hide a newly created native compose shell before its ID fields arrive.
  // Opacity retains native layout/initialization; pre-existing dialogs stay alone.
  const surface=root.closest('.AD')||root;if(pending.hidden.has(surface))return;
  pending.hidden.set(surface,[surface,surface.style.getPropertyValue('opacity'),surface.style.getPropertyPriority('opacity'),surface.style.getPropertyValue('pointer-events'),surface.style.getPropertyPriority('pointer-events')]);surface.style.setProperty('opacity','0','important');surface.style.setProperty('pointer-events','none','important');
 }
 const replyKey=view=>{const value=view.getElement?.()?.querySelector('input[name="rm"]')?.value;return typeof value==='string'&&/^[\w:#-]{1,180}$/.test(value)?value.replace(/^#/,''):null;};
 const diagnostic=(phase,direction,entry)=>{document.documentElement.dataset.gsbNativeTransfer=JSON.stringify({phase,direction,explicit:entry?.explicit===true,mode:entry?.value?.bridgeOn??null});};
 function captureNative(event){
  const target=event.target;if(!target?.closest)return;
  const candidates=[];
  for(const [view,record] of live){
   if(view.isInlineReplyForm?.()){
    const button=record.root.querySelector('.M9 > [role=menu]:first-child > .SK > [role=menuitem]:last-child');
    const control=target.closest('[data-tooltip],[aria-label]'),label=control?.getAttribute('data-tooltip')||control?.getAttribute('aria-label');
    const named=record.root.contains(target)&&['返信をポップアウト','Pop-out reply','Pop out reply'].includes(label);
    if(button?.contains(target)||named)candidates.push({view,record,direction:'out',inline:false});
   }else if(target.closest('span.e.eIY6Gd[role="link"]')&&record.entry.originHost?.contains(target)){
    candidates.push({view,record,direction:'back',inline:true});
   }
  }
  if(candidates.length!==1)return;
  const {view,record,direction,inline}=candidates[0],key=replyKey(view)||record.replyKey;
  if(!key){diagnostic('missing-key',direction,record.entry);return;}
  nativeTransfer={source:view,entry:record.entry,key,inline,direction,at:Date.now()};
  diagnostic('intent',direction,record.entry);
 }
 function observeNative(){
  if(observing)return;observing=true;
  diagnostic('connected',null,null);
  // Window capture precedes Gmail's form replacement. Do not cancel or
  // simulate its native action; return links live outside the popup root.
  for(const name of ['pointerdown','mousedown','click'])window.addEventListener(name,captureNative,true);
 }
 const nativeKey=view=>{const value=view.getElement?.()?.querySelector('input[name="composeid"]')?.value;return typeof value==='string'&&/^[\w-]{1,160}$/.test(value)?value:null;};
 const remember=(view,entry)=>{const key=nativeKey(view);if(!key)return;movedKeys.delete(key);movedKeys.set(key,entry);if(movedKeys.size>256)movedKeys.delete(movedKeys.keys().next().value);};
 function session(view){
  if(entries.has(view))return entries.get(view);
  observeNative();
  const root=view.getElement?.(),sourceKey=replyKey(view),intent=nativeTransfer;
  if(transfer&&transfer.source!==view)concealTarget(root,transfer);
  const previous=movedKeys.get(nativeKey(view));
  const matched=intent&&Date.now()-intent.at<2000&&intent.source!==view&&intent.key===sourceKey&&!!view.isInlineReplyForm?.()===intent.inline;
  if(intent&&!matched)diagnostic(sourceKey?'unmatched':'target-missing-key',intent.direction,intent.entry);
  const entry=matched?intent.entry:previous||{value:null,explicit:false,ready:Promise.resolve()};entries.set(view,entry);
  if(view.isInlineReplyForm?.()&&root)entry.originHost=root.closest('.gA.gt')||root.parentElement;
  // Native popup intent may precede SDK registration. Recover its origin only
  // through the exact saved draft ID; reply-target IDs alone are not unique.
  let originRevision=0;
  const identifyOrigin=()=>{
   if(!view.getCurrentDraftID)return;const revision=++originRevision;
   entry.originReady=Promise.resolve().then(()=>view.getCurrentDraftID()).then(id=>{
    if(revision!==originRevision||typeof id!=='string'||! /^[\w-]{1,160}$/.test(id))return;
    let group=draftOrigins.get(id);if(!group){group={hosts:new Set(),waiting:new Set()};draftOrigins.set(id,group);if(draftOrigins.size>128)draftOrigins.delete(draftOrigins.keys().next().value);}
    for(const host of group.hosts)if(!host.isConnected)group.hosts.delete(host);
    if(view.isInlineReplyForm?.()&&entry.originHost?.isConnected)group.hosts.add(entry.originHost);
    else group.waiting.add(entry);
    if(group.hosts.size===1)for(const waiting of group.waiting)if(!waiting.originHost?.isConnected)waiting.originHost=[...group.hosts][0];
   }).catch(()=>{});
  };
  identifyOrigin();view.on?.('draftSaved',identifyOrigin);
  if(root){live.set(view,{root,entry,replyKey:sourceKey});view.on?.('destroy',()=>live.delete(view));}
  if(matched){nativeTransfer=null;remember(view,entry);diagnostic('linked',intent.direction,entry);}
  if(transfer&&transfer.source!==view){const pending=transfer;entry.ready=pending.promise.then(target=>{
   if(target===view&&!entry.explicit){entry.value=pending.entry.value&&{...pending.entry.value};entry.explicit=pending.entry.explicit;}
  }).catch(()=>{});}
  return entry;
 }
 async function move(view,action,{conceal=false}={}){
  if(transfer)throw Error('COMPOSE_TRANSFER_BUSY');
  let resolve,reject;const pending={source:view,entry:session(view),key:replyKey(view),conceal,existingDialogs:new Set(document.querySelectorAll('[role="dialog"]')),hidden:new Map(),promise:new Promise((a,b)=>{resolve=a;reject=b;})};
  // A transfer can end before a target handler is registered.
  pending.promise.catch(()=>{});transfer=pending;let observer,success=false;
  if(conceal){observer=new MutationObserver(records=>{for(const record of records)for(const node of record.addedNodes)if(node.nodeType===1){const root=node.closest('[role="dialog"]');if(root)concealTarget(root,pending);for(const dialog of node.querySelectorAll('[role="dialog"]'))concealTarget(dialog,pending);}});observer.observe(document.body,{childList:true,subtree:true});}
  try{const target=await action();if(!target||target===view)throw Error('COMPOSE_TRANSFER_FAILED');
   const entry=session(target);if(!entry.explicit){entry.value=pending.entry.value&&{...pending.entry.value};entry.explicit=pending.entry.explicit;}
   // Gmail may return to the original inline form/compose key. Keep both keys
   // from this explicit SDK transfer, not a message subject/thread heuristic.
   const targetRoot=target.getElement?.();for(const [el,value] of pending.hidden)if(!targetRoot||el!==targetRoot&&!el.contains(targetRoot)){restoreStaged([value]);pending.hidden.delete(el);}
   remember(view,entry);remember(target,entry);staged.set(target,[...pending.hidden.values()]);success=true;resolve(target);return target;
  }catch(error){reject(error);throw error;}finally{observer?.disconnect();if(!success)restoreStaged(pending.hidden.values());if(transfer===pending)transfer=null;}
 }
 function connect(sdk){observeNative();const seen=new WeakSet();const register=view=>{
  if(seen.has(view))return;seen.add(view);const record={view};messages.add(record);
  view.on('destroy',()=>messages.delete(record));
 };sdk.Conversations?.registerMessageViewHandlerAll?.(register);sdk.Conversations?.registerMessageViewHandler?.(register);}
 const address=c=>(typeof c==='string'?c:c?.emailAddress)?.trim().toLowerCase()||'';
 const unique=items=>[...new Set(items.map(address).filter(Boolean))];
 const nativeRecipients=view=>({to:unique(view.getToRecipients?.()||[]),cc:unique(view.getCcRecipients?.()||[]),bcc:unique(view.getBccRecipients?.()||[])});
 const replyAll=(view,before)=>{
  const root=view.getElement?.();
  const kind=root?.querySelector('[aria-label="返信の種類"] img,[data-tooltip="返信の種類"] img,[aria-label="Type of response"] img');
  return kind?kind.classList.contains('mK'):!!root?.querySelector('.mK')||before.cc.length>0||before.to.length>1;
 };
 function applyReply(view,choice){
  const route=choice?.route;if(!route)return false;
  // Never overwrite an edit made while the source metadata was being read.
  if(JSON.stringify(nativeRecipients(view))!==JSON.stringify(route.before))return false;
  if(JSON.stringify(route.to)!==JSON.stringify(route.before.to))view.setToRecipients?.(route.to);
  if(JSON.stringify(route.cc)!==JSON.stringify(route.before.cc))view.setCcRecipients?.(route.cc);
  return true;
 }
 const replyRouteMatches=(view,{to,cc})=>{
  const current=nativeRecipients(view);
  const same=(actual,wanted)=>actual.length===wanted.length&&wanted.every(address=>actual.includes(address));
  return same(current.to,to)&&same(current.cc,cc);
 };
 async function replyChoice(view,senders,{nativeIncoming=false}={}){
  const trace=(reason,extra={})=>{const root=view.getElement?.();if(root)root.dataset.gsbReplyDecision=JSON.stringify({reason,...extra});};
  if(!view.isReply?.()||view.isForward?.())return null;
  const before=nativeRecipients(view);
  trace('reading-target');
  if(globalThis.GsbMaterialSend){
   const target=await view.getBridgeReplyTargetID?.();
   if(typeof target==='string'&&/^[a-f0-9]{1,40}$/.test(target)){
    const r=await chrome.runtime.sendMessage({type:'PRODUCT_REPLY_SOURCE',profileBinding:GsbProductProfile.profileBinding,messageId:target});
    if(!r?.ok)throw Error('REPLY_SOURCE_UNAVAILABLE');
    if(r.value?.available){
     const meta=r.value,gmail=address(GsbProductProfile.gmailMailbox),from=address(meta.sender);
     const sentAs=senders.find(s=>address(s.address)===from),addresses=new Set([...meta.to,...meta.cc].map(address));
     const matches=senders.filter(s=>addresses.has(address(s.address)));
     const selected=from===gmail?null:sentAs||(matches.length===1&&!addresses.has(gmail)?matches[0]:null);
     trace('authoritative-source',{ownSender:!!sentAs});
     if(nativeIncoming&&!sentAs)return {bridgeOn:!!selected,senderId:selected?.id||null};
     // Hidden response menus contain both icons. Only the active selector's
     // icon identifies reply vs reply-all; existing CC can be a stale route.
     const own=new Set([gmail,...senders.map(s=>address(s.address))]),all=replyAll(view,before);
     const targets=meta.reply_to.length?meta.reply_to:[meta.sender];
     const sentFromUs=!!sentAs||from===gmail;
     let to=unique(sentFromUs?meta.to:all?[...targets,...meta.to]:targets).filter(a=>!own.has(a));
     let cc=all?unique(meta.cc).filter(a=>!own.has(a)&&!to.includes(a)):[];
     // A reply to a message explicitly sent only to its own address is still
     // addressed to that sender. Filtering reply-all participants must not erase it.
     const selfOnly=sentFromUs&&unique(meta.to).length===1&&address(meta.to[0])===from;
     // Repair Gmail's own-sender default and stale material targets. Preserve
     // an explicitly edited, non-default destination on an existing draft.
     if(sentFromUs&&(!nativeIncoming||before.to.length)&&!before.to.some(a=>own.has(a)||a.includes('+gsb-'))){to=before.to;cc=before.cc;}
     const known=new Set([...targets,...meta.to,...meta.cc,...own].map(address));
     if([...before.to,...before.cc].some(a=>!known.has(a)&&!a.includes('+gsb-'))){to=before.to;cc=before.cc;}
     if(selfOnly&&!to.length&&!cc.length&&!before.bcc.length)to=[from];
     return {bridgeOn:!!selected,senderId:selected?.id||null,route:{before,to,cc}};
    }
   }
  }
  const sync=replyKey(view);
  let source=sync&&[...messages].find(r=>{const root=r.view.getElement?.();return root&&[root,...root.querySelectorAll('[data-message-id]')].some(el=>el.getAttribute('data-message-id')?.replace(/^#/,'')===sync);});
  const target=source?null:await view.getBridgeReplyTargetID?.();if(!source&&!target){trace('target-unavailable');return null;}
  trace('finding-source',{messages:messages.size});
  // All-message handlers can run before messageLoad. Do not cache that failure.
  if(!source)for(const r of messages){try{if(await r.view.getMessageIDAsync()===target){source=r;break;}}catch{}}
  if(!source){trace('source-unavailable');return null;}
  trace('reading-recipients');
  const recipients=await source.view.getRecipientsFull();if(!Array.isArray(recipients)){trace('recipients-unavailable');return null;}
  const addresses=new Set(recipients.map(c=>c.emailAddress?.trim().toLowerCase()).filter(Boolean));
  const from=address(source.view.getSender?.());
  const sentAs=senders.find(s=>address(s.address)===from);
  const matches=senders.filter(s=>addresses.has(address(s.address)));
  const gmail=globalThis.GsbProductProfile?.gmailMailbox?.trim().toLowerCase();
  trace('matched',{externalMatches:matches.length,gmailMatch:!!(gmail&&addresses.has(gmail)),registeredCount:senders.length,sourceSenderPresent:!!from,sourceSenderRegistered:!!sentAs,sourceSenderGmail:!!gmail&&from===gmail});
  const selected=from===gmail?null:sentAs||(matches.length===1&&!(gmail&&addresses.has(gmail))?matches[0]:null);
  if(nativeIncoming&&!sentAs)return from?{bridgeOn:!!selected,senderId:selected?.id||null}:null;
  if(!selected)return {bridgeOn:false,senderId:null};
  const own=new Set([gmail,...senders.map(s=>address(s.address))].filter(Boolean));
  let to=before.to.filter(a=>!own.has(a)),cc=before.cc.filter(a=>!own.has(a));
  let selfOnly=false;
  if(nativeIncoming&&sentAs&&before.to.length&&before.to.every(a=>!own.has(a)))return {bridgeOn:true,senderId:selected.id};
  if(sentAs){
   const typed=await source.view.getBridgeRecipients?.();
   if(!Array.isArray(typed)||typed.some(c=>!['to','cc','bcc'].includes(c.type))){trace('sent-recipients-unavailable');return null;}
   // Gmail sees the external From as another person. Use the original To for
   // an own-message reply; preserve reply-all CC only when Gmail selected it.
   const originalTo=unique(typed.filter(c=>c.type==='to'));
   selfOnly=originalTo.length===1&&originalTo[0]===from;
   to=originalTo.filter(a=>!own.has(a));
   if(nativeIncoming?replyAll(view,before):view.getElement?.().querySelector('.mK'))cc=unique(typed.filter(c=>c.type==='cc')).filter(a=>!own.has(a));
  }
  cc=cc.filter(a=>!to.includes(a));
  if(selfOnly&&!to.length&&!cc.length&&!before.bcc.length)to=[from];
  return {bridgeOn:true,senderId:selected.id,route:{before,to,cc}};
 }
 globalThis.GsbComposeSession=Object.freeze({session,move,connect,replyChoice,applyReply,replyRouteMatches,moving:view=>transfer?.source===view,
  reveal(view){const items=staged.get(view);if(items){restoreStaged(items);staged.delete(view);}},
  update(view,value,{explicit=false}={}){const entry=session(view);entry.value={...value};entry.explicit=entry.explicit||explicit;remember(view,entry);}});
})();
