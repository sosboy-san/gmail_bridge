// Durable metadata only. No body, attachments, credentials, or Gmail writes.
const exact=(v,k)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).sort().join(',')===k;
const fail=()=>{throw Error('RECIPIENT_RECOVERY_REQUIRED');};
const canonical=v=>JSON.stringify(v,(_,value)=>value&&typeof value==='object'&&!Array.isArray(value)?Object.fromEntries(Object.keys(value).sort().map(k=>[k,value[k]])):value);
export const recoveryPhases=Object.freeze(['SAVED','REWRITING','READY','DISPATCHED','RESTORING','RESTORED','RECOVERY_REQUIRED']);
export function recipientSnapshot(value){
 if(!exact(value,'composeKind,preferences,recipients')||!['new','reply','reply-all','forward'].includes(value.composeKind))fail();
 if(!exact(value.preferences,'bridgeOn,senderId')||typeof value.preferences.bridgeOn!=='boolean'||!(value.preferences.senderId===null||typeof value.preferences.senderId==='string'&&/^[a-z0-9_-]{1,64}$/.test(value.preferences.senderId)))fail();
 if(!exact(value.recipients,'bcc,cc,to'))fail();let count=0;
 for(const names of Object.values(value.recipients)){
  if(!Array.isArray(names)||names.some(s=>typeof s!=='string'||s.length>254||! /^[^\s<>@,;\r\n]+@[^\s<>@,;\r\n]+\.[^\s<>@,;\r\n]+$/.test(s)))fail();count+=names.length;
 }
 if(!count||count>100)fail();return structuredClone(value);
}
export function recipientVault({storage,keyFor,preferenceKeyFor,clock=Date.now,operationId=()=>crypto.randomUUID().replaceAll('-','')}){
 const load=async(p,id)=>{const key=await keyFor(p,id),row=(await storage.get(key))[key];if(row===undefined)return null;
  if(row.version!==1||row.profileBinding!==p||row.draftId!==id||!recoveryPhases.includes(row.phase)||!Number.isSafeInteger(row.revision)||! /^[a-f0-9]{32}$/.test(row.operationId))fail();
  recipientSnapshot(row.original);return row;};
 const write=async(key,row,extra={})=>{await storage.set({[key]:row,...extra});if(canonical((await storage.get(key))[key])!==canonical(row))fail();return structuredClone(row);};
 return {load,async restorePreferences(p,id,value){await storage.set({[await preferenceKeyFor(p,id)]:value});},
  async prepare(p,id,snapshot){const original=recipientSnapshot(snapshot),previous=await load(p,id);
   if(previous&&previous.phase!=='RESTORED'){if(canonical(previous.original)!==canonical(original))fail();return previous;}
   const all=await storage.get(null);if(Object.entries(all).filter(([k,r])=>{
    if(!k.startsWith('product-recipient-v1-')||r.phase==='RESTORED')return false;
    const task=all['product-material-v1-'+r.operationId];
    // Retain completed metadata for audit without counting it as unresolved.
    return !(r.phase==='DISPATCHED'&&task?.profileBinding===r.profileBinding&&task?.draftId===r.draftId&&['COMPLETED','CANCELLED'].includes(task.status?.state));
   }).length>=128)fail();
   return write(await keyFor(p,id),{version:1,profileBinding:p,draftId:id,operationId:operationId(),revision:1,phase:'SAVED',original,createdAt:clock(),updatedAt:clock()});},
  async transition(p,id,operation,revision,phase,{cancelled=false}={}){const row=await load(p,id),allowed={SAVED:['REWRITING','RESTORING'],REWRITING:['READY','RESTORING','RECOVERY_REQUIRED'],READY:['RESTORING'],DISPATCHED:cancelled?['RESTORING']:[],RESTORING:['RESTORED','RECOVERY_REQUIRED'],RECOVERY_REQUIRED:['RESTORING']};
   allowed.READY.push('DISPATCHED');
   if(!row||row.operationId!==operation||row.revision!==revision||!allowed[row.phase]?.includes(phase))fail();
   const value={...row,phase,revision:row.revision+1,updatedAt:clock()};
   const extra=phase==='RESTORED'?{[await preferenceKeyFor(p,id)]:row.original.preferences}:{};
   return write(await keyFor(p,id),value,extra);}
 };
}
