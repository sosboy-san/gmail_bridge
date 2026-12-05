// Gmail adapter boundary: GET is supplied by a future authenticated broker.
// No token storage, OAuth initiation, NAS transport or write method exists here.
import {validateDraft} from './protocol.js';
import {classifyGmailAttachments} from './gmail-attachments.js';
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

export class GmailMimeReader {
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
