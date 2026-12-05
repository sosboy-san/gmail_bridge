// Compare what is being sent, not Gmail's generated editor markup.
// Saved MIME remains unchanged. Layout/classes/formatting do not identify a draft.
export function gmailComposeMeaning(html,Parser=globalThis.DOMParser){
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
export function sameGmailComposeMeaning(shown,saved,Parser=globalThis.DOMParser){
 const a=gmailComposeMeaning(shown,Parser),b=gmailComposeMeaning(saved,Parser);
 return {text:a.text===b.text,links:JSON.stringify(a.links)===JSON.stringify(b.links),
  images:a.images.length===b.images.length&&a.images.every((image,i)=>image.src===b.images[i].src&&image.alt===b.images[i].alt)};
}
export function sameGmailRecipients(shown,saved){
 const key=(v,k)=>JSON.stringify((v[k]||[]).map(a=>a.toLowerCase()).sort());
 return ['to','cc','bcc'].every(k=>key(shown,k)===key(saved,k));
}
