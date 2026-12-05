(()=>{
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

// Compare what is being sent, not Gmail's generated editor markup.
// Saved MIME remains unchanged. Layout/classes/formatting do not identify a draft.
function gmailComposeMeaning(html,Parser=globalThis.DOMParser){
 const doc=new Parser().parseFromString(html||'','text/html'),links=[],images=[];
 const link=value=>{try{const u=new URL(value);return u.href;}catch{return value;}};
 for(const node of doc.querySelectorAll('script,style'))node.remove();
 for(const chip of doc.querySelectorAll('div.gmail_drive_chip')){
  // Gmail's live editor surrounds a Drive chip with U+200B caret anchors.
  // Saved MIME omits them. Remove only boundary anchors, never body-wide ZWJ/ZWNJ.
  const before=chip.previousSibling,after=chip.nextSibling;
  if(before?.nodeType===3)before.data=before.data.replace(/\u200b(?=[\s\u200b]*$)/gu,'');
  if(after?.nodeType===3)after.data=after.data.replace(/^[\s\u200b]*/u,value=>value.replace(/\u200b/g,''));
  const a=chip.querySelector('a[href]');
  if(a){links.push(link(a.getAttribute('href')));const text=doc.createTextNode(chip.textContent||'');chip.replaceWith(text);}
 }
 for(const a of doc.querySelectorAll('a[href]'))links.push(link(a.getAttribute('href')));
 for(const img of doc.querySelectorAll('img')){
  const glyph=img.getAttribute('data-emoji')||img.getAttribute('data-goomoji')||'',alt=img.getAttribute('alt')||'';
  let u;try{u=new URL(img.getAttribute('src'));}catch{}
  if(glyph&&glyph===alt&&glyph.length<=40&&/\p{Extended_Pictographic}/u.test(glyph)&&u?.protocol==='https:'&&u.hostname==='fonts.gstatic.com'&&u.pathname.startsWith('/s/e/notoemoji/'))img.replaceWith(doc.createTextNode(glyph));
  else{const src=img.getAttribute('src')||'';let original=src;
   try{
    const parsed=new URL(src,'https://mail.google.com/'),surl=img.getAttribute('data-surl')||'';
    // The editor's temporary blob URL is not MIME identity. Gmail retains the
    // real Content-ID in data-surl; the selected snapshot must contain that CID.
    const gmailBlob=parsed.protocol==='blob:'&&parsed.origin==='https://mail.google.com';
    const gmailAttachment=parsed.protocol==='https:'&&['mail.google.com','mail-attachment.googleusercontent.com'].includes(parsed.hostname);
    if((gmailBlob||gmailAttachment)&&/^cid:[^\s<>]+$/i.test(surl))original=surl;
    else if(/^ci[0-9]+\.googleusercontent\.com$/.test(parsed.hostname)&&/^#https?:\/\//.test(parsed.hash))original=new URL(parsed.hash.slice(1)).href;
   }catch{}
   images.push({src:original,alt});img.replaceWith(doc.createTextNode('\ufffc'));}
 }
 // textContent drops BR and visual block boundaries. Preserve line meaning first,
 // then compare whitespace-insensitively like the existing recipient/body adapter.
 for(const br of doc.querySelectorAll('br'))br.replaceWith(doc.createTextNode('\n'));
 for(const block of doc.querySelectorAll('div,p,li,blockquote,tr,td,th,h1,h2,h3,h4,h5,h6'))block.append(doc.createTextNode('\n'));
 return {text:doc.body.textContent.replace(/\s+/gu,' ').trim(),links:links.sort(),images};
}
function sameGmailComposeMeaning(shown,saved,Parser=globalThis.DOMParser){
 const a=gmailComposeMeaning(shown,Parser),b=gmailComposeMeaning(saved,Parser);
 return {text:a.text===b.text,links:JSON.stringify(a.links)===JSON.stringify(b.links),
  images:a.images.length===b.images.length&&a.images.every((image,i)=>image.src===b.images[i].src&&image.alt===b.images[i].alt)};
}
function sameGmailRecipients(shown,saved){
 const key=(v,k)=>JSON.stringify((v[k]||[]).map(a=>a.toLowerCase()).sort());
 return ['to','cc','bcc'].every(k=>key(shown,k)===key(saved,k));
}
// Conservative MIME classification; a CID header alone does not make an inline part.
function cid(value) {
  if(!value)return null;
  const text=value.trim().replace(/^<([^<>]+)>$/,'$1');
  if(!/^[!#-'*+\-/0-9=?A-Z^_`a-z{|}~.@]+$/.test(text))throw Error('MIME_CID_AMBIGUOUS');
  return text;
}
function htmlCidReferences(html) {
  // Decode URL-relevant numeric entities/CSS escapes before detecting schemes.
  // A CID-like value anywhere else is conservatively unsupported, never discarded.
  let value=(html||'').replace(/&#(x[0-9a-f]+|[0-9]+);?/gi,(_,n)=>{
    const cp=n[0].toLowerCase()==='x'?parseInt(n.slice(1),16):Number(n);
    if(!Number.isInteger(cp)||cp>0x10ffff||cp===0)throw Error('MIME_CID_AMBIGUOUS');
    return String.fromCodePoint(cp);
  }).replace(/&colon;/gi,':').replace(/&(?:Tab|NewLine);/g,'');
  value=value.replace(/\\([0-9a-f]{1,6})\s?/gi,(_,n)=>String.fromCodePoint(parseInt(n,16)))
    .replace(/\\([^0-9a-f\r\n])/gi,'$1');
  const refs=new Set();
  for(const match of value.matchAll(/\bcid[\t\r\n ]*:[\t\r\n ]*([^\s"'<>);]+)/gi)) {
    let decoded;try{decoded=decodeURIComponent(match[1]);}catch{throw Error('MIME_CID_AMBIGUOUS');}
    refs.add(cid(decoded));
  }
  if(/\bcid\s*:/i.test(value)&&refs.size===0)throw Error('MIME_CID_AMBIGUOUS');
  return refs;
}
function classifyGmailAttachments(attachments,html) {
  const refs=htmlCidReferences(html),ids=new Set();
  for(const file of attachments) {
    // Gmail sometimes uses an empty Content-ID for an ordinary attachment.
    const id=file.disposition==='attachment'&&file.content_id?.trim()==='<>'?null:cid(file.content_id);
    if(id&&ids.has(id))throw Error('MIME_CID_AMBIGUOUS');
    if(id)ids.add(id);
    const ancestors=file.mime_ancestors||[];
    const known=ancestors.every(t=>['multipart/mixed','multipart/alternative','multipart/related'].includes(t));
    let kind;
    if(id&&refs.has(id))kind='cid-referenced';
    else if(file.disposition==='inline')kind='inline';
    else if(known&&!ancestors.includes('multipart/related')&&file.disposition==='attachment'&&file.name)kind='regular';
    else if(known&&!id&&!file.disposition&&!ancestors.includes('multipart/related')&&file.name)kind='regular';
    else kind='ambiguous';
    file.attachment_kind=kind;
    file.inline=kind==='inline'||kind==='cid-referenced';
  }
  // A reference with no matching part is also unsafe to flatten into a normal message.
  if([...refs].some(id=>!ids.has(id)))throw Error('MIME_CID_UNRESOLVED');
  return attachments;
}
// Gmail adapter boundary: GET is supplied by a future authenticated broker.
// No token storage, OAuth initiation, NAS transport or write method exists here.
const fail=code=>{throw new Error(code);};
const bytes=(value,limit=1500000)=>{
  if(typeof value!=='string'||value.length>limit||!/^[\w=-]*$/.test(value))fail('MIME_ENCODING_INVALID');
  return Uint8Array.from(atob(value.replaceAll('-','+').replaceAll('_','/')),c=>c.charCodeAt(0));
};
const encoded=values=>{let s='';for(const b of values)s+=String.fromCharCode(b);return btoa(s);};
const header=(part,name)=>{
  const values=(part.headers||[]).filter(h=>h.name.toLowerCase()===name.toLowerCase());
  if(values.length>1)fail('MIME_DUPLICATE_HEADER');
  return values[0]?.value||'';
};
function addresses(value) {
  if(!value)return [];
  // Conservative mailbox subset; unsupported lists are blocked, never silently truncated.
  const matches=value.match(/(?:"[^"\r\n]*"|[^,"\r\n])+/g)||[];
  return matches.map(item=>{
    const text=item.trim(),m=text.match(/^(?:[^<>]*<)?([^\s<>@,;]+@[^\s<>@,;]+)>?$/);
    if(!m)fail('MIME_ADDRESS_UNSUPPORTED');return m[1];
  });
}
function decodedHeader(value) {
  return value.replace(/=\?([^?]+)\?([bq])\?([^?]*)\?=/gi,(_,charset,kind,data)=>{
    let raw;
    if(kind.toLowerCase()==='b')raw=Uint8Array.from(atob(data),c=>c.charCodeAt(0));
    else {
      const text=data.replaceAll('_',' ').replace(/=([0-9a-f]{2})/gi,(_,hex)=>String.fromCharCode(parseInt(hex,16)));
      raw=Uint8Array.from(text,c=>c.charCodeAt(0));
    }
    return new TextDecoder(charset,{fatal:true}).decode(raw);
  });
}

class GmailMimeReader {
  constructor({get,account,limits=null,compact=false,presentationOnly=false}) {this.get=get;this.account=account;this.limits=limits;this.compact=compact;this.presentationOnly=presentationOnly===true;}
  async read(draftId) {
    if(typeof draftId!=='string'||!/^[\w-]{1,160}$/.test(draftId))fail('DRAFT_ID_INVALID');
    const account=await this.get('profile',{});
    if(account.emailAddress?.toLowerCase()!==this.account.toLowerCase())fail('GMAIL_ACCOUNT_MISMATCH');
    const path='drafts/'+draftId;
    const first=await this.get(path,{format:'raw'});
    const full=await this.get(path,{format:'full'});
    for(const draft of [first,full])if(draft.id!==draftId||!draft.message?.labelIds?.includes('DRAFT'))fail('DRAFT_BINDING_INVALID');
    if(typeof first.message.id!=='string'||!/^[\w-]{1,160}$/.test(first.message.id)||full.message.id!==first.message.id)fail('MIME_VERSION_CHANGED');
    if(first.message.threadId!==full.message.threadId)fail('MIME_VERSION_CHANGED');
    let rawVersion=first.message.raw;
    if(this.compact){
      if(!/^[a-f0-9]{64}$/.test(first.message.raw_sha256)||!Number.isSafeInteger(first.message.raw_size)||first.message.raw_size<0||first.message.raw_size>(this.limits?.mime_bytes??1048576))fail('MIME_ENCODING_INVALID');
      rawVersion=first.message.raw_sha256+':'+first.message.raw_size;
    }else{const raw=bytes(first.message.raw);if(raw.length>1024*1024)fail('MIME_SIZE');}
    const dto={to:addresses(header(full.message.payload,'To')),cc:addresses(header(full.message.payload,'Cc')),
      bcc:addresses(header(full.message.payload,'Bcc')),subject:decodedHeader(header(full.message.payload,'Subject')),
      text:'',html:null,attachments:[]};
    let parts=0,total=0;
    const visit=async(part,depth=0,ancestors=[])=>{
      if(++parts>80||depth>12)fail('MIME_COMPLEXITY');
      if(part.mimeType?.startsWith('multipart/')){
        if(!['multipart/mixed','multipart/alternative','multipart/related'].includes(part.mimeType))fail('MIME_STRUCTURE_UNSUPPORTED');
        if(!part.parts?.length)fail('MIME_MULTIPART_EMPTY');
        for(const child of part.parts)await visit(child,depth+1,[...ancestors,part.mimeType]);return;
      }
      if(part.mimeType?.startsWith('message/'))fail('MIME_STRUCTURE_UNSUPPORTED');
      let body=part.body||{},data=body.data;
      if(body.attachmentId){
        if(!/^[\w-]{1,500}$/.test(body.attachmentId))fail('ATTACHMENT_ID_INVALID');
        const result=await this.get('messages/'+full.message.id+'/attachments/'+body.attachmentId,{});data=result.data;
      }
      const value=bytes(data||'',this.limits?Math.ceil((this.limits.attachment_bytes+131072)/3)*4:1500000);total+=value.length;if(total>(this.limits?this.limits.attachment_bytes+131072:700000))fail('MIME_SIZE');
      if(body.size!==undefined&&body.size!==value.length)fail('MIME_PART_SIZE_MISMATCH');
      const disposition=header(part,'Content-Disposition').split(';')[0].trim().toLowerCase();
      if(disposition&&!['attachment','inline'].includes(disposition))fail('MIME_STRUCTURE_UNSUPPORTED');
      if(part.filename||disposition||!['text/plain','text/html'].includes(part.mimeType)){
        if(!part.filename&&!(this.limits?.inline_images&&header(part,'Content-ID')&&part.mimeType?.startsWith('image/')))fail('MIME_UNNAMED_PART_UNSUPPORTED');
        dto.attachments.push({name:decodedHeader(part.filename||'inline-image'),content_type:part.mimeType,data_b64:encoded(value),
          content_type_header:header(part,'Content-Type')||part.mimeType,disposition,mime_ancestors:ancestors,
          inline:disposition==='inline',content_id:header(part,'Content-ID')||null});
      } else {
        const charset=header(part,'Content-Type').match(/charset\s*=\s*"?([^;"\s]+)/i)?.[1]||'utf-8';
        const text=new TextDecoder(charset,{fatal:true}).decode(value);
        if(part.mimeType==='text/plain'){if(dto.text)fail('MIME_MULTIPLE_TEXT_PARTS');dto.text=text;}
        else {if(dto.html!==null)fail('MIME_MULTIPLE_HTML_PARTS');dto.html=text;}
      }
    };
    await visit(full.message.payload);
    classifyGmailAttachments(dto.attachments,dto.html);
    // Saved incomplete drafts are displayable, but never delivery candidates.
    if(!this.presentationOnly)validateDraft(dto,this.limits);
    const last=await this.get(path,{format:'raw'});
    if(last.id!==draftId||last.message?.id!==first.message.id||last.message?.raw!==first.message.raw
      ||last.message?.raw_sha256!==first.message.raw_sha256||last.message?.raw_size!==first.message.raw_size
      ||last.message?.threadId!==first.message.threadId
      ||!last.message?.labelIds?.includes('DRAFT'))fail('MIME_CHANGED_DURING_READ');
    return {...(this.presentationOnly?{presentationOnly:true}:{}),account:this.account,draftId,messageId:first.message.id,threadId:first.message.threadId||null,
      rawVersion,nativeFrom:decodedHeader(header(full.message.payload,'From')),
      replyHeaders:{inReplyTo:header(full.message.payload,'In-Reply-To'),references:header(full.message.payload,'References')},dto};
  }
}
// NAS supplies only the selected draft snapshot, never Gmail credentials.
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
class NasDraftReader {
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
// Per-compose review only. No Composer/prepare/commit dependency or delivery capability.
const clone=value=>structuredClone(value);
const freeze=value=>{if(value&&typeof value==='object'){Object.values(value).forEach(freeze);Object.freeze(value);}return value;};
class GmailReview {
  constructor({adapter,reader,senders,onChange=()=>{},timeoutMs=10000}) {
    if(!Number.isFinite(timeoutMs)||timeoutMs<1||timeoutMs>15000)throw Error('REVIEW_TIMEOUT_INVALID');
    this.timeoutMs=timeoutMs;
    this.adapter=adapter;this.reader=reader;this.senders=new Map(senders.map(s=>[s.id,freeze(clone(s))]));
    this.sender='gmail';this.generation=0;this.ticket=0;this.active=null;this.candidate=null;
    this.closed=false;this.reason='EDITING';this.onChange=onChange;
    this.unsubscribe=adapter.subscribe(event=>{
      if(event==='destroy')this.closed=true;
      if(event==='sending'||event==='sent'||event==='cancelFailed')this.nativeConflict=true;
      this.invalidate(event==='destroy'?'COMPOSE_CLOSED':'REVIEW_REQUIRED');
    });
  }
  state(){return {sender:this.sender,generation:this.generation,reason:this.reason,candidate:this.candidate,
    integratedSendEnabled:false,bridgeJobs:0,prepareCalls:0,commitCalls:0};}
  publish(reason){this.reason=reason;this.onChange(this.state());return this.state();}
  invalidate(reason='REVIEW_REQUIRED'){this.generation++;this.ticket++;this.active=null;this.candidate=null;this.publish(reason);}
  selectSender(id){
    if(id!=='gmail'&&!this.senders.has(id))throw Error('SENDER_INVALID');
    if(this.closed)return;
    if(id!==this.sender){this.sender=id;this.invalidate('SENDER_CHANGED_REVIEW_REQUIRED');}
  }
  review(){
    if(this.active)return this.active;
    const ticket=++this.ticket,generation=this.generation,sender=this.sender;
    const run=async()=>{
      try {
        if(this.closed)throw Error('COMPOSE_CLOSED');
        if(sender==='gmail')throw Error('USE_GMAIL_NATIVE_SEND');
        if(this.nativeConflict)throw Error('NATIVE_SEND_CONFLICT');
        const before=this.adapter.observe();
        if(!before.compatible||!before.cancelRegistered)throw Error('GMAIL_COMPATIBILITY_FAILED');
        if(before.uploading!==false)throw Error('WAIT_ATTACHMENT_UPLOAD');
        if(!before.saved)throw Error('WAIT_SAVED_DRAFT');
        this.publish('READING_LATEST_MIME');
        let timer;
        const read=async()=>{
          const id=await this.adapter.getDraftId(),mime=await this.reader.read(id);
          if(await this.adapter.getDraftId()!==id)throw Error('DRAFT_CHANGED_DURING_READ');
          return {id,mime};
        };
        let id,mime;
        try {({id,mime}=await Promise.race([read(),new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('MIME_READ_TIMEOUT')),this.timeoutMs);})]));}
        finally {clearTimeout(timer);}
        const after=this.adapter.observe();
        if(ticket!==this.ticket||generation!==this.generation||sender!==this.sender)return {reason:'STALE_REVIEW_DISCARDED'};
        if(!after.saved||after.uploading!==false||!after.compatible||!after.cancelRegistered
          ||before.revision!==after.revision||before.composeKind!==after.composeKind)throw Error('DRAFT_CHANGED_DURING_READ');
        if(mime.presentationOnly===true)throw Error('PRESENTATION_ONLY_DRAFT');
        if(mime.draftId!==id||mime.account!==before.account||mime.account!==after.account)throw Error('DRAFT_ACCOUNT_MISMATCH');
        const composeKind=after.composeKind||'new';
        if(!['new','reply','forward'].includes(composeKind))throw Error('GMAIL_COMPATIBILITY_FAILED');
        if(composeKind==='forward'&&(mime.replyContext||((mime.replyHeaders?.inReplyTo||mime.replyHeaders?.references)&&!mime.forwardContext)))
          throw Error('FORWARD_REPLY_HEADERS_UNSUPPORTED');
        // Adapter must compare current recipients/subject/body/attachment metadata with saved MIME.
        if(!this.adapter.matches(mime))throw Error('FORM_MIME_MISMATCH');
        this.candidate=freeze({sender:clone(this.senders.get(sender)),generation,draft:{...clone(mime),composeKind}});
        return this.publish('REVIEW_READY_DELIVERY_DISABLED');
      } catch(error) {
        if(ticket!==this.ticket)return {reason:'STALE_REVIEW_DISCARDED'};
        this.candidate=null;
        const allowed=new Set(['PRESENTATION_ONLY_DRAFT','COMPOSE_CLOSED','USE_GMAIL_NATIVE_SEND','NATIVE_SEND_CONFLICT','GMAIL_COMPATIBILITY_FAILED',
          'WAIT_ATTACHMENT_UPLOAD','DRAFT_CAPACITY_EXCEEDED','DRAFT_VERSION_CHANGED','DRAFT_GOOGLE_AUTH_REQUIRED','DRAFT_GOOGLE_ACCESS_DENIED','DRAFT_NOT_FOUND','DRAFT_RATE_LIMITED','DRAFT_PROVIDER_UNAVAILABLE','DRAFT_READ_FAILED','ATTACHMENT_SIZE','MIME_SIZE','BODY_SIZE','MIME_COMPLEXITY','MIME_STRUCTURE_UNSUPPORTED','MIME_UNNAMED_PART_UNSUPPORTED','INLINE_MIME_UNSUPPORTED','MIME_ATTACHMENT_AMBIGUOUS','MIME_CID_UNRESOLVED','MIME_CID_AMBIGUOUS','AUTH_REQUIRED','ACCESS_DENIED','NOT_FOUND','API_UNAVAILABLE','CONNECTION_UNCONFIRMED','WAIT_SAVED_DRAFT','DRAFT_CHANGED_DURING_READ','DRAFT_ACCOUNT_MISMATCH','FORM_MIME_MISMATCH','FORM_MIME_IMAGE_MISMATCH','FORM_MIME_TEXT_MISMATCH','FORM_MIME_HTML_MISMATCH','FORM_MIME_ATTACHMENT_MISMATCH','DRAFT_BINDING_INVALID',
          'MIME_CHANGED_DURING_READ','MIME_VERSION_CHANGED','GMAIL_ACCOUNT_MISMATCH','MIME_READ_TIMEOUT','FORWARD_REPLY_HEADERS_UNSUPPORTED']);
        return this.publish(allowed.has(error.message)?error.message:'MIME_READ_FAILED');
      } finally {if(ticket===this.ticket)this.active=null;}
    };
    // Defer execution so even an immediate failure cannot leave a stale active promise.
    this.active=Promise.resolve().then(run);return this.active;
  }
  dispose(){this.closed=true;this.invalidate('COMPOSE_CLOSED');this.unsubscribe?.();}
}

