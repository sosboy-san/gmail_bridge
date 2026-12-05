// Isolated compatibility boundary. A form candidate alone is never saved proof.
(()=>{
 if(globalThis.GsbVerifiedDraftIdentity)return;
 const attached=new WeakSet(),valid=id=>typeof id==='string'&&/^[\w-]{1,160}$/.test(id);
 const bounded=(promise,ms)=>new Promise(resolve=>{const t=setTimeout(()=>resolve(null),ms);Promise.resolve(promise).then(v=>{clearTimeout(t);resolve(v);},()=>{clearTimeout(t);resolve(null);});});
 function attach(view,getCandidate,allowed=()=>true){
  if(attached.has(view)||typeof view.getCurrentDraftID!=='function'||typeof view.getDraftID!=='function')return;
  if(!getCandidate&&typeof view.getBridgeDraftIDCandidate!=='function')return;
  attached.add(view);const native=view.getCurrentDraftID.bind(view),initial=view.getDraftID.bind(view);
  let verified=null,pending=null,failedAt=0;
  const candidate=()=>{try{return getCandidate?getCandidate():view.getBridgeDraftIDCandidate();}catch{return null;}};
  const read=async()=>{
   if(view.destroyed)return null;
   const id=candidate();if(!allowed()||!valid(id))return native();
   if(verified?.id===id&&Date.now()-verified.at<15000)return id;
   if(pending?.id===id)return pending.promise;
   if(Date.now()-failedAt<1500)return null;
   const promise=(async()=>{
    const sdkId=await bounded(Promise.resolve().then(native),1000);
    if(view.destroyed||!allowed()||candidate()!==id)return null;
    if(sdkId===id)return id;
    if(sdkId!=null)return null;
    // This is the existing, profile-scoped GET. The server checks exact draft
    // id, DRAFT label, and a valid message version. No prepare or send intent.
    const r=await bounded(chrome.runtime.sendMessage({type:'PRODUCT_API',profileBinding:GsbProductProfile.profileBinding,draftId:id,method:'GET',path:'/v1/gmail/draft-versions/'+id}),10000);
    if(view.destroyed||!allowed()||candidate()!==id)return null;
    if(r?.ok===true&&r.value?.draft_id===id&&valid(r.value?.message_id)){
     verified={id,at:Date.now()};return id;
    }
    failedAt=Date.now();return null;
   })();pending={id,promise};
   try{return await promise;}finally{if(pending?.promise===promise)pending=null;}
  };
  // Use one identity boundary everywhere, including the review adapter's two
  // reads. The SDK's cached first-save promise can otherwise remain empty.
  view.getCurrentDraftID=read;view.getDraftID=(...args)=>allowed()&&valid(candidate())?read():initial(...args);
 }
 globalThis.GsbVerifiedDraftIdentity=Object.freeze({attach});
})();

