// Durable metadata only. The server already owns the exact prepared MIME.
// No tab, compose object, credentials or message body is retained here.
export function publicOperationStatus(row){
 const fields=['operation_id','job_id','revision','digest','state','source_state','delivery_issue','retry_safe','sent_copy_state','sent_copy_issue','drive_shared','drive_unconfirmed','retry_generation'];
 return Object.fromEntries(fields.filter(k=>['string','number','boolean'].includes(typeof row?.[k])).map(k=>[k,row[k]]));
}
export function acceptedSend({chromeAPI,serial,ready,profile,binding,connection,journalKey,publish,publishCompleted=async()=>{},clock=Date.now,setTimer=setTimeout,clearTimer=clearTimeout}){
 const prefix='gsb-accepted-',timers=new Map(),historyReadAfter=new Map();
 const watchesHistory=row=>row?.closed?.accepted?.state==='REVIEW'&&(row.closed.accepted.historyWatch===true||row.closed.observedStatus?.delivery_issue==='HISTORY_REVIEW');
 const clear=async key=>{if(timers.has(key))clearTimer(timers.get(key));timers.delete(key);await chromeAPI.alarms.clear(prefix+key);};
 const schedule=async(key,at)=>{
  await clear(key);
  await chromeAPI.alarms.create(prefix+key,{when:Math.max(clock()+1,at)});
  const timer=setTimer(()=>{timers.delete(key);serial(()=>deliver(key)).catch(()=>{});},Math.max(0,at-clock()));timer?.unref?.();timers.set(key,timer);
 };
 const head=async profileBinding=>Object.entries(await chromeAPI.storage.local.get(null)).filter(([key,row])=>key.startsWith('product-operation-v1-')&&row?.closed?.profileBinding===profileBinding&&row.closed.accepted?.state==='SUBMITTED').sort(([ka,a],[kb,b])=>(a.closed.accepted.watchStarted||0)-(b.closed.accepted.watchStarted||0)||ka.localeCompare(kb))[0]?.[0];
 const status=async(key,row)=>{
  const {accepted,observedStatus,protection}=row.closed;
  if(accepted.state==='REVIEW'||observedStatus?.state==='FAILED'&&!observedStatus.delivery_issue)return {cached:false};
  return {cached:true,status:observedStatus?{...observedStatus,protection}:null,
   waiting:accepted.state==='SUBMITTED'&&!['COMPLETED','UNKNOWN','FAILED','CANCELLED'].includes(observedStatus?.state)&&await head(row.closed.profileBinding)!==key};
 };
 async function deliver(key){
  await ready;let row=(await chromeAPI.storage.local.get(key))[key];const a=row?.closed?.accepted;
  if(!a||!['WAITING','COMMIT_INTENT','CANCEL_INTENT','SUBMITTED','DISPLAY_PENDING'].includes(a.state)&&!watchesHistory(row))return;
  const p=await profile();if(row.closed.profileBinding!==binding(p)||key!==await journalKey(p,row.closed.draftId))return;
  if(a.state==='CANCEL_INTENT'){await cancel(p,key,row);return;}
  if(a.state==='WAITING'&&clock()<a.deadline){await schedule(key,a.deadline);return;}
  // All tabs share this durable observer. Submitted followers do no server
  // reads until the current observation finishes or requires human review.
  if(a.state==='SUBMITTED'&&await head(row.closed.profileBinding)!==key){await schedule(key,clock()+2000);return;}
  // Persist intent before any network action. After an ambiguous commit only
  // query the server; never repeat the commit automatically.
  try{
   // Once submitted, this branch only observes the existing operation. The
   // source tab is not responsible for detecting remote cleanup completion.
   if(a.state==='DISPLAY_PENDING'){
    await publishCompleted(p,row.closed.draftId,row.operation_id,row.closed.observedStatus?.delivery_issue==='HISTORY_WAIVED');
    await chromeAPI.storage.local.set({[key]:{...row,closed:{...row.closed,accepted:{...a,state:'FINISHED'}}}});
    await clear(key);return;
   }
   if(watchesHistory(row))historyReadAfter.set(key,clock()+4000);
   const transport=await connection(p),status=await transport('GET','/v1/operations/'+row.operation_id);
   if(status.operation_id!==row.operation_id)throw Error('RESPONSE_INVALID');
   row={...row,closed:{...row.closed,observedStatus:publicOperationStatus(status)}};
   await chromeAPI.storage.local.set({[key]:row});
   if(a.state==='SUBMITTED'||a.state==='REVIEW'){
    if(status.state==='COMPLETED'&&['DELETED','DIRECT_DONE'].includes(status.source_state)){
     const waived=status.delivery_issue==='HISTORY_WAIVED';
     const protection=status.source_state==='DIRECT_DONE'?'released':'done';
     const value={...row,closed:{...row.closed,phase:'FINISHED',protection,accepted:{...a,state:'DISPLAY_PENDING'}}};
     await chromeAPI.storage.local.set({[key]:value});
     await publish(p,row.closed.draftId,protection);
     await publishCompleted(p,row.closed.draftId,row.operation_id,waived);
     await chromeAPI.storage.local.set({[key]:{...value,closed:{...value.closed,accepted:{...a,state:'FINISHED'}}}});
     historyReadAfter.delete(key);
     await clear(key);return;
    }
    if(status.delivery_issue==='HISTORY_REVIEW'||a.state==='REVIEW'&&status.state==='COMPLETED'&&['BOUND','DELETE_INTENT'].includes(status.source_state)){
     // Read-only observation outside the submission queue.
     await chromeAPI.storage.local.set({[key]:{...row,closed:{...row.closed,protection:'review',accepted:{...a,state:'REVIEW',historyWatch:true}}}});
     if(a.state!=='REVIEW')await publish(p,row.closed.draftId,'review');
     await schedule(key,clock()+(clock()-(a.watchStarted||clock())<60000?5000:30000));return;
    }
    if(['FAILED','CANCELLED','UNKNOWN'].includes(status.state)||['MISSING','CHANGED','CLEANUP_HOLD','CLEANUP_SCOPE','CLEANUP_UNKNOWN'].includes(status.source_state)||a.state==='REVIEW'){
     const released=['FAILED','CANCELLED'].includes(status.state),mode=released?'released':'review';
     await chromeAPI.storage.local.set({[key]:{...row,closed:{...row.closed,protection:mode,accepted:{...a,historyWatch:false,state:released?'CANCELLED':'REVIEW'}}}});
     historyReadAfter.delete(key);
     await publish(p,row.closed.draftId,mode);await clear(key);return;
    }
    await schedule(key,clock()+(clock()-(a.watchStarted||clock())<60000?2000:30000));return;
   }
   if(status.state==='PREPARED'&&a.state==='WAITING'){
    // The commit endpoint checks the current permission and settings again.
    const intent={...row,closed:{...row.closed,phase:'COMMIT_INTENT',accepted:{...a,state:'COMMIT_INTENT'}}};
    await chromeAPI.storage.local.set({[key]:intent});
    const result=await transport('POST','/v1/operations/'+row.operation_id+'/commit',{revision:a.revision,digest:a.digest});
    if(result.operation_id!==row.operation_id)throw Error('RESPONSE_INVALID');
    await chromeAPI.storage.local.set({[key]:{...intent,closed:{...intent.closed,phase:'SUBMITTED',observedStatus:publicOperationStatus(result),accepted:{...a,state:'SUBMITTED',watchStarted:clock()}}}});
   }else{
    const terminal=['CANCELLED','FAILED'].includes(status.state),unknown=['PREPARED','UNKNOWN'].includes(status.state);
    await chromeAPI.storage.local.set({[key]:{...row,closed:{...row.closed,phase:terminal?'CANCELLED':unknown?'COMMIT_INTENT':'SUBMITTED',protection:terminal?'released':unknown?'review':'sending',accepted:{...a,state:terminal?'CANCELLED':unknown?'REVIEW':'SUBMITTED',...(!terminal&&!unknown?{watchStarted:clock()}:{})}}}});
    await publish(p,row.closed.draftId,terminal?'released':unknown?'review':'sending');
   }
   const saved=(await chromeAPI.storage.local.get(key))[key];
   if(saved?.closed?.accepted?.state==='SUBMITTED')await schedule(key,clock()+1000);else await clear(key);
  }catch(error){
   // Auth/network failure before commit is retryable. Once intent is written,
   // restart recovery is status-only, including when the response was lost.
   const limited=error?.code==='RATE_LIMITED'||error?.message==='RATE_LIMITED';
   const next=limited?(Math.floor(clock()/60000)+1)*60000+1000:clock()+30000;
   if(watchesHistory(row))historyReadAfter.set(key,next);
   await schedule(key,next);
  }
 }
 async function accept(p,key,row,{revision,digest,deadline},stillOpen=async()=>{}){
  if(row?.closed?.accepted){const a=row.closed.accepted;if(a.revision!==revision||a.digest!==digest)throw Error('RECEIPT_CHANGED');return {accepted:true,deadline:a.deadline};}
  if(row?.closed?.phase!=='PREPARED'||revision!==1||!/^[a-f0-9]{64}$/.test(digest)||!Number.isSafeInteger(deadline)||deadline>clock()+30000)throw Error('ROUTE_REJECTED');
  // Schedule a durable wake before publishing acceptance. serial() ensures it
  // cannot execute until this transaction has either completed or failed.
  await schedule(key,Math.max(clock(),deadline));
  try{await stillOpen();}catch(error){await clear(key);throw error;}
  await chromeAPI.storage.local.set({[key]:{...row,closed:{...row.closed,phase:'ACCEPTED_WAIT',accepted:{state:'WAITING',revision,digest,deadline}}}});
  return {accepted:true,deadline};
 }
 async function cancel(p,key,row){
  if(!row?.closed?.accepted)throw Error('ROUTE_REJECTED');
  if(row.closed.accepted.state==='CANCELLED')return {state:'CANCELLED'};
  if(!['WAITING','CANCEL_INTENT'].includes(row.closed.accepted.state))throw Error('TOO_LATE_TO_CANCEL');
  // Persist cancellation intent before transport; recovery must never send it.
  const value={...row,closed:{...row.closed,phase:'CANCEL_INTENT',accepted:{...row.closed.accepted,state:'CANCEL_INTENT'}}};
  await chromeAPI.storage.local.set({[key]:value});await clear(key);
  let result;try{const transport=await connection(p);result=await transport('POST','/v1/operations/'+row.operation_id+'/cancel',{});}catch(error){await schedule(key,clock()+30000);throw error;}
  if(result.state!=='CANCELLED')throw Error('CANCEL_UNCONFIRMED');
  await chromeAPI.storage.local.set({[key]:{...value,closed:{...value.closed,phase:'CANCELLED',protection:'released',observedStatus:publicOperationStatus(result),accepted:{...value.closed.accepted,state:'CANCELLED'}}}});
  await publish(p,row.closed.draftId,'released');return {state:'CANCELLED'};
 }
 async function checkHistory(key,row){
  const submitted=row.closed.accepted?.state==='SUBMITTED';
  if(submitted)return {watching:true}; // The regular observer owns submission.
  if(!watchesHistory(row))return {watching:false};
  if(clock()<(historyReadAfter.get(key)||0))return {watching:true};
  await deliver(key);
  const latest=(await chromeAPI.storage.local.get(key))[key];
  return {watching:watchesHistory(latest)};
 }
 const resume=async()=>{await ready;const all=await chromeAPI.storage.local.get(null);for(const [key,row]of Object.entries(all))if(key.startsWith('product-operation-v1-')&&(['WAITING','COMMIT_INTENT','CANCEL_INTENT','DISPLAY_PENDING','SUBMITTED'].includes(row?.closed?.accepted?.state)||watchesHistory(row)))await schedule(key,Math.max(clock(),Number.isFinite(row.closed.accepted.deadline)?row.closed.accepted.deadline:clock()));};
 chromeAPI.alarms.onAlarm.addListener(alarm=>{if(alarm.name.startsWith(prefix))serial(()=>deliver(alarm.name.slice(prefix.length))).catch(()=>{});});
 const recovered=serial(resume);recovered.catch(()=>{});
 return {accept,cancel,status,checkHistory,recovered};
}
