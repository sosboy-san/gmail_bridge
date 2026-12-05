// PRIVATE GMAIL ADAPTER. See docs/gmail-native-refresh.md before changing.
// Self-contained: Chrome serializes this function into the granted MAIN world.
// Only native read/refresh operations; no send, discard, navigation or count edits.
export async function refreshGmailNative(options){
 const result={version:1,code:'UNAVAILABLE',thread:false,list:false,editorsPreserved:true};
 const visible=e=>{if(!e?.isConnected||e.hidden)return false;const r=e.getBoundingClientRect(),s=getComputedStyle(e);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
 const normalize=id=>{try{return /^#thread-f:\d+$/.test(id)?BigInt(id.slice(10)).toString(16):id;}catch{return null;}};
 const sameRoute=()=>location.href===options.url;
 const account=()=>[...document.querySelectorAll('[aria-label]')].some(e=>/Google/.test(e.getAttribute('aria-label'))&&e.getAttribute('aria-label').toLowerCase().includes('('+options.mailbox.toLowerCase()+')'));
 if(location.origin!=='https://mail.google.com'||!sameRoute()||!account()){result.code='CONTEXT_CHANGED';return result;}
 // SDK ThreadView has no public getElement(). Gmail main excludes floating
 // compose dialogs; use that boundary rather than modifying SDK internals.
 const threadRoots=[...document.querySelectorAll('[role="main"]')].filter(visible);
 if(threadRoots.some(root=>[...root.querySelectorAll('[contenteditable="true"]')].some(e=>visible(e)&&!e.closest('.gsb-completed-source')))){
  result.code='INLINE_EDITOR';return result;
 }
 // Gmail parks the closed Drive Picker offscreen with its role and layout
 // intact. Only a dialog that can cover the viewport blocks reconciliation.
 const openOverlay=element=>{
  if(!visible(element))return false;
  const {left,top,right,bottom}=element.getBoundingClientRect();
  return left<innerWidth&&top<innerHeight&&right>0&&bottom>0;
 };
 if([...document.querySelectorAll('[role="dialog"]:not(.inboxsdk__compose):not([data-gsb-dialog]),[role="menu"]:focus-within')].some(openOverlay)){result.code='DIALOG_OPEN';return result;}
 let controller;
 function findController(){
  const toolbars=[...document.querySelectorAll('.inboxsdk__thread_toolbar_parent')].filter(visible);
  if(toolbars.length!==1){result.code='THREAD_TOOLBAR_UNAVAILABLE';return null;}
  const candidates=new Set();
  // Gmail may detach the .iH event map while retaining the toolbar. Its
  // native buttons still reference the same controller. Inspect references
  // only, never execute a listener or select a controller by class name.
  for(const e of [toolbars[0],...toolbars[0].querySelectorAll('*')]){
   const keys=Object.keys(e).filter(k=>k.startsWith('closure_lm'));
   for(const k of keys)for(const event of ['mouseover','click','keydown'])for(const listener of e[k]?.listeners?.[event]||[]){
   let p=listener.handler,seen=new Set();
   for(let i=0;p&&!seen.has(p)&&i<12;i++){
    seen.add(p);
    if(typeof p.reload==='function'&&typeof p.threadId==='string'&&normalize(p.threadId)===options.threadId&&!p.isDisposed?.()){candidates.add(p);break;}
    p=typeof p.getParent==='function'?p.getParent():null;
   }
   }
  }
  if(candidates.size>1){result.code='THREAD_CONTROLLER_AMBIGUOUS';return null;}
  const found=[...candidates][0];
  if(!found)result.code='THREAD_CONTROLLER_UNAVAILABLE';
  return found;
 }
 if(options.threadId){controller=findController();if(!controller)return result;}
 // Sidebar rendering is separate from native list refresh. This optional
 // adapter replays only Gmail's own label-modified presentation callback.
 // No counters are assigned and no mail/label mutation method is invoked.
 function redrawDraftCount(){
  const anchors=[...document.querySelectorAll('a[href$="#drafts"]')].filter(visible);
  if(anchors.length!==1)return 'UNAVAILABLE';const anchor=anchors[0],roots=[];
  for(let e=anchor,depth=0;e&&depth<8;e=e.parentElement,depth++){
   for(const key of Object.keys(e).filter(k=>k.startsWith('closure_lm'))){
    const map=Object.getOwnPropertyDescriptor(e,key)?.value;
    for(const listeners of Object.values(map?.listeners||{}))if(Array.isArray(listeners))for(const entry of listeners)if(entry.handler&&typeof entry.handler==='object')roots.push(entry.handler);
   }
  }
  const seen=new Set(),queue=roots.map(value=>({value,depth:0})),services=new Set();
  while(queue.length&&seen.size<512){
   const {value,depth}=queue.shift();if(seen.has(value)||value===window||value.nodeType||Array.isArray(value))continue;seen.add(value);
   for(let proto=value,level=0;proto&&level<3;proto=Object.getPrototypeOf(proto),level++)for(const descriptor of Object.values(Object.getOwnPropertyDescriptors(proto))){
    if(typeof descriptor.value==='function'&&Function.prototype.toString.call(descriptor.value).includes('onLabelCountUpdate_'))services.add(value);
   }
   if(depth>=4)continue;
   for(const [key,descriptor]of Object.entries(Object.getOwnPropertyDescriptors(value))){const next=descriptor.value;if(!['appContext','settings'].includes(key)&&next&&typeof next==='object'&&!next.nodeType&&!Array.isArray(next))queue.push({value:next,depth:depth+1});}
  }
  if(services.size!==1)return services.size?'AMBIGUOUS':'UNAVAILABLE';
  const service=[...services][0],candidates=[];
  // Follow the native section event subscriptions, not obfuscated class names
  // or method names. Validate the exact callback protocol observed in Gmail.
  for(const section of Object.values(Object.getOwnPropertyDescriptors(service)).map(d=>d.value)){
   const target=section&&typeof section==='object'&&Object.getOwnPropertyDescriptor(section,'eventTarget')?.value;if(!target)continue;
   for(const manager of Object.values(Object.getOwnPropertyDescriptors(target)).map(d=>d.value)){
    const listeners=manager&&typeof manager==='object'&&Object.getOwnPropertyDescriptor(manager,'listeners')?.value;if(!listeners)continue;
    for(const entries of Object.values(listeners))if(Array.isArray(entries))for(const entry of entries){
     const handler=entry.handler;if(!handler||typeof handler!=='object')continue;
     for(const records of Object.values(Object.getOwnPropertyDescriptors(handler)).map(d=>d.value))if(Array.isArray(records))for(const record of records){
      if(!record||typeof record!=='object')continue;const values=Object.values(Object.getOwnPropertyDescriptors(record)).map(d=>d.value);
      const receiver=values.find(v=>v&&typeof v==='object'&&v.element?.contains?.(anchor));
      const callback=values.find(v=>{if(typeof v!=='function')return false;const source=Function.prototype.toString.call(v);return ['a.removed','a.modified','a.WXa','replaceChild'].every(token=>source.includes(token));});
      if(receiver&&callback&&!candidates.some(c=>c.receiver===receiver&&c.callback===callback))candidates.push({receiver,callback});
     }
    }
   }
  }
  if(candidates.length!==1)return candidates.length?'AMBIGUOUS':'UNAVAILABLE';
  const {receiver,callback}=candidates[0],labels=[];
  for(const models of Object.values(Object.getOwnPropertyDescriptors(receiver)).map(d=>d.value))if(Array.isArray(models))for(const model of models){
   if(model&&typeof model.getName==='function'&&typeof model.getId==='function'&&model.getName()==='#^r')labels.push(model);
  }
  const unique=[...new Set(labels)];if(unique.length!==1||unique[0].getId()!=='#^r')return 'UNAVAILABLE';
  if(!sameRoute()||intervened||!anchor.isConnected)return 'CONTEXT_CHANGED';
  callback.call(receiver,{removed:[],modified:[unique[0].getId()],WXa:[]});return 'REDRAWN';
 }
 const focused=document.activeElement,selection=getSelection(),ranges=[];
 if(selection)for(let i=0;i<selection.rangeCount;i++)ranges.push(selection.getRangeAt(i).cloneRange());
 // Retain all external editors by identity. Never reconstruct their content.
 const editors=[...document.querySelectorAll('[contenteditable="true"],textarea,input')].filter(e=>visible(e)&&!threadRoots.some(root=>root.contains(e))).map(e=>({e,text:e.isContentEditable?e.innerHTML:e.value,start:e.selectionStart,end:e.selectionEnd}));
 const scrolls=[...new Set([document.scrollingElement,...document.querySelectorAll('*')])].filter(e=>e&&(e.scrollTop||e.scrollLeft)).map(e=>({e,x:e.scrollLeft,y:e.scrollTop}));
 let intervened=false,refreshCover,surfaceObserver;const hiddenSurfaces=new Map();
 const reveal=()=>{for(const [el,saved] of hiddenSurfaces){for(const [name,value,priority] of saved)el.style.setProperty(name,value,priority);}hiddenSurfaces.clear();refreshCover?.remove();};
 const conceal=()=>{if(intervened||!sameRoute())return;for(const main of [...document.querySelectorAll('[role=main]')].filter(visible))for(const surface of main.querySelectorAll('.iY')){if(!visible(surface)||hiddenSurfaces.has(surface)||[...surface.querySelectorAll('[contenteditable=true]')].some(e=>visible(e)&&!e.closest('.gsb-completed-source')))continue;hiddenSurfaces.set(surface,['opacity','pointer-events'].map(name=>[name,surface.style.getPropertyValue(name),surface.style.getPropertyPriority(name)]));surface.style.setProperty('opacity','0','important');surface.style.setProperty('pointer-events','none','important');}};
 const input=e=>{if(e.isTrusted){intervened=true;reveal();}};
 const events=['pointerdown','keydown','input','wheel','touchstart'];
 for(const name of events)document.addEventListener(name,input,{capture:true,passive:true});
 const restore=()=>{
  if(intervened||!sameRoute())return;
  if(focused?.isConnected&&focused!==document.body)focused.focus({preventScroll:true});
  if(selection&&ranges.every(r=>r.startContainer.isConnected&&r.endContainer.isConnected)){selection.removeAllRanges();for(const r of ranges)selection.addRange(r);}
  for(const {e,start,end} of editors)if(e.isConnected&&typeof start==='number'&&typeof e.setSelectionRange==='function')try{e.setSelectionRange(start,end);}catch{}
  for(const {e,x,y} of scrolls)if(e.isConnected){e.scrollLeft=x;e.scrollTop=y;}
 };
 try{
  if(controller){
   const root=threadRoots[0],rect=root?.getBoundingClientRect(),bar=[...document.querySelectorAll('.inboxsdk__thread_toolbar_parent')].filter(visible);
   const toolbar=bar.length===1?bar[0].getBoundingClientRect():null;
   const left=rect&&Math.max(0,rect.left),right=rect&&Math.min(innerWidth,rect.right),top=rect&&toolbar&&Math.max(0,rect.top,toolbar.bottom),bottom=rect&&Math.min(innerHeight,rect.bottom);
   const bounded=toolbar&&[left,right,top,bottom,toolbar.top,toolbar.bottom].every(Number.isFinite)&&toolbar.top>=0&&toolbar.bottom>0&&right>left&&bottom>top;
   if(bounded){
    refreshCover=document.createElement('div');refreshCover.dataset.gsbConversationRefresh='true';refreshCover.setAttribute('role','status');refreshCover.textContent='会話の表示を更新しています…';
    // Composite the current surface's ancestor colors. Do not flash a white
    // cover on dark themes; the reply itself is hidden with opacity, not paint.
    // The actual conversation surface can be a painted child of main (for
    // example white message paper inside a black surrounding theme).
    const surface=[...root.querySelectorAll('.iY')].find(visible)||root;
    const layers=[];for(let el=surface;el;el=el.parentElement)layers.push(getComputedStyle(el).backgroundColor);
    let rgb=[255,255,255];for(const color of layers.reverse()){
     const values=color.match(/[\d.]+/g)?.map(Number);if(!values||values.length<3)continue;
     const alpha=values.length>3?values[3]:1;rgb=rgb.map((v,i)=>Math.round(values[i]*alpha+v*(1-alpha)));
    }
    refreshCover.style.cssText='position:fixed;z-index:3;box-sizing:border-box;font:13px Arial;padding:10px 16px;pointer-events:none;overflow:hidden;white-space:nowrap';
    refreshCover.style.backgroundColor='rgb('+rgb.join(',')+')';
    const luminance=values=>values.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
    const backgroundLight=luminance(rgb),themeText=getComputedStyle(surface.querySelector('.hP,.gD')||surface).color,textRGB=themeText.match(/[\d.]+/g)?.slice(0,3).map(Number),textLight=textRGB?.length===3?luminance(textRGB):null;
    const contrast=textLight===null?0:(Math.max(textLight,backgroundLight)+.05)/(Math.min(textLight,backgroundLight)+.05);
    refreshCover.style.color=contrast>=4.5?themeText:backgroundLight<.179?'#e8eaed':'#202124';
    Object.assign(refreshCover.style,{left:left+'px',top:top+'px',width:(right-left)+'px',height:Math.min(36,bottom-top)+'px'});document.body.append(refreshCover);
    conceal();surfaceObserver=new MutationObserver(conceal);surfaceObserver.observe(document.body,{childList:true,subtree:true});
   }
  }
  // Standard list refresh also invalidates the list model behind a conversation.
  // It is not evidence of sidebar/count completion; caller verifies separately.
  const allRefresh=[...document.querySelectorAll('[act="20"][role="button"]')],visibleRefresh=allRefresh.filter(visible);
  // Gmail retains a hidden old route's toolbar after a list/thread transition.
  // Prefer the one actually displayed; a sole hidden button is the thread case.
  // A conversation can retain multiple hidden list toolbars (for example
  // Inbox and a label). Refresh those standard read-only list models too;
  // never choose a guessed private list method. Bound the work and require
  // a verified current conversation when no visible list control exists.
  const refresh=visibleRefresh.length===1?visibleRefresh:visibleRefresh.length===0&&controller&&allRefresh.length<=4?allRefresh:allRefresh.length===1?allRefresh:[];
  if(refresh.length){
   // Gmail lazily constructs toolbar buttons on hover/down. Use its ordinary
   // mouse sequence (also used by SDK ListRouteView.refresh), not click alone.
   for(const button of refresh){
    for(const type of ['mouseover','mousedown','mouseup','click','mouseleave','mouseout'])button.dispatchEvent(new MouseEvent(type,{bubbles:true,cancelable:true,view:window}));
    // Gmail's synthetic mousedown focuses its native control even when the
    // caller is our disabled header button (so the prior focus is BODY).
    // Release only that induced focus through Gmail's normal blur handling;
    // never strip native classes or blur a pre-existing user focus here.
    if(button.contains(document.activeElement)&&!button.contains(focused))document.activeElement.blur?.();
   }
   result.list=true;
  }
  if(controller){
   if(!sameRoute()||controller.isDisposed?.()){result.code='CONTEXT_CHANGED';return result;}
   // A first reload may paint the old cached conversation while the native
   // list refresh is still completing. Reacquire the replacement controller
   // and allow one further read under the same cover; never reuse a disposed
   // controller, navigate, or reload after trusted user interaction.
   for(let attempt=0;attempt<2&&!result.thread;attempt++){
    if(attempt){if(intervened||!sameRoute())break;controller=findController();if(!controller)break;}
    controller.reload();
    const began=Date.now();
    while(Date.now()-began<7000&&sameRoute()){
     restore();
     const copy=options.messageId&&[...document.querySelectorAll('[data-legacy-message-id]')].some(e=>e.getAttribute('data-legacy-message-id')===options.messageId);
     if(copy||!options.messageId&&controller.isDisposed?.()){
      // Hidden tabs can suspend animation frames indefinitely. Rendering must
      // never hold a completed read or block the next manual refresh.
      if(!intervened&&document.visibilityState!=='hidden'&&typeof requestAnimationFrame==='function')await new Promise(resolve=>{
       const timer=setTimeout(resolve,250);requestAnimationFrame(()=>requestAnimationFrame(()=>{clearTimeout(timer);resolve();}));
      });
      result.thread=true;break;
     }
     await new Promise(r=>setTimeout(r,100));
    }
   }
  }else if(result.list){
   // List refresh completes asynchronously and can blur an external composer.
   // Verify the actual copy's row, restoring only while the user has not acted.
   const began=Date.now();let found=!options.messageId;
   do{
    restore();
    if(options.messageId)found=[...document.querySelectorAll('[data-legacy-last-message-id],[data-legacy-last-non-draft-message-id]')].some(e=>visible(e)&&(e.getAttribute('data-legacy-last-message-id')===options.messageId||e.getAttribute('data-legacy-last-non-draft-message-id')===options.messageId));
    if(found&&Date.now()-began>=(options.messageId?150:1000))break;
    await new Promise(r=>setTimeout(r,50));
   }while(Date.now()-began<7000&&sameRoute());
   if(!found){result.list=false;result.code='LIST_PENDING';return result;}
  }
  if(!intervened&&sameRoute()){try{result.countView=redrawDraftCount();}catch{result.countView='UNAVAILABLE';}}
  restore();
  result.editorsPreserved=editors.every(({e,text})=>e.isConnected&&(e.isContentEditable?e.innerHTML:e.value)===text);
  result.code=!sameRoute()?'CONTEXT_CHANGED':!result.editorsPreserved?'EDITOR_CHANGED':options.threadId&&!result.thread?'THREAD_PENDING':result.list?'REFRESHED':'LIST_UNAVAILABLE';
  return result;
 }catch{result.code='NATIVE_REFRESH_FAILED';return result;}
 finally{surfaceObserver?.disconnect();reveal();restore();for(const name of events)document.removeEventListener(name,input,true);}
}
