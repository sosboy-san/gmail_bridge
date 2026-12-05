// InboxSDK stays behind this boundary. Save/upload and form/MIME comparison evidence
// must be supplied by the Gmail compatibility adapter, never inferred from an ID.
// Gmail inserts a bare wbr into the displayed body for optional word wrapping.
// Retain every content/style/attribute difference; remove only this empty display hint.
export function stripGmailSoftBreaks(serializedHTML) {
  return serializedHTML.replace(/<wbr>/g,'');
}

// Comparison only. Never rewrite the MIME submitted to the NAS.
export function normalizeGmailDraftHTML(html, Parser=globalThis.DOMParser) {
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
export function inboxSdkComposeKind(view) {
  // Forward may also be an inline/reply-style SDK compose. Do not infer from Fwd:.
  if(view.isForward?.()===true)return 'forward';
  return view.isReply?.()===true?'reply':'new';
}
export function inboxSdkReviewAdapter({view,account,evidence,matches}) {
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
export function inboxSdkDraftDiscard({view,root,account,draftId,isDisposed}) {
  return proof=>{
    if(isDisposed()||!root.isConnected||!view.getBodyElement().isConnected
      ||typeof view.discard!=='function'||proof?.account!==account||proof?.draftId!==draftId
      ||typeof proof?.operationId!=='string'||!proof.operationId)throw Error('DRAFT_CLEANUP_UNAVAILABLE');
    return view.discard();
  };
}
