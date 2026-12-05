// Metadata-only durable observer. Never repeats Gmail native sending or SMTP.
export function materialStatus(value,op){
 if(value?.operation_id!==op||typeof value.state!=='string'||! /^[A-Z_]{1,40}$/.test(value.state)||typeof value.self_address!=='string'||! /^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(value.self_address))throw Error('RESPONSE_INVALID');
 return Object.fromEntries(['operation_id','state','material_stage','self_address','message_id','issue','edit_draft'].filter(k=>value[k]===null||typeof value[k]==='string').map(k=>[k,value[k]]));
}
export function materialTasks({chromeAPI,serial,ready,profile,binding,connection,recovery}){
 const prefix='product-material-v1-',wake='gsb-material-',timers=new Map(),terminal=new Set(['COMPLETED','FAILED','UNKNOWN','CANCELLED','REVIEW']);
 const save=async row=>{await chromeAPI.storage.local.set({[prefix+row.operationId]:row});return row;};
 const load=async op=>(await chromeAPI.storage.local.get(prefix+op))[prefix+op];
 async function schedule(op,ms=3000){
  clearTimeout(timers.get(op));await chromeAPI.alarms.create(wake+op,{when:Date.now()+ms});
  const timer=setTimeout(()=>{timers.delete(op);serial(()=>tick(op)).catch(()=>{});},ms);timer?.unref?.();timers.set(op,timer);
 }
 async function tick(op){
  await ready;let row=await load(op);if(!row?.armed||terminal.has(row.status?.state))return;
  const p=await profile();if(row.profileBinding!==binding(p))return;
  try{
   const wire=await connection(p);let status=materialStatus(await wire('GET','/v1/material/'+op),op);
   if(status.operation_id!==op)throw Error('RESPONSE_INVALID');
   if(status.state==='WAITING')status=materialStatus(await wire('POST','/v1/material/'+op+'/advance',{}),op);
   if(status.state==='COMPLETED'&&!['COMPLETED','CLEANUP_INTENT','CLEANUP_UNKNOWN'].includes(status.material_stage))status=materialStatus(await wire('POST','/v1/material/'+op+'/finish',{}),op);
   if(status.operation_id!==op)throw Error('RESPONSE_INVALID');
   row=await save({...row,status,lastError:null});
  }catch(error){
   const code=error?.code||error?.message;
   const needsReview=['MATERIAL_INTERNAL_RECIPIENT','MATERIAL_AMBIGUOUS','MATERIAL_RECIPIENT_MISMATCH','MATERIAL_INVALID','MATERIAL_CHANGED','REPLY_CONTEXT_UNSUPPORTED','MIME_STRUCTURE_UNSUPPORTED','MIME_UNNAMED_PART_UNSUPPORTED'].includes(code);
   row=await save({...row,...(needsReview?{status:{...row.status,state:'REVIEW',issue:code}}:{}),lastError:'MATERIAL_CHECK_UNAVAILABLE'});
  }
  if(!terminal.has(row.status?.state))await schedule(op,Date.now()-row.createdAt<120000?3000:30000);
  else{clearTimeout(timers.get(op));timers.delete(op);await chromeAPI.alarms.clear(wake+op);}
 }
 async function begin(p,id){
  const original=await recovery.load(binding(p),id);
  if(original?.phase!=='SAVED'||!original.original.preferences.bridgeOn)throw Error('RECIPIENT_RECOVERY_REQUIRED');
  const op=original.operationId,previous=await load(op);
  if(previous?.armed)throw Error('QUERY_EXISTING_OPERATION');
  const wire=await connection(p),cap=await wire('GET','/v1/capabilities');
  const selected=cap.sender_bindings?.find(s=>s.id===original.original.preferences.senderId&&s.gmail_mailbox.toLowerCase()===p.gmailMailbox);
  if(!cap.sent_material_send||!cap.send_enabled||!cap.commit_enabled||!selected)throw Error('MATERIAL_UNAVAILABLE');
  let row=previous||{operationId:op,draftId:id,profileBinding:binding(p),createdAt:Date.now(),armed:false};
  await save(row);
  const status=materialStatus(await wire('POST','/v1/material/'+op+'/begin',{sender_id:selected.id,gmail_id:selected.history_account_id,compose_kind:original.original.composeKind,recipients:original.original.recipients}),op);
  if(status.operation_id!==op||status.state!=='WAITING'||status.self_address!==p.gmailMailbox.split('@')[0]+'+gsb-'+op+'@'+p.gmailMailbox.split('@')[1])throw Error('RESPONSE_INVALID');
  return save({...row,status});
 }
 async function route(p,m){
  if(m.type==='PRODUCT_MATERIAL_LIST')return Object.entries(await chromeAPI.storage.local.get(null)).filter(([key,r])=>key.startsWith(prefix)&&r.profileBinding===binding(p)).map(([,r])=>r).slice(-100);
  if(m.type==='PRODUCT_MATERIAL_BEGIN')return begin(p,m.draftId);
  let row=await load(m.operationId);if(!row||row.profileBinding!==binding(p)||row.draftId!==m.draftId)throw Error('QUERY_EXISTING_OPERATION');
  if(m.type==='PRODUCT_MATERIAL_ARM'){
   if(row.armed)throw Error('QUERY_EXISTING_OPERATION');
   const original=await recovery.load(binding(p),m.draftId);
   if(original?.operationId!==m.operationId||original.phase!=='DISPATCHED')throw Error('RECIPIENT_RECOVERY_REQUIRED');
   await schedule(row.operationId);return save({...row,armed:true});
  }
  if(['PRODUCT_MATERIAL_CANCEL','PRODUCT_MATERIAL_REEDIT'].includes(m.type)){
   const wire=await connection(p),status=materialStatus(await wire('POST','/v1/material/'+row.operationId+(m.type==='PRODUCT_MATERIAL_REEDIT'?'/reedit':'/cancel'),{}),row.operationId);
   if(status.state!=='CANCELLED')throw Error('CANCEL_UNCONFIRMED');
   if(status.edit_draft){
    const original=await recovery.load(binding(p),row.draftId);
    if(!original)throw Error('RECIPIENT_RECOVERY_REQUIRED');
    // The new draft's own preferences are persisted before returning to Gmail.
    await recovery.restorePreferences(binding(p),status.edit_draft,original.original.preferences);
   }
   return save({...row,status});
  }
  if(m.type==='PRODUCT_MATERIAL_CHECK'){await tick(row.operationId);return load(row.operationId);}
  throw Error('ROUTE_REJECTED');
 }
 chromeAPI.alarms.onAlarm.addListener(a=>{if(a.name.startsWith(wake))serial(()=>tick(a.name.slice(wake.length))).catch(()=>{});});
 serial(async()=>{await ready;for(const [key,row]of Object.entries(await chromeAPI.storage.local.get(null)))if(key.startsWith(prefix)&&row.armed&&!terminal.has(row.status?.state))await schedule(row.operationId,1000);}).catch(()=>{});
 return {route};
}
