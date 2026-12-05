// Account-scoped sender bindings for the proven beta protocol; no credentials.
export function capabilities(value){
  if(value?.sent_material_send!==undefined&&typeof value.sent_material_send!=='boolean')throw Error('CAPABILITIES_REJECTED');
  if(value?.closed_draft_send!==undefined&&typeof value.closed_draft_send!=='boolean')throw Error('CAPABILITIES_REJECTED');
  if(value?.compose_direct_send!==undefined&&typeof value.compose_direct_send!=='boolean')throw Error('CAPABILITIES_REJECTED');
  if(value?.eml_send!==undefined&&typeof value.eml_send!=='boolean')throw Error('CAPABILITIES_REJECTED');
  if(value?.eml_ram!==undefined&&typeof value.eml_ram!=='boolean')throw Error('CAPABILITIES_REJECTED');
  if(value?.source_sent_copy!==undefined&&typeof value.source_sent_copy!=='boolean')throw Error('CAPABILITIES_REJECTED');
  const limits=value?.attachment_limits;
  if(limits!==undefined&&(!limits||!Number.isSafeInteger(limits.attachment_bytes)||limits.attachment_bytes<524288||limits.attachment_bytes>25*1024*1024
    ||limits.attachment_count!==10||!Number.isSafeInteger(limits.mime_bytes)||limits.mime_bytes<1048576||limits.mime_bytes>40*1024*1024
    ||!Number.isSafeInteger(limits.request_bytes)||limits.request_bytes<2097152||limits.request_bytes>56*1024*1024
    ||!Number.isSafeInteger(limits.snapshot_bytes)||limits.snapshot_bytes<2097152||limits.snapshot_bytes>40*1024*1024
    ||typeof limits.inline_images!=='boolean'))throw Error('CAPABILITIES_REJECTED');
  const mapped=Array.isArray(value?.sender_bindings);
  const personal=value?.recipient_policy==='personal';
  const id=v=>typeof v==='string'&&/^[a-z0-9_-]{1,64}$/.test(v);
  const mail=v=>typeof v==='string'&&/^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(v);
  const inactive=Array.isArray(value?.senders)&&value.senders.length===0&&value.send_enabled===false&&value.commit_enabled===false;
  const fail=()=>{throw Error('CAPABILITIES_REJECTED');};
  if(!value||value.mode!=='smtp_gmail_beta'||value.namespace!=='phase-e-beta-v1'||value.revision!==1
    ||(value.recipient_policy!==undefined&&!['fixed','personal'].includes(value.recipient_policy))||(personal&&!mapped&&!inactive)
    ||(value.protocol_version!==undefined&&value.protocol_version!==1)||value.queue!=='nas-queue'
    ||typeof value.send_enabled!=='boolean'||typeof value.commit_enabled!=='boolean'
    ||(value.sending_state!==undefined&&(!['ready','disabled','error'].includes(value.sending_state)
      ||(value.sending_state==='ready')!==(value.send_enabled&&value.commit_enabled)))
    ||(value.receiving_state!==undefined&&!['ready','disabled','error','unknown'].includes(value.receiving_state))
    ||(value.send_enabled&&!value.commit_enabled)||value.attachment_content_types!==true
    ||!Array.isArray(value.senders)||(!inactive&&(value.senders.length<1||value.senders.length>64||new Set(value.senders).size!==value.senders.length||value.senders.some(v=>!id(v))||(!mapped&&value.senders.length!==1)))
    ||(!inactive&&!mapped&&(typeof value.sender_address!=='string'||! /^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(value.sender_address)))
    ||(!inactive&&!mapped&&(typeof value.history_account_id!=='string'||! /^[a-z0-9_-]{1,64}$/.test(value.history_account_id)))
    ||!Number.isSafeInteger(value.max_request_bytes)||value.max_request_bytes<1||value.max_request_bytes>(limits?.request_bytes??2097152)
    ||(!inactive&&!personal&&(!Array.isArray(value.recipients)||value.recipients.length<1||value.recipients.length>20
    ||new Set(value.recipients).size!==value.recipients.length
    ||value.recipients.some(a=>typeof a!=='string'||! /^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(a))))
    ||(value.reply_enabled!==undefined&&typeof value.reply_enabled!=='boolean'))fail();
  if(mapped&&(value.sender_bindings.length!==value.senders.length||value.sender_bindings.some((b,i)=>!b||b.id!==value.senders[i]||!id(b.id)||!mail(b.address)||!id(b.history_account_id)||!mail(b.gmail_mailbox)||typeof b.display_name!=='string'||b.display_name.length>80||/[\x00-\x1f\x7f]/.test(b.display_name))||new Set(value.sender_bindings.map(b=>b.address.toLowerCase())).size!==value.sender_bindings.length))fail();
  const c=value.capacity;
  if(!Number.isSafeInteger(value.max_active_operations)||value.max_active_operations<1||value.max_active_operations>1000
    ||!Number.isSafeInteger(value.max_retained_bytes)||value.max_retained_bytes<2097152||value.max_retained_bytes>1073741824
    ||!c||!['active','retained','retained_bytes','limit'].every(k=>Number.isSafeInteger(c[k])&&c[k]>=0)
    ||c.active>c.retained||c.limit!==value.max_active_operations
    ||c.available!==(c.active<c.limit&&c.retained_bytes<value.max_retained_bytes))fail();
  // Explicit projection: API responses cannot smuggle credentials to a content script.
  const projected=Object.fromEntries(['mode','namespace','revision','protocol_version','queue','send_enabled','commit_enabled','sending_state','receiving_state',
    'attachment_content_types','senders','sender_address','history_account_id','max_request_bytes','recipient_policy',
    ...(!personal?['recipients']:[]),
    'reply_enabled','closed_draft_send','compose_direct_send','eml_send','eml_ram','source_sent_copy','sent_material_send','max_active_operations','max_retained_bytes'].filter(k=>Object.hasOwn(value,k)&&(!mapped||!['sender_address','history_account_id'].includes(k))&&(!inactive||!['sender_address','history_account_id','recipients'].includes(k))).map(k=>[k,structuredClone(value[k])]));
  if(limits)projected.attachment_limits=Object.fromEntries(['attachment_bytes','attachment_count','mime_bytes','request_bytes','snapshot_bytes','inline_images'].map(k=>[k,limits[k]]));
  projected.capacity=Object.fromEntries(['active','retained','retained_bytes','limit','available'].map(k=>[k,c[k]]));
  if(mapped)projected.sender_bindings=value.sender_bindings.map(b=>Object.fromEntries(['id','address','display_name','history_account_id','gmail_mailbox'].map(k=>[k,b[k]])));
  if(mapped&&projected.sender_bindings.length===1)Object.assign(projected,{sender_address:projected.sender_bindings[0].address,history_account_id:projected.sender_bindings[0].history_account_id});
  return projected;
}
