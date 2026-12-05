// Visual protection only. Sending identities come from SDK draft IDs, never subjects/body.
(()=>{
 const states=new Map(),rows=new Set(),composes=new Set(),closingViews=new WeakSet(),visuals=new Map(),viewVisuals=new WeakMap();let sdkRef,connected=false;
 const routeHosts=new Set(),finishedVisuals=new Set(),deletedInlineEditors=new Set();
 const failureActions=new Map();
 const waivedInlineDrafts=new Set(),waivedDismissed=new Set();
 function dismissWaivedInline(editor,id){
  const item=[...composes].find(item=>item.el===editor&&item.view.isInlineReplyForm?.()&&!item.view.destroyed);
  if(!item||typeof item.view.discard!=='function'||waivedDismissed.has(id))return;
  waivedDismissed.add(id);
  if(waivedDismissed.size>128)waivedDismissed.delete(waivedDismissed.values().next().value);
  queueMicrotask(()=>{
   const current=editor.querySelector('input[name="draft"]')?.value?.replace(/^#/,'').replace(/^msg-a:/,'');
   if(current!==id||!editor.isConnected||item.view.destroyed||states.get(id)!=='done')return;
   closingViews.add(item.view);
   paint(item);
   try{item.view.discard();}catch{closingViews.delete(item.view);paint(item);}
  });
 }
 // Gmail rebuilds native forms before SDK registration/async ID resolution.
 // Match only an exact native draft key against already authenticated SDK IDs.
 // This is a presentation hint, never authority for send/delete/acceptance.
 function paintRoutes(){
  if(!globalThis.document?.body)return;
  const next=new Set(),deleted=new Set();
  for(const field of document.querySelectorAll('.gA.gt input[name="draft"]')){
   if(field.closest('[contenteditable=true]'))continue;
   const value=field.value||'';
   const key=value.match(/^#msg-a:([\w-]{1,160})$/)?.[1]||value.match(/^#?(?:msg-a:)?(r-?\d{1,30})$/)?.[1];
   if(!key)continue;
   const mode=states.get(key);
   if(mode==='done'){
    const editor=field.closest('.inboxsdk__compose_inlineReply');
    if(editor){
     deleted.add(editor);editor.classList.add('gsb-deleted-inline-draft');
     if(waivedInlineDrafts.has(key))dismissWaivedInline(editor,key);
    }
   }
   if(!key||finishedVisuals.has(key)||!['sending','drive-confirmation','done'].includes(mode))continue;
   const host=field.closest('.gA.gt');if(!host)continue;next.add(host);
   if(!host.classList.contains('gsb-reply-route-hidden'))host.classList.add('gsb-reply-route-hidden');
  }
  for(const host of routeHosts)if(!next.has(host))host.classList.remove('gsb-reply-route-hidden');
  routeHosts.clear();for(const host of next)routeHosts.add(host);
  for(const editor of deletedInlineEditors)if(!deleted.has(editor))editor.classList.remove('gsb-deleted-inline-draft');
  deletedInlineEditors.clear();for(const editor of deleted)deletedInlineEditors.add(editor);
 }
 function finishVisual(id){visuals.get(id)?.release();finishedVisuals.add(id);paintRoutes();}
 function beginVisual(view,id){
  const previous=viewVisuals.get(view);
  if(previous){if(valid(id)){previous.id=id;visuals.set(id,previous);}return previous;}
  const root=view.getElement(),inline=!!view.isInlineReplyForm?.(),host=inline?root.closest('.gA.gt'):globalThis.GsbComposeSession?.session(view)?.originHost;
  if(!host||host===root||!host.isConnected)return null;
  // Native session linkage, never subject/body guesses, identifies the source
  // slot of a manually popped-out reply. Hide the popup during preparation too.
  const existing=valid(id)&&visuals.get(id);
  if(existing){if(existing.host===host&&host.isConnected)return existing;existing.release();}
  const surface=inline?null:root.closest('.AD')||root;
  const surfaceStyles=surface&&['opacity','pointer-events'].map(name=>[name,surface.style.getPropertyValue(name),surface.style.getPropertyPriority(name)]);
  if(surface){surface.style.setProperty('opacity','0','important');surface.style.setProperty('pointer-events','none','important');}
  const heldFrames=[];
  for(const dialog of document.querySelectorAll('[role="dialog"].inboxsdk__compose')){
   const frame=dialog.closest('.AD');if(!frame||frame===surface||host.contains(frame)||heldFrames.some(item=>item.frame===frame))continue;
   const rect=frame.getBoundingClientRect();if(!rect.width||!rect.height)continue;
   const props=['--gsb-held-left','--gsb-held-top','--gsb-held-width','--gsb-held-height'];
   const saved=props.map(name=>[name,frame.style.getPropertyValue(name),frame.style.getPropertyPriority(name)]);
   for(const [name,value] of props.map((name,i)=>[name,[rect.left,rect.top,rect.width,rect.height][i]+'px']))frame.style.setProperty(name,value);
   frame.classList.add('gsb-compose-position-held');heldFrames.push({frame,saved});
  }
  const releaseFrames=()=>{for(const {frame,saved} of heldFrames){frame.classList.remove('gsb-compose-position-held');for(const [name,value,priority] of saved)frame.style.setProperty(name,value,priority);}};
  const old={position:host.style.position,minHeight:host.style.minHeight,height:host.style.height,overflow:host.style.overflow};
  const height=Math.ceil(host.getBoundingClientRect().height);
  const mask=document.createElement('div');mask.dataset.gsbReplyTransition=valid(id)?id:'pending';mask.setAttribute('aria-hidden','true');
  mask.style.cssText='position:absolute;inset:0;z-index:1001;background:transparent;pointer-events:none';
  if(getComputedStyle(host).position==='static')host.style.position='relative';
  host.style.minHeight=height+'px';host.style.height=height+'px';host.style.overflow='hidden';host.classList.add('gsb-reply-transition');host.append(mask);
  // The host survives native popOut/close; conceal replacement forms before
  // SDK registration and asynchronous identity checks can finish. The native
  // form stays available to Gmail/SDK layout checks; opacity hides the whole
  // reply slot without a visible mask or changing its layout.
  const events=['pointerdown','mousedown','click','keydown','beforeinput','paste','cut','drop'];
  const block=e=>{if(e.isTrusted){e.preventDefault();e.stopImmediatePropagation();}};
  for(const name of events)host.addEventListener(name,block,true);
  let released=false;const token={id:valid(id)?id:null,host,release(){if(released)return;released=true;releaseFrames();if(surface)for(const [name,value,priority] of surfaceStyles)surface.style.setProperty(name,value,priority);for(const name of events)host.removeEventListener(name,block,true);mask.remove();host.classList.remove('gsb-reply-transition');host.style.position=old.position;host.style.minHeight=old.minHeight;host.style.height=old.height;host.style.overflow=old.overflow;if(visuals.get(token.id)===token)visuals.delete(token.id);viewVisuals.delete(view);}};
  viewVisuals.set(view,token);if(token.id)visuals.set(token.id,token);return token;
 }
 const valid=id=>typeof id==='string'&&/^[\w-]{1,160}$/.test(id);
 const busy=mode=>mode==='sending'||mode==='drive-confirmation';
 const blocked=mode=>busy(mode)||mode==='review'||mode==='done';
 const label=mode=>mode==='review'?'要確認・送信結果を確認してください':mode==='done'?'送信済み・一覧を更新中':mode==='drive-confirmation'?'共有確認中':'送信中';
 async function openReview(id){
  const r=await chrome.runtime.sendMessage({type:'PRODUCT_OPEN_DELIVERY_REVIEW',profileBinding:globalThis.GsbProductProfile?.profileBinding,draftId:id});
  if(!r?.ok)throw Error('DELIVERY_REVIEW_UNAVAILABLE');
 }
 function finishReply(item){
  if(item.cleanupAttempted||item.kind!=='compose'||!item.view.isInlineReplyForm?.())return;
  item.cleanupAttempted=true;
  Promise.resolve().then(()=>item.view.getCurrentDraftID()).then(current=>{
   // Only dismiss a stale inline editor after the authenticated operation
   // reports source DELETED, with that exact draft still in this editor.
   if(states.get(item.id)!=='done'||!composes.has(item)||item.view.destroyed||!item.el.isConnected)return;
   if(current!==item.id){item.cleanupFailed=true;item.el.dataset.gsbReplyCleanup='identity-unconfirmed';return;}
   // The server has already deleted this exact source. Hide only its stale
   // editor; never simulate native Discard (which shows Undo and may delete).
   item.el.dataset.gsbReplyCleanup='dismissed';item.el.classList.add('gsb-completed-source');
  }).catch(()=>{item.cleanupFailed=true;item.el.dataset.gsbReplyCleanup='failed';}).finally(()=>{closingViews.delete(item.view);if(composes.has(item))paint(item);});
 }
 function paint(item){
  const mode=states.get(item.id),deletedRow=item.kind==='row'&&item.exclusive&&mode==='done';
  if(item.kind==='row')item.el.classList.toggle('gsb-completed-source',deletedRow);
  const on=!deletedRow&&blocked(mode)&&item.exclusive&&!closingViews.has(item.view);
  // A recreated matching inline can arrive without a linked popup session.
  // Once its real draft ID is known, use the same transparent slot protection.
  if(on&&busy(mode)&&item.kind==='compose'&&item.view.isInlineReplyForm?.())beginVisual(item.view,item.id);
  if(!on){if(item.mask){item.mask.remove();item.mask=null;item.el.classList.remove('gsb-draft-protected');item.el.removeAttribute('data-gsb-draft-protection');if(!item.wasInert)item.el.removeAttribute('inert');if(item.wasDisabled===null)item.el.removeAttribute('aria-disabled');else item.el.setAttribute('aria-disabled',item.wasDisabled);}return;}
  if(!item.mask){
   item.wasInert=item.el.hasAttribute('inert');item.wasDisabled=item.el.getAttribute('aria-disabled');item.el.setAttribute('inert','');item.el.setAttribute('aria-disabled','true');item.el.classList.add('gsb-draft-protected');
   const mask=document.createElement('div'),icon=document.createElement('span'),text=document.createElement('span'),review=document.createElement('button');
   const buttons=document.createElement('div'),retry=document.createElement('button'),keep=document.createElement('button');
   review.type='button';review.textContent='管理画面で対応';review.dataset.gsbReviewAction='true';
   review.addEventListener('click',async e=>{e.stopPropagation();review.disabled=true;try{await openReview(item.id);}catch{item.text.textContent='管理画面を開けません。もう一度お試しください。';}finally{review.disabled=false;}});
   for(const [button,action,caption] of [[retry,'retry','再試行'],[keep,'keep','下書きに戻す']]){
    button.type='button';button.textContent=caption;
    button.addEventListener('click',async e=>{
     e.stopPropagation();retry.disabled=keep.disabled=true;
     try{await failureActions.get(item.id)?.run(action);}
     catch(error){text.textContent=error.message;}
     finally{retry.disabled=keep.disabled=false;}
    });
   }
   buttons.append(review,retry,keep);
   mask.dataset.gsbDraftMask='true';mask.setAttribute('role','group');mask.append(icon,text,buttons);item.mask=mask;item.icon=icon;item.text=text;item.buttons=buttons;item.review=review;item.retry=retry;item.keep=keep;
   const parent=item.el.tagName==='TR'?(item.el.cells?.[0]||item.el):item.el;parent.append(mask);
  }
  const action=failureActions.get(item.id),actionable=mode==='review'&&!!action;
  item.review.hidden=mode!=='review'||actionable;item.retry.hidden=!actionable;item.keep.hidden=!actionable||action.cleanup;
  item.retry.textContent=action?.cleanup?'下書きの片付けを再試行':'再試行';
  if(mode==='review'&&!item.wasInert){item.el.removeAttribute('inert');if(item.wasDisabled===null)item.el.removeAttribute('aria-disabled');else item.el.setAttribute('aria-disabled',item.wasDisabled);}
  else{item.el.setAttribute('inert','');item.el.setAttribute('aria-disabled','true');}
  item.mask.dataset.state=mode;item.icon.className=busy(mode)?'gsb-draft-spinner':'';item.icon.textContent=mode==='review'?'!':mode==='done'?'✓':'';item.text.textContent=mode==='done'&&item.kind==='compose'?(item.cleanupFailed?'送信済みです。画面を更新してください':'送信済み・返信欄を片付けています'):label(mode);item.el.setAttribute('data-gsb-draft-protection',mode);
  if(actionable)item.text.textContent=action.cleanup?'送信済み・下書きの片付け未確認':'送信完了を確認できませんでした。再試行すると重複する場合があります。';
  if(mode==='done')finishReply(item);
 }
 function watch(view,kind){
  const el=view.getElement?.();if(!el||el===document.body||el===document.documentElement)return;
  const item={view,el,id:null,kind,exclusive:kind==='compose',mask:null};const collection=kind==='row'?rows:composes;collection.add(item);
  el.classList.remove('gsb-completed-source');
  let identityObserver;
  if(kind==='compose'){
   identityObserver=new MutationObserver(()=>{
    if(!el.classList.contains('gsb-completed-source'))return;
    Promise.resolve(view.getCurrentDraftID?.()).then(id=>{if(id&&id!==item.id){el.classList.remove('gsb-completed-source');item.id=id;item.cleanupAttempted=false;paint(item);}}).catch(()=>{});
   });identityObserver.observe(el,{childList:true,subtree:true,attributes:true,attributeFilter:['value','data-draft-id','data-message-id']});
  }
  if(kind==='compose')view.on?.('draftSaved',()=>{Promise.resolve(view.getCurrentDraftID?.()).then(id=>{
   if(id&&id!==item.id){el.classList.remove('gsb-completed-source');item.id=id;item.cleanupAttempted=false;paint(item);}
  }).catch(()=>{});});
  const block=e=>{if(item.mask&&!(states.get(item.id)==='review'&&(item.buttons?.contains(e.target)||e.type==='keydown'&&['Tab','Escape'].includes(e.key)))){e.preventDefault();e.stopImmediatePropagation();}};
  for(const type of ['click','dblclick','pointerdown','mousedown','keydown','beforeinput','paste','cut','drop','contextmenu'])el.addEventListener(type,block,true);
  const release=()=>{identityObserver?.disconnect();collection.delete(item);item.exclusive=false;paint(item);el.classList.remove('gsb-completed-source');for(const type of ['click','dblclick','pointerdown','mousedown','keydown','beforeinput','paste','cut','drop','contextmenu'])el.removeEventListener(type,block,true);};view.on?.('destroy',release);
  Promise.resolve(kind==='row'?view.getDraftID?.():view.getCurrentDraftID?.()??view.getDraftID?.()).then(id=>{
   if(!collection.has(item)||view.destroyed||!valid(id))return;item.id=id;
   if(kind==='row')item.exclusive=view.getVisibleMessageCount?.()===0&&view.getVisibleDraftCount?.()===1;
   paint(item);
  }).catch(()=>{});
  if(kind==='compose')paintRoutes();
 }
 // Gmail can repaint a stale standalone draft before InboxSDK assigns the
 // replacement row its draft ID. Match Gmail's explicit standalone marker.
 const draftRowSelector=id=>`tr[role="row"]:has([data-standalone-draft-id="#msg-a:${id}"])`;
 const deletedRows=new Set();
 let deletedRowStyle;
 function markDeletedRow(id,deleted){
  if(deleted===deletedRows.has(id))return;
  if(deleted){deletedRows.add(id);if(deletedRows.size>128)deletedRows.delete(deletedRows.values().next().value);}
  else deletedRows.delete(id);
  if(!deletedRowStyle){deletedRowStyle=document.createElement('style');document.head.append(deletedRowStyle);}
  deletedRowStyle.textContent=deletedRows.size?[...deletedRows].map(draftRowSelector).join(',')+'{display:none!important}':'';
 }
 function set(id,mode){if(!valid(id)||!['sending','drive-confirmation','review','released','done'].includes(mode))return;if(mode==='review')finishVisual(id);if(states.get(id)===mode)return;states.set(id,mode);markDeletedRow(id,mode==='done');if(busy(mode))finishedVisuals.delete(id);paintRoutes();for(const item of [...rows,...composes])if(item.id===id)paint(item);}
 function connect(sdk){
  if(connected)return;connected=true;sdkRef=sdk;
 const style=document.createElement('style');style.textContent='.gsb-completed-source{display:none!important}.gsb-draft-protected{position:relative!important}.gsb-draft-protected [data-gsb-draft-mask]{position:absolute;inset:0;z-index:1000;background:rgba(241,243,244,.86);display:flex;align-items:center;gap:10px;padding:0 14px;color:#3c4043;font:13px Arial;cursor:wait}.gsb-draft-protected [data-state=review]{color:#8a4300;background:rgba(254,247,224,.93);cursor:not-allowed}.gsb-draft-protected [data-gsb-draft-mask]>span:first-child{box-sizing:border-box;width:16px;height:16px;flex-shrink:0;text-align:center}.gsb-draft-spinner{border:2px solid #cdd7d1;border-top-color:#137333;border-radius:50%;animation:gsb-draft-spin .8s linear infinite}@keyframes gsb-draft-spin{to{transform:rotate(360deg)}}';document.head.append(style);
  const routeStyle=document.createElement('style');routeStyle.textContent='.gsb-reply-route-hidden{opacity:0!important;pointer-events:none!important}.gsb-deleted-inline-draft{display:none!important}';document.head.append(routeStyle);
  new MutationObserver(paintRoutes).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['value']});
 const transitionStyle=document.createElement('style');transitionStyle.textContent='.gsb-reply-transition{isolation:isolate;opacity:0!important;pointer-events:none!important}.gsb-compose-position-held{position:fixed!important;left:var(--gsb-held-left)!important;top:var(--gsb-held-top)!important;width:var(--gsb-held-width)!important;height:var(--gsb-held-height)!important;right:auto!important;bottom:auto!important}';document.head.append(transitionStyle);
  sdk.Lists?.registerThreadRowViewHandler?.(view=>watch(view,'row'));
  sdk.Compose?.registerComposeViewHandler?.(view=>watch(view,'compose'));
  const bulkGuard=e=>{
   if([...composes].some(item=>item.el.contains(e.target)))return;
   let selected=[];try{selected=sdkRef.Lists?.getSelectedThreadRowViews?.()||[];}catch{return;}
   if(!selected.some(view=>[...rows].some(item=>item.view===view&&item.mask)))return;
   const button=e.target.closest?.('[role=button],[role=menuitem],button');const text=button&&(button.getAttribute('aria-label')||button.getAttribute('data-tooltip')||button.textContent||'').trim();
   const key=e.type==='keydown'&&['#','Delete','Backspace','e'].includes(e.key)&&!e.ctrlKey&&!e.metaKey&&!e.altKey;
   if(key||e.type==='click'&&/^(削除|破棄|アーカイブ|移動|迷惑|Delete|Discard|Archive|Move to|Report spam)/i.test(text||'')){e.preventDefault();e.stopImmediatePropagation();}
  };document.addEventListener('click',bulkGuard,true);document.addEventListener('keydown',bulkGuard,true);
 }
 chrome.runtime.onMessage?.addListener((m,sender)=>{if(sender?.id===chrome.runtime.id&&m?.type==='PRODUCT_DRAFT_PROTECTION'&&m.profileBinding===globalThis.GsbProductProfile?.profileBinding)set(m.draftId,m.mode);});
 function allowClosing(view,value){if(value)closingViews.add(view);else closingViews.delete(view);for(const item of composes)if(item.view===view)paint(item);}
 function deliveryActions(id,run,{cleanup=false}={}){if(run)failureActions.set(id,{run,cleanup});else failureActions.delete(id);for(const item of [...rows,...composes])if(item.id===id)paint(item);}
 const hasDraftRow=id=>valid(id)&&(!!document.querySelector(draftRowSelector(id))||[...rows].some(item=>item.id===id&&item.exclusive&&item.el.isConnected));
 const hasDeletedInlineEditor=(id,root)=>states.get(id)==='done'&&[...root.querySelectorAll('.inboxsdk__compose_inlineReply input[name="draft"]')]
  .some(field=>field.value?.replace(/^#/,'').replace(/^msg-a:/,'')===id);
 function reconcileWaivedDraft(id){
  if(!valid(id)||states.get(id)!=='done')return;
  waivedInlineDrafts.add(id);
  if(waivedInlineDrafts.size>128)waivedInlineDrafts.delete(waivedInlineDrafts.values().next().value);
  paintRoutes();
 }
 globalThis.GsbDraftProtection=Object.freeze({connect,set,allowClosing,beginVisual,finishVisual,openReview,deliveryActions,hasDraftRow,hasDeletedInlineEditor,reconcileWaivedDraft});
})();