// Freeze the live editor before any network await. Retrieve only the resources
// referenced by that snapshot, through the current Gmail tab.
globalThis.GsbComposeSnapshot=(()=>{
 const cards='[aria-label^="添付ファイル "],[aria-label^="Attachment "]';
 const inline=image=>image.getAttribute('data-surl')?.startsWith('cid:')||/^(blob:|data:|cid:)/i.test(image.src);
 const inlineFile=(image,cid)=>({url:image.src,cid,savedCid:image.getAttribute('data-surl')});
 const originals=editor=>[...editor.querySelectorAll('img')].filter(image=>!image.closest('.gmail_drive_chip'));
 const key=file=>JSON.stringify([Boolean(file.cid),file.url,file.savedCid||null]);
 const fileName=card=>{
  const label=card.getAttribute('aria-label')||'';
  const name=label.match(/^添付ファイル (.+?)。添付ファイルを表示/u)?.[1]||
   label.match(/^Attachment (.+?)\. Press Enter/i)?.[1];
  return name||card.querySelector('.vI')?.textContent||
   card.querySelector('a')?.textContent?.trim().replace(/\s*[（(][\d.,]+\s*[KMG]?B[）)]\s*$/i,'');
 };

 function attachments(root,{strict=false}={}){
  return [...root.querySelectorAll(cards)].flatMap(card=>{
   const link=card.querySelector('a[href]');
   if(!link){
    if(strict)throw Error('COMPOSE_ATTACHMENT_NEEDS_SAVED_DRAFT');
    return [];
   }
   return [{name:fileName(card),url:link.href}];
  });
 }

 const replyQuote=node=>node?.matches?.('div.gmail_quote')&&
   node.firstElementChild?.matches('div.gmail_attr')&&node.querySelector(':scope > blockquote.gmail_quote');
 const quoteIn=editor=>editor&&[...editor.querySelectorAll('div.gmail_quote')].find(replyQuote);

 function nativeQuoteButton(view,root){
  const editor=view.getBodyElement?.();
  if(!editor||quoteIn(editor))return null;
  return [...root.querySelectorAll('.ajR[role="button"],button.ajR')].find(button=>
    ['短縮されたコンテンツを表示する','Show trimmed content'].includes(button.getAttribute('aria-label')))||null;
 }

 async function revealNativeQuote(view,root,button){
  button.click();
  for(let i=0;i<=8&&root.isConnected;i++){
   if(quoteIn(view.getBodyElement()))return true;
   if(i<8)await new Promise(resolve=>setTimeout(resolve,50));
  }
  return false;
 }

 function replyText(node,quote,attribution){
  const blocks=new Set(['address','blockquote','div','li','p','pre','section','tr']);
  let text='';
  const line=()=>{if(text&&!text.endsWith('\n'))text+='\n';};
  function visit(child){
   if(child.nodeType===3){text+=child.data;return;}
   if(child.nodeType!==1||child.hidden||['script','style','wbr'].includes(child.localName))return;
   if((child===quote||child===attribution?.nextElementSibling)&&text.trimEnd())text=text.trimEnd()+'\n\n';
   if(child.localName==='br'){text+='\n';return;}
   if(child.localName==='img'){if(child.alt)text+=child.alt;return;}
   if(child.localName==='blockquote'){
    line();
    text+=replyText(child).split('\n').map(value=>value?'> '+value:'>').join('\n')+'\n';
    return;
   }
   const block=blocks.has(child.localName);
   if(block)line();
   for(const item of child.childNodes)visit(item);
   if(block)line();
  }
  for(const child of node.childNodes)visit(child);
  return text.replace(/^\n+|\n+$/g,'');
 }

 function nativeReplyBody(body){
  const quote=quoteIn(body);
  if(!quote)return null;
  // Gmail's editor marks its reply text, but its outgoing HTML omits the marker.
  const parent=quote.parentElement,separator=quote.previousElementSibling;
  const authored=separator?.localName==='br'?separator.previousElementSibling:null;
  if(authored?.localName==='div'&&authored.getAttribute('gmail_original')==='1'){
   authored.removeAttribute('gmail_original');
  }
  quote.classList.add('gmail_quote_container');
  const attr=quote.firstElementChild;
  const block=quote.querySelector(':scope > blockquote.gmail_quote');
  const nativeStyle='margin:0px 0px 0px 0.8ex;border-left:1px solid rgb(204,204,204);padding-left:1ex';
  const compactStyle=style=>style.replace(/\s/g,'').replace(/;$/,'');
  if(compactStyle(block.getAttribute('style')||'')===compactStyle(nativeStyle))block.setAttribute('style',nativeStyle);
  // Gmail sends the attribution address as a mailto link even when the editor
  // displays it as a text node. Leave all existing and user-added links alone.
  for(const node of [...attr.childNodes]){
   if(node.nodeType!==3)continue;
   const match=/<([\w.!#$%&'*+\/=?^_`{|}~-]+@[\w.-]+)>/u.exec(node.data);
   if(!match)continue;
   const email=match[1],link=body.ownerDocument.createElement('a');
   link.href='mailto:'+email;link.textContent=email;
   const address=node.splitText(match.index+1);
   address.splitText(email.length);
   address.replaceWith(link);
   break;
  }
  if(authored?.localName==='div'&&authored.hasAttribute('dir')&&parent!==body&&parent.localName==='div'&&
     parent.attributes.length===1&&parent.getAttribute('dir')===authored.getAttribute('dir')&&
     body.children.length===1&&body.firstElementChild===parent&&
     [...body.childNodes].every(node=>node===parent||node.nodeType===3&&!node.data.trim())){
   parent.replaceWith(...parent.childNodes);
  }
  return replyText(body,quote,attr);
 }

 function freeze(view,root,{reply=false}={}){
  const editor=view.getBodyElement();
  const body=editor.cloneNode(true);
  const files=attachments(root,{strict:true});
  const images=originals(editor);
  for(const card of body.querySelectorAll('.gmail_drive_chip')){
   const link=card.querySelector('a[href]');
   if(!link||!['https://drive.google.com','https://docs.google.com'].includes(new URL(link.href).origin))throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   const plain=body.ownerDocument.createElement('a');
   plain.href=link.href;plain.textContent=link.textContent.trim()||'Google Drive';
   card.replaceWith(plain);
  }
  for(const [index,image] of [...body.querySelectorAll('img')].entries()){
   const original=images[index];
   if(!inline(original))continue;
   const cid='image-'+(index+1)+'@bridge.invalid';
   files.push({name:original.alt||'inline-'+(index+1),...inlineFile(original,cid)});
   image.setAttribute('src','cid:'+cid);
   for(const name of ['data-surl','srcset','data-image-whitelisted'])image.removeAttribute(name);
  }
  const addresses=list=>list.map(item=>typeof item==='string'?item:item.emailAddress);
  const text=reply?nativeReplyBody(body)??editor.innerText:editor.innerText;
  return {subject:view.getSubject(),text,html:body.innerHTML,files,
   to:addresses(view.getToRecipients()),cc:addresses(view.getCcRecipients()),bcc:addresses(view.getBccRecipients())};
 }

 function savedInlineParts(bundle,draftId){
  const {raw,full,attachmentBodies}=bundle;
  if(raw?.id!==draftId||full?.id!==draftId||!full.message?.id||raw.message?.id!==full.message.id||
   !raw.message.labelIds?.includes('DRAFT')||!full.message.labelIds?.includes('DRAFT'))throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
  const images=[],seen=new Set();
  function collect(part){
   if(part?.mimeType?.startsWith('multipart/')){for(const child of part.parts||[])collect(child);return;}
   const ids=(part?.headers||[]).filter(header=>header.name.toLowerCase()==='content-id');
   if(!ids.length)return;
   if(ids.length!==1)throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   const contentId=ids[0].value.trim().replace(/^<|>$/g,'');
   if(!contentId)return;
   if(seen.has(contentId))throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   seen.add(contentId);
   if(!part.mimeType?.startsWith('image/'))return;
   const body=part.body;
   const data=body?.attachmentId?attachmentBodies?.[body.attachmentId]?.data:body?.data;
   if(typeof data==='string'&&Number.isSafeInteger(body.size))images.push({
    contentId,type:part.mimeType,data,size:body.size
   });
  }
  collect(full.message.payload);
  return images;
 }

 async function readSavedInline(file,remaining,signal,loadInline){
   const contentId=decodeURIComponent(new URL(file.savedCid||file.url).pathname);
   const matches=(await loadInline()).filter(part=>part.contentId===contentId);
   if(signal?.aborted||matches.length!==1)throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   const part=matches[0];
   if(part.size>remaining)throw Error('ATTACHMENT_SIZE');
   const binary=atob(part.data.replaceAll('-','+').replaceAll('_','/'));
   if(binary.length!==part.size)throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   return {blob:new Blob([Uint8Array.from(binary,char=>char.charCodeAt(0))]),type:part.type};
 }

 async function read(file,remaining,limits,signal,loadInline){
   const saved=file.cid&&limits.inline_images&&loadInline;
   if(saved&&/^cid:/i.test(file.url))return readSavedInline(file,remaining,signal,loadInline);
   try{return await readGmail(file,remaining,limits,signal);}
   catch(error){
    if(!saved||error.message==='ATTACHMENT_SIZE'||signal?.aborted||!file.savedCid?.startsWith('cid:'))throw error;
    const url=new URL(file.url);
    if(url.origin!==location.origin||url.searchParams.get('view')!=='fimg')throw error;
    return readSavedInline(file,remaining,signal,loadInline);
   }
 }

 async function readGmail(file,remaining,limits,signal){
   const url=new URL(file.url);
   const route=url.searchParams.get('view');
   const dataImage=file.cid&&url.protocol==='data:'&&/^data:image\//i.test(file.url);
   if(!dataImage&&(url.origin!==location.origin||!(url.protocol==='blob:'||url.protocol==='https:'&&['att','fimg'].includes(route))))throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   if(file.cid&&route==='fimg'){
    url.searchParams.set('view','att');url.searchParams.set('disp','safe');url.searchParams.delete('sz');
   }
   let response;
   const timeout=AbortSignal.timeout(15000);
   try{response=await fetch(url.href,{credentials:'same-origin',referrerPolicy:'no-referrer',signal:signal?AbortSignal.any([timeout,signal]):timeout});}
   catch{throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');}
   if(response.redirected){
    const target=new URL(response.url);
    if(target.protocol!=='https:'||target.origin!==location.origin&&!target.hostname.endsWith('.googleusercontent.com'))throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   }
   let type=response.headers.get('content-type')?.split(';')[0].toLowerCase();
   if(!response.ok||!response.body||!type||file.cid&&(!limits.inline_images||!type.startsWith('image/')&&type!=='application/octet-stream'))throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   const reader=response.body.getReader(),chunks=[];
   let size=0;
   try{
    for(;;){
     const {done,value}=await reader.read();
     if(done)break;
     size+=value.length;
     if(size>remaining)throw Error('ATTACHMENT_SIZE');
     chunks.push(value);
    }
   }catch(error){
    await reader.cancel().catch(()=>{});
    throw Error(error.message==='ATTACHMENT_SIZE'?'ATTACHMENT_SIZE':'COMPOSE_ATTACHMENT_UNAVAILABLE');
   }finally{reader.releaseLock();}
   const blob=new Blob(chunks);
   if(file.cid&&type==='application/octet-stream'){
    const signature=String.fromCharCode(...new Uint8Array(await blob.slice(0,12).arrayBuffer()));
    if(signature.startsWith('\x89PNG\r\n\x1a\n'))type='image/png';
    else if(signature.startsWith('\xff\xd8\xff'))type='image/jpeg';
    else if(/^GIF8[79]a/.test(signature))type='image/gif';
    else if(signature.startsWith('RIFF')&&signature.slice(8)==='WEBP')type='image/webp';
    else throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   }
   return {blob,type};
 }

 function watch(view,root,getContext,report=()=>{}){
  // Only this live composer owns these bytes. An exact URL and part kind is
  // required; neither a filename nor the previous draft's identity is enough.
  const entries=new Map();
  const unsaved=Symbol('open-composer');
  let scope=null,tail=Promise.resolve(),closed=false,hidden=false;
  const win=root.ownerDocument.defaultView;
  const publish=()=>{
   const status={ready:0,pending:0,failed:0,bytes:0};
   for(const entry of entries.values()){
    status[entry.state]++;
    status.bytes+=entry.value?.blob.size??0;
   }
   report(status);
  };
  const forget=entry=>{entry.controller.abort();entry.value=null;};
  const clearEntries=()=>{for(const entry of entries.values())forget(entry);entries.clear();publish();};
  function sync(){
   if(closed)return;
   const context=!hidden&&getContext();
   const nextScope=context?(context.id||unsaved):null;
   if(scope!==nextScope){
    const firstId=scope===unsaved&&typeof nextScope==='string';
    scope=nextScope;
    if(!firstId)clearEntries();
   }
   if(!context)return;
   let editor;
   try{editor=view.getBodyElement();}catch{return;}
   if(!editor)return;
   if(context.prefetch===false){if(entries.size)clearEntries();return;}
   const files=attachments(root).concat(originals(editor).filter(inline).map(image=>inlineFile(image,true)));
   const current=new Map(files.map(file=>[key(file),file]));
   for(const [id,entry] of entries)if(!current.has(id)){entries.delete(id);forget(entry);}
   if(files.length>context.limits.attachment_count){clearEntries();return;}
   // Gmail sometimes opens a saved image with only a Content-ID. Read the
   // selected draft once for these exact images and retain only their bytes.
   let inlineParts;
   const loadInline=context.id&&context.loadInline?()=>inlineParts??=context.loadInline(context.id):undefined;
   for(const [id,file] of current){
    if(entries.has(id))continue;
    if(file.cid&&/^cid:/i.test(file.url)&&!loadInline)continue;
    const entry={controller:new AbortController(),state:'pending',value:null,promise:null};
    entries.set(id,entry);
    entry.promise=tail.then(async()=>{
     if(entry.controller.signal.aborted)return;
     const used=[...entries.values()].reduce((sum,item)=>sum+(item.value?.blob.size??0),0);
     try{
      const value=await read(file,context.limits.attachment_bytes-used,context.limits,entry.controller.signal,loadInline);
      if(!entry.controller.signal.aborted){entry.value=value;entry.state='ready';}
     }catch{entry.state='failed';}
     finally{if(entries.get(id)===entry)publish();}
    });
    tail=entry.promise;
   }
   publish();
  }
  const observer=new win.MutationObserver(sync);
  observer.observe(root,{childList:true,subtree:true,attributes:true,attributeFilter:['href','src','data-surl','aria-label','value']});
  function pageHide(){hidden=true;scope=null;clearEntries();}
  function pageShow(){hidden=false;sync();}
  win.addEventListener('pagehide',pageHide);
  win.addEventListener('pageshow',pageShow);
  return {
   sync,
   claim(files,draftId){
    if(hidden||getContext()?.id!==draftId)return [];
    return files.map(file=>scope===draftId?entries.get(key(file)):undefined);
   },
   destroy(){
    closed=true;observer.disconnect();clearEntries();
    win.removeEventListener('pagehide',pageHide);
    win.removeEventListener('pageshow',pageShow);
   }
  };
 }

 async function resolve(snapshot,limits,claimed=[],onAssets=()=>{},loadInline){
  const {files,...body}=snapshot;
  if(files.length>limits.attachment_count)throw Error('ATTACHMENT_SIZE');
  let remaining=limits.attachment_bytes;
  let reused=0;
  let inlineParts;
  const loadOnce=loadInline?()=>inlineParts??=loadInline():undefined;
  const resolved=[];
  for(const [index,file] of files.entries()){
   const entry=claimed[index];
   if(entry?.state==='pending')await entry.promise;
   if(entry?.controller.signal.aborted)throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
   const cached=entry?.value;
   const asset=cached??await read(file,remaining,limits,undefined,loadOnce);
   if(cached)reused++;
   remaining-=asset.blob.size;
   if(remaining<0)throw Error('ATTACHMENT_SIZE');
   resolved.push(asset);
  }
  onAssets({reused,files:files.length});
  const attachments=[];
  for(const [index,file] of files.entries()){
   const {blob,type}=resolved[index];
   const bytes=new Uint8Array(await blob.arrayBuffer());
   let data;
   if(typeof bytes.toBase64==='function')data=bytes.toBase64();
   else{
    let binary='';
    for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
    data=btoa(binary);
   }
   attachments.push({name:file.name,mime_type:type,data_b64:data,...(file.cid?{content_id:file.cid}:{})});
  }
  return {...body,attachments};
 }
 return Object.freeze({freeze,resolve,watch,savedInlineParts,nativeQuoteButton,revealNativeQuote});
})();

globalThis.GsbDriveConfirmation = (() => {
  const brandIconUrl='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAYAAABXAvmHAAACYUlEQVR42u2ay23qQBSGU4JLCG/IysnNXSf7PDT7pICkgTx2lkAUQO5+bgM0ABRgGiANsEdUcHL+KBNN8Ixt7BiPESP9GzODv+8cv4Q5OtrXcVw79jiCE5QcMHipwWv1GsAlhxyLBFsSvM9ZccjRgM23Vt5xeF3CMwnICsCrSFP1qWLxdAFRQQHxLVBv1AMOqfinPvX7fZpMJhSGYakBA1jApDOC2ShwdX1Fi8WCXBtgAluigIvwukSsANqEtrk6wKYdSlGBRrNBzVaTBoMBrddrZ8DBAiawgTEiwBsDBa9ycXnhRDfAABadDaxgjhVQKasbetU3YxWQUtLN7U1kAbbt8uTGvmwcYLQKqENmNBoZzbG96JG0bzAmCiRVoYhupN1faoG0FdlF1TdP6ogATw6wwHbVKaobWb4XjF/z0gvEXRXO/pyR/C+3hscarN32qpdZIO66jNzd39FyuUxcjzmYu7k+7X0nt0CebmSt+q8LbNuNvFVPFGi1WwGHwnmY6Y759Pxk7MZ4PP6MqepYk+UOD0awgvlXBNSYTqdGUJMY5mZ+NipKQHXj4fHBCo/P8j5XFSpg60bequ9cQD83sh7rWwm0O+2AQ/P5nFwfYAQrmA8CB4GDwL4IdLqdgENv/96cFwAjWMEcEXh5fXFeAIxWAWTx7vBPi8ymOK0CQggnJcAEtkQB5PzvOQ2HQ5rNZp8nTZkBA1jApDP+EOj2uoJDFYvQBbwKCvx80ccbZIXgZeQt5VcXVhWAX0Wqr0n4jkuAzY99Ww+73klPcsixSGvlTYMXQERwgpIDBm9v/1XzAT3VVVtsNWK6AAAAAElFTkSuQmCC'; // The extension build embeds the official icon.
  let nextDialogId=0;
  const make = (doc,tag,text) => {
    const element=doc.createElement(tag);
    if(text)element.textContent=text;
    return element;
  };

  function composeTheme(element) {
    for(;element;element=element.parentElement){
      const color=element.ownerDocument.defaultView.getComputedStyle(element).backgroundColor;
      const channels=color.match(/^rgba?\(([^)]+)\)$/)?.[1].split(/,\s*/).map(Number);
      if(!channels||channels.length<3||channels.some(value=>!Number.isFinite(value))||(channels[3]??1)<.95)continue;
      const [red,green,blue]=channels;
      return red*.2126+green*.7152+blue*.0722<128?'dark':'light';
    }
    return 'light';
  }

  async function open(loadSharing,composeBody) {
    const {files,recipients=[]}=await loadSharing();
    const pending=files.filter(file=>file.state!=='verified');
    const choices=Object.fromEntries(files.map(file=>[file.file_id,'keep']));
    if(!pending.length)return choices;

    const doc=document;
    const dialog=make(doc,'dialog');
    dialog.className='gsb-drive-confirmation';
    dialog.lang='ja';
    dialog.dataset.theme=composeTheme(composeBody);
    const brand=make(doc,'header');
    brand.className='gsb-drive-brand';
    const icon=make(doc,'img');
    icon.alt='';
    icon.width=24;
    icon.height=24;
    if(brandIconUrl)icon.src=brandIconUrl;
    brand.append(icon,make(doc,'span','Gmail Bridge'));
    const recipientSharing=recipients.length>0&&pending.every(file=>file.can_share_recipients);
    const linkSharing=pending.every(file=>file.can_share);
    const displayName=file=>file.name?.replace(/\s+/gu,' ').trim()||'Driveファイル';
    const unavailable=pending.filter(file=>!file.can_share&&!file.can_share_recipients);
    const title=make(doc,'h2',unavailable.length
      ?'アクセス権を確認できないファイルがあります'
      :pending.length===1
        ?`「${displayName(pending[0])}」へのアクセス権を必要としているユーザーがいます`
        :'これらのファイルへのアクセス権を必要としているユーザーがいます');
    title.id='gsb-drive-title-'+(++nextDialogId);
    dialog.setAttribute('aria-labelledby',title.id);
    const content=make(doc,'div');
    content.className='gsb-drive-content';
    content.append(title);
    const help=make(doc,'p','「他のユーザーと共有」は、このメールの宛先にアクセス権を付けます。リンク共有では、リンクを入手した人もアクセスできます。');
    help.className='gsb-drive-help';
    help.id=title.id+'-help';
    help.hidden=true;
    const helpToggle=make(doc,'button','?');
    helpToggle.type='button';
    helpToggle.setAttribute('aria-label','GMBの共有ヘルプ');
    helpToggle.setAttribute('aria-controls',help.id);
    helpToggle.setAttribute('aria-expanded','false');
    helpToggle.addEventListener('click',()=>{
      help.hidden=!help.hidden;
      helpToggle.setAttribute('aria-expanded',String(!help.hidden));
    });
    brand.append(helpToggle);
    content.append(help);

    if(pending.length>1){
      const names=make(doc,'ul');
      names.className='gsb-drive-files';
      names.setAttribute('aria-label','アクセス権の確認が必要なファイル');
      for(const file of pending)names.append(make(doc,'li',displayName(file)));
      content.append(names);
    }

    const group=make(doc,'fieldset');
    const legend=make(doc,'legend','共有方法');
    legend.className='gsb-drive-visually-hidden';
    group.append(legend);
    content.append(group);
    const roles=new Map();
    let scope=recipientSharing?'recipients':'keep';

    function addScope(value,caption) {
      const row=make(doc,'div');
      row.className='gsb-drive-option';
      const label=make(doc,'label');
      const radio=make(doc,'input');
      radio.type='radio';
      radio.name=title.id;
      radio.value=value;
      radio.checked=value===scope;
      radio.autofocus=radio.checked;
      label.append(radio,make(doc,'span',caption));
      row.append(label);
      radio.addEventListener('change',()=>{if(radio.checked)scope=value;});
      if(value==='recipients'){
        const addresses=make(doc,'ul');
        addresses.className='gsb-drive-audience';
        addresses.setAttribute('aria-label','共有するメールの宛先');
        addresses.tabIndex=0;
        for(const address of recipients){
          const row=make(doc,'li');
          const initial=make(doc,'span',[...address.trim()][0]?.toUpperCase()||'?');
          initial.className='gsb-drive-initial';
          initial.setAttribute('aria-hidden','true');
          const text=make(doc,'span',address);
          text.className='gsb-drive-recipient-address';
          row.append(initial,text);
          addresses.append(row);
        }
        row.append(addresses);
      }
      if(value!=='keep'){
        const select=make(doc,'select');
        select.setAttribute('aria-label',caption+'の権限');
        if(value==='link'){
          const selectLinkScope=()=>{
            radio.checked=true;
            scope=value;
          };
          select.addEventListener('pointerdown',event=>{
            if(event.button===0)selectLinkScope();
          });
          select.addEventListener('click',selectLinkScope);
          select.addEventListener('keydown',event=>{
            if(['Enter',' ','F4'].includes(event.key)||event.altKey&&event.key==='ArrowDown')selectLinkScope();
          });
        }
        for(const [role,text] of [['reader','閲覧者'],['commenter','閲覧者（コメント可）'],['writer','編集者']]){
          const option=make(doc,'option',text);
          option.value=role;
          select.append(option);
        }
        roles.set(value,select);
        row.append(select);
      }
      group.append(row);
    }

    if(recipientSharing)addScope('recipients','他のユーザーと共有');
    if(linkSharing)addScope('link','リンクを知っている全員にアクセスを許可');
    addScope('keep','アクセス権を更新せずに送信');
    for(const file of unavailable){
      const notice=make(doc,'p',displayName(file)+'の共有設定を確認または変更できません。');
      content.append(notice);
      if(/^[A-Za-z0-9_-]+$/.test(file.file_id)){
        const target=new URL('https://drive.google.com/open');
        target.searchParams.set('id',file.file_id);
        const link=make(doc,'a','Driveでファイルを開く');
        link.href=target.href;
        link.target='_blank';
        link.rel='noopener noreferrer';
        notice.append(' ',link);
      }
    }

    const actions=make(doc,'footer');
    const cancel=make(doc,'button','キャンセル');
    const send=make(doc,'button','送信');
    cancel.type=send.type='button';
    actions.append(cancel,send);
    dialog.append(brand,content,actions);
    doc.body.append(dialog);
    return new Promise(resolve=>{
      let result;
      const handleKeys=event=>{
        if(!dialog.open||!dialog.contains(event.target))return;
        if(event.key==='Tab'&&event.target===(event.shiftKey?helpToggle:send)){
          event.preventDefault();
          (event.shiftKey?send:helpToggle).focus();
          return;
        }
        if(event.key!=='Escape')return;
        event.preventDefault();
        event.stopImmediatePropagation();
        dialog.close();
      };
      cancel.addEventListener('click',()=>dialog.close());
      send.addEventListener('click',()=>{
        if(scope!=='keep'){
          const value=(scope==='recipients'?'recipients:':'')+roles.get(scope).value;
          for(const file of pending)choices[file.file_id]=value;
        }
        result=choices;
        dialog.close();
      });
      dialog.addEventListener('close',()=>{
        doc.defaultView.removeEventListener('keydown',handleKeys,true);
        dialog.remove();
        resolve(result);
      },{once:true});
      dialog.showModal();
      doc.defaultView.addEventListener('keydown',handleKeys,true);
    });
  }
  return Object.freeze({open});
})();

(()=>{
let encoder;
const encode = value => (encoder ??= new TextEncoder()).encode(value);
const address = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;
const messageId = /^<[!-~]+@[!-~]+>$/;

function base64(bytes) {
  if (typeof bytes.toBase64 === 'function') return bytes.toBase64();
  let binary = '';
  for (let offset = 0; offset < bytes.length; offset += 8192) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
  }
  return btoa(binary);
}

function encodedSubject(subject) {
  if (/^[\x20-\x7e]{0,65}$/.test(subject) && !subject.includes('=?')) return subject;
  const words = [];
  let chunk = '', size = 0;
  for (const character of subject) {
    const length = encode(character).length;
    if (size + length > 42) {
      words.push('=?UTF-8?B?' + base64(encode(chunk)) + '?=');
      chunk = '';
      size = 0;
    }
    chunk += character;
    size += length;
  }
  if (chunk) words.push('=?UTF-8?B?' + base64(encode(chunk)) + '?=');
  return words.join('\r\n ');
}

const wrap = data => (data.match(/.{1,76}/g) || []).join('\r\n');
function textPart(subtype, value) {
  const encoded = base64(encode(value.replace(/\r\n|\r|\n/g, '\r\n')));
  return `Content-Type: text/${subtype}; charset=UTF-8\r\nContent-Transfer-Encoding: base64\r\n\r\n${wrap(encoded)}\r\n`;
}

function filePart(file) {
  const name = [...encode(file.name)].map(byte => '%' + byte.toString(16).padStart(2, '0'));
  const sections = [];
  for (let index = 0; index < name.length; index += 15) {
    sections.push(`filename*${index / 15}*=${index ? '' : "UTF-8''"}${name.slice(index, index + 15).join('')}`);
  }
  const mediaType = /^([\w!#$&^.+-]+\/[\w!#$&^.+-]+)(?:;\s*charset="?([\w.-]{1,64})"?)?/i.exec(file.mime_type || '');
  const type = mediaType ? mediaType[1] + (mediaType[2] ? `; charset=${mediaType[2]}` : '') : 'application/octet-stream';
  const cid = file.content_id;
  if (cid && !/^[A-Za-z0-9_.@+-]{1,200}$/.test(cid)) throw Error('INLINE_MIME_UNSUPPORTED');
  return `Content-Type: ${type}\r\nContent-Disposition: ${cid ? 'inline' : 'attachment'};\r\n ${sections.join(';\r\n ')}\r\n` +
    (cid ? `Content-ID: <${cid}>\r\n` : '') + `Content-Transfer-Encoding: base64\r\n\r\n${wrap(file.data_b64)}\r\n`;
}

function multipart(subtype, parts) {
  const boundary = 'gsb-' + crypto.randomUUID();
  const type = subtype === 'related' ? '; type="text/html"' : '';
  return `Content-Type: multipart/${subtype}; boundary="${boundary}"${type}\r\n\r\n` +
    parts.map(part => `--${boundary}\r\n${part}`).join('') + `--${boundary}--\r\n`;
}

function replyHeaders(alias) {
  if (!alias) return '';
  const encoded = alias.split('.')[1];
  const data = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(encoded.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0))));
  const refs = [...data.references, data.parent_id];
  if (!refs.every(id => messageId.test(id) && !/[<>]/.test(id.slice(1,-1)) && id.length <= 970)) throw Error('REPLY_CONTEXT_INVALID');
  return `In-Reply-To: ${data.parent_id}\r\nReferences:\r\n ${refs.join('\r\n ')}\r\n`;
}

function makeEml(operation, sender, snapshot, replyContext) {
  const {to, cc, bcc, subject, text, html, attachments} = snapshot;
  if (![sender, ...to, ...cc, ...bcc].every(value => address.test(value)) || /[\x00-\x1f\x7f]/.test(subject)) throw Error('ROUTE_REJECTED');
  let content = textPart('plain', text);
  if (html !== null) {
    const inline = attachments.filter(file => file.content_id).map(filePart);
    const htmlPart = textPart('html', html);
    content = multipart('alternative', [content, inline.length ? multipart('related', [htmlPart, ...inline]) : htmlPart]);
  }
  const files = attachments.filter(file => !file.content_id).map(filePart);
  if (files.length) content = multipart('mixed', [content, ...files]);
  const addresses = (name, values) => values.length ? `${name}: ${values.join(',\r\n ')}\r\n` : '';
  return `From: ${sender}\r\nReply-To: ${sender}\r\n${addresses('To',to)}${addresses('Cc',cc)}` +
    `Subject: ${encodedSubject(subject)}\r\nDate: ${new Date().toUTCString()}\r\n` +
    `Message-ID: <${operation}@phase2.example.invalid>\r\nX-Send-Bridge-Job: ${operation}\r\n` +
    replyHeaders(replyContext) + `MIME-Version: 1.0\r\n${content}`;
}

function packEml(metadata, eml) {
  const envelope = encode(JSON.stringify(metadata));
  const prefix = envelope.byteLength.toString(16).padStart(8,'0');
  return new Blob([prefix,envelope,eml], {type:'application/octet-stream'});
}

globalThis.GsbEml=Object.freeze({makeEml});
})();
// Closed-compose normal send. Metadata-only broker journal; no DOM/MIME matching.
(()=>{
 const active=new Set(),notices=new Map(),completionSignals=new Map();
 let connected=false,statusTail=Promise.resolve(),nextStatusRead=0,resumeBinding=null,resumeBusy=false,sendingDraft=null;
 function sending(value){
  if(sendingDraft===value)return;
  sendingDraft=value;document.dispatchEvent(new Event('gsb-smtp-busy'));
 }
 function connect(sdk){
  if(connected)return;connected=true;globalThis.GsbSendView?.connect(sdk);
  chrome.runtime.onMessage?.addListener((message,sender)=>{
   if(sender?.id!==chrome.runtime.id)return;
   if(message?.type==='PRODUCT_DRAFT_PROTECTION'&&message.profileBinding===resumeBinding&&message.mode==='released'){
    const notice=notices.get(message.draftId);
    if(notice&&!notice.manage.hidden&&!active.has(message.draftId)){notice.card.remove();notices.delete(message.draftId);}
   }
   if(message?.type!=='PRODUCT_SEND_COMPLETED')return;
   const signal=completionSignals.get(message.operationId);
   if(signal&&signal.binding===message.profileBinding&&signal.id===message.draftId)signal.wake();
   if(message.historyWaived===true&&message.profileBinding===resumeBinding&&!signal){
    const n=notices.get(message.draftId);
    if(n&&!n.manage.hidden){n.card.remove();notices.delete(message.draftId);}
   }
  });
 }
 function dismissAfter(id,n,ms){
  clearTimeout(n.dismissTimer);
  n.dismissTimer=setTimeout(()=>{if(notices.get(id)!==n)return;n.card.remove();notices.delete(id);},ms);
 }
 function finishDraftOutcome(id,n,message){
  for(const button of [n.query,n.manage,n.retry,n.keep,n.edit,n.undo,n.reflect])button.hidden=true;
  n.card.meter.replaceChildren();n.card.meter.removeAttribute('role');n.card.caption.textContent='';
  delete n.box.dataset.gsbSendNotice;
  n.card.kind('success');n.set(message);dismissAfter(id,n,5000);
 }
 function completeNotice(id,n,binding,operation){
  if(n.finished)return;n.finished=true;
  const retained=n.keptDraft?' 下書きは残しています。':'';
  const update=state=>{
   clearTimeout(n.dismissTimer);
   if(state.code!=='QUEUED')globalThis.GsbDraftProtection?.finishVisual?.(id);
   if(state.state==='dismissed'||state.state==='complete'&&state.manual){n.card.remove();notices.delete(id);return;}
   if(state.state==='complete'){
    const detail={'sent-list':'送信済みに表示しました。','draft-search':'下書きの検索結果に残っていないことを確認しました。','current-list':'現在の一覧・下書き件数を更新しました。','current-view':'現在の表示・下書き件数を更新しました。'};
    n.progress(5);n.set('送信サーバーがメールを受け付けました。'+(detail[state.scope]||'表示も更新しました。')+retained);n.card.kind('success');n.card.caption.textContent=n.keptDraft?'送信履歴を保存しました':'履歴保存・下書き削除・表示更新完了';n.reflect.hidden=true;dismissAfter(id,n,5000);
   }
   else{
    const queued=state.code==='QUEUED',reason=state.reason||state.code;
    n.progress(queued?4:5);n.card.meter.style.display=queued?'':'none';
    n.set((queued?'メールは送信済みです。Gmailの表示を更新しています。':reason==='INLINE_EDITOR'?'メールは送信済みです。編集中のメールを保護するため、表示の更新を待っています。':reason==='USER_BUSY'?'メールは送信済みです。操作が落ち着いてから表示を更新します。':reason==='AUTO_DISABLED'?'メールは送信済みです。必要に応じて「表示を更新」を押してください。':'メールは送信済みです。表示の更新を確認できませんでした。「表示を更新」で確認できます。')+retained);
    n.card.kind(queued?'busy':'success');n.card.caption.textContent='送信済み・表示更新待ち';n.reflect.hidden=typeof n.reflect.onclick!=='function';
   }
  };
  const reflect=globalThis.GsbSendView?.completed(id,()=>api(binding,id,'GET','/v1/operations/'+operation+'/view-receipt'),update);
  if(reflect){n.reflect.textContent='表示を更新';n.reflect.hidden=false;n.reflect.onclick=async()=>{n.reflect.disabled=true;try{if(!await reflect())update({state:'pending',code:'MANUAL_PENDING'});}catch{update({state:'pending',code:'MANUAL_FAILED'});}finally{n.reflect.disabled=false;}};}
  else{n.progress(5);n.card.meter.style.display='none';n.set('送信サーバーがメールを受け付けました。必要に応じてGmailの一覧を更新してください。'+retained);dismissAfter(id,n,5000);}
 }
 const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const request=async(type,binding,extra={},onTiming)=>{const r=await chrome.runtime.sendMessage({type,profileBinding:binding,...extra});onTiming?.(r?.timing);if(!r?.ok)throw Error(r?.error||'PRODUCT_REQUEST_UNCONFIRMED');return r.value;};
 const api=(binding,id,method,path,body,onTiming)=>request('PRODUCT_API',binding,{draftId:id,method,path,...(body===undefined?{}:{body})},onTiming);
 const readStatus=(binding,id,operation)=>{
  // Share a read budget across simultaneous sends.
  const task=statusTail.then(async()=>{
   await pause(Math.max(0,nextStatusRead-Date.now()));
   try{const local=await request('PRODUCT_CLOSED_STATUS',binding,{draftId:id,operationId:operation});
    if(local.cached)return local.waiting||!local.status?{confirmation_waiting:true}:local.status;
    return await api(binding,id,'GET','/v1/operations/'+operation);}
   catch(error){if(error.message==='RATE_LIMITED')nextStatusRead=Math.max(nextStatusRead,(Math.floor(Date.now()/60000)+1)*60000+1000);throw error;}
   finally{nextStatusRead=Math.max(nextStatusRead,Date.now()+2000);}
  });statusTail=task.catch(()=>{});return task;
 };
 const protect=(id,mode)=>globalThis.GsbDraftProtection?.set(id,mode);
 function watchHistory(binding,id,operation,n){
  if(n.historyTimer)return;
  const wake=async()=>{
   if(notices.get(id)!==n||!n.box.isConnected||n.manage.hidden){n.historyTimer=null;return;}
   let watching=true;
   try{watching=(await request('PRODUCT_HISTORY_WATCH',binding,{draftId:id,operationId:operation})).watching;}
   catch{}
   n.historyTimer=watching?setTimeout(wake,4000):null;
  };
  n.historyTimer=setTimeout(wake,4000);
 }
 const closing=(view,value)=>globalThis.GsbDraftProtection?.allowClosing(view,value);
 function savedHtml(value,{rendered=false,ltr=false}={}){
  const page=new DOMParser().parseFromString(value,'text/html');
  for(const quote of page.querySelectorAll('.gmail_quote.gmail_quote_container'))quote.classList.remove('gmail_quote_container');
  for(const link of page.querySelectorAll('.gmail_attr a[href^="mailto:"]')){
   if(link.getAttribute('href')==='mailto:'+link.textContent&&[...link.attributes].every(a=>a.name==='href'||a.name==='target'&&a.value==='_blank'))link.replaceWith(...link.childNodes);
  }
  if(rendered)for(const link of page.querySelectorAll('a[href][data-saferedirecturl]')){
   const redirect=new URL(link.getAttribute('data-saferedirecturl'));
   if(redirect.origin!=='https://www.google.com'||redirect.pathname!=='/url'||redirect.searchParams.get('source')!=='gmail'||
      redirect.searchParams.get('q')!==link.getAttribute('href'))continue;
   link.removeAttribute('data-saferedirecturl');
   if(link.getAttribute('target')==='_blank')link.removeAttribute('target');
  }
  for(const node of page.querySelectorAll('[style]')){
   if(/^background-color\s*:\s*transparent\s*;?\s*$/i.test(node.getAttribute('style')))node.setAttribute('style','background-color:transparent');
  }
  for(const image of page.querySelectorAll('img')){
   const original=image.getAttribute('data-surl');
   if(!/^cid:[^\s<>]+$/u.test(original||''))continue;
   const source=image.getAttribute('src');
   if(source!==original){
    if(!rendered)continue;
    const native=new URL(source);
    if(native.origin!==location.origin||!(native.protocol==='blob:'||['att','fimg'].includes(native.searchParams.get('view'))))continue;
   }
   image.setAttribute('src',original);image.removeAttribute('data-surl');image.removeAttribute('data-image-whitelisted');
  }
  const wrapper=page.body.children.length===1&&page.body.firstElementChild;
  if(ltr&&wrapper?.tagName==='DIV'&&wrapper.getAttribute('dir')==='ltr'&&wrapper.attributes.length===1&&
     [...page.body.childNodes].every(node=>node===wrapper||node.nodeType===3&&!node.textContent.trim()))wrapper.replaceWith(...wrapper.childNodes);
  return page;
 }
 function captureSavedDraft(view,root){
  if(!globalThis.GsbReviewRuntime?.NasDraftReader)return null;
  try{
   const editor=view.getBodyElement();
   if(!editor||!root.contains(editor)||editor.querySelector('picture,video,audio,iframe,object,embed,svg,.ajR'))return null;
   if(root.querySelector('.ajR')&&!editor.querySelector('.gmail_quote'))return null;
   const rich=editor.querySelector('img')||root.querySelector('[aria-label^="添付ファイル "],[aria-label^="Attachment "]');
   const snapshot=rich?GsbComposeSnapshot.freeze(view,root):null;
   const ltr=editor.ownerDocument.defaultView.getComputedStyle(editor).direction==='ltr';
   const html=savedHtml(view.getHTMLContent(),{rendered:true,ltr});
   const recipients=method=>view[method]().map(contact=>typeof contact==='string'?contact:contact.emailAddress);
   return {html,snapshot,ltr,subject:view.getSubject(),to:recipients('getToRecipients'),cc:recipients('getCcRecipients'),bcc:recipients('getBccRecipients')};
  }catch{return null;}
 }
 async function revealNativeQuote(view,root,allow){
  const editor=view.getBodyElement?.();
  if(!editor||editor.querySelector('.gmail_quote'))return false;
  const button=root.querySelector('.ajR[role="button"]');
  if(!button||!['短縮されたコンテンツを表示する','Show trimmed content'].includes(button.getAttribute('aria-label')))return false;
  // Gmail initially substitutes an ellipsis for the quoted message. Ask its
  // native control to materialize the quote before taking the proof snapshot.
  allow();button.click();
  for(let i=0;i<8&&root.isConnected;i++){
   if(view.getBodyElement()?.querySelector('.gmail_quote'))return true;
   await pause(50);
  }
  return false;
 }
 async function matchesSavedDraft(binding,id,version,proof,kind,report){
  const runtime=globalThis.GsbReviewRuntime;
  let stage='read';
  const reject=reason=>{report(reason);return false;};
  try{
   const path=kind==='forward'?'/v1/gmail/forward-drafts/':'/v1/gmail/drafts/';
   const bundle=await api(binding,id,'GET',path+id);
   stage='mime';
   const reader=new runtime.NasDraftReader({account:GsbProductProfile.gmailMailbox,readSnapshot:()=>bundle});
   const {draftId,messageId,replyContext,forwardContext,dto}=await reader.read(id);
   stage='content';
   const html=proof.html.body.innerHTML.trimEnd();
   if(draftId!==id||messageId!==version||!(kind==='forward'?forwardContext&&!replyContext:replyContext))return reject('scope');
   if(dto.subject!==proof.subject||!runtime.sameGmailRecipients(proof,dto))return reject('envelope');
   if(typeof dto.html!=='string'||savedHtml(dto.html,{ltr:proof.ltr}).body.innerHTML.trimEnd()!==html)return reject('html');
   const normalized=text=>text.replace(/\s+/gu,' ').trim();
   let plain=normalized(dto.text.replace(/^>+[ \t]?/gm,''));
   for(const link of proof.html.querySelectorAll('a[href]')){
    const label=normalized(link.textContent);
    if(label)plain=plain.replace(label+' <'+link.getAttribute('href')+'>',label);
   }
   for(const image of proof.html.querySelectorAll('img'))plain=plain.replace('[image: '+normalized(image.alt)+']','\ufffc');
   if(plain!==runtime.gmailComposeMeaning(html).text)return reject('text');
   if(!proof.snapshot)return dto.attachments.length===0||reject('attachment_count');
   if(proof.snapshot.files.length!==dto.attachments.length||!bundle.attachment_limits)return reject('attachment_count');
   stage='attachment_read';
   const {attachments}=await GsbComposeSnapshot.resolve(proof.snapshot,bundle.attachment_limits);
   if(attachments.length!==dto.attachments.length)return reject('attachment_count');
   const originals=dto.attachments.slice();
   return attachments.every((part,index)=>{
    const file=proof.snapshot.files[index];
    const originalId=file.savedCid?.startsWith('cid:')?file.savedCid.slice(4):null;
    const match=originals.findIndex(saved=>file.cid
     ?originalId&&saved.inline&&saved.content_id?.replace(/^<|>$/g,'')===originalId
     :!saved.inline);
    if(match<0||originals[match].data_b64!==part.data_b64||
       (file.cid?originals[match].content_type!==part.mime_type:originals[match].name!==part.name))return reject('attachment_mismatch');
    originals.splice(match,1);return true;
   });
  }catch{return reject(stage);}
 }
 function requestForwardSave(view,root){
  const body=view.getBodyElement?.();
  if(!body||!root.contains(body))return;
  const doc=body.ownerDocument,focused=doc.activeElement;
  body.focus({preventScroll:true});
  const selection=doc.getSelection();
  if(selection&&doc.activeElement===body&&typeof doc.execCommand==='function'){
   // A synthetic input event does not reliably dirty Gmail's editor. Replace
   // one existing plain character with itself through Chromium's editing path.
   const walker=doc.createTreeWalker(body,NodeFilter.SHOW_TEXT);
   for(let text=walker.nextNode();text;text=walker.nextNode()){
    const offset=text.data.search(/[A-Za-z0-9\u3041-\u3096\u30a1-\u30fa\u4e00-\u9fff]/);
    if(offset<0||text.parentElement.closest('[contenteditable="false"],a,script,style'))continue;
    const original=body.innerHTML,range=doc.createRange();
    range.setStart(text,offset);range.setEnd(text,offset+1);
    selection.removeAllRanges();selection.addRange(range);
    const edited=doc.execCommand('insertText',false,text.data[offset]);
    if(body.innerHTML!==original){
     if(edited)doc.execCommand('undo');
     throw Error('SAVE_PENDING');
    }
    break;
   }
  }
  body.dispatchEvent(new Event('input',{bubbles:true}));
  // Match the pinned InboxSDK save notification without replacing the HTML,
  // which would recreate Gmail's inline images and attachment references.
  for(const type of ['keydown','keypress','keyup'])body.dispatchEvent(new CustomEvent('inboxsdk_event_relay',{
   bubbles:true,detail:{type,bubbles:true,cancelable:true,props:{keyCode:190,charCode:0,ctrlKey:false,metaKey:false,altKey:false,shiftKey:false}}
  }));
  body.blur();if(focused!==body&&focused?.isConnected)focused.focus({preventScroll:true});
 }
 // Hidden SDK popOut/close can focus a different composer. Preserve an
 // external editor already active at that boundary, unless the user acts.
 function preserveExternal(root,host=root.closest('.gA.gt')){
  const doc=root.ownerDocument||document,el=doc.activeElement;
  if(!el?.closest?.('.inboxsdk__compose')||root.contains(el))return null;
  const selection=doc.getSelection(),ranges=[];
  if(selection)for(let i=0;i<selection.rangeCount;i++)ranges.push(selection.getRangeAt(i).cloneRange());
  const start=el.selectionStart,end=el.selectionEnd,x=el.scrollLeft,y=el.scrollTop;
  let intervened=false;const events=['pointerdown','keydown','input','wheel','touchstart'],input=e=>{if(e.isTrusted)intervened=true;};
  for(const name of events)doc.addEventListener(name,input,{capture:true,passive:true});
  const restore=()=>{if(intervened||!el.isConnected)return;el.focus({preventScroll:true});if(selection&&ranges.every(r=>r.startContainer.isConnected&&r.endContainer.isConnected)){selection.removeAllRanges();for(const r of ranges)selection.addRange(r);}if(typeof start==='number')el.setSelectionRange?.(start,end);el.scrollLeft=x;el.scrollTop=y;};
  const release=()=>{for(const name of events)doc.removeEventListener(name,input,true);};
  return {restore,release,async settle(){
   // Gmail restores the inline form after the popup destroy event. Its late
   // initialization can reset the selection again; retain protection until
   // that same slot's Bridge controls are ready, or the user intervenes.
   const began=Date.now();
   while(host?.isConnected&&!intervened&&Date.now()-began<8000){
    restore();
    const marker=host.querySelector('.inboxsdk__compose [data-gsb-sdk-probe]');
    if(marker?.dataset.gsbPreferenceStage==='ready')break;
    await new Promise(resolve=>setTimeout(resolve,50));
   }
   restore();release();
  }};
 }

 const watch=view=>{
  let dirty=false,savedMessageId=null,saveSequence=0,editSequence=0,interacted=false,destroyed=false;const trace=[];
  const root=view.getElement?.();
  const signature=()=>{try{
   if(!view.getHTMLContent||!view.getSubject||!view.getToRecipients)return null;
   const html=view.getHTMLContent(),meaning=globalThis.GsbReviewRuntime?.gmailComposeMeaning;
   const addresses=values=>(values||[]).map(c=>(typeof c==='string'?c:c.emailAddress).trim().toLowerCase());
   return JSON.stringify({subject:view.getSubject(),body:meaning?meaning(html):html,to:addresses(view.getToRecipients()),cc:addresses(view.getCcRecipients?.()),bcc:addresses(view.getBccRecipients?.()),files:[...root.querySelectorAll('[aria-label^="添付ファイル "],[aria-label^="Attachment "]')].map(n=>n.querySelector('a')?.textContent?.trim()).filter(Boolean).sort()});
  }catch{return null;}};
  let last=signature();
  const record=event=>{trace.push({event,editSequence,saveSequence,dirty});if(trace.length>12)trace.shift();};
  const markEdited=current=>{last=current;dirty=true;savedMessageId=null;editSequence++;record('edited');};
  const edited=()=>{const current=signature();if(current!==null&&current===last){record('unchanged-event');return;}markEdited(current);};
  // SDK bodyChanged includes layout mutations; fromContactChanged also emits
  // the initial sender. Neither is evidence that a saved draft was edited.
  const interaction=()=>{interacted=true;};
  for(const name of ['pointerdown','keydown'])root?.addEventListener(name,interaction,true);
  for(const name of ['input','change'])root?.addEventListener(name,edited,true);
  for(const name of ['recipientsChanged','fromContactChanged'])view.on(name,()=>{if(interacted)edited();});
  view.on('destroy',()=>{
   destroyed=true;
   for(const name of ['pointerdown','keydown'])root?.removeEventListener(name,interaction,true);
   for(const name of ['input','change'])root?.removeEventListener(name,edited,true);
  });
  view.on('draftSaved',event=>{
   dirty=false;savedMessageId=null;interacted=false;last=signature();const sequence=++saveSequence,edit=editSequence;record('saved-event');
   try{Promise.resolve(event?.getMessageID?.()).then(id=>{if(sequence===saveSequence&&edit===editSequence&&typeof id==='string'&&/^[\w-]{1,160}$/.test(id))savedMessageId=id;}).catch(()=>{});}catch{}
  });
  return ()=>{
   // Gmail can remove an attachment chip without dispatching an input event.
   // Compare while the editor is still present, before trusting its save ID.
   if(!destroyed&&root?.isConnected){
    const current=signature();
    if(current!==null&&current!==last)markEdited(current);
   }
   return {dirty,savedMessageId,saveSequence,trace:trace.map(e=>({...e}))};
  };
 };
 function notice(id,{resumed=false,subject}={}){
  if(notices.has(id)){clearTimeout(notices.get(id).dismissTimer);notices.get(id).card.remove();}
  const card=GsbNotices.create({layout:'send'}),{box,icon,meter:gauge,caption,actions}=card,query=document.createElement('button'),steps=[];
  const edit=document.createElement('button'),undo=document.createElement('button'),reflect=document.createElement('button'),manage=document.createElement('button');
  const retry=document.createElement('button'),keep=document.createElement('button');
  for(const [button,text] of [[edit,'再編集'],[undo,'送信を取り消す'],[reflect,'表示を更新'],[manage,'管理画面で対応'],[retry,''],[keep,'']]){button.type='button';button.textContent=text;button.hidden=true;}
  manage.onclick=async()=>{manage.disabled=true;try{await GsbDraftProtection.openReview(id);}catch{card.set('管理画面を開けません。もう一度お試しください。');}finally{manage.disabled=false;}};
  box.dataset.gsbClosedTask='true';query.type='button';query.textContent='送信状況を確認';query.hidden=true;actions.append(query);
  card.show('',{kind:'busy'});actions.append(query,manage,retry,keep,edit,undo,reflect);
  card.setSubject(subject);
  const detail=document.createElement('p');detail.hidden=true;card.text.after(detail);
  const setDetail=message=>{detail.textContent=message;detail.hidden=!message;};
  gauge.setAttribute('role','progressbar');gauge.setAttribute('aria-label','送信の進捗');gauge.setAttribute('aria-valuemin','0');gauge.setAttribute('aria-valuemax','5');
  if(!document.querySelector('[data-gsb-gauge-style]')){const style=document.createElement('style');style.dataset.gsbGaugeStyle='true';style.textContent='@keyframes gsb-stage-flow{from{background-position:0 0}to{background-position:24px 0}}.gsb-stage-active{background:repeating-linear-gradient(100deg,#8ab4f8 0px,#8ab4f8 8px,#5f6368 8px,#5f6368 16px)!important;animation:gsb-stage-flow .8s linear infinite}';document.head.append(style);}
  for(let i=0;i<5;i++){const step=document.createElement('span');step.style.cssText='flex:1;border-radius:3px;background:#e7dfc8';gauge.append(step);steps.push(step);}
  const labels=['送信を準備中','メールを送信中','送信履歴を保存中','送信後の片付け中','表示を更新中','送信しました'];let phase=0;const began=Date.now(),timings=[];
  const value={card,box,query,edit,undo,reflect,manage,retry,keep,resumed,setDetail,set:message=>{setDetail('');card.set(message);},progress:(next,stopped=false)=>{
   gauge.style.display='';
   if(next!==undefined&&next!==null&&next!==phase){timings.push({stage:phase,at_ms:Date.now()-began});box.dataset.gsbTiming=JSON.stringify(timings);}phase=next??phase;
   if(phase===4)document.documentElement.dataset.gsbLastSendTiming=JSON.stringify({completed_at_ms:Date.now(),delete_observed_ms:Date.now()-began,stages:timings});
   card.kind(phase===5?'success':stopped?'warning':'busy');icon.setAttribute('aria-label',phase===5?'完了':stopped?'停止':'処理中');
   const eml=value.emlTransfer;
   const stepIndex=eml?(eml==='uploading'?0:stopped?2:phase>=2?3:1):phase;
   const progressText=eml?(eml==='uploading'?(stopped?'転送結果を確認できませんでした':'GMBへ転送中'):
    'GMBへの転送 100%'):(phase===5?'履歴保存・後片付け・表示更新完了':String(phase+1)+'/5 '+labels[phase]+(stopped?'・停止':''));
   gauge.setAttribute('aria-valuemax',eml?'3':'5');
   gauge.setAttribute('aria-valuenow',String(stepIndex));
   gauge.setAttribute('aria-valuetext',eml?progressText:labels[phase]+(stopped?'・停止':''));
   caption.textContent=progressText;
   caption.style.display=eml==='accepted'&&phase===1&&!stopped?'block':'';
   steps.forEach((step,i)=>{step.hidden=!!eml&&i>=3;step.classList.toggle('gsb-stage-active',i===stepIndex&&!stopped);step.style.background=i<stepIndex?'#81c995':stopped&&i===stepIndex?'#f28b82':'#5f6368';});
  }};value.progress(0);notices.set(id,value);return value;
 }
 const describe=row=>{
  if(row.state==='UNKNOWN'&&['CHECK_REQUESTED','CHECKING'].includes(row.sent_copy_state))return '送信履歴と照合しています。';
  if(['SMTP_ACCEPTED','HISTORY_PENDING','COMPLETED'].includes(row.state)&&row.sent_copy_state&&!['VERIFIED','NOT_REQUIRED'].includes(row.sent_copy_state)){
   if(['FAILED','UNKNOWN','CHECK_FAILED','NOT_FOUND'].includes(row.sent_copy_state)){
    const issue=({SENT_FOLDER_UNAVAILABLE:'送信元の送信済みフォルダーが見つかりません。',SENT_AUTH_FAILED:'送信元の控えの保存で認証に失敗しました。',SENT_NOT_CONFIGURED:'送信元に控えを保存するには、受信サーバーの設定が必要です。',SENT_SAVE_UNKNOWN:'送信元の控えが保存されたか確認できません。'})[row.sent_copy_issue]||'送信元の控えを保存できませんでした。';
    return 'メールは送信済みです。'+issue;
   }
   return '送信は完了しています。送信元の送信履歴を保存中です。';
  }
  if(row.source_state==='MISSING')return '送信するメールが見つかりません。メールを開き直してください。';
  if(row.source_state==='CHANGED')return 'メールが編集されたため送信を止めました。もう一度送信してください。';
  if(row.state==='UNKNOWN')return '送信結果を確認できませんでした。すでに送信されている可能性があります。二重送信を防ぐため、送り直す前に「送信状況を確認」を押してください。';
  if(row.state==='COMPLETED'){
   if(['DELETED','DIRECT_DONE'].includes(row.source_state))return '送信サーバーがメールを受け付けました。';
   if(row.source_state==='CLEANUP_SCOPE')return 'メールは送信済みです。Gmailの権限が不足しているため、元の下書きが残っています。';
   if(row.source_state==='CLEANUP_HOLD')return '送信は完了しています。送信後に編集された内容は残しています。';
   if(row.source_state==='CLEANUP_UNKNOWN')return 'メールは送信済みです。元の下書きを片付けられたか確認できません。';
   return '送信後の片付け中です。元の作成データを削除しています。';
  }
  if(row.state==='FAILED')return '送信を完了できませんでした。メールは保存されています。原因を解消してもう一度送信してください。';
  if(row.state==='CANCELLED')return '送信を取り消しました。下書きは残しています。';
  if(row.state==='PREPARED')return '送信前に処理が中断しました。もう一度送信してください。';
  if(['SMTP_ACCEPTED','HISTORY_PENDING'].includes(row.state))return '送信サーバーがメールを受け付けました。送信履歴を保存中です。';
  return 'メールを送信中です。';
 };
 const errorText=code=>({SEND_BUSY:'別のメールを送信中です。完了してから送信してください。下書きは残しています。',REPLY_CONTEXT_INVALID:'返信元の確認処理に失敗しました。送信前に停止しています。作成画面を開き直してもう一度送信してください。',REPLY_DRAFT_CHANGED:'返信が更新されたため送信前に停止しました。もう一度送信してください。',REPLY_CONTEXT_UNSUPPORTED:'返信元の情報を確認できません。元のメールから返信を開き直してください。',REPLY_TARGET_INVALID:'返信元の情報を確認できません。元のメールから返信を開き直してください。',REPLY_PARENT_NOT_UNIQUE:'返信元のメールを一意に確認できません。元のメールから返信を開き直してください。',REPLY_SUBJECT_MISMATCH:'返信元と件名の対応を確認できません。元のメールから返信を開き直してください。',AUTH_REQUIRED:'GMBへのログインが必要です。ログイン後、もう一度送信してください。',AUTH_REFRESH_UNCONFIRMED:'GMBのログイン状態を確認できません。ログインを確認してもう一度送信してください。',AUTH_REFRESH_UNAVAILABLE:'GMBへログインし直してから、もう一度送信してください。',CONNECTION_UNCONFIRMED:'GMBとの通信を確認できません。接続を直した後、送信ボタンでもう一度確認してください。',DRAFT_GOOGLE_AUTH_REQUIRED:'Gmailとの接続認証が切れています。管理画面で接続を直した後、もう一度送信してください。',DRAFT_GOOGLE_ACCESS_DENIED:'Gmailへのアクセスが拒否されました。管理画面で接続設定を確認してください。',DRAFT_RATE_LIMITED:'Gmailが混み合っています。時間を置いてもう一度送信してください。',DRAFT_PROVIDER_UNAVAILABLE:'Gmailと通信できません。接続を直してもう一度送信してください。',BODY_SIZE:'メールの本文が容量制限を超えています。内容を調整してもう一度送信してください。',RECIPIENT_NOT_ALLOWED:'宛先の形式を確認してもう一度送信してください。',MIME_STRUCTURE_UNSUPPORTED:'このメール形式を処理できません。内容を変更してもう一度送信してください。',MIME_MULTIPLE_TEXT_PARTS:'このメール形式を処理できません。内容を変更してもう一度送信してください。',INLINE_MIME_UNSUPPORTED:'本文中の画像を処理できません。画像を通常の添付に変えてもう一度送信してください。',SOURCE_MISSING:'送信するメールが見つかりません。メールを開き直してください。',SOURCE_CHANGED:'メールが編集されたため送信を止めました。もう一度送信してください。',SAVE_PENDING:'メールの保存に時間がかかっています。少し待ってから、もう一度送信してください。',CLOSE_FAILED:'送信の準備を完了できませんでした。もう一度送信してください。',ATTACHMENT_UPLOAD_WAIT:'添付ファイルのアップロードが完了していません。メールは保存されています。',DRAFT_CAPACITY_EXCEEDED:'添付ファイルと本文内画像を含むメールの容量が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や本文内画像を減らしてください。下書きは残しています。',MIME_SIZE:'添付ファイルと本文内画像を含むメールの容量が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や本文内画像を減らしてください。下書きは残しています。',ATTACHMENT_SIZE:'添付ファイルと本文内画像の合計容量または件数が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や画像を減らしてください。下書きは残しています。',SUBJECT_INVALID:'件名を確認してください。メールは保存されています。',RECIPIENT_COUNT:'宛先を確認してください。メールは保存されています。',QUERY_EXISTING_OPERATION:'既存の送信状況を確認しています。'})[code]||'送信状況を確認できません。送信ボタンから再確認できます。確認できるまで二重には送信しません。';
 function failureActions(binding,id,operation,n,row){
  if(row.state==='COMPLETED'&&row.source_state==='CLEANUP_UNKNOWN'){
   const retryCleanup=async()=>{
    if(n.actionBusy||active.has(id))return;
    n.actionBusy=true;n.retry.disabled=true;active.add(id);
    try{
     await request('PRODUCT_RETRY_CLEANUP',binding,{draftId:id,operationId:operation});
     n.set('メールは送信済みです。下書きの片付けを再試行しています。');
     await follow(binding,id,operation,n);
    }catch{
     n.set('メールは送信済みです。下書きの片付け状況を確認できませんでした。');
     queryButton(binding,id,operation,n);
    }finally{active.delete(id);n.actionBusy=false;n.retry.disabled=false;}
   };
   n.keep.hidden=true;n.retry.hidden=false;n.retry.textContent='下書きの片付けを再試行';
   n.retry.onclick=retryCleanup;
   globalThis.GsbDraftProtection?.deliveryActions?.(id,retryCleanup,{cleanup:true});
   return true;
  }
  const available=Number.isSafeInteger(row.retry_generation)&&row.source_state==='BOUND'
   &&['FAILED','UNKNOWN'].includes(row.state)&&!(row.eml===true&&row.state==='UNKNOWN');
  n.keep.hidden=!available;n.retry.hidden=!available||row.eml===true;
  n.retry.textContent=available?'再試行':'';n.keep.textContent=available?'下書きに戻す':'';
  if(!available){globalThis.GsbDraftProtection?.deliveryActions?.(id,null);return false;}
  const action=async value=>{
   if(n.actionBusy||active.has(id)||row.eml===true&&value==='retry')return;
   n.actionBusy=true;n.retry.disabled=n.keep.disabled=true;
   let acknowledged=false;
   try{
    await request('PRODUCT_DELIVERY_ACTION',binding,{draftId:id,operationId:operation,generation:row.retry_generation,action:value});
    acknowledged=true;
    globalThis.GsbDraftProtection?.deliveryActions?.(id,null);
    n.retry.hidden=n.keep.hidden=true;
    if(value==='keep'){
     protect(id,'released');finishDraftOutcome(id,n,'下書きに戻しました。');return;
    }
    protect(id,'sending');active.add(id);n.set('同じメールを再試行しています。');n.progress(1);
    await follow(binding,id,operation,n);
   }catch(error){
    const message=acknowledged?'再試行を受け付けました。「送信状況を確認」で結果を確認できます。':
     error.message==='DELIVERY_ACTION_UNAVAILABLE'&&value==='retry'?'再試行できません。送信設定を確認するか、下書きに戻してください。':
     value==='keep'?'下書きに戻せたか確認できません。「送信状況を確認」を押してください。':'再試行の受付を確認できません。「送信状況を確認」を押してください。';
    n.set(message);queryButton(binding,id,operation,n);throw Error(message);
   }finally{active.delete(id);n.actionBusy=false;n.retry.disabled=n.keep.disabled=false;}
  };
  n.retry.onclick=()=>action('retry').catch(()=>{});n.keep.onclick=()=>action('keep').catch(()=>{});
  globalThis.GsbDraftProtection?.deliveryActions?.(id,action);return true;
 }
 async function poll(binding,id,operation,n,once=false,observed=null){
  const row=observed||await readStatus(binding,id,operation);
  n.card.setSubject(row.display_subject);
  if(row.confirmation_waiting){n.set('送信状況の確認待ちです。先のメールを確認しています。');return false;}
  const canAct=failureActions(binding,id,operation,n,row);
  if(['ENDED_KEEP','ENDED_DISCARDED'].includes(row.source_state)){
   protect(id,'released');active.delete(id);
   finishDraftOutcome(id,n,row.source_state==='ENDED_KEEP'?'下書きに戻しました。':'送信依頼を終了し、下書きを削除しました。');return true;
  }
  n.edit.hidden=true;
  const accepted=['SMTP_ACCEPTED','HISTORY_PENDING','COMPLETED'].includes(row.state);
  if(sendingDraft===id&&(accepted||['FAILED','UNKNOWN','CANCELLED','REJECTED'].includes(row.state)))sending(null);
  const copying=accepted&&row.sent_copy_state&&!['VERIFIED','NOT_REQUIRED'].includes(row.sent_copy_state);
  const finished=row.state==='COMPLETED'&&['DELETED','DIRECT_DONE'].includes(row.source_state)&&!copying;
  if(finished&&row.delivery_issue==='HISTORY_WAIVED'){
   protect(id,row.source_state==='DELETED'?'done':'released');active.delete(id);
   if(row.source_state==='DELETED')globalThis.GsbSendView?.refreshWaivedDraft?.(id);
   n.card.remove();notices.delete(id);return true;
  }
  const kept=finished&&row.source_state==='DIRECT_DONE';
  const mode=kept?'released':row.protection||(finished?'done':['FAILED','CANCELLED'].includes(row.state)||['MISSING','CHANGED'].includes(row.source_state)?'released':row.state==='UNKNOWN'||['CLEANUP_HOLD','CLEANUP_SCOPE','CLEANUP_UNKNOWN'].includes(row.source_state)||['FAILED','UNKNOWN','CHECK_FAILED'].includes(row.sent_copy_state)||row.delivery_issue==='HISTORY_REVIEW'?'review':row.state==='PREPARED'?'review':'sending');
  protect(id,mode);n.manage.hidden=canAct||(mode!=='review'&&row.state!=='FAILED');if(canAct)n.query.hidden=true;
  const problems={HISTORY_PREPARATION_FAILED:'Gmailへの送信履歴の保存先を確認できなかったため、送信前に停止しました。Gmailの接続・権限を確認してから再度送信してください。',SMTP_CONNECT_FAILED:'メールサーバーに接続できません。接続を直した後、もう一度送信してください。',SMTP_AUTH_FAILED:'送信元の認証に失敗しました。設定を直した後、もう一度送信してください。',SMTP_RECIPIENT_REJECTED:'宛先がメールサーバーに拒否されました。宛先を直してもう一度送信してください。',SMTP_MESSAGE_TOO_LARGE:'送信サーバーの容量上限を超えています。添付を減らすかDriveリンクに差し替えてください。下書きは残しています。',SMTP_REJECTED:'メールサーバーが送信を拒否しました。内容や容量を確認してもう一度送信してください。',REQUEST_REJECTED:'送信前の確認で止まりました。メールを開き直してもう一度送信してください。',HISTORY_PENDING:'送信サーバーはメールを受け付けました。送信履歴を保存中です。',HISTORY_REVIEW:'送信サーバーはメールを受け付けました。送信履歴の保存を確認してください。'};
  const unknown=row.state==='UNKNOWN'&&(!row.source_state||row.source_state==='BOUND')&&
   !['CHECK_REQUESTED','CHECKING'].includes(row.sent_copy_state);
  const emlFailure={
   REQUEST_INTERRUPTED:'GMBが再起動したため、送信処理が中断しました。',
   SMTP_CONNECT_FAILED:'SMTPサーバーに接続できませんでした。',
   SMTP_CONNECT_TIMEOUT:'SMTPサーバーへの接続がタイムアウトしました。',
   SMTP_SEND_TIMEOUT:'SMTPサーバーとの通信が途中でタイムアウトしました。',
   SMTP_DATA_TIMEOUT:'SMTP通信がタイムアウトし、メールの受付を確認できませんでした。',
   SMTP_AUTH_FAILED:'SMTPサーバーの認証に失敗しました。',
   SMTP_RECIPIENT_REJECTED:'SMTPサーバーが宛先を拒否しました。',
   SMTP_MESSAGE_TOO_LARGE:'メールがSMTPサーバーの容量上限を超えています。',
   SMTP_REJECTED:'SMTPサーバーがメールの送信を拒否しました。',
   REQUEST_REJECTED:'送信前の確認で処理が止まりました。'
  };
  if(row.eml===true)n.emlTransfer='accepted';
  const deliveryText=row.eml===true&&['ACCEPTED','PENDING','SENDING'].includes(row.state)
   ? row.state==='SENDING'?'SMTPで送信中です。':'SMTPの送信結果を待っています。'
   : row.eml===true&&['FAILED','UNKNOWN'].includes(row.state)
    ? (row.state==='UNKNOWN'?'送信結果は未確認です。':'送信失敗。')+
     (emlFailure[row.delivery_issue]||'SMTPサーバーの受付を確認できませんでした。')+'下書きは残しています。'+
     (row.state==='UNKNOWN'?'送り直す前に「送信状況を確認」を押してください。':'')
   : row.eml===true&&['SMTP_ACCEPTED','HISTORY_PENDING'].includes(row.state)&&!copying
   ? '送信成功。Gmailの送信済みに保存中です。'
   : unknown
   ? canAct?'送信完了を確認できませんでした。再試行すると重複して届く場合があります。':describe(row)
   : row.sent_copy_state&&!['VERIFIED','NOT_REQUIRED'].includes(row.sent_copy_state)||['MISSING','CHANGED'].includes(row.source_state)
    ? describe(row):problems[row.delivery_issue]||describe(row);
  const sharingText=row.drive_shared>0?`Driveの共有を確認済み ${row.drive_shared} 件。 `:'';
  const historyReview=row.delivery_issue==='HISTORY_REVIEW'&&accepted;
  n.set(historyReview?'送信は完了しています。Gmailの送信履歴は確認待ちです。「送信状況を確認」から状態を確認できます。':row.drive_unconfirmed>0?`${sharingText}共有変更を確認できないファイルがあり、メールは未送信です。下書きから共有を確認してください。`:
   ['FAILED','UNKNOWN'].includes(row.state)?sharingText+deliveryText:deliveryText);
  if(historyReview){n.query.hidden=false;n.manage.hidden=false;watchHistory(binding,id,operation,n);}
  const done=row.state==='COMPLETED',phase=copying?2:done?(finished?4:3):['SMTP_ACCEPTED','HISTORY_PENDING'].includes(row.state)?2:['SENDING','PENDING','ACCEPTED','UNKNOWN'].includes(row.state)||row.delivery_issue?.startsWith('SMTP_')?1:0;
  n.progress(phase,['UNKNOWN','FAILED','CANCELLED'].includes(row.state)||['MISSING','CHANGED','CLEANUP_HOLD','CLEANUP_SCOPE','CLEANUP_UNKNOWN'].includes(row.source_state));
  if(finished){n.keptDraft=kept;if(kept)globalThis.GsbDraftProtection?.finishVisual?.(id);active.delete(id);n.query.hidden=true;n.edit.hidden=true;completeNotice(id,n,binding,operation);return true;}
  if(row.state==='UNKNOWN'&&['CHECK_REQUESTED','CHECKING'].includes(row.sent_copy_state))return false;
  if(row.delivery_issue==='HISTORY_REVIEW'||copying&&['FAILED','UNKNOWN','CHECK_FAILED','NOT_FOUND'].includes(row.sent_copy_state)){
   n.card.meter.style.display='none';n.card.kind('info');active.delete(id);return true;
  }
  if(row.state==='CANCELLED'){
   active.delete(id);finishDraftOutcome(id,n,'送信を取り消しました。下書きは残しています。');return true;
  }
  if(row.eml===true&&row.state==='FAILED'&&row.source_state==='RETRY_RELEASED'){
   active.delete(id);n.query.hidden=true;n.manage.hidden=true;
   editButton(binding,id,n);
   if(!n.edit.hidden&&await n.edit.onclick())n.edit.hidden=true;
   return true;
  }
  if(['UNKNOWN','FAILED'].includes(row.state)||row.state==='PREPARED'&&row.protection!=='sending'||['MISSING','CHANGED','CLEANUP_HOLD','CLEANUP_SCOPE','CLEANUP_UNKNOWN'].includes(row.source_state)){
   if(!canAct&&!accepted&&(row.protection==='released'||row.retry_safe===true)){
    editButton(binding,id,n);
   }
   active.delete(id);return true;
  }
  return once?true:false;
 }
  function queryButton(binding,id,operation,n){n.query.hidden=false;n.query.onclick=async()=>{n.query.disabled=true;try{await poll(binding,id,operation,n,true);}catch{n.setDetail('最新の送信状況を取得できませんでした。時間を置いて、もう一度確認してください。');}finally{n.query.disabled=false;}};}
 function editButton(binding,id,n){
   if(!globalThis.GsbSendView)return;n.edit.hidden=false;n.edit.onclick=async()=>{n.edit.disabled=true;n.setDetail('');let view;try{
    view=await GsbSendView.reopen(id,()=>api(binding,id,'GET','/v1/gmail/draft-versions/'+id));
    n.card.setSubject(view?.getSubject?.());
    if(n.forwardRecipients){
     await GsbRecipientRecovery.recover?.(view,{retry:true});
     await GsbRecipientRecovery.restoreMissing(view,id,n.forwardRecipients);
    }
   return true;
   }catch{
    n.setDetail(view?'下書きは開いています。転送の宛先を確認してください。':'下書きを自動で表示できませんでした。Gmailの下書き一覧から開けます。');
    return false;
   }finally{n.edit.disabled=false;}};
 }
 async function follow(binding,id,operation,n){
  queryButton(binding,id,operation,n);
  let completed=false,wake;
  const signal={binding,id,wake:()=>{completed=true;wake?.();}};
  completionSignals.set(operation,signal);
  try{
   for(let i=0;i<105;i++){
    try{
     let observed=null;
     if(completed){
      completed=false;
      // Completion has already been persisted by the broker. Read its local
      // journal immediately without consuming the network polling budget.
      const result=await request('PRODUCT_CLOSED_STATUS',binding,{draftId:id,operationId:operation});
      if(result.cached&&result.status?.state==='COMPLETED'&&['DELETED','DIRECT_DONE'].includes(result.status.source_state))observed=result.status;
     }
     const done=await poll(binding,id,operation,n,false,observed);delete n.box.dataset.gsbStatusRetry;if(done)return;
    }
    catch(error){if(error.message!=='RATE_LIMITED')throw error;n.box.dataset.gsbStatusRetry='RATE_LIMITED';n.set('送信状況の確認が混み合っています。再送せず、確認を待っています。');}
    if(!completed)await new Promise(resolve=>{
     const timeout=setTimeout(()=>{wake=null;resolve();},2000);
     wake=()=>{clearTimeout(timeout);wake=null;resolve();};
    });
   }
  }finally{if(completionSignals.get(operation)===signal)completionSignals.delete(operation);}
  active.delete(id);
  n.progress(undefined,true);
  n.set('送信状況の確認に時間がかかっています。「送信状況を確認」で確認してください。確認できるまで再送しません。');
 }
 async function run({view,root,draftId,senderId,composeKind,profileBinding,tracker,undoSendSeconds=0,displayCaptured=false,saveForward=false,forward=null,directSnapshot,claimedAssets,resolveReply,limits,clickedAt,sendTiming,loadInline}){

  const confidential=()=>globalThis.GsbStableSendControls?.protectedDraft(root);
  if(sendingDraft||active.has(draftId)||confidential())return;
  sending(draftId);
  globalThis.GsbDraftProtection?.beginVisual?.(view,draftId);
  active.add(draftId);protect(draftId,'sending');const n=notice(draftId,{subject:directSnapshot?.subject??view.getSubject?.()});let operation,prepared,external,cancelRequested=false,committing=false,accepted=false,cancelTask,driveCancelled=false;let leaving=false;const onPageHide=()=>{leaving=true;};globalThis.addEventListener('pagehide',onPageHide);const closingViews=[];
  if(!displayCaptured)globalThis.GsbSendView?.capture(view,draftId);
  n.forwardRecipients=forward?.recipients;
  const grace=[0,5,10,20,30].includes(undoSendSeconds)?undoSendSeconds:5;
  let deadline=(Number.isFinite(clickedAt)?clickedAt:Date.now())+grace*1000;
  const remaining=Math.max(0,deadline-Date.now());
  let expire=setTimeout(()=>{n.undo.hidden=true;},remaining);
  // The timer controls visibility, not whether an already initiated gesture
  // is accepted. A visible Undo press must win until the commit boundary.
  const cancel=()=>{if(committing||cancelRequested)return;cancelRequested=true;n.box.dataset.gsbCancelRequested='true';n.undo.disabled=true;n.set('送信を取り消しています。');if(accepted)cancelTask=request('PRODUCT_CLOSED_CANCEL',profileBinding,{draftId,operationId:operation}).then(value=>({value}),error=>({error}));};
  n.undo.hidden=remaining===0;n.undo.onpointerdown=cancel;n.undo.onclick=cancel;
  try{
   n.progress(0);n.set('送信を準備しています。まだ受付は完了していません。');
   if(directSnapshot){
    const trace=sendTiming??{clickedAt};
    const record=fields=>{if(Number.isFinite(clickedAt))document.documentElement.dataset.gsbDirectSendTiming=JSON.stringify(Object.assign(trace,fields));};
    record({beginAt:Date.now()});
    const starting=request('PRODUCT_CLOSED_BEGIN',profileBinding,{draftId,senderId,composeKind},beginBroker=>record({beginBroker,beginDoneAt:Date.now()}));
    const assetsTask=GsbComposeSnapshot.resolve(directSnapshot,limits,claimedAssets,assets=>{
     record({assetsAt:Date.now(),...assets});
    },loadInline).then(value=>({value}),error=>({error}));
    const start=await starting;
    if(start.existingOperationId){operation=start.existingOperationId;n.undo.hidden=true;await follow(profileBinding,draftId,operation,n);return;}
    operation=start.operationId;
    const [assets,replyContext]=await Promise.all([assetsTask,composeKind==='reply'?resolveReply():null]);
    record({assetsReadyAt:Date.now()});
    if(assets.error)throw assets.error;
    const snapshot=assets.value;
    if(composeKind==='reply'&&!replyContext)throw Error('REPLY_CONTEXT_UNAVAILABLE');
    if(cancelRequested||leaving||!root.isConnected)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
    if(confidential())throw Error('CONFIDENTIAL_MODE');
    if(start.eml&&!/\b(?:drive|docs)\.google\.com\b/i.test(snapshot.html||'')){
     record({emlStartAt:Date.now()});
     const eml=GsbEml.makeEml(operation,start.address,snapshot,replyContext);
     record({emlAt:Date.now(),emlBytes:eml.length});
     const {to,cc,bcc}=snapshot;
     if(Date.now()<deadline)n.set('送信までの間は、取り消せます。');
     while(!cancelRequested&&!leaving&&Date.now()<deadline)await pause(Math.min(100,deadline-Date.now()));
     if(cancelRequested||leaving||!root.isConnected)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
     if(confidential())throw Error('CONFIDENTIAL_MODE');
     committing=true;n.undo.hidden=true;
     n.emlTransfer='uploading';n.set('GMBへメールを転送中です。');n.progress(0);
     try{
      record({uploadAt:Date.now()});
      await api(profileBinding,draftId,'POST','/v1/operations/'+operation+'/send-eml',{eml,to,cc,bcc,...(replyContext?{reply_context:replyContext}:{})},uploadBroker=>record({uploadBroker,uploadDoneAt:Date.now()}));
     }catch(error){
      if(!['CONNECTION_UNCONFIRMED','PRODUCT_REQUEST_UNCONFIRMED','RESPONSE_INVALID','INVALID_RECEIPT','API_UNAVAILABLE'].includes(error.message))throw error;
      const observed=await readStatus(profileBinding,draftId,operation).catch(()=>null);
      if(!observed||observed.job_id!==operation)throw Error('EML_RESULT_NOT_CONFIRMED');
     }
     n.box.dataset.gsbAccepted='true';n.emlTransfer='accepted';n.set('SMTPの送信結果を待っています。');n.progress(1);
     closing(view,true);closingViews.push(view);view.close();
     await follow(profileBinding,draftId,operation,n);return;
    }
    await request('PRODUCT_CLOSED_CHECKPOINT',profileBinding,{draftId,operationId:operation});
    prepared=await api(profileBinding,draftId,'POST','/v1/operations/'+operation+'/prepare-closed',{draft_id:draftId,gmail_account_id:start.gmailId,sender_account_id:senderId,compose_kind:composeKind,snapshot,...(replyContext?{reply_context:replyContext}:{})});
   }else{
   const uploading=()=>!!root.querySelector('[role="progressbar"],[aria-label*="アップロード中"],[aria-label*="Uploading"]');
   for(let i=0;i<30&&uploading()&&!cancelRequested;i++){n.set('添付ファイルのアップロードを待っています。');await pause(1000);}
   if(cancelRequested)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
   if(uploading())throw Error('ATTACHMENT_UPLOAD_WAIT');
   const versionPath='/v1/gmail/draft-versions/'+draftId;
   let beforeForwardSave;
   let forwardVersion;
   external=preserveExternal(root,root.closest('.gA.gt')||globalThis.GsbComposeSession?.session(view)?.originHost);
   if(saveForward){
    try{beforeForwardSave=(await api(profileBinding,draftId,'GET',versionPath)).message_id;}
    catch(error){if(error.message!=='SOURCE_MISSING')throw error;}
    if(view.isInlineReplyForm?.()||globalThis.GsbRecipientRecovery?.draftKey(view)!==draftId)throw Error('CLOSE_FAILED');
    if(cancelRequested||leaving)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
    closing(view,true);closingViews.push(view);
    if(forward){
     const restored=await GsbRecipientRecovery.restoreMissing(view,draftId,forward.recipients);
     // If the live composer was clean and both surfaces have the same
     // recipients, a saved version already visible to Gmail is usable.
     if(!restored&&!forward.state.dirty&&!tracker().dirty&&(!forward.state.savedMessageId||forward.state.savedMessageId===beforeForwardSave))forwardVersion=beforeForwardSave;
    }
    if(!forwardVersion)requestForwardSave(view,root);
    // A newly moved forward does not always save on close if Gmail has not
    // processed its dirty event yet. Give native autosave a chance before close.
    for(let attempt=0;attempt<5&&!forwardVersion;attempt++){
     await pause(1250);
     if(cancelRequested||leaving)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
     try{
      const version=await api(profileBinding,draftId,'GET',versionPath);
      if(version.draft_id===draftId&&(version.message_id!==beforeForwardSave||tracker().savedMessageId===version.message_id))forwardVersion=version.message_id;
     }catch(error){if(error.message!=='SOURCE_MISSING')throw error;}
    }
    if(globalThis.GsbRecipientRecovery?.draftKey(view)!==draftId)throw Error('CLOSE_FAILED');
   }
   if(confidential())throw Error('CONFIDENTIAL_MODE');
   // Start metadata/auth work while Gmail saves and closes the composer.
   // A caught wrapper prevents an unhandled rejection if closing fails first.
   const starting=request('PRODUCT_CLOSED_BEGIN',profileBinding,{draftId,senderId,composeKind}).then(value=>({value}),error=>({error}));
   let state=tracker();
   if(view.isInlineReplyForm?.()){
    // Start the native transfer before yielding to network: a tray click must
    // not destroy the inline form while its metadata request is in flight.
    const transferVersionTask=(state.savedMessageId||state.advanceFrom?Promise.resolve({message_id:state.savedMessageId||state.advanceFrom}):api(profileBinding,draftId,'GET','/v1/gmail/draft-versions/'+draftId)).then(value=>({value}),error=>({error}));
    closing(view,true);closingViews.push(view);const previousView=view;
    view=await (globalThis.GsbComposeSession?GsbComposeSession.move(previousView,()=>previousView.popOut(),{conceal:true}):previousView.popOut());closing(view,true);closingViews.push(view);root=view.getElement();
    const newer=watch(view),previous=state;
    if(await view.getDraftID()!==draftId)throw Error('CLOSE_FAILED');
    external?.restore();
    const transferred=await transferVersionTask;if(transferred.error)throw transferred.error;const transferVersion=transferred.value;
    tracker=()=>{const current=newer();return current.saveSequence>0?current:{dirty:previous.dirty||current.dirty,advanceFrom:current.dirty?null:transferVersion.message_id};};
   }
   if(confidential())throw Error('CONFIDENTIAL_MODE');
   state=tracker();const savedAtClose=state.savedMessageId||null;let closeEvent;let timer;
   let draftProof=composeKind!=='new'&&state.dirty?captureSavedDraft(view,root):null;
   if(composeKind==='reply'&&state.dirty&&!draftProof&&await revealNativeQuote(view,root,()=>{
    if(!closingViews.includes(view)){closing(view,true);closingViews.push(view);}
   }))draftProof=captureSavedDraft(view,root);
   if(cancelRequested||leaving)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
   const closed=new Promise(resolve=>view.on('destroy',event=>resolve(event)));
   if(!closingViews.includes(view)){closing(view,true);closingViews.push(view);}view.close();
   try{closeEvent=await Promise.race([closed,new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('CLOSE_FAILED')),10000);})]);}finally{clearTimeout(timer);}
   await external?.settle();external=null;
   if(closeEvent?.closedByInboxSDK!==true)throw Error('CLOSE_FAILED');
   const begun=await starting;if(begun.error)throw begun.error;const start=begun.value;
   if(start.existingOperationId){n.undo.hidden=true;operation=start.existingOperationId;await follow(profileBinding,draftId,operation,n);return;}
   operation=start.operationId;
   if(cancelRequested)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
   await request('PRODUCT_CLOSED_CHECKPOINT',profileBinding,{draftId,operationId:operation});
   if(cancelRequested)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
   if(!cancelRequested)n.set('送信を準備しています。まだ受付は完了していません。');
   // Gmail can finish autosaving while close() is in progress. The earlier
   // pre-close dirty snapshot must not outlive that save acknowledgement.
   state=tracker();
   const baseline=state.advanceFrom||closeEvent.messageID||null;
   if(!saveForward&&state.dirty&&!baseline)throw Error('SAVE_PENDING');
   // A clean SDK save acknowledgement already names the version. The server
   // checks it against its single MIME read and the final metadata read.
   // Dirty/unknown saves still need metadata polling; never use their old ID.
   // A save acknowledged during close may not yet be visible through Gmail
   // API. Keep the metadata wait for that transition, before reading MIME.
   const saved=!state.dirty&&(!state.savedMessageId||state.savedMessageId===savedAtClose)&&(state.savedMessageId||baseline);
   let version=!saveForward&&typeof saved==='string'&&/^[\w-]{1,160}$/.test(saved)?{message_id:saved}:null;
   for(let i=0;!version&&i<20;i++){
    if(cancelRequested)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
    let current;
    try{current=await api(profileBinding,draftId,'GET',versionPath);}
    catch(error){if(!saveForward||error.message!=='SOURCE_MISSING')throw error;await pause(500);continue;}
    if(cancelRequested)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
    // The server binds the downloaded MIME to this exact message version and
    // checks its version again. Re-reading an unchanged ID here adds no proof.
    state=tracker();
    n.box.dataset.gsbSaveState=JSON.stringify({dirty:state.dirty===true,saves:state.saveSequence||0,checks:i+1,hasSavedVersion:!!state.savedMessageId});if(state.trace)n.box.dataset.gsbSaveTrace=JSON.stringify(state.trace);
    const matches=saveForward?current.draft_id===draftId&&(current.message_id===forwardVersion||current.message_id!==beforeForwardSave||state.savedMessageId===current.message_id):!state.dirty?(!state.savedMessageId||current.message_id===state.savedMessageId):current.message_id!==baseline;
    // A missed SDK notification can leave the message version unchanged even
    // though the exact reply is already in Gmail. Accept only a matching draft
    // with a verified reply or forward context, full text and HTML, and bytes
    // matching each visible attachment or inline image.
    if(matches){version=current;break;}
    if(i===2&&draftProof){
     const proven=await matchesSavedDraft(profileBinding,draftId,current.message_id,draftProof,composeKind,value=>{n.box.dataset.gsbSavedDraftReason=value;});
     n.box.dataset.gsbSavedDraftProof=proven?'matched':'unconfirmed';
     if(proven){version=current;break;}
    }
    await pause(500);
   }
   if(cancelRequested)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
   if(!version)throw Error('SAVE_PENDING');
   prepared=await api(profileBinding,draftId,'POST','/v1/operations/'+operation+'/prepare-closed',{draft_id:draftId,message_id:version.message_id,gmail_account_id:start.gmailId,sender_account_id:senderId,compose_kind:composeKind});
   }
   if(prepared.drive_confirmation_required&&!leaving&&!cancelRequested){
    clearTimeout(expire);n.undo.hidden=true;
    protect(draftId,'drive-confirmation');
    n.set('Driveファイルの共有を確認してください。メールはまだ送信していません。');
    const path='/v1/operations/'+operation+'/drive-';
    const choices=await GsbDriveConfirmation.open(()=>api(profileBinding,draftId,'GET',path+'check'),view.getBodyElement?.()||root);
    if(choices&&!leaving&&!cancelRequested){
     await api(profileBinding,draftId,'POST',path+'confirm',{digest:prepared.digest,choices});
     protect(draftId,'sending');
     deadline=Date.now()+grace*1000;
     n.undo.hidden=grace===0;expire=setTimeout(()=>{n.undo.hidden=true;},grace*1000);
    }else{driveCancelled=!choices&&!leaving;cancelRequested=true;}
   }
   if(leaving)throw Error('SEND_CANCELLED_BEFORE_PREPARE');
   if(cancelRequested){const cancelled=await api(profileBinding,draftId,'POST','/v1/operations/'+operation+'/cancel',{});if(cancelled.state!=='CANCELLED')throw Error('CANCEL_UNCONFIRMED');throw Error('SEND_CANCELLED_BEFORE_PREPARE');}
   const receipt=await request('PRODUCT_CLOSED_ACCEPT',profileBinding,{draftId,operationId:operation,revision:prepared.revision,digest:prepared.digest,deadline});
   if(receipt.accepted!==true)throw Error('PRODUCT_REQUEST_UNCONFIRMED');
   accepted=true;n.box.dataset.gsbAccepted='true';
   if(directSnapshot&&!cancelRequested){
    closing(view,true);closingViews.push(view);view.close();
   }
   n.set(deadline>Date.now()?'GMBが送信依頼を受け付けました。送信前なら取り消せます。':'GMBが送信依頼を受け付けました。');
   if(cancelRequested&&!cancelTask)cancelTask=request('PRODUCT_CLOSED_CANCEL',profileBinding,{draftId,operationId:operation}).then(value=>({value}),error=>({error}));
   while(!cancelRequested&&Date.now()<deadline)await pause(Math.min(100,deadline-Date.now()));
   n.undo.hidden=true;
   if(cancelTask){const result=await cancelTask;if(result.error)throw result.error;if(result.value?.state!=='CANCELLED')throw Error('CANCEL_UNCONFIRMED');throw Error('SEND_CANCELLED_BEFORE_PREPARE');}
   committing=true;
   await follow(profileBinding,draftId,operation,n);
  }catch(error){
   let mode='review';try{const released=await request('PRODUCT_CLOSED_RELEASE',profileBinding,{draftId});mode=released.mode;if(!operation)operation=released.operationId||undefined;}catch{}
   n.box.dataset.gsbErrorCode=/^[A-Z_]{1,64}$/.test(error.message)?error.message:'PRODUCT_REQUEST_UNCONFIRMED';
   protect(draftId,mode);n.manage.hidden=mode!=='review'||!operation;n.progress(null,true);n.set(error.message==='EML_RESULT_NOT_CONFIRMED'?'送信結果を受け取れませんでした。下書きを保持し、再接続時に送信結果を確認します。':error.message==='CONFIDENTIAL_MODE'?'情報保護モードが有効です。Gmailの送信ボタンを使ってください。':error.message==='COMPOSE_ATTACHMENT_UNAVAILABLE'?'添付または本文内画像の原本を取得できません。作成中のメールを保持しています。ファイルを入れ直してから再試行できます。':error.message==='REPLY_CONTEXT_UNAVAILABLE'?'返信元を確認できなかったため、送信していません。作成画面を保持しています。接続を確認し、もう一度送信してください。':error.message==='SEND_CANCELLED_BEFORE_PREPARE'&&mode==='released'?'送信を取り消しました。':errorText(error.message));active.delete(draftId);if(operation&&mode!=='released')queryButton(profileBinding,draftId,operation,n);
   if(mode==='released'){
    editButton(profileBinding,draftId,n);
    if(error.message==='SAVE_PENDING')n.set(n.edit.hidden
     ?'下書きの保存を確認できなかったため、送信していません。Gmailの下書きから開き直して、内容を確認してください。'
     :'下書きの保存を確認できなかったため、送信していません。「再編集」で開き直して、内容を確認してから送信してください。');
   }
   if(error.message==='SEND_CANCELLED_BEFORE_PREPARE'&&mode==='released'){
    const result=driveCancelled?'Driveの共有確認をキャンセルしました。メールは送信していません。':'送信を取り消しました。下書きは残しています。';
    // A cancelled Drive confirmation leaves the direct editor open. Routing
    // to that existing draft through Gmail again can minimize the editor.
    const editorStillOpen=directSnapshot&&root.isConnected&&!view.destroyed&&!view.isMinimized?.()&&
     globalThis.GsbRecipientRecovery?.draftKey(view)===draftId;
    if(editorStillOpen||await n.edit.onclick?.())finishDraftOutcome(draftId,n,result);
    else{
     n.card.kind('info');n.card.meter.replaceChildren();n.card.caption.textContent='';n.query.hidden=true;n.set(result);
    }
   }
  }finally{if(sendingDraft===draftId)sending(null);globalThis.removeEventListener('pagehide',onPageHide);external?.restore();external?.release();if(!n.finished)globalThis.GsbDraftProtection?.finishVisual?.(draftId);clearTimeout(expire);n.undo.hidden=true;for(const view of closingViews){closing(view,false);globalThis.GsbComposeSession?.reveal(view);}}
 }
 async function resume(binding){
  resumeBinding=binding;if(resumeBusy)return;resumeBusy=true;
  try{const rows=await request('PRODUCT_CLOSED_LIST',binding);for(const row of rows){
   if(row.phase==='FINISHED'){protect(row.draftId,'done');globalThis.GsbSendView?.refreshWaivedDraft?.(row.draftId);continue;}
   protect(row.draftId,row.protection||'sending');if(row.protection==='released'||active.has(row.draftId))continue;active.add(row.draftId);const prior=notices.get(row.draftId);const n=prior||notice(row.draftId,{resumed:true});n.manage.hidden=row.protection!=='review';if(!prior)n.set('以前の送信状況を確認しています。');
   if(row.accepted?.state==='WAITING'&&Number.isSafeInteger(row.accepted.deadline)&&Date.now()<row.accepted.deadline){
    n.undo.hidden=false;let cancelling=false;
    const cancel=async()=>{if(cancelling)return;cancelling=true;n.undo.disabled=true;n.set('送信を取り消しています。');try{
     const value=await request('PRODUCT_CLOSED_CANCEL',binding,{draftId:row.draftId,operationId:row.operationId});
     if(value.state!=='CANCELLED')throw Error('CANCEL_UNCONFIRMED');
     protect(row.draftId,'released');finishDraftOutcome(row.draftId,n,'送信を取り消しました。下書きは残しています。');
    }catch(error){n.set(errorText(error.message));}finally{n.undo.hidden=true;}};
    n.undo.onpointerdown=cancel;n.undo.onclick=cancel;setTimeout(()=>{n.undo.hidden=true;},Math.max(0,row.accepted.deadline-Date.now()));
   }
   follow(binding,row.draftId,row.operationId,n).catch(async error=>{let mode='review';try{mode=(await request('PRODUCT_CLOSED_RELEASE',binding,{draftId:row.draftId})).mode;}catch{}protect(row.draftId,mode);active.delete(row.draftId);n.set(errorText(error.message));});}}catch{}finally{resumeBusy=false;}
 }
 // Owner actions in management can end a reviewed request in another tab.
 // Reconcile on return to Gmail; this path only queries, never submits again.
 globalThis.addEventListener('focus',()=>{if(resumeBinding)resume(resumeBinding);});
 globalThis.addEventListener('online',()=>{if(resumeBinding)resume(resumeBinding);});
 document.addEventListener('visibilitychange',()=>{if(!document.hidden&&resumeBinding)resume(resumeBinding);});
 globalThis.GsbClosedSend=Object.freeze({watch,run,resume,connect,pending:id=>active.has(id),sending:()=>sendingDraft!==null});
})();
