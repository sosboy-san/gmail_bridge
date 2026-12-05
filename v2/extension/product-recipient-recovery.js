 // Durable recipients and a single, explicitly armed native self-send.
(()=>{
 if(globalThis.GsbRecipientRecovery)return;
 const states=new WeakMap(),viewsByDraft=new Map(),idPattern=/^r-?\d{1,30}$/;
 const request=async(type,id,extra={})=>{const r=await chrome.runtime.sendMessage({type,profileBinding:GsbProductProfile.profileBinding,draftId:id,...extra});if(!r?.ok)throw Error(r?.error||'RECIPIENT_RECOVERY_REQUIRED');return r.value;};
 // Private compatibility boundary: the same field/normalization as the pinned
 // SDK. This is a LOCAL correlation key, never proof of server save readiness.
 const draftKey=view=>{const value=view.getElement?.()?.querySelector('input[name="draft"]')?.value;const id=typeof value==='string'?value.replace(/^#/,'').replace(/^msg-a:/,''):null;return idPattern.test(id||'')?id:null;};
 const recipients=view=>Object.fromEntries(['to','cc','bcc'].map((name,i)=>[name,[view.getToRecipients,view.getCcRecipients,view.getBccRecipients][i].call(view).map(c=>typeof c==='string'?c:c.emailAddress)]));
 const same=(a,b)=>JSON.stringify(Object.fromEntries(['to','cc','bcc'].map(k=>[k,a[k].map(s=>s.toLowerCase())])))===JSON.stringify(Object.fromEntries(['to','cc','bcc'].map(k=>[k,b[k].map(s=>s.toLowerCase())])));
 const live=(view,id)=>!view.destroyed&&view.getElement?.()?.isConnected&&draftKey(view)===id;
 const notify=(s,text,kind='warning')=>{s.notice??=GsbNotices.create();s.notice.show(text,{kind,autoClose:kind==='success'?8000:0});};
 const transition=async(s,phase)=>s.row=await request('PRODUCT_RECIPIENT_TRANSITION',s.row.draftId,{operationId:s.row.operationId,revision:s.row.revision,phase});
 async function assign(view,id,value){
  if(!live(view,id))throw Error('RECIPIENT_RECOVERY_REQUIRED');
  const current=recipients(view);
  for(const [key,setter] of [['to','setToRecipients'],['cc','setCcRecipients'],['bcc','setBccRecipients']]){
   if(JSON.stringify(current[key].map(v=>v.toLowerCase()))!==JSON.stringify(value[key].map(v=>v.toLowerCase())))view[setter](value[key]);
  }
  for(let n=0;n<30;n++){
   if(!live(view,id))throw Error('RECIPIENT_RECOVERY_REQUIRED');
   if(same(recipients(view),value))return;
   await new Promise(resolve=>setTimeout(resolve,50));
  }
  throw Error('RECIPIENT_RECOVERY_REQUIRED');
 }
 async function restore(view){
  const s=states.get(view);if(!s)throw Error('RECIPIENT_RECOVERY_REQUIRED');
  const id=draftKey(view);if(!id||s.row?.draftId!==id)throw Error('RECIPIENT_RECOVERY_REQUIRED');
  s.blocked=true;
  try{
   s.row=await request('PRODUCT_RECIPIENT_LOAD',id);
   if(!s.row)throw Error('RECIPIENT_RECOVERY_REQUIRED');
   if(s.row.phase!=='RESTORED'&&s.row.phase!=='RESTORING')await transition(s,'RESTORING');
   await assign(view,id,s.row.original.recipients);
   if(s.row.phase!=='RESTORED')await transition(s,'RESTORED');
   s.blocked=false;for(const fn of s.listeners)fn(s.row.original.preferences);
   notify(s,'中断した送信の宛先とGMB設定を復元しました。まだ送信していません。','success');
   return s.row;
  }catch(error){
   notify(s,'宛先とGMB設定は保管しています。復元できるまで送信を停止しています。');
   const retry=document.createElement('button');retry.type='button';retry.textContent='元の宛先を復元';retry.onclick=()=>{retry.disabled=true;restore(view).catch(()=>{});};s.notice.actions.append(retry);throw error;
  }
 }
 function attach(view){
  if(states.has(view))return states.get(view);
  const s={blocked:true,row:null,listeners:new Set()};states.set(view,s);
  const root=view.getElement?.(),protect=e=>{if(s.blocked&&e.isTrusted){e.preventDefault();e.stopImmediatePropagation();}};
  for(const name of ['beforeinput','keydown','pointerdown'])root?.addEventListener(name,protect,true);
  view.on('presending',e=>{
   if(s.nativeActive&&!s.nativeSeen&&same(recipients(view),{to:[s.selfAddress],cc:[],bcc:[]})){s.nativeSeen=true;return;}
   if(s.blocked)e.cancel();
  });
  view.on('destroy',()=>{s.closed=true;for(const [id,v]of viewsByDraft)if(v===view)viewsByDraft.delete(id);for(const name of ['beforeinput','keydown','pointerdown'])root?.removeEventListener(name,protect,true);s.notice?.hide();});
  load(view,s);return s;
 }
 function load(view,s){
  s.failed=false;
  s.ready=(async()=>{
   const id=draftKey(view);if(!id){s.blocked=false;return null;}viewsByDraft.set(id,view);
   try{
    try{s.row=await request('PRODUCT_RECIPIENT_LOAD',id);}
    catch(error){
     if(/extension context invalidated/i.test(error.message))throw error;
     await new Promise(resolve=>setTimeout(resolve,300));
     if(s.closed||!live(view,id))throw Error('RECIPIENT_RECOVERY_REQUIRED');
     s.row=await request('PRODUCT_RECIPIENT_LOAD',id);
    }
    if(!s.row||s.row.phase==='RESTORED'){s.blocked=false;return s.row;}
    if(s.row.phase==='DISPATCHED'){
     const tasks=await chrome.runtime.sendMessage({type:'PRODUCT_MATERIAL_LIST',profileBinding:GsbProductProfile.profileBinding});
     if(tasks?.ok&&tasks.value?.find(t=>t.operationId===s.row.operationId)?.status?.state==='CANCELLED')return restore(view);
     notify(s,'自分宛て送信の結果を確認中です。再送せず、送信状況の通知から確認してください。');return s.row;
    }
    return await restore(view);
   }catch(error){s.failed=true;throw Error(/extension context invalidated/i.test(error.message)?'RECIPIENT_CONTEXT_INVALIDATED':'RECIPIENT_RECOVERY_REQUIRED');}
  })();s.ready.catch(()=>{});return s.ready;
 }
 async function prepare(view,preferences,{composeKind}={}){
  const s=attach(view);await s.ready;
  if(s.row&&s.row.phase!=='RESTORED')throw Error('RECIPIENT_RECOVERY_REQUIRED');
  const id=draftKey(view);if(!id||!live(view,id))throw Error('RECIPIENT_RECOVERY_REQUIRED');viewsByDraft.set(id,view);
  s.blocked=true;s.row=null;
  try{
   const snapshot={recipients:recipients(view),preferences:{...preferences},composeKind:composeKind||(view.isForward?.()?'forward':view.isReply?.()?'reply':'new')};
   s.row=await request('PRODUCT_RECIPIENT_PREPARE',id,{snapshot});
   if(!live(view,id)||!same(recipients(view),snapshot.recipients))throw Error('RECIPIENT_RECOVERY_REQUIRED');
   return s.row;
  }catch(error){if(!s.row)s.blocked=false;throw error;}
 }
 async function rewritePrepared(view,s,selfAddress){
  try{await transition(s,'REWRITING');await assign(view,s.row.draftId,{to:[selfAddress],cc:[],bcc:[]});await transition(s,'READY');
   notify(s,'宛先とGMB設定を保管しています。元の宛先へ復元できます。');
   const button=document.createElement('button');button.type='button';button.textContent='元の宛先を復元';button.onclick=()=>{button.disabled=true;restore(view).catch(()=>{});};s.notice.actions.append(button);return s.row;
  }catch(error){notify(s,'宛先の変更を完了できませんでした。元の情報は保管しています。再読み込みすると復元を試みます。');throw error;}
 }
 async function rewrite(view,preferences,options){const s=attach(view);await prepare(view,preferences,options);return rewritePrepared(view,s,GsbProductProfile.gmailMailbox);}
 async function send(view,preferences,options){
  const s=attach(view);await prepare(view,preferences,options);let task,nativeCalled=false;
  try{
   task=await request('PRODUCT_MATERIAL_BEGIN',s.row.draftId);
   await rewritePrepared(view,s,task.status.self_address);s.notice.hide();
   await transition(s,'DISPATCHED');
   await request('PRODUCT_MATERIAL_ARM',s.row.draftId,{operationId:s.row.operationId});
   s.selfAddress=task.status.self_address;s.nativeActive=true;s.nativeSeen=false;
   // A second presending is always cancelled. Native dispatch is never retried,
   // including when its SDK callback or the browser disappears.
   nativeCalled=true;view.send();
   globalThis.GsbMaterialSend?.track({...task,armed:true});return task;
  }catch(error){
   if(!nativeCalled){
    try{if(task)await request('PRODUCT_MATERIAL_CANCEL',s.row.draftId,{operationId:s.row.operationId});await restore(view);}catch{}
   }
   throw error;
  }
 }
 globalThis.GsbRecipientRecovery=Object.freeze({connect:sdk=>sdk.Compose.registerComposeViewHandler(attach),prepare,rewrite,restore,
  send,draftKey,nativeAllowed:view=>states.get(view)?.nativeActive===true,
  capture:recipients,
  async restoreMissing(view,id,expected){
   if(!live(view,id))throw Error('RECIPIENT_RECOVERY_REQUIRED');
   const actual=recipients(view);
   if(same(actual,expected))return false;
   if(['to','cc','bcc'].some(key=>actual[key].some(address=>!expected[key].some(value=>value.toLowerCase()===address.toLowerCase()))))throw Error('RECIPIENT_RECOVERY_REQUIRED');
   await assign(view,id,expected);return true;
  },
  async restoreDraft(id){const v=viewsByDraft.get(id);if(v){states.get(v).nativeActive=false;return restore(v);}return null;},
  recover(view,{retry=false}={}){const s=attach(view);return retry&&s.failed?load(view,s):s.ready;},
  blocked:view=>states.get(view)?.blocked===true,
  onRestored(view,fn){attach(view).listeners.add(fn);}});
})();
