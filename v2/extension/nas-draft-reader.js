// NAS supplies only the selected draft snapshot, never Gmail credentials.
import {GmailMimeReader} from './gmail-mime-reader.js';
// Gmail full headers unfold References differently from the raw MIME parser.
// Accept only whitespace between identical, ordered Message-ID tokens.
function sameMessageIds(left,right,{single=false}={}) {
  const tokens=value=>{
    if(typeof value!=='string'||value.length>16384||/[^\x20-\x7e\t\r\n]/.test(value)
      ||/\r(?!\n)|\n(?![ \t])/.test(value))return null;
    const items=value.trim()?value.trim().split(/[ \t\r\n]+/):[];
    if(items.length>(single?1:64)||items.some(v=>!/^<[^\s<>@]+@[^\s<>@]+>$/.test(v)))return null;
    return items;
  };
  const a=tokens(left),b=tokens(right);
  return !!a&&!!b&&a.length===b.length&&a.every((v,i)=>v===b[i]);
}
export class NasDraftReader {
  constructor({readSnapshot,account,onDiagnostic=()=>{},presentationOnly=false}){this.readSnapshot=readSnapshot;this.account=account;this.onDiagnostic=onDiagnostic;this.presentationOnly=presentationOnly===true;}
  async read(id){
    let stage='DRAFT_ID';
    const report=(state,code='')=>{try{this.onDiagnostic({stage:state,code});}catch{}};
    try {
    if(typeof id!=='string'||! /^[\w-]{1,160}$/.test(id))throw Error('DRAFT_ID_INVALID');
    stage='SNAPSHOT_REQUEST';report(stage);
    const bundle=await this.readSnapshot(id);
    stage='MIME_PARSE';report(stage);
    const get=async(path,params)=>{
      if(path==='profile')return bundle.profile;
      if(path==='drafts/'+id&&params.format==='raw')return bundle.raw;
      if(path==='drafts/'+id&&params.format==='full')return bundle.full;
      const prefix='messages/'+bundle.full?.message?.id+'/attachments/';
      if(path.startsWith(prefix)&&Object.hasOwn(bundle.attachmentBodies||{},path.slice(prefix.length)))
        return bundle.attachmentBodies[path.slice(prefix.length)];
      throw Error('DRAFT_GET_UNAVAILABLE');
    };
    const draft=await new GmailMimeReader({get,account:this.account,limits:bundle.attachment_limits,compact:bundle.snapshot_version===2,presentationOnly:this.presentationOnly}).read(id);
    stage='CONTEXT_CHECK';report(stage);
    if(bundle.forwardContext){
      const c=bundle.forwardContext;
      if(c.draftId!==id||c.threadId!==draft.threadId||c.delivery!=='new-message'||bundle.replyContext
        ||!sameMessageIds(c.inReplyTo,draft.replyHeaders.inReplyTo,{single:true})
        ||!sameMessageIds(c.references,draft.replyHeaders.references))
        throw Error('FORWARD_CONTEXT_INVALID');
      draft.forwardContext={...structuredClone(c),...draft.replyHeaders};
    }
    if(bundle.replyContext){
      const c=bundle.replyContext;
      if(c.draftId!==id||c.threadId!==draft.threadId||c.parentId!==draft.replyHeaders.inReplyTo
        ||c.subject!==draft.dto.subject||!Array.isArray(c.references)
        ||c.references.join(' ')!==[...new Set(draft.replyHeaders.references.trim().split(/\s+/).filter(v=>v!==c.parentId)),c.parentId].join(' ')
        ||typeof c.alias!=='string'||c.alias.length>16000||!/^reply-v1\.[A-Za-z0-9_-]+\.[a-f0-9]{64}$/.test(c.alias)
        ||!Array.isArray(c.suggestedSenderIds)||c.suggestedSenderIds.some(v=>typeof v!=='string'||! /^[a-z0-9_-]{1,64}$/.test(v)))throw Error('REPLY_CONTEXT_INVALID');
      draft.replyContext=structuredClone(c);
    }
    report('COMPLETE');return draft;
    }catch(error){
      const allowed=new Set(['DRAFT_ID_INVALID','AUTH_REQUIRED','AUTH_REFRESH_UNAVAILABLE','AUTH_REFRESH_UNCONFIRMED',
        'ACCESS_DENIED','NOT_FOUND','API_UNAVAILABLE','CONNECTION_UNCONFIRMED','RESPONSE_INVALID','ROUTE_REJECTED',
        'CAPABILITIES_REJECTED','PROFILE_CHANGED','RATE_LIMITED','MIME_VERSION_CHANGED','MIME_CHANGED_DURING_READ',
        'MIME_PART_SIZE_MISMATCH','MIME_ENCODING_INVALID','GMAIL_ACCOUNT_MISMATCH','FORWARD_CONTEXT_INVALID','REPLY_CONTEXT_INVALID']);
      report(stage,allowed.has(error?.message)?error.message:error instanceof TypeError?'TYPE_ERROR':'READ_FAILED');
      throw error;
    }
  }
}