function renderGmailReview(root,state,doc=root.ownerDocument,{bridgeSending=false,compact=false,debug=false}={}) {
  root.replaceChildren();
  const line=(label,value)=>{const p=doc.createElement('p');p.textContent=label+'：'+value;root.append(p);};
  if(compact){
    if(!state.candidate){line('確認',reviewMessage(state.reason));return;}
    const {sender,draft}=state.candidate,{dto}=draft;
    line('送信元',sender.address);
    for(const key of ['to','cc','bcc'])if(dto[key].length)line({to:'宛先',cc:'Cc',bcc:'Bcc'}[key],dto[key].join(', '));
    line('件名',dto.subject);
    if(/https:\/\/(?:drive|docs)\.google\.com\//i.test(dto.html||dto.text))line('Driveリンク','本文のリンクとして送信します。宛先が開ける共有設定か確認してください（GMBでは共有権限を変更しません）。');
    const body=doc.createElement('details'),summary=doc.createElement('summary'),text=doc.createElement('p');
    summary.textContent='本文を確認';text.textContent=dto.text||'HTML形式の本文です。Gmailの編集画面で内容を確認してください。';body.append(summary,text);root.append(body);
    line('添付',dto.attachments.length?dto.attachments.map(a=>a.name+'（'+atob(a.data_b64).length+' バイト）').join('、'):'なし');
    if(debug){
      const details=doc.createElement('details'),heading=doc.createElement('summary'),content=doc.createElement('div');heading.textContent='デバッグ情報';
      renderGmailReview(content,state,doc,{bridgeSending});details.append(heading,content);root.append(details);
      const ids=doc.createElement('p');ids.textContent='draft ID：'+draft.draftId;content.append(ids);
    }
    return;
  }
  line('状態',reviewMessage(state.reason));
  if(!state.candidate)return;
  const {sender,draft}=state.candidate,{dto}=draft;
  line('GMB送信元',`${sender.name} <${sender.address}>`);
  if(draft.nativeFrom)line('Gmail下書きのFrom（参考）',draft.nativeFrom);
  if(draft.composeKind==='forward'){
    line('操作','手動転送（返信先スレッドを指定せず、新しい送信履歴を作ります）');
    if(draft.forwardContext?.inReplyTo||draft.forwardContext?.references)
      line('Gmail内の参照情報','転送下書きの返信ヘッダーは保持して照合します。配送メールには返信ヘッダーを付けません。');
  }
  if(draft.replyContext){
    line('返信対象',draft.replyContext.parentId);
    line('返信スレッド',draft.replyContext.threadId);
    line('受信ラベルからの送信元候補',(draft.replyContext.suggestedSenderIds||[]).join('、')||'対応なし・現在の選択を使用');
  }
  for(const key of ['to','cc','bcc'])line(key.toUpperCase(),dto[key].join(', '));
  line('件名',dto.subject);
  line('本文',dto.text||'テキスト本文なし。下記のHTMLソースを確認してください。');
  if(dto.html!==null){const details=doc.createElement('details'),summary=doc.createElement('summary'),pre=doc.createElement('pre');
    summary.textContent='HTML本文（安全なソース表示）';pre.textContent=dto.html;details.append(summary,pre);root.append(details);}
  line('添付',dto.attachments.length?dto.attachments.map(a=>`${a.name} (${atob(a.data_b64).length} bytes / ${a.content_type_header||a.content_type||'application/octet-stream'}${a.inline?' / inline':''})`).join('、'):'なし');
  line('配送',bridgeSending?'確認後、下の「GMBで送信」で送信します。内容表示だけでは送信しません。':'ローカル確認のみ。送信依頼は作成していません。');
  if(!bridgeSending){const button=doc.createElement('button');button.type='button';button.disabled=true;button.textContent='送信確定（この段階では無効）';root.append(button);}
}

function reviewMessage(reason) {
  return ({EDITING:'編集中',REVIEW_REQUIRED:'内容を確認してください。',SENDER_CHANGED_REVIEW_REQUIRED:'送信元が変わりました。もう一度内容を確認してください。',
    READING_LATEST_MIME:'保存済みの最新内容を確認しています。',REVIEW_READY_DELIVERY_DISABLED:'内容を確認できます。まだ送信依頼は作成していません。',
    WAIT_ATTACHMENT_UPLOAD:'添付ファイルをアップロード中です。完了後にもう一度確認してください。',
    DRAFT_CAPACITY_EXCEEDED:'添付ファイルと本文内画像を含むメールの容量が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や本文内画像を減らしてください。下書きは残しています。',
    ATTACHMENT_SIZE:'添付ファイルと本文内画像の合計容量または件数が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や画像を減らしてください。',
    BODY_SIZE:'本文の容量が上限を超えています（テキスト・HTML各64KiBまで）。本文を減らしてください。',
    MIME_COMPLEXITY:'メールのMIME構造が複雑すぎるため確認できません。添付や引用を減らしてください。',
    MIME_STRUCTURE_UNSUPPORTED:'このメール形式は未対応です。添付メールなどを通常のファイル添付へ変更してください。',
    MIME_UNNAMED_PART_UNSUPPORTED:'名前のない添付の形式を確認できません。通常のファイル添付へ変更してください。',
    MIME_SIZE:'添付ファイルと本文内画像を含むメールの容量が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や本文内画像を減らしてください。下書きは残しています。',
    DRAFT_VERSION_CHANGED:'Gmailが下書きを保存中に内容が変わりました。保存完了後にもう一度確認してください。',
    MIME_VERSION_CHANGED:'Gmailの保存内容が更新中です。保存完了後にもう一度確認してください。',
    DRAFT_GOOGLE_AUTH_REQUIRED:'サーバーのGmail認可を確認できません。管理画面で認可状態を確認してください。',
    DRAFT_GOOGLE_ACCESS_DENIED:'Gmailの下書きを読む権限がありません。管理画面で認可状態を確認してください。',
    DRAFT_NOT_FOUND:'保存済み下書きが見つかりません。Gmailの保存完了を待ってください。',
    DRAFT_RATE_LIMITED:'Gmailの取得回数制限です。少し待って再確認してください。',
    DRAFT_PROVIDER_UNAVAILABLE:'Gmailへの接続に失敗しました。管理画面で接続状態を確認してください。',
    INLINE_MIME_UNSUPPORTED:'この本文画像形式はまだ送れません。画像を通常の添付に変更してください。',
    MIME_ATTACHMENT_AMBIGUOUS:'添付または本文画像の対応を確認できません。送信依頼は作成していません。',
    MIME_CID_UNRESOLVED:'本文画像のファイルが保存されていません。画像のアップロード完了後に再確認してください。',
    MIME_CID_AMBIGUOUS:'本文画像の識別情報を確認できません。画像を挿入し直してください。',
    AUTH_REQUIRED:'GMBへのログインが必要です。拡張機能の接続設定を確認してください。',
    API_UNAVAILABLE:'GMBサーバーに接続できません。管理画面で状態を確認してください。',
    WAIT_SAVED_DRAFT:'下書きの保存・添付の完了を待ってから、もう一度確認してください。',USE_GMAIL_NATIVE_SEND:'通常GmailではGmailの送信操作を使います。',
    COMPOSE_CLOSED:'作成画面が閉じられました。',NATIVE_SEND_CONFLICT:'Gmail送信の動作を検出したためGMB送信は利用できません。',
    GMAIL_COMPATIBILITY_FAILED:'Gmail連携を確認できません。単独フォームを利用してください。',
    FORWARD_REPLY_HEADERS_UNSUPPORTED:'転送下書きに返信用の情報があります。送信せず内容を確認してください。',
    MIME_READ_TIMEOUT:'内容の取得が時間内に終わりませんでした。送信依頼は作成していません。',
    FORM_MIME_IMAGE_MISMATCH:'本文画像と保存済み下書きの対応をまだ確認できません。画像のアップロードとGmailの保存完了後にもう一度送信してください。送信依頼はまだ作成していません。',
    FORM_MIME_TEXT_MISMATCH:'本文の文面と保存済み下書きが一致しません。Gmailの保存完了後にもう一度送信してください。送信依頼はまだ作成していません。',
    FORM_MIME_HTML_MISMATCH:'本文のリンク先と保存済み下書きが一致しません。Gmailの保存完了後にもう一度送信してください。送信依頼はまだ作成していません。',
    FORM_MIME_ATTACHMENT_MISMATCH:'画面の添付一覧と保存済み添付が一致しません。アップロードと保存の完了後に再確認してください。',
    DRAFT_BINDING_INVALID:'Gmailの下書きIDをまだ確認できません。最初の保存完了後にもう一度確認してください。',
    FORM_MIME_MISMATCH:'画面と保存済み内容が一致しません。保存後に再確認してください。',
    DRAFT_CHANGED_DURING_READ:'確認中に下書きが変わりました。もう一度確認してください。',
    MIME_CHANGED_DURING_READ:'確認中に保存内容が変わりました。もう一度確認してください。'}[reason])||'下書きを確認できませんでした。送信依頼は作成していません。';
}
// InboxSDK stays behind this boundary. Save/upload and form/MIME comparison evidence
// must be supplied by the Gmail compatibility adapter, never inferred from an ID.
// Gmail inserts a bare wbr into the displayed body for optional word wrapping.
// Retain every content/style/attribute difference; remove only this empty display hint.
function stripGmailSoftBreaks(serializedHTML) {
  return serializedHTML.replace(/<wbr>/g,'');
}

// Comparison only. Never rewrite the MIME submitted to the NAS.
function normalizeGmailDraftHTML(html, Parser=globalThis.DOMParser) {
  const doc=new Parser().parseFromString(html,'text/html');
  const body=doc.body;
  const replyContainer=e=>e?.nodeType===1&&e.localName==='div'
    &&['gmail_quote','gmail_quote gmail_quote_container'].includes(e.getAttribute('class'));
  const plainLTR=e=>e?.nodeType===1&&e.localName==='div'&&e.attributes.length===1&&e.getAttribute('dir')==='ltr';
  const nodes=parent=>Array.from(parent.childNodes);
  // The observed saved reply adds exactly one neutral LTR envelope around a
  // leading LTR body + BR + Gmail quote. Do not unwrap arbitrary user markup.
  let top=nodes(body);
  while(top[0]?.nodeType===3&&!top[0].data.trim())top.shift();
  while(top.at(-1)?.nodeType===3&&!top.at(-1).data.trim())top.pop();
  // Gmail adds one neutral LTR envelope to saved new drafts. Compare its rich
  // children structurally; preserve all inner styles, links, images and whitespace.
  // Nested directional containers and bidi text remain outside this normalization.
  if(top.length===1&&plainLTR(top[0])) {
    const children=nodes(top[0]),bold=children[0];
    const directional=/[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufeff\u200e\u200f\u202a-\u202e\u2066-\u2069\u{10800}-\u{10fff}\u{1e800}-\u{1eeff}]/u;
    // Also observed: plain single-line text saved inside that exact neutral envelope.
    if(children.length>1&&!top[0].querySelector('[dir],.gmail_quote,.gmail_quote_container')&&!directional.test(top[0].textContent))top=children;
    else if(children.length>0&&children.every(n=>n.nodeType===3)&&top[0].textContent.trim()
      &&!/[\r\n]/.test(top[0].textContent)&&!directional.test(top[0].textContent))top=children;
    else if(children.length===1&&bold?.localName==='b'&&bold.attributes.length===0
      &&nodes(bold).length>0&&nodes(bold).every(n=>n.nodeType===3)
      &&bold.textContent.trim()&&!/[\r\n]/.test(bold.textContent)
      &&!directional.test(bold.textContent))top=children;
  }
  if(top.length===1&&plainLTR(top[0])) {
    const children=nodes(top[0]);
    if(children.length===3&&plainLTR(children[0])&&children[1].localName==='br'
      &&children[1].attributes.length===0&&replyContainer(children[2]))top=children;
  }
  const quoteReply=top.length===3&&top[0]?.localName==='div'&&top[0].getAttribute('dir')==='ltr'
    &&top[1]?.localName==='br'&&top[1].attributes.length===0&&replyContainer(top[2]);
  // Observed standard forward: one LTR body with a direct Gmail quote whose
  // first child is Gmail's forwarded-message attribution. Do not touch quoted body links.
  const forwardQuotes=top.length===1&&plainLTR(top[0])
    ?nodes(top[0]).filter(replyContainer):[];
  const forwardQuote=forwardQuotes.length===1?forwardQuotes[0]:null;
  const forwardAttr=forwardQuote?.firstElementChild;
  const knownForward=forwardAttr?.localName==='div'&&forwardAttr.getAttribute('dir')==='ltr'
    &&forwardAttr.getAttribute('class')==='gmail_attr'&&forwardAttr.attributes.length===2
    &&forwardAttr.textContent.startsWith('---------- Forwarded message ---------');
  const knownQuoteStyle='margin:0px0px0px0.8ex;border-left:1pxsolidrgb(204,204,204);padding-left:1ex';
  function visit(node) {
    if(node.nodeType===3)return ['text',node.data.replace(/\r\n?/g,'\n')];
    if(node.nodeType!==1)return ['node',node.nodeType,node.nodeValue];
    if(node.localName==='wbr'&&node.attributes.length===0)return null;
    // Only Gmail's generated attribution address, never links in the body/quote.
    if(quoteReply&&node.localName==='a'&&node.parentElement?.localName==='div'
      &&node.parentElement.getAttribute('class')==='gmail_attr'
      &&node.parentElement.parentElement===top[2]
      &&Array.from(node.attributes).every(a=>a.name==='href'||(a.name==='target'&&a.value==='_blank'))
      &&node.hasAttribute('href')&&nodes(node).every(n=>n.nodeType===3)
      &&/^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+$/.test(node.textContent)
      &&node.getAttribute('href')==='mailto:'+node.textContent)return ['text',node.textContent];
    const forwardAddress=knownForward&&node.localName==='a'&&forwardAttr.contains(node)
      &&Array.from(node.attributes).every(a=>a.name==='href'||(a.name==='target'&&a.value==='_blank'))
      &&nodes(node).every(n=>n.nodeType===3||(n.nodeType===1&&n.localName==='wbr'&&n.attributes.length===0))
      &&/^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+$/.test(node.textContent)
      &&node.getAttribute('href')==='mailto:'+node.textContent;
    const attrs=Array.from(node.attributes).filter(a=>!(quoteReply&&node===top[0]
      &&a.name==='gmail_original'&&a.value==='1')&&!(forwardAddress&&a.name==='target'&&a.value==='_blank')).map(a=>{
      let value=a.value;
      if(quoteReply&&node===top[2]&&a.name==='class')value='gmail_quote';
      if(knownForward&&node===forwardQuote&&a.name==='class')value='gmail_quote';
      if(quoteReply&&node.localName==='blockquote'&&node.getAttribute('class')==='gmail_quote'
        &&node.parentElement===top[2]&&a.name==='style'
        &&value.replace(/\s/g,'').replace(/;$/,'')===knownQuoteStyle)value=knownQuoteStyle;
      return [a.name,value];
    }).sort((a,b)=>a[0].localeCompare(b[0]));
    const children=nodes(node).map(visit).filter(n=>n!==null);
    // Replacing one generated anchor must not make adjacent text-node boundaries significant.
    const merged=[];
    for(const child of children) {
      if(child[0]==='text'&&merged.at(-1)?.[0]==='text')merged.at(-1)[1]+=child[1];
      else merged.push(child);
    }
    return ['element',node.localName,attrs,merged];
  }
  return JSON.stringify(top.map(visit).filter(n=>n!==null));
}
function inboxSdkComposeKind(view) {
  // Forward may also be an inline/reply-style SDK compose. Do not infer from Fwd:.
  if(view.isForward?.()===true)return 'forward';
  return view.isReply?.()===true?'reply':'new';
}
function inboxSdkReviewAdapter({view,account,evidence,matches}) {
  let revision=0,compatible=true,cancelRegistered=false;
  const listeners=new Set(),handlers=[];
  const emit=event=>{revision++;for(const listener of listeners)listener(event);};
  for(const name of ['bodyChanged','recipientsChanged','subjectChanged','fromContactChanged','destroy','sending','sent']) {
    const handler=()=>emit(name);
    try{view.on(name,handler);handlers.push([name,handler]);}catch{compatible=false;}
  }
  return {
    // Caller reports successful registration of its synchronous native-send guard.
    setCancelRegistered(value){cancelRegistered=value===true;emit('guardChanged');},
    observe(){
      const saved=evidence?.(revision)||{};
      return {account,revision,composeKind:inboxSdkComposeKind(view),compatible:compatible&&saved.compatible===true,cancelRegistered,
        saved:saved.saved===true&&saved.revision===revision,uploading:saved.uploading};
    },
    async getDraftId(){
      const waited=await view.getDraftID(),current=await view.getCurrentDraftID();
      if(!current||current!==waited)throw Error('DRAFT_BINDING_INVALID');return current;
    },
    replyTarget(){
      if(inboxSdkComposeKind(view)!=='reply')return {isReply:false,threadHint:null};
      const hint=view.getThreadID?.();
      return {isReply:true,threadHint:typeof hint==='string'?hint:null,inline:view.isInlineReplyForm?.()===true};
    },
    matches(mime){return matches?.(mime)===true;},
    subscribe(listener){listeners.add(listener);return ()=>listeners.delete(listener);},
    dispose(){listeners.clear();for(const [name,handler] of handlers)view.off?.(name,handler);},
  };
}

// A window-scoped capability, used only after GmailSendSession's latest-MIME
// and official-ID checks. Never search Gmail for a trash button or another draft.
function inboxSdkDraftDiscard({view,root,account,draftId,isDisposed}) {
  return proof=>{
    if(isDisposed()||!root.isConnected||!view.getBodyElement().isConnected
      ||typeof view.discard!=='function'||proof?.account!==account||proof?.draftId!==draftId
      ||typeof proof?.operationId!=='string'||!proof.operationId)throw Error('DRAFT_CLEANUP_UNAVAILABLE');
    return view.discard();
  };
}
globalThis.GsbReviewRuntime=Object.freeze({GmailMimeReader,NasDraftReader,GmailReview,inboxSdkComposeKind,inboxSdkReviewAdapter,inboxSdkDraftDiscard,renderGmailReview,reviewMessage,gmailComposeMeaning,sameGmailComposeMeaning,sameGmailRecipients,stripGmailSoftBreaks,normalizeGmailDraftHTML});
})();
