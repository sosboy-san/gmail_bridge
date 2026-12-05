// Gmail tokens never enter this context. The E route can prepare/status/cancel only.
globalThis.GsbRealDraftReview=Object.freeze({
  attach({view,root,uiRoot=root,select,guardState}) {
    const {GmailReview,GmailMimeReader,inboxSdkComposeKind,inboxSdkReviewAdapter,inboxSdkDraftDiscard,renderGmailReview,normalizeGmailDraftHTML}=GsbReviewRuntime;
    const account=GsbProductProfile.gmailMailbox;
    const region=document.createElement('section');region.setAttribute('role','region');region.setAttribute('aria-label','GMB確認内容');
    region.style.cssText='padding:10px;background:#f3f8ff;color:#123;max-height:300px;overflow:auto;font:13px sans-serif;border:1px solid #9ac;';
    uiRoot.append(region);
    const composeKind=inboxSdkComposeKind(view),replyForm=composeKind==='reply',forwardForm=composeKind==='forward';
    region.dataset.composeKind=composeKind;
    const replyHint=document.createElement('div');replyHint.setAttribute('role','status');
    if(replyForm)uiRoot.append(replyHint);
    const betaTrial=true;
    const prepareTrial=true;
    const apiType='PRODUCT_API',journalType='PRODUCT_JOURNAL';
    let debugMode=false;let dirty=false,attachmentDirty=false,disposed=false,model,sendSession,sendControls,initializing;
    let officialDraftId,preparedCapability;
    const broker=async message=>{
      const response=await chrome.runtime.sendMessage({...message,profileBinding:GsbProductProfile.profileBinding});
      if(!response?.ok){
        const codes=['AUTH_REQUIRED','AUTH_REFRESH_UNAVAILABLE','AUTH_REFRESH_UNCONFIRMED','ACCESS_DENIED','NOT_FOUND',
          'API_UNAVAILABLE','CONNECTION_UNCONFIRMED','RESPONSE_INVALID','ROUTE_REJECTED','CAPABILITIES_REJECTED','PROFILE_CHANGED','RATE_LIMITED','DRAFT_CAPACITY_EXCEEDED','DRAFT_VERSION_CHANGED','DRAFT_GOOGLE_AUTH_REQUIRED','DRAFT_GOOGLE_ACCESS_DENIED','DRAFT_NOT_FOUND','DRAFT_RATE_LIMITED','DRAFT_PROVIDER_UNAVAILABLE','DRAFT_READ_FAILED','ATTACHMENT_SIZE','MIME_SIZE','INLINE_MIME_UNSUPPORTED','MIME_ATTACHMENT_AMBIGUOUS','MIME_CID_UNRESOLVED','MIME_CID_AMBIGUOUS'];
        throw Error(codes.includes(response?.error)?response.error:'READ_FAILED');
      }
      return response.value;
    };
    const selectedSender=()=>select.value==='external-a'?preparedCapability?.senders?.[0]:select.value;
    const normalizeHTML=html=>GsbReviewRuntime.gmailComposeMeaning?JSON.stringify(GsbReviewRuntime.gmailComposeMeaning(html)):normalizeGmailDraftHTML(html);
    const normalizeText=text=>text.replace(/\s+/gu,'');
    const attachments=()=>Array.from(root.querySelectorAll('[aria-label^="添付ファイル "]')).map(e=>{
      const link=e.querySelector('a');return link?.textContent.replace(/\s*（[^）]*）\s*$/,'').trim();
    }).filter(Boolean).sort();
    const attachmentNodes=new WeakMap();let attachmentSequence=0;
    const attachmentIdentity=()=>Array.from(root.querySelectorAll('[aria-label^="添付ファイル "]')).map(e=>{
      if(!attachmentNodes.has(e))attachmentNodes.set(e,++attachmentSequence);
      return {node:attachmentNodes.get(e),label:e.getAttribute('aria-label'),href:e.querySelector('a')?.getAttribute('href'),text:e.textContent};
    }); // Identity/change evidence stays in memory; never used as an official API ID.
    const uploading=()=>!!root.querySelector('[role="progressbar"],[aria-label*="アップロード中"],[aria-label*="Uploading"]');
    const content=()=>({subject:view.getSubject(),html:normalizeHTML(view.getHTMLContent()),
      text:normalizeText(view.getTextContent()),
      to:view.getToRecipients().map(c=>c.emailAddress.toLowerCase()),
      cc:view.getCcRecipients().map(c=>c.emailAddress.toLowerCase()),
      bcc:view.getBccRecipients().map(c=>c.emailAddress.toLowerCase()),files:attachments(),attachmentIdentity:attachmentIdentity(),uploading:uploading()});
    const changed=()=>{dirty=true;};
    // Listener ordering: update dirty/save evidence before the adapter advances its revision.
    for(const event of ['bodyChanged','recipientsChanged','subjectChanged','fromContactChanged'])view.on(event,changed);
    view.on('draftSaved',()=>{dirty=false;attachmentDirty=false;});
    const adapter=inboxSdkReviewAdapter({view,account,
      evidence:revision=>({revision,saved:!dirty&&!attachmentDirty,uploading:uploading(),compatible:guardState()}),
      matches:mime=>{
        const current=content(),dto=mime.dto;
        const target=adapter.replyTarget();
        const savedHTML=new DOMParser().parseFromString(dto.html||'','text/html');
        const meaning=dto.html!==null?GsbReviewRuntime.sameGmailComposeMeaning(view.getHTMLContent(),dto.html,DOMParser):null;
        const checks={subject:current.subject===dto.subject,html:meaning?meaning.links&&meaning.images:true,
          text:meaning?meaning.text:current.text===normalizeText(dto.text||''),upload:current.uploading===false,
          recipients:GsbReviewRuntime.sameGmailRecipients(current,dto),
          attachments:JSON.stringify(current.files)===JSON.stringify(dto.attachments.filter(a=>!a.inline).map(a=>a.name).sort())};
        region.dataset.matchChecks=JSON.stringify(checks);
        region.dataset.matchSizes=JSON.stringify({domHTML:current.html.length,apiHTML:normalizeHTML(dto.html||'').length,
          domText:current.text.length,apiHTMLText:normalizeText(savedHTML.body.textContent).length,apiPlain:normalizeText(dto.text||'').length});
        if(target.isReply){
          checks.reply=!!mime.replyContext&&(!target.threadHint||target.threadHint===mime.threadId);
        }
        if(forwardForm)checks.forward=!!mime.forwardContext&&!mime.replyContext;
        if(!checks.html)throw Error(meaning&&!meaning.images?'FORM_MIME_IMAGE_MISMATCH':'FORM_MIME_HTML_MISMATCH');
        if(!checks.text)throw Error('FORM_MIME_TEXT_MISMATCH');
        if(!checks.attachments)throw Error('FORM_MIME_ATTACHMENT_MISMATCH');
        return Object.values(checks).every(Boolean);
      }});
    const reader=new GsbReviewRuntime.NasDraftReader({account,
      onDiagnostic:({stage,code})=>{region.dataset.readStage=stage;region.dataset.readFailure=code;},
      readSnapshot:draftId=>{region.dataset.readDraftId=draftId;return broker({type:apiType,draftId,method:'GET',path:(forwardForm?'/v1/gmail/forward-drafts/':'/v1/gmail/drafts/')+draftId});}});
    model=new GmailReview({adapter,reader,timeoutMs:15000,
      senders:[],
      onChange:state=>{
        renderGmailReview(region,state,region.ownerDocument,{bridgeSending:betaTrial,compact:true,debug:debugMode});
        region.dataset.state=state.reason;region.dataset.sender=state.sender;
        region.dataset.confirmed=String(!!state.candidate);region.dataset.prepareCalls='0';region.dataset.commitCalls='0';
        if(state.candidate){region.dataset.draftId=state.candidate.draft.draftId;region.dataset.attachmentCount=String(state.candidate.draft.dto.attachments.length);}
        else {delete region.dataset.draftId;delete region.dataset.attachmentCount;}
        sendControls?.refresh();
      }});
    adapter.setCancelRegistered(guardState());
    if(!prepareTrial)model.selectSender(select.value);
    select.addEventListener('change',()=>{
      if(prepareTrial&&!sendSession){model.invalidate('REVIEW_REQUIRED');return;}
      model.selectSender(selectedSender());
    });
    const sendRoot=document.createElement('section');
    if(prepareTrial){
      sendRoot.setAttribute('aria-label',betaTrial?'β統合送信確認':'E専用受付・配送なし');
      sendRoot.style.cssText='padding:10px;background:#fff4d9;color:#123;font:13px sans-serif;';
      sendRoot.textContent=betaTrial?'β APIの接続確認待ち。表示だけでは送信しません。':'E専用APIの接続確認待ち。送信確定・配送は利用できません。';
      uiRoot.append(sendRoot);
      const externalB=Array.from(select.options).find(o=>o.value==='external-b');if(externalB)externalB.remove();
    }
    const initialize=async()=>{
      if(!prepareTrial||sendSession)return;
      if(initializing)return initializing;
      initializing=(async()=>{
        officialDraftId=await adapter.getDraftId();
        const request=(method,path,body)=>broker({type:apiType,draftId:officialDraftId,method,path,...(body===undefined?{}:{body})});
        preparedCapability=await request('GET','/v1/capabilities');
        if(replyForm&&preparedCapability.reply_enabled!==true)throw Error('REPLY_NOT_ENABLED');
        if(betaTrial ? preparedCapability.namespace!=='phase-e-beta-v1'||preparedCapability.mode!=='smtp_gmail_beta'||typeof preparedCapability.commit_enabled!=='boolean'||(preparedCapability.send_enabled&&!preparedCapability.commit_enabled)
          : preparedCapability.namespace!=='phase-e-prepare-v1'||preparedCapability.prepare_only!==true||preparedCapability.commit_enabled!==false)throw Error('E_NAMESPACE_REJECTED');
        const {GmailSendSession,operationId,nasSenderBindings,mountGmailSendControls}=GsbPrepareRuntime;
        const bindings=nasSenderBindings(preparedCapability);
        model.senders=new Map(bindings.map(binding=>[binding.id,Object.freeze(binding)]));
        if(!model.senders.has(selectedSender()))throw Error('NAS_SENDER_CHANGED');
        if(replyForm){
          const snapshot=await reader.read(officialDraftId),target=adapter.replyTarget();
          if(await adapter.getDraftId()!==officialDraftId||!snapshot.replyContext
            ||(target.threadHint&&target.threadHint!==snapshot.threadId))throw Error('REPLY_CONTEXT_INVALID');
          const suggested=bindings.filter(b=>snapshot.replyContext.suggestedSenderIds.includes(b.id));
          replyHint.textContent=suggested.length?'受信ラベルからの返信元候補：'+suggested.map(b=>b.address).join('、')+'。送信前に変更できます。':'送信元を選択してください。';
          for(const binding of suggested){
            const choose=document.createElement('button');choose.type='button';choose.textContent=binding.address+'を選択';
            choose.addEventListener('click',()=>{select.value=binding.id;select.dispatchEvent(new Event('change'));});replyHint.append(choose);
          }
        }
        const journal={
          ...(betaTrial?{supportsCleanupEvidence:true}:{}),
          load:()=>broker({type:journalType+'_LOAD',draftId:officialDraftId}),
          save:value=>broker({type:journalType+'_SAVE',draftId:officialDraftId,operationId:value.operation_id,
            ...(value.cleanup_evidence?{cleanupEvidence:value.cleanup_evidence}:{})}),
          ...(betaTrial?{claimCleanup:(operationId,evidence)=>broker({type:'PRODUCT_CLEANUP_CLAIM',draftId:officialDraftId,operationId,evidence})}:{}),
          ...(betaTrial?{beginRevision:previousOperationId=>broker({type:'PRODUCT_JOURNAL_BEGIN_REVISION',draftId:officialDraftId,previousOperationId})}:{}),
        };
        if(!navigator.locks?.request)throw Error('COMPOSE_LOCK_REQUIRED');
        const lock=work=>navigator.locks.request((betaTrial?'gsb-beta-':'gsb-e-prepare-')+officialDraftId,{ifAvailable:true},async held=>{
          if(!held)throw Error('COMPOSE_BUSY');
          const saved=await journal.load();
          if((saved?.operation_id||null)!==sendSession.composer.operation)throw Error('QUERY_EXISTING_OPERATION');
          return work();
        });
        sendSession=new GmailSendSession({mode:betaTrial?'beta-full':'prepare-cancel-only',review:model,
          discardDraft:betaTrial?inboxSdkDraftDiscard({view,root,account,draftId:officialDraftId,isDisposed:()=>disposed}):null,
          readCapabilities:()=>request('GET','/v1/capabilities'),
          capacityAvailable:async cap=>betaTrial?cap.namespace==='phase-e-beta-v1'&&cap.capacity?.available===true:cap.namespace==='phase-e-prepare-v1'&&cap.prepare_only===true&&cap.commit_enabled===false,
          transport:async(method,path,body)=>{
            if(method==='POST'&&path.endsWith('/prepare')){
              const sorted=value=>Array.isArray(value)?value.map(sorted):value&&typeof value==='object'
                ?Object.fromEntries(Object.keys(value).sort().map(k=>[k,sorted(value[k])])):value;
              const hash=async bytes=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');
              const utf8=value=>new TextEncoder().encode(value);
              let replyContext={};
              if(body.reply_context_alias){
                const segment=body.reply_context_alias.split('.')[1].replace(/-/g,'+').replace(/_/g,'/');
                const data=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(segment),c=>c.charCodeAt(0))));
                replyContext=Object.fromEntries(['thread_id','parent_id','references','subject'].map(k=>[k,data[k]]));
              }
              const ascii=JSON.stringify(sorted({dto:{...body,reply_context_alias:body.reply_context_alias||null},context:replyContext}))
                .replace(/[\u007f-\uffff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
              const normalize=value=>(value||'').replace(/\r\n?/g,'\n').replace(/\n+$/g,'');
              const verification={inputDigest:await hash(utf8(ascii)),subjectHash:await hash(utf8(body.subject)),
                textHash:await hash(utf8(normalize(body.text))),htmlHash:await hash(utf8(normalize(body.html))),
                attachments:await Promise.all(body.attachments.map(async a=>({name:a.name,contentType:a.mime_type||'application/octet-stream',
                  hash:await hash(Uint8Array.from(atob(a.data_b64),c=>c.charCodeAt(0)))})))};
              sendRoot.dataset.verification=JSON.stringify(verification);
              if(await adapter.getDraftId()!==officialDraftId)throw Error('DRAFT_BINDING_INVALID');
              // Recheck again after awaiting the ID, immediately before crossing the broker boundary.
              const evidence=adapter.observe(),guard=sendSession.activeGuard;
              if(!guard||model.generation!==guard.generation||!evidence.compatible||!evidence.cancelRegistered
                ||!evidence.saved||evidence.uploading!==false)throw Error('REVIEW_CHANGED_CONFIRM_AGAIN');
            }
            const result=await request(method,path,body);
            sendRoot.dataset.operationId=result.operation_id;sendRoot.dataset.jobId=result.job_id;
            sendRoot.dataset.state=result.state;sendRoot.dataset.digest=result.digest;
            if(method==='POST'&&path.endsWith('/commit'))sendRoot.dataset.commitCalls='1';
            else if(!sendRoot.dataset.commitCalls)sendRoot.dataset.commitCalls='0';
            if(method==='POST'&&path.endsWith('/prepare'))sendRoot.dataset.prepareCalls='1';
            if(method==='POST'&&path.endsWith('/cancel'))sendRoot.dataset.cancelCalls='1';
            return result;
          },journal,lock,id:operationId});
        await sendSession.restore();
        sendControls=mountGmailSendControls(sendRoot,sendSession,{compact:true,autoStatus:true});
        model.selectSender(selectedSender());
      })().finally(()=>{initializing=null;});
      return initializing;
    };
    let last=JSON.stringify({files:attachmentIdentity(),uploading:uploading()});
    const observer=new MutationObserver(()=>{
      if(disposed)return;
      const next=JSON.stringify({files:attachmentIdentity(),uploading:uploading()});
      if(next!==last){last=next;dirty=true;attachmentDirty=true;model.invalidate('REVIEW_REQUIRED');}
    });
    observer.observe(root,{subtree:true,childList:true,attributes:true,characterData:true});
    let lastBody=normalizeHTML(view.getHTMLContent());
    const bodyObserver=new MutationObserver(()=>{if(!disposed){
      const nextBody=normalizeHTML(view.getHTMLContent());
      if(nextBody!==lastBody){lastBody=nextBody;dirty=true;model.invalidate('REVIEW_REQUIRED');}
    }});
    bodyObserver.observe(view.getBodyElement(),{subtree:true,childList:true,characterData:true,attributes:true});
    view.on('destroy',()=>{sendControls?.dispose();disposed=true;observer.disconnect();bodyObserver.disconnect();adapter.dispose();});
    let reviewing=null;
    const review=async()=>{
      await initialize();
      // Also bind the current visible form across ID/MIME reads; no hidden ID conversions.
      const before=JSON.stringify(content());
      // SDK initialization can emit change events on an already-saved reopened draft.
      // Resolve dirty only from stable official IDs + actual saved MIME equality, not a timer.
      if(dirty&&!attachmentDirty&&!uploading()) {
        model.publish('READING_LATEST_MIME');
        const generation=model.generation,id=await adapter.getDraftId(),mime=await reader.read(id);
        if(generation!==model.generation||before!==JSON.stringify(content())||await adapter.getDraftId()!==id){model.invalidate('DRAFT_CHANGED_DURING_READ');return;}
        if(!adapter.matches(mime))return model.publish('FORM_MIME_MISMATCH');
        dirty=false;
      }
      const result=await model.review();
      if(before!==JSON.stringify(content()))model.invalidate('DRAFT_CHANGED_DURING_READ');
      return result;
    };
    return Object.freeze({async sendNormally(options={}){await initialize();const inputGeneration=model.generation;return GsbPrepareRuntime.sendNormally({session:sendSession,review:()=>review().then(result=>result||model.state()),...options,guard:()=>model.generation===inputGeneration&&(options.guard?.()??true)});},operationState(){return sendSession?.summary()||{operationId:null,state:'DRAFT'};},async queryStatus(){await initialize();return sendSession.status();},setMode(value){adapter.setCancelRegistered(value===true&&guardState());model.invalidate('REVIEW_REQUIRED');if(value&&sendSession)model.selectSender(selectedSender());else if(!value)model.selectSender('gmail');},invalidateReview(){model.invalidate('REVIEW_REQUIRED');},useNative(){adapter.setCancelRegistered(false);model.selectSender('gmail');},setDebug(value){debugMode=value===true;renderGmailReview(region,model.state(),region.ownerDocument,{bridgeSending:betaTrial,compact:true,debug:debugMode});sendControls?.setDebug?.(debugMode);},invalidate(){adapter.setCancelRegistered(false);model.invalidate('GMAIL_COMPATIBILITY_FAILED');},review(){
      if(reviewing)return reviewing;
      reviewing=review().catch(error=>{
        const codes=['DRAFT_GET_UNAVAILABLE','DRAFT_BINDING_INVALID','DRAFT_ID_INVALID','MIME_ENCODING_INVALID','MIME_SIZE',
          'MIME_VERSION_CHANGED','MIME_CHANGED_DURING_READ','MIME_PART_SIZE_MISMATCH','MIME_ADDRESS_UNSUPPORTED',
          'MIME_DUPLICATE_HEADER','SUBJECT_INVALID','ATTACHMENT_NAME','GMAIL_ACCOUNT_MISMATCH',
          'FORWARD_CONTEXT_INVALID','E_CONNECTION_UNCONFIRMED','REPLY_CONTEXT_INVALID',
          'DRAFT_READ_AUTH_REQUIRED','DRAFT_READ_ACCESS_DENIED','DRAFT_READ_NOT_FOUND','DRAFT_READ_API_UNAVAILABLE',
          'DRAFT_READ_ROUTE_REJECTED','DRAFT_READ_RESPONSE_INVALID','DRAFT_READ_CONNECTION_UNCONFIRMED'];
        region.dataset.failureCode=codes.includes(error.message)?error.message:'MIME_READ_UNAVAILABLE';
        model.invalidate('MIME_READ_FAILED');
      }).finally(()=>{reviewing=null;});return reviewing;
    }});
  },
});
