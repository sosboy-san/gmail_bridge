// Shared D3 protocol integration. Production trial is prepare-only by construction.
import {Composer,validateDraft,receipt} from './protocol.js';
import {capabilities} from './nas-connection.js';
import {cleanupEvidence,cleanupFingerprint,newCleanupEvidence,cleanupReceiptMatches,checkpointCleanupJournal,bindCleanupReceipt,claimCleanupJournal} from './draft-cleanup-evidence.js';
const fail=code=>{throw Error(code);};
const copy=value=>structuredClone(value);
export function nasSenderBindings(value) {
  const cap=capabilities(value);
  // Current API exposes an authoritative address only in its single-account D3 profile.
  // Never guess an address from a sender ID or reuse the probe's external-a/b aliases.
  if(cap.sender_bindings)return cap.sender_bindings.map(b=>({id:b.id,name:b.display_name||b.address,address:b.address,historyAccountId:b.history_account_id,gmailMailbox:b.gmail_mailbox}));
  if(!['smtp_gmail_trial','smtp_gmail_beta'].includes(cap.mode)||cap.senders.length!==1)fail('ACCOUNT_MAPPING_UNAVAILABLE');
  return [{id:cap.senders[0],name:'NAS登録アカウント',address:cap.sender_address,
    historyAccountId:cap.history_account_id}];
}
export function deliveryDTO(candidate,capability) {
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
export class GmailSendSession {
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

export async function gmailDraftJournal({storage,locks,account,draftId}) {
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
