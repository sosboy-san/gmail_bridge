// One explicit send gesture. Reuses the immutable review, durable journal and
// SMTP-once protocol. Existing operations are never recommitted or auto-cleaned.
export class NormalSendError extends Error {
  constructor(code,stage,state){super(code);this.stage=stage;this.state=state;}
}
export async function sendNormally({session,review,guard=()=>true,onStage=()=>{},wait=ms=>new Promise(r=>setTimeout(r,ms))}){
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
