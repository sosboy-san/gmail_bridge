// Conservative MIME classification; a CID header alone does not make an inline part.
function cid(value) {
  if(!value)return null;
  const text=value.trim().replace(/^<([^<>]+)>$/,'$1');
  if(!/^[!#-'*+\-/0-9=?A-Z^_`a-z{|}~.@]+$/.test(text))throw Error('MIME_CID_AMBIGUOUS');
  return text;
}
export function htmlCidReferences(html) {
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
export function classifyGmailAttachments(attachments,html) {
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
