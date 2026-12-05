// Only hashes and public operation/receipt identifiers may cross the journal boundary.
const cleanupHex32=/^[a-f0-9]{32}$/,cleanupHex64=/^[a-f0-9]{64}$/;
export function cleanupEvidence(value) {
  if(!value||typeof value!=='object'||Array.isArray(value)
    ||Object.keys(value).sort().join(',')!=='digest,disposition,fingerprint,job_id,nonce,version'
    ||value.version!==1||!cleanupHex32.test(value.nonce)||!cleanupHex64.test(value.fingerprint)
    ||!((value.job_id===null&&value.digest===null)||(cleanupHex32.test(value.job_id)&&cleanupHex64.test(value.digest)))
    ||![null,'ATTEMPTED'].includes(value.disposition))throw Error('DRAFT_CLEANUP_EVIDENCE_INVALID');
  return structuredClone(value);
}
export async function cleanupFingerprint(key,nonce) {
  if(typeof key!=='string'||!cleanupHex32.test(nonce))throw Error('DRAFT_CLEANUP_EVIDENCE_INVALID');
  const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode('gsb-draft-cleanup-v1\0'+nonce+'\0'+key));
  return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
}
export async function newCleanupEvidence(key) {
  const nonce=crypto.randomUUID().replaceAll('-','');
  return {version:1,nonce,fingerprint:await cleanupFingerprint(key,nonce),job_id:null,digest:null,disposition:null};
}
export function cleanupReceiptMatches(evidence,row) {
  return !!evidence&&!!row&&evidence.job_id===row.job_id&&evidence.digest===row.digest;
}
export function checkpointCleanupJournal(saved,value) {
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
export function bindCleanupReceipt(saved,row) {
  if(!saved?.cleanup_evidence)return saved;
  const evidence=cleanupEvidence(saved.cleanup_evidence);
  if(row.operation_id!==saved.operation_id||!cleanupHex32.test(row.job_id)||!cleanupHex64.test(row.digest))throw Error('INVALID_RECEIPT');
  if(evidence.job_id!==null&&!cleanupReceiptMatches(evidence,row))throw Error('RECEIPT_CHANGED');
  return {...saved,cleanup_evidence:{...evidence,job_id:row.job_id,digest:row.digest}};
}
export function claimCleanupJournal(saved,operation,evidence,row) {
  const stored=cleanupEvidence(saved?.cleanup_evidence),expected=cleanupEvidence(evidence);
  if(saved.operation_id!==operation||row.operation_id!==operation||row.state!=='COMPLETED'
    ||!cleanupReceiptMatches(stored,row)||stored.nonce!==expected.nonce||stored.fingerprint!==expected.fingerprint
    ||stored.disposition!==null)throw Error('DRAFT_CLEANUP_UNAVAILABLE');
  return {...saved,cleanup_evidence:{...stored,disposition:'ATTEMPTED'}};
}
