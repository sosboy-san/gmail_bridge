(()=>{
// Transport is injected. This module neither reads credentials nor opens connections.
const STATES = new Set(['PREPARED', 'ACCEPTED', 'PENDING', 'SENDING',
  'SMTP_ACCEPTED', 'HISTORY_PENDING', 'COMPLETED', 'UNKNOWN', 'FAILED', 'CANCELLED']);
const HEX32 = /^[a-f0-9]{32}$/;
const HEX64 = /^[a-f0-9]{64}$/;
const TERMINAL = new Set(['COMPLETED', 'FAILED', 'CANCELLED']);
const CAN_START_ANOTHER = new Set([...TERMINAL, 'ACCEPTED']);

function operationId() {
  return crypto.randomUUID().replaceAll('-', '');
}

function receipt(value, operation) {
  if (!value || value.operation_id !== operation || !HEX32.test(operation) ||
      !STATES.has(value.state) || value.revision !== 1 ||
      typeof value.digest !== 'string' || !HEX64.test(value.digest) ||
      typeof value.job_id !== 'string' || !HEX32.test(value.job_id)) {
    throw new Error('INVALID_RECEIPT');
  }
  return value;
}

function recipients(text) {
  const values = text.split(/[;,\n]/).map(x => x.trim()).filter(Boolean);
  if (values.some(x => !/^[^\s<>@,;]+@[^\s<>@,;]+$/.test(x)) ||
      new Set(values).size !== values.length) throw new Error('RECIPIENT_INVALID');
  return values;
}

function validateDraft(dto, limits=null) {
  const size = text => new TextEncoder().encode(text).length;
  const all = ['to', 'cc', 'bcc'].flatMap(k => dto[k]);
  if (!all.length || all.length > 20) throw new Error('RECIPIENT_COUNT');
  if (!dto.subject || size(dto.subject) > 998 || /[\u0000-\u001f\u007f]/.test(dto.subject)) {
    throw new Error('SUBJECT_INVALID');
  }
  if (size(dto.text) > 65536 || (dto.html !== null && size(dto.html) > 65536)) {
    throw new Error('BODY_SIZE');
  }
  if (dto.attachments.length > 10) throw new Error('ATTACHMENT_SIZE');
  let total = 0;
  for (const file of dto.attachments) {
    if (!file.name || size(file.name) > 255 || file.name === '.' || file.name === '..' ||
        /[\\/:\u0000-\u001f\u007f]/.test(file.name)) throw new Error('ATTACHMENT_NAME');
    total += atob(file.data_b64).length;
  }
  if (total > (limits?.attachment_bytes ?? 512 * 1024)) throw new Error('ATTACHMENT_SIZE');
  return dto;
}

class Composer {
  constructor(transport, journal, id = operationId) {
    this.transport = transport;
    this.journal = journal;
    this.id = id;
    this.operation = null;
    this.state = 'DRAFT';
    this.current = null;
    this.frozen = null;
    this.busy = false;
  }

  async restore() {
    const saved = await this.journal.load();
    if (saved) {
      if (!HEX32.test(saved.operation_id)) throw new Error('JOURNAL_INVALID');
      this.operation = saved.operation_id;
      this.state = 'UNCONFIRMED';
      // No body/draft is persisted. Restore can query/cancel, never silently commit.
    }
  }

  async exclusive(work) {
    if (this.busy) throw new Error('BUSY');
    this.busy = true;
    try { return await work(); } finally { this.busy = false; }
  }

  async checkpoint() {
    // Durable intent precedes mutation. No subject, address, body, attachment or token.
    await this.journal.save({operation_id: this.operation});
  }

  async accept(value) {
    const next = receipt(value, this.operation);
    if (this.current && (next.job_id !== this.current.job_id || next.digest !== this.current.digest)) {
      throw new Error('RECEIPT_CHANGED');
    }
    this.current = next;
    this.state = this.current.state;
    return this.current;
  }

  async mutate(action, body) {
    this.state = 'UNCONFIRMED';
    await this.checkpoint(); // Failure here means no mutation request was made.
    try {
      return await this.accept(await this.transport('POST',
        `/v1/operations/${this.operation}/${action}`, body));
    } catch {
      // Even a non-2xx response may follow a durable commit. Query first.
      this.state = 'UNCONFIRMED';
      throw new Error('RESULT_UNCONFIRMED');
    }
  }

  async prepare(dto) {
    return this.exclusive(async () => {
      if (this.state !== 'DRAFT' || this.operation) throw new Error('QUERY_FIRST');
      this.frozen = structuredClone(validateDraft(dto,this.limits));
      this.operation = this.id();
      return this.mutate('prepare', this.frozen);
    });
  }

  async commit() {
    return this.exclusive(async () => {
      if (this.state !== 'PREPARED' || !this.frozen || !this.current) {
        throw new Error('REVIEW_REQUIRED');
      }
      return this.mutate('commit', {revision: this.current.revision, digest: this.current.digest});
    });
  }

  async query() {
    return this.exclusive(async () => {
      if (!this.operation) throw new Error('NO_OPERATION');
      this.state = 'UNCONFIRMED';
      // No automatic POST, including 404, timeout, auth failure or invalid responses.
      return this.accept(await this.transport('GET', `/v1/operations/${this.operation}`));
    });
  }

  async cancel() {
    return this.exclusive(async () => {
      if (!['PREPARED','ACCEPTED'].includes(this.state)) throw new Error('QUERY_FIRST');
      return this.mutate('cancel', {});
    });
  }

  async newDraft() {
    return this.exclusive(async () => {
      if (!CAN_START_ANOTHER.has(this.state)) throw new Error('QUERY_FIRST');
      await this.journal.clear();
      this.operation = null;
      this.current = null;
      this.frozen = null;
      this.state = 'DRAFT';
    });
  }
}
// Account-scoped sender bindings for the proven beta protocol; no credentials.
function capabilities(value){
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
// Only hashes and public operation/receipt identifiers may cross the journal boundary.
const cleanupHex32=/^[a-f0-9]{32}$/,cleanupHex64=/^[a-f0-9]{64}$/;
function cleanupEvidence(value) {
  if(!value||typeof value!=='object'||Array.isArray(value)
    ||Object.keys(value).sort().join(',')!=='digest,disposition,fingerprint,job_id,nonce,version'
    ||value.version!==1||!cleanupHex32.test(value.nonce)||!cleanupHex64.test(value.fingerprint)
    ||!((value.job_id===null&&value.digest===null)||(cleanupHex32.test(value.job_id)&&cleanupHex64.test(value.digest)))
    ||![null,'ATTEMPTED'].includes(value.disposition))throw Error('DRAFT_CLEANUP_EVIDENCE_INVALID');
  return structuredClone(value);
}
async function cleanupFingerprint(key,nonce) {
  if(typeof key!=='string'||!cleanupHex32.test(nonce))throw Error('DRAFT_CLEANUP_EVIDENCE_INVALID');
  const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode('gsb-draft-cleanup-v1\0'+nonce+'\0'+key));
  return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
}
async function newCleanupEvidence(key) {
  const nonce=crypto.randomUUID().replaceAll('-','');
  return {version:1,nonce,fingerprint:await cleanupFingerprint(key,nonce),job_id:null,digest:null,disposition:null};
}
function cleanupReceiptMatches(evidence,row) {
  return !!evidence&&!!row&&evidence.job_id===row.job_id&&evidence.digest===row.digest;
}
function checkpointCleanupJournal(saved,value) {
  if(!value||Object.keys(value).some(k=>!['operation_id','cleanup_evidence'].includes(k))
    ||!cleanupHex32.test(value.operation_id)||(saved?.operation_id&&saved.operation_id!==value.operation_id))throw Error('QUERY_EXISTING_OPERATION');
  let evidence=saved?.cleanup_evidence?cleanupEvidence(saved.cleanup_evidence):null;
  if(Object.hasOwn(value,'cleanup_evidence')){
    const incoming=cleanupEvidence(value.cleanup_evidence);
    // Never mint evidence retroactively for a legacy ID, replace its fingerprint,
    // or clear a durable cleanup attempt when Composer checkpoints again.
    if(saved?.operation_id&&(!evidence||incoming.nonce!==evidence.nonce||incoming.fingerprint!==evidence.fingerprint))throw Error('DRAFT_CLEANUP_EVIDENCE_INVALID');
    if(!saved?.operation_id){
      if(incoming.job_id!==null||incoming.digest!==null||incoming.disposition!==null)throw Error('DRAFT_CLEANUP_EVIDENCE_INVALID');
      evidence=incoming;
    }
  }
  return {operation_id:value.operation_id,...(saved?.previous_operations?{previous_operations:saved.previous_operations}:{}),
    ...(saved?.previous_cleanup_evidence?{previous_cleanup_evidence:saved.previous_cleanup_evidence}:{}),
    ...(evidence?{cleanup_evidence:evidence}:{})};
}
function bindCleanupReceipt(saved,row) {
  if(!saved?.cleanup_evidence)return saved;
  const evidence=cleanupEvidence(saved.cleanup_evidence);
  if(row.operation_id!==saved.operation_id||!cleanupHex32.test(row.job_id)||!cleanupHex64.test(row.digest))throw Error('INVALID_RECEIPT');
  if(evidence.job_id!==null&&!cleanupReceiptMatches(evidence,row))throw Error('RECEIPT_CHANGED');
  return {...saved,cleanup_evidence:{...evidence,job_id:row.job_id,digest:row.digest}};
}
function claimCleanupJournal(saved,operation,evidence,row) {
  const stored=cleanupEvidence(saved?.cleanup_evidence),expected=cleanupEvidence(evidence);
  if(saved.operation_id!==operation||row.operation_id!==operation||row.state!=='COMPLETED'
    ||!cleanupReceiptMatches(stored,row)||stored.nonce!==expected.nonce||stored.fingerprint!==expected.fingerprint
    ||stored.disposition!==null)throw Error('DRAFT_CLEANUP_UNAVAILABLE');
  return {...saved,cleanup_evidence:{...stored,disposition:'ATTEMPTED'}};
}
// Shared D3 protocol integration. Production trial is prepare-only by construction.
const fail=code=>{throw Error(code);};
const copy=value=>structuredClone(value);
function nasSenderBindings(value) {
  const cap=capabilities(value);
  // Current API exposes an authoritative address only in its single-account D3 profile.
  // Never guess an address from a sender ID or reuse the probe's external-a/b aliases.
  if(cap.sender_bindings)return cap.sender_bindings.map(b=>({id:b.id,name:b.display_name||b.address,address:b.address,historyAccountId:b.history_account_id,gmailMailbox:b.gmail_mailbox}));
  if(!['smtp_gmail_trial','smtp_gmail_beta'].includes(cap.mode)||cap.senders.length!==1)fail('ACCOUNT_MAPPING_UNAVAILABLE');
  return [{id:cap.senders[0],name:'NAS登録アカウント',address:cap.sender_address,
    historyAccountId:cap.history_account_id}];
}
function deliveryDTO(candidate,capability) {
  const cap=capabilities(capability),binding=nasSenderBindings(cap).find(s=>s.id===candidate?.sender?.id);
  if(!binding||binding.address!==candidate.sender.address||(binding.gmailMailbox&&binding.gmailMailbox.toLowerCase()!==candidate.draft.account?.toLowerCase()))fail('NAS_SENDER_CHANGED');
  const dto=copy(candidate.draft.dto);
  if(candidate.draft.composeKind==='forward'){
    const d=candidate.draft,c=d.forwardContext;
    if(d.replyContext||((d.replyHeaders?.inReplyTo||d.replyHeaders?.references)&&!c))fail('FORWARD_REPLY_HEADERS_UNSUPPORTED');
    if(c&&(c.delivery!=='new-message'||c.draftId!==d.draftId||c.threadId!==d.threadId
      ||c.inReplyTo!==d.replyHeaders?.inReplyTo||c.references!==d.replyHeaders?.references))fail('FORWARD_CONTEXT_INVALID');
  }
  if(candidate.draft.composeKind!=='forward'&&(candidate.draft.replyHeaders?.inReplyTo||candidate.draft.replyHeaders?.references)){
    const c=candidate.draft.replyContext;
    if(cap.mode!=='smtp_gmail_beta'||cap.reply_enabled!==true||!c||c.draftId!==candidate.draft.draftId
      ||c.threadId!==candidate.draft.threadId||c.parentId!==candidate.draft.replyHeaders.inReplyTo
      ||c.subject!==dto.subject||!/^reply-v1\.[A-Za-z0-9_-]+\.[a-f0-9]{64}$/.test(c.alias||''))fail('REPLY_CONTEXT_UNSUPPORTED');
    dto.reply_context_alias=c.alias;
  }
  if(dto.attachments.some(a=>a.inline||['inline','cid-referenced'].includes(a.attachment_kind))&&!cap.attachment_limits?.inline_images)fail('INLINE_MIME_UNSUPPORTED');
  if(dto.attachments.some(a=>a.attachment_kind==='ambiguous'||(a.content_id&&!['regular','cid-referenced'].includes(a.attachment_kind))))fail('MIME_ATTACHMENT_AMBIGUOUS');
  if(cap.recipient_policy!=='personal'&&cap.recipients&&[...dto.to,...dto.cc,...dto.bcc].some(a=>!cap.recipients.includes(a)))fail('NAS_RECIPIENT_REJECTED');
  if(cap.mode==='smtp_gmail_trial'&&(dto.to.length!==1||dto.cc.length||dto.bcc.length))fail('NAS_TRIAL_POLICY_REJECTED');
  dto.sender_account_id=binding.id;dto.history_account_id=binding.historyAccountId;
  // Preserve the MIME type/parameters; never silently change a text/image file to octet-stream.
  dto.attachments=dto.attachments.map(a=>{
    const type=a.content_type_header||a.content_type||'application/octet-stream';
    if(type!=='application/octet-stream'&&cap.attachment_content_types!==true)fail('ATTACHMENT_CONTENT_TYPE_UNSUPPORTED_BY_API');
    if(a.inline&&(!a.content_id||a.attachment_kind!=='cid-referenced'||!/^image\//i.test(type)))fail('MIME_ATTACHMENT_AMBIGUOUS');
    return {name:a.name,data_b64:a.data_b64,...(type==='application/octet-stream'?{}:{mime_type:type}),...(a.inline?{content_id:a.content_id.replace(/^<([^<>]+)>$/,'$1')}:{})};
  });
  validateDraft(dto,cap.attachment_limits);
  if(new TextEncoder().encode(JSON.stringify(dto)).length>cap.max_request_bytes)fail('NAS_REQUEST_TOO_LARGE');
  return dto;
}
function snapshotKey(candidate) {
  if(!candidate?.draft||!candidate.sender)fail('REVIEW_REQUIRED');
  return JSON.stringify({sender:candidate.sender,account:candidate.draft.account,id:candidate.draft.draftId,
    raw:candidate.draft.rawVersion,dto:candidate.draft.dto,reply:candidate.draft.replyContext||null,
    thread:candidate.draft.threadId||null,headers:candidate.draft.replyHeaders||null,nativeFrom:candidate.draft.nativeFrom||null,
    ...(candidate.draft.composeKind==='forward'?{composeKind:'forward',forward:candidate.draft.forwardContext||null}:{})});
}
class GmailSendSession {
  constructor({review,readCapabilities,capacityAvailable,transport,journal,lock,id,mode='prepare-only',discardDraft=null}) {
    if(!['prepare-only','prepare-cancel-only','mock-full','beta-full'].includes(mode))fail('LIVE_COMMIT_DISABLED');
    if(typeof lock!=='function')fail('COMPOSE_LOCK_REQUIRED');
    this.review=review;this.readCapabilities=readCapabilities;this.capacityAvailable=capacityAvailable;
    this.lock=lock;this.mode=mode;this.busy=false;this.preparedKey=null;
    this.activeGuard=null;
    this.journal=journal;
    this.discardDraft=discardDraft;this.draftDisposition=null;
    this.cleanupEvidence=null;this.pendingCleanupEvidence=null;this.cleanupRejectedKey=null;
    this.composer=new Composer(async(method,path,body)=>{
      if(mode==='prepare-only'&&!(method==='GET'||(method==='POST'&&path.endsWith('/prepare'))))fail('LIVE_COMMIT_DISABLED');
      if(mode==='prepare-cancel-only'&&!(method==='GET'||(method==='POST'&&/\/(prepare|cancel)$/.test(path))))fail('LIVE_COMMIT_DISABLED');
      const cancellation=method==='POST'&&path.endsWith('/cancel');
      // Composer checkpoints intent asynchronously. Check the window again after that
      // await and immediately before the mutation reaches the injected transport.
      if(method==='POST'&&!cancellation&&(!this.activeGuard||this.review.nativeConflict
        ||this.review.generation!==this.activeGuard.generation
        ||snapshotKey(this.review.candidate)!==this.activeGuard.key))fail('REVIEW_CHANGED_CONFIRM_AGAIN');
      if(method==='POST'&&!cancellation){
        const evidence=this.review.adapter?.observe?.();
        if(!evidence?.compatible||!evidence.cancelRegistered||!evidence.saved||evidence.uploading!==false)fail('GMAIL_COMPATIBILITY_FAILED');
      }
      const value=await transport(method,path,body);
      if(method==='POST'&&path.endsWith('/prepare')&&typeof journal.bindCleanupReceipt==='function')
        await journal.bindCleanupReceipt(receipt(value,this.composer.operation));
      return value;
    },{load:()=>journal.load(),save:async value=>{
      const proof=this.pendingCleanupEvidence;
      await journal.save({...value,...(proof?{cleanup_evidence:proof}:{})});
      this.pendingCleanupEvidence=null;
    }},id);
  }
  async restore(){
    await this.composer.restore();
    const saved=await this.journal.load();
    if(saved?.operation_id===this.composer.operation&&saved?.cleanup_evidence){
      this.cleanupEvidence=cleanupEvidence(saved.cleanup_evidence);
      if(this.cleanupEvidence.disposition==='ATTEMPTED')this.draftDisposition='UNCONFIRMED';
    }
  }
  async exclusive(work) {
    if(this.busy)fail('BUSY');this.busy=true;
    try{return await this.lock(work);}finally{this.busy=false;}
  }
  async fresh(expectedKey) {
    if(this.review.nativeConflict)fail('NATIVE_SEND_CONFLICT');
    const result=await this.review.review();
    if(result.reason!=='REVIEW_READY_DELIVERY_DISABLED'||!this.review.candidate)fail('LATEST_REVIEW_REQUIRED');
    if(snapshotKey(this.review.candidate)!==expectedKey)fail('REVIEW_CHANGED_CONFIRM_AGAIN');
    return this.review.candidate;
  }
  async prepare() {
    return this.exclusive(async()=>{
      if(this.composer.operation)fail('QUERY_EXISTING_OPERATION');
      const expected=snapshotKey(this.review.candidate),candidate=await this.fresh(expected);
      const generation=this.review.generation,cap=capabilities(await this.readCapabilities());
      if(this.mode==='beta-full'&&cap.mode!=='smtp_gmail_beta')fail('LIVE_COMMIT_DISABLED');
      if(!cap.send_enabled)fail('NAS_SEND_DISABLED');
      const dto=deliveryDTO(candidate,cap);
      if(!await this.capacityAvailable?.(cap))fail('NAS_CAPACITY_UNCONFIRMED');
      const proof=this.journal.supportsCleanupEvidence&&typeof this.discardDraft==='function'
        ?await newCleanupEvidence(expected):null;
      // No await between the final window guard and Composer.prepare's durable checkpoint.
      if(this.review.generation!==generation||this.review.nativeConflict||snapshotKey(this.review.candidate)!==expected)fail('REVIEW_CHANGED_CONFIRM_AGAIN');
      this.preparedKey=expected;
      this.pendingCleanupEvidence=proof;this.cleanupEvidence=proof;
      this.activeGuard={key:expected,generation};
      this.composer.limits=cap.attachment_limits;return this.composer.prepare(dto);
    });
  }
  async commit() {
    if(!['mock-full','beta-full'].includes(this.mode))fail('LIVE_COMMIT_DISABLED');
    return this.exclusive(async()=>{
      if(this.composer.state==='UNKNOWN')fail('UNKNOWN_DO_NOT_RESEND');
      if(!this.preparedKey)fail('REVIEW_REQUIRED');
      await this.fresh(this.preparedKey);
      const generation=this.review.generation;
      if(this.mode==='beta-full'){
        const cap=capabilities(await this.readCapabilities());
        if(cap.mode!=='smtp_gmail_beta'||!cap.send_enabled)fail('LIVE_COMMIT_DISABLED');
        if(JSON.stringify(deliveryDTO(this.review.candidate,cap))!==JSON.stringify(this.composer.frozen))fail('NAS_SENDER_CHANGED');
      }
      if(this.review.generation!==generation||snapshotKey(this.review.candidate)!==this.preparedKey)fail('REVIEW_CHANGED_CONFIRM_AGAIN');
      this.activeGuard={key:this.preparedKey,generation:this.review.generation};
      return this.composer.commit();
    });
  }
  async cancel(){
    if(!['prepare-cancel-only','mock-full','beta-full'].includes(this.mode))fail('LIVE_COMMIT_DISABLED');
    return this.exclusive(()=>this.composer.cancel());
  }
  async status(){return this.exclusive(()=>this.composer.query());}
  async inspectCleanup(){
    return this.exclusive(async()=>{
      const result=(reason,details={})=>({state:this.composer.state,cleanupCheck:{reason,eligible:false,...details}});
      if(!this.composer.operation)return result('NO_OPERATION');
      const saved=await this.journal.load();
      if(saved?.operation_id!==this.composer.operation)return result('OPERATION_BINDING_INVALID');
      const row=await this.composer.query();
      if(row.state!=='COMPLETED')return result('NOT_COMPLETED');
      const evidence=saved.cleanup_evidence?cleanupEvidence(saved.cleanup_evidence):null;
      const review=await this.review.review();
      if(review.reason!=='REVIEW_READY_DELIVERY_DISABLED'||!this.review.candidate)return result('LATEST_REVIEW_REQUIRED');
      const candidate=this.review.candidate,key=snapshotKey(candidate),generation=this.review.generation;
      const adapter=this.review.adapter,before=adapter.observe(),id=await adapter.getDraftId();
      const fingerprint=evidence?await cleanupFingerprint(key,evidence.nonce):null;
      const after=adapter.observe();
      if(this.review.closed||this.review.nativeConflict||generation!==this.review.generation
        ||before.revision!==after.revision||!after.compatible||!after.cancelRegistered||!after.saved||after.uploading!==false
        ||id!==candidate.draft.draftId||after.account!==candidate.draft.account
        ||snapshotKey(this.review.candidate)!==key||adapter.matches(candidate.draft)!==true)return result('DRAFT_CHANGED');
      const details={operationId:row.operation_id,jobId:row.job_id,draftId:id,currentMimeMatched:true,evidenceStored:!!evidence};
      if(!evidence)return result('MISSING_EVIDENCE',details);
      if(evidence.disposition!==null||this.draftDisposition)return result('CLEANUP_ALREADY_ATTEMPTED',details);
      if(!cleanupReceiptMatches(evidence,row))return result('RECEIPT_MISMATCH',details);
      if(fingerprint!==evidence.fingerprint)return result('VERSION_MISMATCH',details);
      return result('MATCHED',{...details,eligible:true});
    });
  }
  async revise(){
    return this.exclusive(async()=>{
      if(this.composer.state!=='CANCELLED'||this.composer.busy||typeof this.journal.beginRevision!=='function')fail('QUERY_EXISTING_OPERATION');
      await this.journal.beginRevision(this.composer.operation);
      // The broker archives the cancelled ID and verifies cancellation with NAS first.
      this.composer.operation=null;this.composer.current=null;this.composer.frozen=null;this.composer.state='DRAFT';
      this.preparedKey=null;this.activeGuard=null;this.review.invalidate?.('REVIEW_REQUIRED');
      return {state:'DRAFT'};
    });
  }
  async cleanup({confirmed=false}={}){
    return this.exclusive(async()=>{
      if(confirmed!==true||this.composer.state!=='COMPLETED'||(!this.preparedKey&&!this.cleanupEvidence)
        ||typeof this.discardDraft!=='function'||this.draftDisposition)fail('DRAFT_CLEANUP_UNAVAILABLE');
      // Query only; restoration never replays prepare/commit or derives a new baseline.
      if(this.cleanupEvidence){
        const saved=await this.journal.load();
        if(saved?.operation_id!==this.composer.operation||!saved.cleanup_evidence)fail('DRAFT_CLEANUP_UNAVAILABLE');
        this.cleanupEvidence=cleanupEvidence(saved.cleanup_evidence);
        await this.composer.query();
        if(this.composer.state!=='COMPLETED'||this.cleanupEvidence.disposition!==null
          ||!cleanupReceiptMatches(this.cleanupEvidence,this.composer.current))fail('DRAFT_CLEANUP_UNAVAILABLE');
      }
      let expected=this.preparedKey;
      if(!expected){
        const result=await this.review.review();
        if(result.reason!=='REVIEW_READY_DELIVERY_DISABLED'||!this.review.candidate)fail('LATEST_REVIEW_REQUIRED');
        expected=snapshotKey(this.review.candidate);
      }else await this.fresh(expected);
      if(this.cleanupEvidence){
        const generation=this.review.generation;
        const fingerprint=await cleanupFingerprint(expected,this.cleanupEvidence.nonce);
        if(generation!==this.review.generation||snapshotKey(this.review.candidate)!==expected
          ||fingerprint!==this.cleanupEvidence.fingerprint){this.cleanupRejectedKey=expected;fail('REVIEW_CHANGED_CONFIRM_AGAIN');}
        // Persist before touching Gmail. Storage/response loss leaves a held attempt.
        if(typeof this.journal.claimCleanup!=='function')fail('DRAFT_CLEANUP_UNAVAILABLE');
        this.draftDisposition='UNCONFIRMED';
        try{await this.journal.claimCleanup(this.composer.operation,this.cleanupEvidence,this.composer.current);}
        catch{fail('DRAFT_CLEANUP_UNCONFIRMED');}
        if(generation!==this.review.generation||snapshotKey(this.review.candidate)!==expected)fail('REVIEW_CHANGED_CONFIRM_AGAIN');
      }
      const adapter=this.review.adapter,generation=this.review.generation,candidate=this.review.candidate;
      const beforeRevision=adapter.observe().revision;
      if(typeof adapter.getDraftId!=='function'||typeof adapter.matches!=='function')fail('DRAFT_CLEANUP_UNAVAILABLE');
      const id=await adapter.getDraftId();
      const current=adapter.observe();
      if(this.review.closed||this.review.generation!==generation||beforeRevision!==current.revision
        ||id!==candidate.draft.draftId||current.account!==candidate.draft.account
        ||!current.saved||current.uploading!==false||!current.compatible||!current.cancelRegistered||this.review.nativeConflict
        ||snapshotKey(this.review.candidate)!==expected||adapter.matches(candidate.draft)!==true)fail('REVIEW_CHANGED_CONFIRM_AGAIN');
      // No await between the final version guard and the window-scoped Gmail action.
      // Mark uncertainty first: a lost discard response must never trigger a retry.
      this.draftDisposition='UNCONFIRMED';
      try{await this.discardDraft(Object.freeze({account:candidate.draft.account,draftId:id,operationId:this.composer.operation}));}
      catch{fail('DRAFT_CLEANUP_UNCONFIRMED');}
      this.draftDisposition='DISCARD_REQUESTED';
      return {state:'COMPLETED',draftDisposition:this.draftDisposition};
    });
  }
  summary(){return {state:this.composer.state,operationId:this.composer.operation,mode:this.mode,
    draftDisposition:this.draftDisposition,
    canRevise:this.composer.state==='CANCELLED'&&typeof this.journal.beginRevision==='function',
    cleanupVersion:this.review.generation,
    canCleanup:this.composer.state==='COMPLETED'&&!!this.review.candidate
      &&(!!this.preparedKey||cleanupReceiptMatches(this.cleanupEvidence,this.composer.current))
      &&!this.review.closed&&!this.review.nativeConflict
      &&(!this.preparedKey||snapshotKey(this.review.candidate)===this.preparedKey)
      &&snapshotKey(this.review.candidate)!==this.cleanupRejectedKey
      &&typeof this.discardDraft==='function'&&!this.draftDisposition,
    canCommit:['mock-full','beta-full'].includes(this.mode)&&this.composer.state==='PREPARED'};}
}

async function gmailDraftJournal({storage,locks,account,draftId}) {
  if(!storage||!locks?.request||!account||!draftId)fail('COMPOSE_LOCK_REQUIRED');
  const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(account+'\0'+draftId));
  const key='gmail-operation-v1-'+Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
  const journal={supportsCleanupEvidence:true,load:async()=>(await storage.get(key))[key],
    save:async value=>storage.set({[key]:checkpointCleanupJournal(await journal.load(),value)}),
    bindCleanupReceipt:async row=>storage.set({[key]:bindCleanupReceipt(await journal.load(),row)}),
    claimCleanup:async(operation,evidence,row)=>storage.set({[key]:claimCleanupJournal(await journal.load(),operation,evidence,row)})};
  // Same official draft in another window shares the journal and lock; it cannot
  // allocate a second ID while the previous intent survives. No automatic reset.
  const lockFor=session=>work=>locks.request(key,{ifAvailable:true},async lock=>{
    if(!lock)fail('COMPOSE_BUSY');
    const saved=await journal.load();
    if((saved?.operation_id||null)!==session.composer.operation)fail('QUERY_EXISTING_OPERATION');
    return work();
  });
  return {journal,lockFor};
}
// Attach outside the review renderer's root. No implicit prepare/commit on display.
const messages={REVIEW_CHANGED_CONFIRM_AGAIN:'内容が変わりました。確認画面からやり直してください。',
  DRAFT_CLEANUP_UNAVAILABLE:'送信した版との対応を確認できないため、下書きは残しています。送信結果を確認してGmailで片付けてください。',
  DRAFT_CLEANUP_UNCONFIRMED:'下書きの削除結果を確認できません。Gmailで確認してください。自動再実行はしません。',
  REPLY_CONTEXT_UNSUPPORTED:'返信先メールとスレッドを確認できないため、GMBへ登録していません。',
  QUERY_EXISTING_OPERATION:'既存の操作の結果を確認してください。新しい依頼は作りません。',
  NAS_RECIPIENT_REJECTED:'確認内容の宛先は、現在のNAS試験設定では利用できません。',
  NAS_CAPACITY_UNCONFIRMED:'NASの受付可能数を確認できません。依頼は登録していません。',
  NATIVE_SEND_CONFLICT:'Gmail送信を検出したため、GMB送信を停止しています。',
  LIVE_COMMIT_DISABLED:'今回の試験では送信確定は利用できません。',
  INLINE_MIME_UNSUPPORTED:'本文内で使うCID添付・埋め込み添付は、この段階では登録できません。',
  MIME_ATTACHMENT_AMBIGUOUS:'添付のMIME構造を確定できないため、登録前に停止しました。',
  ATTACHMENT_CONTENT_TYPE_UNSUPPORTED_BY_API:'接続先APIが元の添付形式に未対応のため、登録前に停止しました。',
  RESULT_UNCONFIRMED:'受付結果が不明です。同じ操作の結果だけを確認してください。自動再送はしません。'};
function operationStatusText(state) {
  return '操作の状態：'+state+(state==='PREPARED'?'（まだ送信していません）':state==='COMPLETED'?'（GMB送信・履歴保存は完了しています。同じ内容を再送しないでください。）':'');
}
function mountGmailSendControls(root,session,{compact=false,autoStatus=false,schedule=setTimeout,unschedule=clearTimeout}={}) {
  const doc=root.ownerDocument,prepare=doc.createElement('button'),status=doc.createElement('button'),result=doc.createElement('p');
  prepare.type=status.type='button';prepare.textContent='確認した内容を準備登録';status.textContent='同じ操作の結果を確認';
  if(compact){prepare.textContent='送信内容を確定';status.textContent='送信状況を確認';}
  result.setAttribute('role','status');root.replaceChildren(prepare,status,result);
  let busy=false,commit=null,cancel=null,cleanup=null,cleanupArmed=false,armedVersion=null,failure=null;
  const cleanupLabel='送信済み下書きの片付けを確認';
  let inspect=null,inspection=null,inspectionVersion=null;
  const inspectionResult=doc.createElement('p');inspectionResult.setAttribute('role','status');
  if(typeof session.inspectCleanup==='function'){
    inspect=doc.createElement('button');inspect.type='button';inspect.textContent='片付け可否を照合（削除なし）';
    root.append(inspect,inspectionResult);
  }
  const revise=doc.createElement('button');revise.type='button';revise.textContent='取消済み依頼を残して、編集した内容を再確認';root.append(revise);
  if(typeof session.discardDraft==='function'){
    cleanup=doc.createElement('button');cleanup.type='button';cleanup.textContent=cleanupLabel;root.append(cleanup);
  }
  if(['prepare-cancel-only','beta-full'].includes(session.mode)){
    cancel=doc.createElement('button');cancel.type='button';cancel.textContent='登録をキャンセル（配送なし）';root.append(cancel);
  }
  if(['mock-full','beta-full'].includes(session.mode)){
    commit=doc.createElement('button');commit.type='button';commit.textContent=session.mode==='beta-full'?'確認した内容をGMBで送信':'モックの送信確定';root.append(commit);
  }
  let pollTimer=null,pollCount=0,pollOperation=null,pollStopped=false,disposed=false;
  const processing=new Set(['ACCEPTED','PENDING','SENDING','SMTP_ACCEPTED','HISTORY_PENDING']);
  const armStatus=()=>{
    if(pollTimer!==null){unschedule(pollTimer);pollTimer=null;}
    const state=session.summary();
    if(state.operationId!==pollOperation){pollOperation=state.operationId;pollCount=0;pollStopped=false;}
    if(!autoStatus||disposed||busy||pollStopped||!root.isConnected||!state.operationId||!processing.has(state.state))return;
    if(pollCount>=60){pollStopped=true;failure={code:'STATUS_CHECK_LIMIT',text:'完了確認に時間がかかっています。「送信状況を確認」で同じ依頼の結果を確認してください。再送しないでください。'};result.textContent=failure.text;return;}
    const operation=state.operationId;
    pollTimer=schedule(()=>{
      pollTimer=null;
      if(disposed||!root.isConnected||session.summary().operationId!==operation)return;
      if(busy){armStatus();return;}
      pollCount++;
      // Read the existing operation only. Never prepare, commit, retry SMTP or delete a draft.
      act(()=>session.status(),true);
    },2000);
    pollTimer?.unref?.();
  };
  let debugMode=false;const diagnostics=doc.createElement('p');diagnostics.dataset.gsbOperationDebug='true';diagnostics.hidden=true;if(compact)root.append(diagnostics);
  const describe=state=>!compact?operationStatusText(state):({PREPARED:'送信準備ができました。「この内容で送信」で送信します。',ACCEPTED:'送信処理中です。繰り返し送信しないでください。',COMPLETED:'送信しました。元の下書きは残しています。再送しないでください。',UNKNOWN:'配送結果を確認できません。自動再送はしません。状況を確認してください。',HISTORY_PENDING:'配送済みです。履歴保存を確認中です。再送しないでください。',CANCELLED:'送信準備を取り消しました。',FAILED:'送信処理で問題が発生しました。再送せず状況を確認してください。'}[state]||'送信状況を確認してください。');
  const show=()=>{
    const state=session.summary();prepare.disabled=busy||!!state.operationId||!session.review.candidate;
    if(!state.canCleanup||armedVersion!==state.cleanupVersion){
      cleanupArmed=false;armedVersion=null;if(cleanup)cleanup.textContent=cleanupLabel;
    }
    revise.hidden=!state.canRevise;revise.disabled=busy||!state.canRevise;
    if(state.state==='COMPLETED')result.textContent=state.draftDisposition==='DISCARD_REQUESTED'
      ?'送信記録を保持したまま、この下書きの削除をGmailへ依頼しました。'
      :state.draftDisposition==='UNCONFIRMED'?'下書きの削除結果を確認できません。Gmailで確認してください。自動再実行はしません。':describe(state.state);
    else if(compact)result.textContent=state.operationId?describe(state.state):'';
    if(failure){result.dataset.failureCode=failure.code;result.textContent=failure.text;}
    if(cleanup)cleanup.disabled=busy||!state.canCleanup;
    if(inspect)inspect.disabled=busy||!state.operationId;
    if(inspection&&inspectionVersion!==state.cleanupVersion){inspection=null;inspectionResult.textContent='内容が変わったため、片付け可否は未確認です。';delete inspectionResult.dataset.cleanupCheck;}
    status.disabled=busy||!state.operationId;if(commit)commit.disabled=busy||!state.canCommit;
    if(cancel)cancel.disabled=busy||!['PREPARED','ACCEPTED'].includes(state.state);
    if(compact){
      prepare.hidden=!!state.operationId||!session.review.candidate;
      if(commit){commit.textContent='この内容で送信';commit.hidden=!state.canCommit;}
      status.hidden=!state.operationId||['PREPARED','COMPLETED'].includes(state.state);
      if(cancel){cancel.textContent='送信準備を取り消す';cancel.hidden=state.state!=='PREPARED';}
      if(inspect)inspect.hidden=state.state!=='COMPLETED';if(cleanup)cleanup.hidden=state.state!=='COMPLETED';
      diagnostics.hidden=!debugMode;diagnostics.textContent=debugMode?'操作ID：'+(state.operationId||'なし')+' / 状態：'+(state.state||'未登録'):'';
    }
    armStatus();
  };
  const act=async (work,automatic=false)=>{
    if(busy||disposed)return;if(!automatic){pollCount=0;pollStopped=false;}busy=true;failure=null;delete result.dataset.failureCode;show();
    try{const row=await work();result.textContent=describe(row.state);
      if(row.cleanupCheck){
        inspection=row.cleanupCheck;inspectionVersion=session.summary().cleanupVersion;
        const reasons={MATCHED:'保存済み指紋と現在のMIMEが一致しました。削除は実行していません。',
          MISSING_EVIDENCE:'保存済み指紋がないため、片付け不可です。下書きを残します。',
          VERSION_MISMATCH:'送信した版と異なるため、片付け不可です。編集内容を残します。',
          CLEANUP_ALREADY_ATTEMPTED:'片付けの開始記録があるため、再削除しません。',
          RECEIPT_MISMATCH:'完了記録との対応が一致しないため、下書きを残します。'};
        inspectionResult.textContent=reasons[inspection.reason]||'現在の下書きと完了記録を確定できないため、片付け不可です。';
        inspectionResult.dataset.cleanupCheck=JSON.stringify(inspection);
      }
    }
    catch(error){
      if(automatic)pollStopped=true;
      failure={code:Object.hasOwn(messages,error.message)?error.message:'OPERATION_UNCONFIRMED',
        text:messages[error.message]||'処理を確認できません。状態を確認し、自動再送しないでください。'};
    }
    finally{busy=false;show();}
  };
  prepare.addEventListener('click',()=>act(()=>session.prepare()));status.addEventListener('click',()=>act(()=>session.status()));
  commit?.addEventListener('click',()=>act(()=>session.commit()));show();
  cancel?.addEventListener('click',()=>act(()=>session.cancel()));
  revise.addEventListener('click',()=>act(()=>session.revise()));
  cleanup?.addEventListener('click',()=>{
    const state=session.summary();if(busy||!state.canCleanup){show();return;}
    if(!cleanupArmed||armedVersion!==state.cleanupVersion){cleanupArmed=true;armedVersion=state.cleanupVersion;
      failure=null;delete result.dataset.failureCode;cleanup.textContent='内容を再照合して、この送信済み下書きを片付ける';
      result.textContent='送信済みの版と現在の下書きを再照合してから削除します。新しい編集があれば残します。もう一度押すと実行します。';return;}
    act(()=>session.cleanup({confirmed:true}));
  });
  inspect?.addEventListener('click',()=>act(()=>session.inspectCleanup()));
  return {dispose(){disposed=true;if(pollTimer!==null)unschedule(pollTimer);pollTimer=null;},refresh:show,setDebug(value){debugMode=value===true;show();}};
}
// One explicit send gesture. Reuses the immutable review, durable journal and
// SMTP-once protocol. Existing operations are never recommitted or auto-cleaned.
class NormalSendError extends Error {
  constructor(code,stage,state){super(code);this.stage=stage;this.state=state;}
}
async function sendNormally({session,review,guard=()=>true,onStage=()=>{},wait=ms=>new Promise(r=>setTimeout(r,ms))}){
  let stage='review';
  const check=()=>{if(!guard())throw Error('REVIEW_CHANGED_CONFIRM_AGAIN');};
  const progress=name=>{stage=name;onStage(name);};
  try{
    if(session.summary().operationId)throw Error('QUERY_EXISTING_OPERATION');
    const saving=new Set(['WAIT_SAVED_DRAFT','WAIT_ATTACHMENT_UPLOAD','DRAFT_BINDING_INVALID','DRAFT_VERSION_CHANGED','MIME_VERSION_CHANGED','MIME_CHANGED_DURING_READ','FORM_MIME_MISMATCH','FORM_MIME_TEXT_MISMATCH','FORM_MIME_IMAGE_MISMATCH','FORM_MIME_ATTACHMENT_MISMATCH','FORM_MIME_HTML_MISMATCH']);
    // Gmail's Send also waits for its pending draft/upload save. These are GETs
    // only, before any intent exists. User edits/closing still cancel this gesture.
    for(let attempt=0;;attempt++){
      check();let reason;
      try{const result=await review();if(result?.reason==='REVIEW_READY_DELIVERY_DISABLED')break;reason=result?.reason||'LATEST_REVIEW_REQUIRED';}
      catch(error){reason=error.message;}
      if(!saving.has(reason)||attempt>=5)throw Error(reason);
      await wait(1000);
    }
    check();progress('prepare');await session.prepare();
    check();progress('commit');let row=await session.commit();
    const operation=session.summary().operationId;
    progress('status');
    for(let count=0;['ACCEPTED','PENDING','SENDING','SMTP_ACCEPTED','HISTORY_PENDING'].includes(row.state);count++){
      if(count>=60)throw Error('STATUS_CHECK_LIMIT');
      await wait(2000);check();
      if(session.summary().operationId!==operation)throw Error('QUERY_EXISTING_OPERATION');
      row=await session.status();
    }
    if(row.state!=='COMPLETED')throw Error(row.state==='UNKNOWN'?'UNKNOWN_DO_NOT_RESEND':'SEND_NOT_COMPLETED');
    check();progress('cleanup');
    // User's normal send action includes cleanup, but only for this new operation
    // after verified SMTP/history completion and unchanged selected draft proof.
    const cleaned=await session.cleanup({confirmed:true});
    if(cleaned.draftDisposition!=='DISCARD_REQUESTED')throw Error('DRAFT_CLEANUP_UNCONFIRMED');
    return cleaned;
  }catch(error){throw new NormalSendError(error?.message||'OPERATION_UNCONFIRMED',stage,session.summary().state);}
}
globalThis.GsbPrepareRuntime=Object.freeze({GmailSendSession,operationId,deliveryDTO,nasSenderBindings,mountGmailSendControls,sendNormally});
})();
