(()=>{
 if(globalThis.GsbProductComposeLoaded)return;globalThis.GsbProductComposeLoaded=true;
 const openComposes=new Set(),draftPreferences=new Map(),preferenceWrites=new Map();
 // Chrome can throw synchronously when an open Gmail tab outlives the extension.
 const requestRuntime=message=>Promise.resolve().then(()=>chrome.runtime.sendMessage(message));
 let pendingAvailability;
 const readAvailability=()=>{
   if(!pendingAvailability)pendingAvailability=requestRuntime({
   type:'PRODUCT_SENDING_STATE',profileBinding:GsbProductProfile.profileBinding,includeSenders:true,
  }).finally(()=>{pendingAvailability=null;});
  return pendingAvailability;
 };
 globalThis.GsbClosedSend?.resume(GsbProductProfile.profileBinding);
 document.addEventListener('gsb-smtp-busy',()=>{
  for(const control of liveControls)control.smtpBusy(GsbClosedSend.sending());
 });
 globalThis.GsbMaterialSend?.resume();
 const composeBase=(view,root)=>{if(!view.getSubject||!view.getHTMLContent||!GsbReviewRuntime.gmailComposeMeaning)return null;const body=GsbReviewRuntime.gmailComposeMeaning(view.getHTMLContent());return JSON.stringify({subject:view.getSubject(),body,files:Array.from(root.querySelectorAll('[aria-label^="添付ファイル "],[aria-label^="Attachment " ]')).map(n=>n.querySelector('a')?.textContent||'').sort()});};
 const liveControls=new Set();let bridgeColor='#137333';
 let sendPreferences,sendPreferencesRequest;
 const rememberSendPreferences=value=>{
  if(typeof value?.debugMode!=='boolean'||!Number.isSafeInteger(value.revision)||value.revision<0||value.revision<(sendPreferences?.revision??0))return;
  sendPreferences=value;
  for(const compose of openComposes)compose.updatePrefetch?.(value);
 };
 const readSendPreferences=()=>{
  if(sendPreferences)return {ok:true,value:sendPreferences};
   if(!sendPreferencesRequest)sendPreferencesRequest=requestRuntime({type:'PRODUCT_GET_UI_PREFERENCES',profileBinding:GsbProductProfile.profileBinding})
   .then(result=>{
    if(result?.ok)rememberSendPreferences(result.value);
    return sendPreferences?{...result,ok:true,value:sendPreferences}:result;
   }).finally(()=>{sendPreferencesRequest=null;});
  return sendPreferencesRequest;
 };
 const display=value=>{if(!/^#[a-f0-9]{6}$/i.test(value?.bridgeColor||''))return;bridgeColor=value.bridgeColor;for(const control of liveControls)control.color(bridgeColor);};
 requestRuntime({type:'PRODUCT_DISPLAY_GET',profileBinding:GsbProductProfile.profileBinding}).then(r=>{if(r?.ok)display(r.value);}).catch(()=>{});
 chrome.runtime.onMessage?.addListener((m,sender)=>{
  if(sender?.id!==chrome.runtime.id||m?.profileBinding!==GsbProductProfile.profileBinding)return;
  if(m.type==='PRODUCT_DISPLAY_CHANGED')display(m.preferences);
  if(m.type==='PRODUCT_UI_PREFERENCES_CHANGED')rememberSendPreferences(m.preferences);
  if(m.type==='PRODUCT_DRAFT_PROTECTION'&&m.mode==='released')for(const compose of openComposes)compose.deliveryReleased?.(m.draftId);
 });
 const doc=document,style=doc.createElement('style');style.dataset.gsbCompactStyle='true';
 style.textContent=`
.gsb-drive-confirmation{--surface:#fff;--ink:#202820;--muted:#47554a;--line:#87968b;--accent:#216646;--tint:#ebf5ee;--inset:clamp(16px,5vw,26px);--control-indent:30px;box-sizing:border-box;width:min(420px,calc(100% - 24px));max-width:none;max-height:calc(100dvh - 24px);overflow:hidden;padding:0;font:16px/1.45 Arial,system-ui,sans-serif;color-scheme:light;color:var(--ink);background:var(--surface);border:1px solid color-mix(in srgb,var(--line) 38%,var(--surface));border-radius:20px;box-shadow:0 10px 32px #17203440}
.gsb-drive-confirmation[open]{display:flex;flex-direction:column}
.gsb-drive-confirmation::backdrop{background:#1a21354d}
.gsb-drive-confirmation .gsb-drive-brand{display:flex;align-items:center;gap:8px;flex:none;padding:12px var(--inset) 5px;color:var(--accent);font-size:13px;font-weight:600}
.gsb-drive-confirmation .gsb-drive-brand img{display:block;flex:none;width:24px;height:24px}
.gsb-drive-confirmation .gsb-drive-brand button{margin-inline-start:auto;min-height:28px;width:28px;padding:0;font-size:15px}
.gsb-drive-confirmation .gsb-drive-content{overflow:auto;min-height:0;padding:6px var(--inset) 2px}
.gsb-drive-confirmation h2{font-size:20px;font-weight:500;line-height:1.35;margin:0 0 16px;word-break:auto-phrase;overflow-wrap:anywhere}
.gsb-drive-confirmation p{margin:0 0 12px;color:var(--muted);font-size:14px}
.gsb-drive-confirmation .gsb-drive-help{padding:9px 12px;border-radius:8px;background:var(--tint)}
.gsb-drive-confirmation fieldset{position:relative;border:0;min-width:0;margin:0;padding:0}
.gsb-drive-confirmation .gsb-drive-visually-hidden{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.gsb-drive-confirmation .gsb-drive-files{display:grid;justify-items:start;gap:7px;list-style:none;margin:0 0 13px;padding:0}
.gsb-drive-confirmation .gsb-drive-files li{box-sizing:border-box;display:flex;gap:9px;align-items:center;max-width:100%;padding:4px 11px;border:1px solid var(--line);border-radius:8px;overflow-wrap:anywhere}
.gsb-drive-confirmation .gsb-drive-files li::before{content:"";flex:none;width:11px;height:14px;border:1px solid var(--accent);border-radius:2px 4px 2px 2px;background:linear-gradient(var(--accent),var(--accent)) center 5px/5px 1px no-repeat,linear-gradient(var(--accent),var(--accent)) center 9px/5px 1px no-repeat}
.gsb-drive-confirmation .gsb-drive-option{padding:7px 0 12px}
.gsb-drive-confirmation label{display:flex;align-items:flex-start;gap:12px;cursor:pointer;font-size:17px;line-height:1.38}
.gsb-drive-confirmation label input{margin:3px 0 0;width:18px;height:18px;flex:none;accent-color:var(--accent)}
.gsb-drive-confirmation .gsb-drive-audience{display:grid;justify-items:start;gap:5px;list-style:none;padding:0;margin:9px 0 0 var(--control-indent);width:fit-content;max-width:calc(100% - var(--control-indent))}
.gsb-drive-confirmation .gsb-drive-audience li{box-sizing:border-box;display:flex;gap:6px;align-items:center;min-width:0;max-width:100%;padding:3px 9px 3px 6px;border:1px solid var(--line);border-radius:20px;background:var(--surface);overflow-wrap:anywhere;font-size:15px}
.gsb-drive-confirmation .gsb-drive-initial{display:grid;place-items:center;flex:none;width:20px;height:20px;border-radius:50%;background:var(--accent);color:var(--surface);font-size:11px}
.gsb-drive-confirmation select{box-sizing:border-box;margin:11px 0 0 var(--control-indent);width:114px;min-height:42px;max-width:calc(100% - var(--control-indent));padding:4px 26px 4px 13px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:var(--ink);font:inherit}
.gsb-drive-confirmation select:has(option[value="commenter"]:checked){width:202px}
.gsb-drive-confirmation select{appearance:none;background:linear-gradient(45deg,transparent 50%,var(--ink) 50%) right 16px center/5px 5px no-repeat,linear-gradient(135deg,var(--ink) 50%,transparent 50%) right 11px center/5px 5px no-repeat,var(--surface)}
@media (forced-colors:active){.gsb-drive-confirmation select{appearance:auto;background:Canvas;padding-inline-end:4px}}
.gsb-drive-confirmation a{color:var(--accent)}
.gsb-drive-confirmation footer{display:flex;flex:none;flex-wrap:wrap;justify-content:flex-end;gap:8px;padding:8px var(--inset) 14px}
.gsb-drive-confirmation button{min-height:40px;padding:5px 15px;border:1px solid transparent;border-radius:20px;background:transparent;color:var(--accent);font:inherit;font-weight:500;cursor:pointer}
.gsb-drive-confirmation button:hover{background:var(--tint)}
.gsb-drive-confirmation :focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.gsb-drive-confirmation[data-theme="dark"]{color-scheme:dark;--surface:#202923;--ink:#edf5ef;--muted:#c7d6ca;--line:#87968b;--accent:#a1dabb;--tint:#304439}
 .gsb-mode-control[hidden]{display:none!important}
 [data-gsb-confidential-masked],[data-gsb-native-from-masked]{display:none!important}
 .gsb-mode-control{display:inline-flex;position:relative;box-sizing:border-box;width:88px;min-width:88px;height:36px;padding:3px 5px;gap:8px;border:1px solid currentColor;border-color:color-mix(in srgb,currentColor 30%,transparent);border-radius:20px;background:color-mix(in srgb,currentColor 5%,transparent);align-items:center;vertical-align:middle;margin-right:12px;flex:none}
 .gsb-connection-action{position:absolute;left:0;bottom:calc(100% + 6px);z-index:1;width:max-content;max-width:min(250px,65vw);font:13px/1.35 Arial,sans-serif;text-align:start;border:1px solid #8c8175;border-radius:8px;background:Canvas;color:CanvasText;text-decoration:underline;cursor:pointer;padding:5px 9px}.gsb-connection-action[hidden]{display:none!important}
 .gsb-mode-switch{display:inline-flex;align-items:center;gap:5px;flex:none;border:0;background:none;color:inherit;font:12px Arial;cursor:pointer;padding:3px 0}
 .gsb-mode-label{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
 .gsb-communication{display:inline-flex;position:relative;align-items:center;justify-content:center;width:28px;height:28px;padding:2px;flex:none;border:0;border-radius:4px;background:transparent;color:inherit;cursor:pointer}
 .gsb-bridge-mark{display:block;width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}.gsb-communication:focus-visible{outline:2px solid currentColor;outline-offset:2px}
 .gsb-communication::after{content:'';display:none;position:absolute;box-sizing:border-box;right:-2px;bottom:-2px;width:10px;height:10px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;background:transparent}
 .gsb-communication[data-state=saving]::after{display:block;animation:gsb-spin .8s linear infinite}
 .gsb-communication[data-state=saved]::after{content:'✓';display:block;width:13px;height:13px;border:0;border-radius:50%;background:var(--gsb-bridge-color,#137333);color:var(--gsb-bridge-text,#fff);font:bold 11px/13px Arial;text-align:center;animation:none}
 .gsb-communication[data-state=error]::after,.gsb-communication[data-state=offline]::after{content:'!';display:block;width:13px;height:13px;border:1px solid currentColor;border-radius:50%;font:bold 10px/11px Arial;text-align:center;animation:none}
 .gsb-quote-toggle{display:block;border:0;border-radius:4px;background:color-mix(in srgb,currentColor 10%,transparent);color:inherit;font:12px/18px Arial;padding:0 6px;margin:6px 0;cursor:pointer}.gsb-quote-toggle[hidden]{display:none!important}
 [data-gsb-quote-fold=closed] [contenteditable=true] .gmail_quote,[data-gsb-quote-fold=closed] [contenteditable=true] .gmail_extra{display:none!important}
 [data-gsb-quote-managed=true] .ajR{display:none!important}
 .bAp.b8.UC.gsb-communication-detail{position:absolute;inset:auto;bottom:calc(100% + 10px);left:0;z-index:1400;width:min(320px,calc(100vw - 64px));height:auto;margin:0;padding:0;display:block;white-space:normal}
 .gsb-communication-detail[hidden]{display:none!important}.gsb-communication-text{background:#202124;color:#f1f3f4}.bAp.b8.UC.gsb-communication-detail .vh{position:relative;display:block;box-sizing:border-box;inset:auto;width:100%;height:auto;margin:0;padding:12px 16px;white-space:normal;font:13px/1.5 Arial;overflow-wrap:anywhere;border-radius:6px;box-shadow:0 2px 8px #0004}
 @media(prefers-reduced-motion:reduce){.gsb-communication::after{animation:none}}
 .gsb-mode-track{display:inline-block;width:32px;height:18px;border-radius:20px;background:#747775;position:relative;flex:none}
 .gsb-mode-track:after{content:'';position:absolute;width:14px;height:14px;background:white;border-radius:50%;left:2px;top:2px;transition:transform .15s}
 .gsb-mode-switch[aria-checked=true] .gsb-mode-track{background:var(--gsb-bridge-color,#137333)}
 .gsb-mode-switch[aria-checked=true] .gsb-mode-track:after{transform:translateX(14px);background:var(--gsb-bridge-text,#fff)}
 .gsb-mode-switch:focus-visible,.gsb-send-split button:focus-visible{outline:2px solid #0b57d0;outline-offset:-3px}
 .gsb-send-slot{display:inline-flex;position:relative;align-items:center;vertical-align:middle;flex:none}
 .gsb-send-split{position:absolute;inset:0;display:flex;border-radius:18px;overflow:hidden;background:var(--gsb-bridge-color,#137333);color:var(--gsb-bridge-text,#fff)}
 .gsb-send-hold{position:absolute;inset:0;z-index:3;display:flex;align-items:center;justify-content:center;background:#e0e0e0;color:#5f6368;border-radius:18px;font:12px Arial;cursor:not-allowed}.gsb-send-hold[hidden]{display:none!important}
 .gsb-send-split[hidden]{display:none!important}
 .gsb-send-main,.gsb-send-arrow{box-sizing:border-box;border:0;border-radius:0;background:transparent;color:inherit;font:inherit;padding:0;margin:0;height:100%;cursor:pointer}
 .gsb-send-main.gsb-sending::before{content:'';display:inline-block;width:12px;height:12px;margin-right:7px;vertical-align:-2px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:gsb-spin .8s linear infinite}
 @keyframes gsb-spin{to{transform:rotate(360deg)}}
 .gsb-send-main.gsb-save-pending{font-size:12px}
 .gsb-send-main{flex:1;min-width:0}.gsb-send-arrow{flex:none;border-left:1px solid #ffffff70;width:32px}
 .gsb-send-split button:disabled{opacity:.5;cursor:default}
 .gsb-mode-control[data-gsb-unavailable] .gsb-mode-track,.gsb-send-split[data-gsb-unavailable]{background:#5f6368;color:white}
 .gsb-mode-control[data-gsb-unavailable] .gsb-mode-track:after{background:white}
 .gsb-send-split:hover{box-shadow:0 1px 3px #0005}.gsb-send-split button:not(:disabled):hover{background:#ffffff18}.gsb-send-split button:not(:disabled):active,.gsb-send-arrow[aria-expanded=true]{background:#ffffff32}
 .gsb-send-tooltip{position:fixed;z-index:1500;padding:4px 8px;border-radius:4px;background:#4b5053;color:#fff;font:bold 12px/1.4 Arial;pointer-events:none;white-space:nowrap}.gsb-send-tooltip[hidden]{display:none!important}
 .gsb-review-panel,.gsb-sender-panel{position:fixed;inset:0;margin:auto;z-index:1200;height:max-content;box-sizing:border-box;width:min(380px,calc(100vw - 32px));max-height:calc(100vh - 32px);overflow:auto;padding:16px;background:#fff;color:#202124;border:1px solid #dadce0;border-radius:12px;box-shadow:0 4px 20px #0004;font:13px/1.5 Arial,sans-serif;overflow-wrap:anywhere}
 .gsb-review-panel[hidden],.gsb-sender-panel[hidden],.gsb-cancel-notice[hidden]{display:none!important}
 .gsb-review-panel header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:8px}
 .gsb-review-panel header button{border:0;background:none;font-size:18px;cursor:pointer}
 .gsb-review-panel label,.gsb-sender-panel label{display:block;margin:8px 0}
 .gsb-review-panel select,.gsb-sender-panel select{box-sizing:border-box;width:100%;font:inherit;padding:8px;border:1px solid #dadce0;border-radius:4px;background:#fff;color:inherit}
 .gsb-review-panel section{border:0!important;background:transparent!important;color:inherit!important;padding:0!important;font:inherit!important;max-height:none!important;overflow:visible!important}
 .gsb-review-panel p{margin:8px 0}.gsb-review-panel button,.gsb-sender-panel button{font:inherit;padding:6px 10px;margin:3px;border:1px solid #dadce0;border-radius:6px;background:#f8fafd;color:#174ea6;cursor:pointer}
 .gsb-review-panel button:disabled{opacity:.5;cursor:default}.gsb-review-panel pre{white-space:pre-wrap;word-break:break-word;font-size:11px}
 .gsb-sender-panel{inset:auto;margin:0;width:max-content;min-width:min(240px,calc(100vw - 32px));max-width:calc(100vw - 32px);padding:6px 0;border:0;border-radius:4px;box-shadow:0 2px 12px #0004;max-height:min(320px,calc(100dvh - 32px));overflow-y:auto;overflow-x:hidden}
 .gsb-sender-panel label[hidden],.gsb-sender-panel button[hidden]{display:none!important}.gsb-menu-status{margin:0;padding:8px 16px}.gsb-menu-status[hidden]{display:none!important}
 .gsb-sender-panel .gsb-sender-menu-item{box-sizing:border-box;display:flex;align-items:center;gap:12px;width:100%;min-height:40px;margin:0;border:0;background:transparent;color:#202124;padding:8px 16px;font:14px Arial;text-align:left;cursor:pointer;white-space:normal;overflow-wrap:anywhere}
 .gsb-sender-menu-item:hover,.gsb-sender-menu-item:focus-visible{background:#f1f3f4;outline:none}.gsb-sender-menu-check{width:20px;flex-shrink:0;color:var(--gsb-bridge-color,#137333);font-size:18px}.gsb-sender-menu-item[aria-checked=false] .gsb-sender-menu-check{visibility:hidden}

 `;doc.head.append(style);
 // Reserve the final switch width before the SDK's asynchronous ComposeView handler.
 // MutationObserver runs before painting newly inserted Gmail toolbar nodes.
 const reserveToolbar=node=>{
  if(node.nodeType!==1)return;
  const buttons=[...(node.matches?.('[role=button]')?[node]:[]),...node.querySelectorAll('[role=button]')];
  if(node.parentElement)buttons.push(...node.parentElement.querySelectorAll(':scope > [role=button]'));
  for(const native of buttons){
   if(!/^(送信|Send)(?:\s|$)/.test(native.getAttribute('aria-label')||native.getAttribute('data-tooltip')||''))continue;
   const group=native.parentElement,host=group?.parentElement;
   if(!host||group.closest('.gsb-send-slot')||!group.querySelector('[role=button][aria-haspopup=true]')||group.previousElementSibling?.classList.contains('gsb-mode-control'))continue;
   const placeholder=doc.createElement('span');placeholder.className='gsb-mode-control';placeholder.dataset.gsbReserved='true';placeholder.setAttribute('aria-hidden','true');host.insertBefore(placeholder,group);
  }
 };
 const toolbarObserver=new MutationObserver(records=>{for(const record of records)for(const node of record.addedNodes)reserveToolbar(node);});
 toolbarObserver.observe(doc.body,{childList:true,subtree:true});reserveToolbar(doc.body);
 InboxSDK.load(2,'sdk_GmailBridge2_6c5d573ec1',{eventTracking:false,globalErrorLogging:false}).then(sdk=>{
  globalThis.GsbRecipientRecovery?.connect(sdk);
  globalThis.GsbDraftProtection?.connect(sdk);
  globalThis.GsbClosedSend?.connect(sdk);
  globalThis.GsbComposeSession?.connect(sdk);
  sdk.Compose.registerComposeViewHandler(view=>{
   const root=view.getElement();if(!root||root.querySelector('[data-gsb-sdk-probe]'))return;
   const marker=doc.createElement('div');marker.hidden=true;marker.dataset.gsbSdkProbe='true';marker.dataset.gsbComposeRevision='20261114-reply-routing-v1';marker.dataset.gsbProductOwner=chrome.runtime.id;root.append(marker);
   const panel=doc.createElement('div');panel.className='gsb-review-panel';panel.hidden=true;panel.setAttribute('role','dialog');panel.setAttribute('aria-label','GMB送信パネル');
   const header=doc.createElement('header'),title=doc.createElement('strong'),close=doc.createElement('button');title.textContent='送信前の確認';close.type='button';close.textContent='×';close.setAttribute('aria-label','GMB確認を閉じる');header.append(title,close);
   const controls=doc.createElement('section');controls.dataset.gsbComposeControls='true';const status=doc.createElement('p');status.setAttribute('role','status');controls.append(status);
   const label=doc.createElement('label');label.textContent='送信元';const select=doc.createElement('select');select.setAttribute('aria-label','GMB送信元');select.disabled=true;const option=doc.createElement('option');option.value='external-a';option.textContent='登録済みアドレスを確認中';select.append(option);label.append(select);
   const senderPanel=doc.createElement('div');senderPanel.className='gsb-sender-panel';senderPanel.hidden=true;senderPanel.setAttribute('role','menu');senderPanel.setAttribute('aria-label','外部送信の送信元');const senderStatus=doc.createElement('p'),senderClose=doc.createElement('button');senderStatus.setAttribute('role','status');senderStatus.className='gsb-menu-status';senderClose.hidden=true;senderClose.type='button';senderClose.textContent='閉じる';senderPanel.append(senderStatus,label,senderClose);doc.body.append(senderPanel);
   const uiRoot=doc.createElement('div');panel.append(header,controls,uiRoot);doc.body.append(panel);
   const notification=GsbNotices.create({className:'gsb-cancel-notice'}),notice=notification.box;
   const registration={view,root};
   const session=globalThis.GsbComposeSession?.session(view);
   const closedTracker=globalThis.GsbClosedSend?.watch(view);
   let review,stable,disposed=false,sendingAvailable=false,recheckingConnection=false,availabilitySequence=0,bridgeMode=false,compatible=false,lastCancel=0,generation=0,deliveryBusy=false,senderSequence=0;
   let preferenceId=null,preferenceReady=false,preferencesTouched=false,modeTouched=false,senderTouched=false,restoringPreferences=false,preferredSender=null,recoveryRecord=null,preferenceTask,preferenceTail=Promise.resolve(),senderChoices=[];
   let materialEnabled=false,closedSendEnabled=false,composeDirectEnabled=false,composeLimits,prefetch,replyRouting=false,replyRouteFailed=false,replyRouteSequence=0;
   let prefetchEnabled=false;
   const loadInline=async id=>{
    const r=await chrome.runtime.sendMessage({type:'PRODUCT_API',profileBinding:GsbProductProfile.profileBinding,draftId:id,method:'GET',path:'/v1/gmail/drafts/'+id});
    if(!r?.ok)throw Error('COMPOSE_ATTACHMENT_UNAVAILABLE');
    return GsbComposeSnapshot.savedInlineParts(r.value,id);
   };
   let directRouteState='pending',directRouteRevision=0,directRouteExpected=null,automaticRoute=null,manualRecipients=false;
   let warmedCapabilities,replySource,confirmedSenders;
   const composeKind=()=>view.isForward?.()?'forward':view.isReply?.()?'reply':'new';
   const replyContext=()=>{
    const key=root.querySelector('input[name="rm"]')?.value;
    if(key&&replySource?.key===key)return replySource.task;
    const task=Promise.resolve().then(async()=>{
     const messageId=await view.getBridgeReplyTargetID?.();
     if(!/^[a-f0-9]{1,40}$/.test(messageId||''))return null;
     const r=await chrome.runtime.sendMessage({type:'PRODUCT_COMPOSE_REPLY',profileBinding:GsbProductProfile.profileBinding,messageId});
     return r?.ok?r.value:null;
    }).catch(()=>null);
    const source={key,task};replySource=source;
    task.then(value=>{if(!value&&replySource===source)replySource=null;});
    return task;
   };
   const setComposeCapabilities=value=>{
    if(!value||warmedCapabilities||disposed)return;
    warmedCapabilities=value;
    materialEnabled=value.sent_material_send===true;
    closedSendEnabled=value.closed_draft_send===true;
    composeDirectEnabled=value.compose_direct_send===true;
    composeLimits=composeDirectEnabled?value.attachment_limits:null;
    if(materialEnabled||directMode()){
     saveStatus?.destroy();saveStatus=null;
     if(materialEnabled)stable?.materialMode?.();else stable?.directMode?.();
    }
    prefetch?.sync();
    if(directReply()){void replyContext();if(bridgeMode)void syncDirectReply();}
   };
   const materialCapability=globalThis.GsbMaterialSend?readAvailability().then(r=>{
    if(r?.ok&&r.value?.capabilities)return {ok:true,value:r.value.capabilities};
    if(!r?.ok)return r;
    return chrome.runtime.sendMessage({type:'PRODUCT_API',profileBinding:GsbProductProfile.profileBinding,draftId:'material-probe',method:'GET',path:'/v1/capabilities'});
   }).then(r=>{if(r?.ok)setComposeCapabilities(r.value);}).catch(()=>{}):Promise.resolve();
   const directMode=()=>composeDirectEnabled&&!materialEnabled&&!!globalThis.GsbComposeSnapshot;
   const directReply=()=>directMode()&&composeKind()==='reply';
   const directId=()=>directMode()&&globalThis.GsbRecipientRecovery?.draftKey(view);
   const readReplyChoice=async()=>{
    const r=await chrome.runtime.sendMessage({type:'PRODUCT_REGISTERED_SENDERS',profileBinding:GsbProductProfile.profileBinding});
    if(!r?.ok||!Array.isArray(r.value?.senders))return null;
    return globalThis.GsbComposeSession?.replyChoice(view,r.value.senders,{nativeIncoming:directReply()});
   };
   const pendingForwardId=()=>closedSendEnabled&&!materialEnabled&&view.isForward?.()&&view.isInlineReplyForm?.()
    &&typeof view.popOut==='function'&&globalThis.GsbComposeSession?.move&&globalThis.GsbClosedSend
    &&['getToRecipients','getCcRecipients','getBccRecipients'].some(method=>view[method]?.()?.length)
    ?globalThis.GsbRecipientRecovery?.draftKey(view):null;
   let saveStatus=null;const quoteFold=globalThis.GsbReplyQuoteFold?.mount(view,root);
   let identityProbe=()=>{};
   const identityBegan=performance.now(),identityTrace=[];let identityReadSequence=0;
   const traceIdentity=(phase,data={})=>{identityTrace.push({ms:Math.round(performance.now()-identityBegan),phase,...data});if(identityTrace.length>24)identityTrace.shift();marker.dataset.gsbIdentityTrace=JSON.stringify(identityTrace);};
   const readCurrentIdentity=async reason=>{const call=++identityReadSequence;traceIdentity('read-start',{call,reason});try{const id=materialEnabled||directMode()?GsbRecipientRecovery.draftKey(view):await view.getCurrentDraftID();traceIdentity('read-end',{call,hasId:typeof id==='string'&&!!id});return id;}catch(error){traceIdentity('read-error',{call});throw error;}};
   const initialIdentity=async()=>{let timer;marker.dataset.gsbPreferenceStage='checking-id';try{return await Promise.race([readCurrentIdentity('initial'),new Promise(resolve=>{timer=setTimeout(()=>{traceIdentity('initial-read-pending');resolve(null);},1000);})]);}finally{clearTimeout(timer);}};
   const awaitDraftIdentity=()=>new Promise((resolve,reject)=>{
    let done=false,checking=false,again=false,revision=0,poll,deadline,expired=false;
    const recovery=GsbNotices.create();
    const expire=()=>{
     if(done||disposed)return;expired=true;revision++;checking=false;again=false;clearTimeout(poll);
     if(pendingForwardId()){stable.draftReady(false);return;}
     marker.dataset.gsbPreferenceStage='identity-timeout';stable.readinessIssue(true);
     recovery.show('下書きの保存確認ができません。このメールを保存して閉じ、下書き一覧から開き直してください。',{kind:'warning'});
     const retry=doc.createElement('button');retry.type='button';retry.textContent='再確認';retry.onclick=()=>{if(done||disposed)return;expired=false;revision++;checking=false;again=false;recovery.hide();stable.readinessIssue(false);marker.dataset.gsbPreferenceStage='waiting-id';arm();check();};recovery.actions.append(retry);
     if(typeof view.close==='function'){const close=doc.createElement('button');close.type='button';close.textContent='このメールを保存して閉じる';close.onclick=()=>{if(done||disposed)return;try{globalThis.GsbDraftProtection?.allowClosing(view,true);view.close();recovery.show('下書き一覧からメールを開き直してください。',{kind:'info'});const link=doc.createElement('a');link.href=location.pathname+'#drafts';link.target='_blank';link.rel='noopener';link.textContent='下書きを別タブで開く';recovery.actions.append(link);}catch{recovery.set('Gmailの「保存して閉じる」を押し、下書き一覧から開き直してください。');}};recovery.actions.append(close);}
    };
    const arm=()=>{clearTimeout(deadline);deadline=setTimeout(expire,120000);};arm();
    const valid=id=>typeof id==='string'&&/^[\w-]{1,160}$/.test(id);
    const recheck=()=>{clearTimeout(poll);if(!done&&!disposed&&!expired)poll=setTimeout(()=>{poll=null;check();},1500);};
    const check=async()=>{
     if(done||disposed||expired)return;if(checking){again=true;traceIdentity('read-queued');return;}checking=true;const at=revision;
     try{
      if(view.isForward?.()&&view.isInlineReplyForm?.())stable.draftReady(false);
      // getDraftID caches its first promise, including an empty new-form
      // result. Always ask the current view again after Gmail saves it.
      const id=await readCurrentIdentity('candidate');
      if(done||at!==revision)return;
      if(valid(id)&&await readCurrentIdentity('confirm')===id&&!done&&at===revision){done=true;clearTimeout(poll);clearTimeout(deadline);recovery.hide();stable.readinessIssue(false);traceIdentity('identity-ready');resolve(id);}
     }catch{if(!done&&at===revision)traceIdentity('candidate-unavailable');}
     finally{if(at===revision){checking=false;if(again&&!done){again=false;queueMicrotask(check);}else recheck();}}
    };
    identityProbe=check;view.on('draftSaved',()=>{if(done||expired)return;traceIdentity('draft-saved');revision++;checking=false;again=false;check();});
    view.on('destroy',()=>{clearTimeout(poll);clearTimeout(deadline);recovery.hide();if(!done&&!preferencesTouched){done=true;reject(Error('COMPOSE_CLOSED'));}});
    // Let the official first-save promise signal progress too, but do not
    // let a stuck or already-empty promise block a later current-ID read.
    try{Promise.resolve(view.getDraftID()).then(id=>{
     if(done||!valid(id))return;
     if(disposed&&preferencesTouched){done=true;clearTimeout(poll);resolve(id);}else check();
    }).catch(()=>{});}catch{}
    check();
   });
   const preferenceRequest=(type,extra={})=>chrome.runtime.sendMessage({type,profileBinding:GsbProductProfile.profileBinding,draftId:preferenceId,...extra});
   const savePreferences=()=>{
    const preferenceMode=stable?.enabled()??bridgeMode;
    globalThis.GsbComposeSession?.update(view,{bridgeOn:preferenceMode,senderId:preferredSender},{explicit:preferencesTouched});
    if(!preferenceReady||restoringPreferences)return;
    const preferences={bridgeOn:preferenceMode,senderId:preferredSender},id=preferenceId;
    draftPreferences.set(id,preferences);
    preferenceTail=(preferenceWrites.get(id)||Promise.resolve()).then(async()=>{const r=await chrome.runtime.sendMessage({type:'PRODUCT_DRAFT_PREFERENCES_SAVE',profileBinding:GsbProductProfile.profileBinding,draftId:id,preferences});if(!r?.ok)throw Error('PREFERENCE_SAVE_FAILED');}).catch(()=>{if(!disposed)notify('このメールのGMB設定を保存できません。開き直した際にON/OFFと送信元を確認してください。');});
    const write=preferenceTail;preferenceWrites.set(id,write);write.finally(()=>{if(preferenceWrites.get(id)===write){preferenceWrites.delete(id);draftPreferences.delete(id);}});
   };
   const restorePreferences=async(retry=false)=>{
    stable.preferencesLoading(true);
    try{
     if(globalThis.GsbRecipientRecovery)await GsbRecipientRecovery.recover(view,{retry});
     if(globalThis.GsbMaterialSend)await materialCapability;
     await session?.ready;if(disposed)return;
     if(session?.value){marker.dataset.gsbPreferenceSource=session.explicit?'manual-session':'session';
      if(!senderTouched)preferredSender=session.value.senderId;
      restoringPreferences=true;try{if(!modeTouched)stable.mode(session.value.bridgeOn,{restore:true});}finally{restoringPreferences=false;}
      if(session.explicit){preferencesTouched=true;modeTouched=true;senderTouched=true;}
     }
     // Read source recipients through the SDK, independently of Bridge receive
     // records. Preserve every explicit choice and saved per-draft preference.
     let automatic=null;
     if((!session?.value||materialEnabled)&&view.isReply?.()&&!view.isForward?.()){
      try{
       // Slow source metadata is still a pending decision, not an OFF result.
       // Keep the loading presentation until it settles; manual choices below
       // remain authoritative even if they are made during this read.
       automatic=await readReplyChoice();
      }catch{}
     }
     // Show the route while Gmail prepares its first saved draft, but keep
     // Bridge delivery unavailable until its exact saved identity is confirmed.
     const currentId=await initialIdentity();
     if(!currentId&&automatic&&!preferencesTouched&&!disposed){marker.dataset.gsbPreferenceSource='automatic';preferredSender=automatic.senderId;if(directReply())automaticRoute=automatic;else if(sendingAvailable)globalThis.GsbComposeSession?.applyReply(view,automatic);restoringPreferences=true;try{stable.mode(automatic.bridgeOn,{restore:true});}finally{restoringPreferences=false;}globalThis.GsbComposeSession?.update(view,{bridgeOn:automatic.bridgeOn,senderId:automatic.senderId});}
     if(!currentId&&!disposed){if(!marker.dataset.gsbPreferenceSource)marker.dataset.gsbPreferenceSource=preferencesTouched?'manual':'default';stable.preferencesLoading(false);}
     marker.dataset.gsbPreferenceStage='waiting-id';
     const id=currentId||await awaitDraftIdentity();if(disposed&&!preferencesTouched)return;
     if(typeof id!=='string'||! /^[\w-]{1,160}$/.test(id)||!disposed&&await readCurrentIdentity('restore-verify')!==id)throw Error('PREFERENCE_ID_FAILED');
     marker.dataset.gsbPreferenceStage='loading';preferenceId=id;const pendingValue=draftPreferences.get(id),r=await preferenceRequest('PRODUCT_DRAFT_PREFERENCES_GET');if(disposed&&!preferencesTouched)return;
     if(!r?.ok)throw Error('PREFERENCE_LOAD_FAILED');
     const value=draftPreferences.get(id)||pendingValue||r.value||session?.value||automatic;
     if(sendingAvailable&&materialEnabled&&automatic&&value?.bridgeOn)globalThis.GsbComposeSession?.applyReply(view,automatic);
     if(value===automatic&&!preferencesTouched&&!disposed){
      if(directReply()){if(!bridgeMode)automaticRoute=automatic;}
      else if(sendingAvailable)globalThis.GsbComposeSession?.applyReply(view,automatic);
     }
     if(!modeTouched)marker.dataset.gsbPreferenceSource=draftPreferences.has(id)||pendingValue?'pending-save':r.value?'saved-draft':session?.value?'session':automatic?'automatic':'default';
     if(value!==null&&(!value||typeof value.bridgeOn!=='boolean'||!(value.senderId===null||typeof value.senderId==='string'&&/^[a-z0-9_-]{1,64}$/.test(value.senderId))))throw Error('PREFERENCE_LOAD_FAILED');
     if(!senderTouched&&preferredSender!==(value?.senderId||null)){
      preferredSender=value?.senderId||null;
     }
     if(preferredSender){const option=doc.createElement('option');option.value=preferredSender;option.textContent='保存した送信元を確認中';select.replaceChildren(option);}
     restoringPreferences=true;
     try{if(!modeTouched&&value)stable.mode(value.bridgeOn,{restore:true});}finally{restoringPreferences=false;}
     marker.dataset.gsbPreferenceStage='checking-operation';if(disposed){preferenceReady=true;if(preferencesTouched||automatic)savePreferences();return;}
     if(globalThis.GsbClosedSend){
      const r=await chrome.runtime.sendMessage({type:'PRODUCT_JOURNAL_LOAD',profileBinding:GsbProductProfile.profileBinding,draftId:id});
      if(r?.ok&&r.value?.closed&&r.value.operation_id){recoveryRecord=r.value;if(r.value.closed.protection!=='released'){restoringPreferences=true;try{stable.mode(true,{restore:true});}finally{restoringPreferences=false;}stable.recovery();}}
     }
     preferenceReady=true;if(preferencesTouched||automatic)savePreferences();stable.preferencesLoading(false);stable.draftReady(true);marker.dataset.gsbPreferenceStage='ready';saveStatus?.identity(id);
     if(bridgeMode&&sendingAvailable)loadSenders(confirmedSenders).catch(()=>notify('保存した送信元を確認できません。サーバー接続を確認してください。'));
    }catch(error){
     marker.dataset.gsbPreferenceStage='failed';if(disposed)return;
     if(error.message==='RECIPIENT_CONTEXT_INVALIDATED'||/extension context invalidated/i.test(error.message)){
      notify('拡張機能が更新されました。Gmailを再読み込みしてから、送信し直してください。');return;
     }
     notify(error.message==='RECIPIENT_RECOVERY_REQUIRED'?'宛先の退避記録を確認できません。送信は保留しています。':'このメールのGMB設定を確認できません。送信は保留しています。');
     const button=doc.createElement('button');button.type='button';button.textContent='再確認';
     button.onclick=()=>{button.disabled=true;notification.hide();preferenceTask=restorePreferences(true);};
     notification.actions.append(button);
    }
   };
   const hidePanels=()=>{panel.hidden=senderPanel.hidden=true;stable?.menu(false);};
   const notify=(text,{kind='warning',autoClose=0}={})=>{
    notification.setSubject(view.getSubject?.());
    notification.show(text,{kind,autoClose});
   };
   const controller=GsbComposeControls.attach(view,state=>{
    compatible=state.compatible===true;controls.dataset.compatible=String(compatible);
    for(const k of ['nativeSendingCount','nativeSentCount','cancelCallCount','presendingCount'])controls.dataset[k]=String(state[k]||0);
    if(!compatible){stable?.fail();review?.invalidate();hidePanels();if(bridgeMode||sendingAvailable)notify('Gmail連携を確認できないためGMB送信を停止しました。単独フォームを利用してください。');}
    if(state.cancelCallCount>lastCancel){lastCancel=state.cancelCallCount;if(bridgeMode&&compatible)queueMicrotask(()=>openReview());}
   });
   const directRecipientsReady=()=>!directReply()||(directRouteState==='ready'&&
     (!directRouteExpected||GsbComposeSession.replyRouteMatches(view,directRouteExpected)));
   const composeReady=()=>!disposed&&root.isConnected&&bridgeMode&&compatible&&stable?.healthy()===true&&!stable.protectedDraft()&&!replyRouting&&!replyRouteFailed&&directRecipientsReady()&&!globalThis.GsbRecipientRecovery?.blocked(view);
   const guard=()=>sendingAvailable&&composeReady();
   const canChooseSender=()=>composeReady()&&(sendingAvailable||recheckingConnection&&senderChoices.length>0);
   const invalidate=()=>{generation++;senderSequence++;hidePanels();review?.invalidateReview();};
   const setDirectRouteState=value=>{directRouteState=value;stable?.recipientState(value);};
   const hasRecipients=()=>['getToRecipients','getCcRecipients','getBccRecipients'].some(name=>view[name]?.()?.length);
   const recipientInput='input[role=combobox][aria-autocomplete=list],textarea.vO';
   const committedManualRecipients=()=>hasRecipients()&&![...root.querySelectorAll(recipientInput)].some(input=>input.value.trim());
   const syncDirectReply=async()=>{
    if(!directReply()||!bridgeMode||disposed)return;
    const revision=++directRouteRevision;
    const active=()=>!disposed&&root.isConnected&&bridgeMode&&revision===directRouteRevision;
    const choice=automaticRoute;automaticRoute=null;directRouteExpected=null;
    if(manualRecipients){setDirectRouteState(committedManualRecipients()?'ready':'blocked');return;}
    setDirectRouteState('pending');
    let sourceDeadline;
    try{
     const source=choice??await Promise.race([readReplyChoice(),new Promise((_,reject)=>{
      sourceDeadline=setTimeout(()=>reject(Error('REPLY_SOURCE_UNAVAILABLE')),5000);
     })]);
     clearTimeout(sourceDeadline);
     if(!active())return;
     if(!source)throw Error('REPLY_SOURCE_UNAVAILABLE');
     const expected=source.route;
     if(expected&&!GsbComposeSession.replyRouteMatches(view,expected)&&!GsbComposeSession.applyReply(view,source))throw Error('REPLY_RECIPIENT_CHANGED');
     for(let attempt=0;active()&&attempt<=20;attempt++){
      if(hasRecipients()&&(!expected||GsbComposeSession.replyRouteMatches(view,expected))){
       directRouteExpected=expected??null;setDirectRouteState('ready');return;
      }
      if(attempt<20)await new Promise(resolve=>setTimeout(resolve,25));
     }
     if(active())throw Error('REPLY_RECIPIENT_UNAVAILABLE');
    }catch{
     if(!active())return;
     setDirectRouteState('blocked');
     notify('返信先を確認できませんでした。宛先を入力し、表示を確認してから送信してください。');
    }finally{clearTimeout(sourceDeadline);}
   };
   const syncReplyRoute=async()=>{
    const sequence=++replyRouteSequence;replyRouting=true;replyRouteFailed=false;stable?.busy(true);
    try{if(!senderChoices.length&&!await loadSenders())throw Error('SENDERS_UNAVAILABLE');const choice=await GsbComposeSession.replyChoice(view,senderChoices);if(!disposed&&sequence===replyRouteSequence&&bridgeMode)GsbComposeSession.applyReply(view,choice);}
    catch{if(!disposed&&sequence===replyRouteSequence){replyRouteFailed=true;notify('返信元の宛先を確認できないため送信を停止しています。サーバー接続を確認し、この返信を開き直してください。');}}
    finally{if(sequence===replyRouteSequence){replyRouting=false;if(!disposed)stable?.busy(false);}}
   };
   const refreshAvailability=async()=>{
    const sequence=++availabilitySequence;let ready=false,reason='CONNECTION_UNCONFIRMED';
    let bindings,capabilities;
    try{const r=await readAvailability();ready=r?.ok===true&&r.value?.available===true;reason=r?.ok?r.value?.reason:r?.error;bindings=r?.value?.senders;capabilities=r?.ok?r.value?.capabilities:null;}catch{}
    if(disposed||sequence!==availabilitySequence)return;
    // A temporary read quota is not evidence that sending was switched off.
    // Keep the last confirmed availability and retry the ordinary next check.
    if(reason==='RATE_LIMITED')return;
    if(ready&&globalThis.GsbMaterialSend)setComposeCapabilities(capabilities);
    const sendersChanged=ready&&Array.isArray(bindings)&&(
     !confirmedSenders||bindings.length!==confirmedSenders.length||
     bindings.some((sender,index)=>sender.id!==confirmedSenders[index].id||sender.address!==confirmedSenders[index].address)
    );
    confirmedSenders=ready?bindings:undefined;
    const keepSenders=!ready&&bridgeMode&&senderChoices.length>0&&(sendingAvailable||recheckingConnection)&&
      ['CONNECTION_UNCONFIRMED','API_UNAVAILABLE'].includes(reason||'CONNECTION_UNCONFIRMED');
    if(keepSenders){
     if(!recheckingConnection){generation++;senderSequence++;review?.invalidateReview();}
     sendingAvailable=false;recheckingConnection=true;
     stable?.availability(false,'RECHECKING',{retainSenders:true});
     return;
    }
    recheckingConnection=false;
    const becameAvailable=ready&&!sendingAvailable;sendingAvailable=ready;stable?.availability(ready,ready?null:reason||'CONNECTION_UNCONFIRMED');
    if((becameAvailable||sendersChanged)&&bridgeMode&&preferenceReady)loadSenders(confirmedSenders).catch(()=>notify('保存した送信元を確認できません。サーバー接続を確認してください。'));
    if(ready&&!compatible)notify('Gmail連携の互換性を確認できないため外部送信は利用できません。');
    if(!ready&&bridgeMode)invalidate();
   };
   let senderLoad;
   const loadSenders=bindings=>{
    if(senderLoad?.sequence===senderSequence)return senderLoad.result;
    const result=readSenders(bindings);
    const load={sequence:senderSequence,result};senderLoad=load;
    const clear=()=>{if(senderLoad===load)senderLoad=null;};
    result.then(clear,clear);
    return result;
   };
   const readSenders=async bindings=>{
    const sequence=++senderSequence,at=generation;select.disabled=true;
    const response=bindings?{ok:true,value:{senders:bindings}}:
     await chrome.runtime.sendMessage({type:'PRODUCT_SENDERS',profileBinding:GsbProductProfile.profileBinding});
    if(disposed||!bridgeMode||at!==generation||sequence!==senderSequence)return false;
    const senders=response?.value?.senders;
    // Each registered sender keeps its own immutable SMTP/history binding.
    if(!response?.ok||!Array.isArray(senders)||!senders.length||senders.length>64||new Set(senders.map(s=>s.id)).size!==senders.length||senders.some(s=>typeof s.id!=='string'||! /^[a-z0-9_-]{1,64}$/.test(s.id)||typeof s.address!=='string'||! /^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(s.address)))throw Error('SENDERS_UNAVAILABLE');
    senderChoices=senders.map(sender=>({...sender}));const selected=preferredSender||select.value;select.replaceChildren();
    for(const sender of senders){const option=doc.createElement('option');option.value=sender.id;option.textContent=sender.address;select.append(option);}
    if(senders.some(s=>s.id===selected))select.value=selected;
    else if(preferredSender){const missing=doc.createElement('option');missing.value=preferredSender;missing.textContent='保存した送信元は利用できません。選び直してください';missing.disabled=true;select.prepend(missing);select.value=preferredSender;select.disabled=false;notify('保存した送信元は利用できません。送信元を選び直してください。');return false;}
    preferredSender=select.value;savePreferences();select.disabled=false;return true;
   };
   async function openReview({displayCaptured=false,blankConfirmed=false}={}){
    if(directReply()&&bridgeMode&&directRouteState==='ready'&&!directRecipientsReady()){void syncDirectReply();return;}
    if((!guard()&&!recoveryRecord)||stable?.protectedDraft()||disposed||deliveryBusy||globalThis.GsbClosedSend?.sending())return;
    const clickedAt=Date.now(),kind=composeKind(),directDraft=directId();
    const sendTiming=directDraft?{clickedAt}:null;
    if(directMode()&&!directDraft&&!recoveryRecord){notify('作成画面を識別できませんでした。画面を開いたまま、もう一度送信してください。');return;}
    let directSnapshot,claimedAssets,replyContextTask,savedAttachmentFallback=false;
    if(directDraft&&(!recoveryRecord||recoveryRecord.closed.protection==='released')){
     try{
      const quoteButton=kind==='reply'?GsbComposeSnapshot.nativeQuoteButton(view,root):null;
      if(quoteButton){
       deliveryBusy=true;stable.busy(true,{lockMode:true});
       try{
        const revealed=GsbComposeSnapshot.revealNativeQuote(view,root,quoteButton);
        quoteFold?.collapse();
        if(!await revealed)throw Error('REPLY_QUOTE_UNAVAILABLE');
       }finally{
        deliveryBusy=false;stable.busy(false);
       }
       if(disposed)return;
       if(!guard()||directId()!==directDraft){
        notify('返信の宛先または作成画面を再確認しています。送信ボタンが使えるようになってから押してください。まだ送信していません。',{kind:'info'});
        return;
       }
      }
      prefetch?.sync();
      directSnapshot=GsbComposeSnapshot.freeze(view,root,{reply:kind==='reply'});
      claimedAssets=prefetch?.claim(directSnapshot.files,directDraft);
      sendTiming.snapshotAt=Date.now();
      if(kind==='reply')replyContextTask=replyContext();
     }
     catch(error){
      if(error.message==='COMPOSE_ATTACHMENT_NEEDS_SAVED_DRAFT')savedAttachmentFallback=true;
      else{notify(error.message==='REPLY_QUOTE_UNAVAILABLE'?'返信元の引用を読み込めませんでした。送信していません。「…」で引用を開いてから、もう一度送信してください。':'作成中の内容を取得できませんでした。添付や本文内画像を確認してください。作成中のメールは保持しています。',{kind:'warning'});return;}
     }
    }
    let clickCapabilities=directSnapshot||savedAttachmentFallback?warmedCapabilities:null;
    if(!directSnapshot&&!savedAttachmentFallback&&globalThis.GsbMaterialSend&&!recoveryRecord){
     const cap=await chrome.runtime.sendMessage({type:'PRODUCT_API',profileBinding:GsbProductProfile.profileBinding,draftId:preferenceId||'material-probe',method:'GET',path:'/v1/capabilities'});
     if(cap?.ok)clickCapabilities=cap.value;
     if(disposed||deliveryBusy||!guard())return;
     if(cap?.ok&&cap.value.sent_material_send===true){
      if(!await loadSenders(clickCapabilities.sender_bindings)||!guard()||deliveryBusy)return;
      deliveryBusy=true;stable.busy(true,{lockMode:true});
      try{await GsbRecipientRecovery.send(view,{bridgeOn:true,senderId:preferredSender||select.value});}
      catch(error){notify(error?.message==='MATERIAL_INTERNAL_RECIPIENT'?'素材用の宛先が残っているため送信を停止しました。正しい宛先の元メールを選んで返信し直すか、宛先を修正してください。本文と設定は保持しています。':'送信の準備を完了できませんでした。宛先と設定は保管しています。復元した下書き、または送信状況の通知を確認してください。');}
      finally{deliveryBusy=false;stable?.busy(false);}
      return;
     }
    }
    // The inline forward can stall before the SDK verifies its first save.
    // Its form ID can correlate a native transfer, never authorize delivery.
    const forwardId=!directSnapshot&&(!recoveryRecord||recoveryRecord.closed.protection==='released')?pendingForwardId():null;
    if(!preferenceReady&&!recoveryRecord&&!forwardId&&!directSnapshot){identityProbe();notify('Gmailの下書き保存を確認中です。ボタンが「送信」に変わってから送信してください。まだ送信していません。',{kind:'info',autoClose:8000});return;}
    if(!recoveryRecord&&!blankConfirmed&&view.getSubject&&!view.getSubject().trim()){
     const text=view.getTextContent?.()||root.querySelector('[contenteditable=true]')?.textContent||'';
     const content=!!text.trim()||!!root.querySelector('[contenteditable=true] img,[aria-label^="添付ファイル "],[aria-label^="Attachment "]');
     if(!doc.defaultView.confirm(content?'件名を入力せずに、このメッセージを送信しますか？':'件名と本文を入力せずに、このメッセージを送信しますか？'))return;
    }
    deliveryBusy=true;stable.busy(true,{lockMode:true});let at=generation;senderPanel.hidden=true;panel.hidden=true;notification.hide();
    const visual=globalThis.GsbDraftProtection?.beginVisual?.(view,preferenceId||forwardId);let visualHanded=false,preparingNotice=true;
    notification.show('送信を準備しています…',{kind:'busy',layout:'send'});
    // Detach an inline reply before the first settings/network await. A tray
    // change destroys the inline view, including its notice and async guard.
    // Carry this explicit click only to the exact native popup for this draft;
    // its fresh handler still performs every normal preflight/acceptance check.
    if(!directSnapshot&&view.isInlineReplyForm?.()&&typeof view.popOut==='function'&&globalThis.GsbComposeSession?.move&&globalThis.GsbClosedSend){
     let target;const transferNotice=GsbNotices.create({layout:'send'});notification.hide();transferNotice.show('送信を準備しています。まだ受付は完了していません。',{kind:'busy'});
     try{
      const id=forwardId||preferenceId,sender=preferredSender;
      if(forwardId&&preferenceId&&preferenceId!==forwardId)throw Error('SEND_HANDOFF_ID_MISMATCH');
      const forward=forwardId?{recipients:GsbRecipientRecovery.capture(view),state:closedTracker()}:null;
      globalThis.GsbSendView?.capture(view,id);
      globalThis.GsbDraftProtection?.allowClosing?.(view,true);
      target=await GsbComposeSession.move(view,()=>view.popOut(),{conceal:true});
      const began=Date.now();let receiver;
      while(!(receiver=[...openComposes].find(item=>item.view===target&&item.acceptSendIntent))&&Date.now()-began<8000)await new Promise(resolve=>setTimeout(resolve,25));
      if(!receiver)throw Error('SEND_HANDOFF_UNAVAILABLE');
      preparingNotice=false;notification.hide();
      if(forwardId)await receiver.saveForwardIntent(id,sender,()=>transferNotice.hide(),forward);
      else await receiver.acceptSendIntent(id,sender,()=>transferNotice.hide(),{blankConfirmed:true});
     }catch(error){
      transferNotice.box.dataset.gsbErrorCode=/^SEND_HANDOFF_[A-Z_]+$/.test(error.message)?error.message:'SEND_HANDOFF_FAILED';
      transferNotice.show('送信の準備を引き継げませんでした。まだ送信していません。下書きを確認し、開いた作成画面から送信してください。',{kind:'warning'});
     }finally{
      globalThis.GsbDraftProtection?.allowClosing?.(view,false);if(target)globalThis.GsbComposeSession?.reveal(target);
      visual?.release();deliveryBusy=false;stable?.busy(false);
     }
     return;
    }
    try{
     if(!preferenceReady&&!directSnapshot){
      identityProbe();
      let timer;
      try{await Promise.race([preferenceTask,new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('DRAFT_SAVE_WAIT')),15000);})]);}
      finally{clearTimeout(timer);}
      if(!preferenceReady)throw Error(marker.dataset.gsbPreferenceStage==='failed'?'PREFERENCE_LOAD_FAILED':'DRAFT_SAVE_WAIT');
      if(!guard())return;at=generation;
     }
     if(sendTiming)sendTiming.preferencesStartAt=Date.now();
     const prefs=await (directSnapshot?readSendPreferences():chrome.runtime.sendMessage({type:'PRODUCT_GET_UI_PREFERENCES',profileBinding:GsbProductProfile.profileBinding}));
     if(sendTiming){sendTiming.preferencesAt=Date.now();sendTiming.preferencesBroker=prefs?.timing;}
     if(!prefs?.ok||typeof prefs.value?.debugMode!=='boolean')throw Error('UI_PREFERENCES_UNAVAILABLE');
     if(recoveryRecord&&!directSnapshot&&globalThis.GsbClosedSend&&!stable.protectedDraft()){
      const composeKind=view.isForward?.()?'forward':view.isReply?.()?'reply':'new';
      preparingNotice=false;notification.hide();visualHanded=true;await GsbClosedSend.run({view,root,draftId:preferenceId,senderId:preferredSender||recoveryRecord.closed.senderId,composeKind,profileBinding:GsbProductProfile.profileBinding,tracker:closedTracker,undoSendSeconds:prefs.value.undoSendSeconds??5,displayCaptured});return;
     }
     if(prefs.value.debugMode){visual?.release();stable.busy(true);}
     if(!await loadSenders(clickCapabilities?.sender_bindings)||!guard()||at!==generation)return;
     if(sendTiming)sendTiming.sendersAt=Date.now();
     preparingNotice=false;notification.hide();
     if(prefs.value.debugMode){
      panel.hidden=false;label.hidden=false;panel.insertBefore(label,uiRoot);debug.checked=true;review.setDebug?.(true);
      await review.review();if(!guard()||at!==generation){panel.hidden=true;review.invalidateReview();}
     }else{
      if(globalThis.GsbClosedSend){
       const draftId=directSnapshot||savedAttachmentFallback?directDraft:await view.getCurrentDraftID()||preferenceId;
       if(directSnapshot||savedAttachmentFallback?directId()!==draftId||preferenceId&&preferenceId!==draftId:draftId!==preferenceId)throw Error('PREFERENCE_ID_FAILED');
       const response=clickCapabilities?{ok:true,value:clickCapabilities}:
        await chrome.runtime.sendMessage({type:'PRODUCT_API',profileBinding:GsbProductProfile.profileBinding,draftId,method:'GET',path:'/v1/capabilities'});
       if(!response?.ok)throw Error('CAPABILITIES_REJECTED');
       if(response.value.closed_draft_send===true){
        if(!guard()||at!==generation)return;
        if(directSnapshot&&(!response.value.compose_direct_send||!response.value.attachment_limits))throw Error('CLOSED_SEND_UNAVAILABLE');
        preparingNotice=false;notification.hide();visualHanded=true;await GsbClosedSend.run({view,root,draftId,senderId:select.value,composeKind:kind,profileBinding:GsbProductProfile.profileBinding,tracker:closedTracker,undoSendSeconds:prefs.value.undoSendSeconds??5,displayCaptured,directSnapshot,claimedAssets,resolveReply:()=>replyContextTask,limits:response.value.attachment_limits,clickedAt,sendTiming,loadInline:()=>loadInline(directDraft)});return;
       }
      }
      if(savedAttachmentFallback)throw Error('CLOSED_SEND_UNAVAILABLE');
      review.setDebug?.(false);
      const currentBase=composeBase(view,root);
      if(currentBase&&Array.from(openComposes).some(other=>other!==registration&&other.root.isConnected&&composeBase(other.view,other.root)===currentBase))notify('似た内容の下書きが別の作成画面にもあります。現在の作成画面の宛先（CC・BCCを含む）で送信します。');
      await review.sendNormally({guard:()=>guard()&&at===generation});
     }
    }catch(error){
     preparingNotice=false;
     if(!disposed){
      const recorded=review.operationState?.()||{operationId:null};
      if(recorded.operationId)stable.hold(recorded.state==='COMPLETED'?'送信済み':'送信結果を確認中');
      const sent=error.stage==='cleanup'||error.state==='COMPLETED';
      const reason=error.message==='DRAFT_SAVE_WAIT'?(marker.dataset.gsbPreferenceStage==='loading'?'GMB設定の確認に時間がかかっています。少し待ってから、もう一度送信してください。まだ送信していません。':'下書きの保存・識別をまだ確認できません。少し待ってから、もう一度送信してください。まだ送信していません。'):error.message==='PREFERENCE_LOAD_FAILED'?'このメールのGMB設定を確認できません。送信していません。Gmailを再読み込みしてから確認してください。':GsbReviewRuntime.reviewMessage(error.message);
      notify(sent?'送信と履歴保存は完了しています。下書きを安全に片付けられなかったため残しました。同じメールを再送しないでください。':error.message==='QUERY_EXISTING_OPERATION'?'この下書きには既存の送信記録があります。再送せず、送信状況を確認してください。':error.message==='UI_PREFERENCES_UNAVAILABLE'?'拡張機能の送信設定を確認できません。送信していません。':error.message==='STATUS_CHECK_LIMIT'?'完了確認に時間がかかっています。送信状況を確認してください。再送しないでください。':error.message==='UNKNOWN_DO_NOT_RESEND'?'配送結果を確認できません。下書きを保持しています。同じメールを再送しないでください。':['commit','status'].includes(error.stage)?'送信結果を確認できません。下書きを保持しています。送信状況を確認し、再送しないでください。':error.stage==='prepare'?'送信依頼の受付結果を確認できません。下書きを保持しています。再送せず送信状況を確認してください。':reason,{kind:error.message==='DRAFT_SAVE_WAIT'?'info':'warning',autoClose:error.message==='DRAFT_SAVE_WAIT'?8000:0});
      if(!recorded.operationId)return;
      const query=doc.createElement('button');query.type='button';query.textContent='送信状況を確認';notification.actions.append(query);
      query.addEventListener('click',async()=>{query.disabled=true;try{const row=await review.queryStatus();stable.hold(row.state==='COMPLETED'?'送信済み':'送信結果を確認中');notify(row.state==='COMPLETED'?'送信と履歴保存は完了しています。下書きは保持しています。再送しないでください。':row.state==='UNKNOWN'?'配送結果が不明です。再送しないでください。':'送信はまだ完了していません。再送せず時間を置いて確認してください。');}catch{notify('送信状況を確認できません。下書きを保持しています。再送しないでください。');}});
     }
    }
    finally{if(preparingNotice)notification.hide();if(!visualHanded)visual?.release();deliveryBusy=false;stable?.busy(false);}
   }
   const positionMenu=()=>{
    if(senderPanel.hidden||!stable)return;
    const anchor=stable.slot.getBoundingClientRect(),menu=senderPanel.getBoundingClientRect();
    senderPanel.style.left=Math.max(8,Math.min(anchor.left,doc.defaultView.innerWidth-menu.width-8))+'px';
    senderPanel.style.top=Math.max(8,anchor.top-menu.height-8)+'px';
   };
   const renderSenderMenu=()=>{
    for(const item of senderPanel.querySelectorAll('[role=menuitemradio]'))item.remove();
    for(const sender of senderChoices){
     const item=doc.createElement('button'),check=doc.createElement('span'),text=doc.createElement('span');item.type='button';item.className='gsb-sender-menu-item';item.setAttribute('role','menuitemradio');item.setAttribute('aria-checked',String(sender.id===select.value));item.dataset.senderId=sender.id;check.className='gsb-sender-menu-check';check.setAttribute('aria-hidden','true');check.textContent='✓';text.textContent=sender.address;item.append(check,text);
     item.addEventListener('click',()=>{if(!canChooseSender()||deliveryBusy)return;select.value=sender.id;select.dispatchEvent(new Event('change'));renderSenderMenu();hidePanels();stable.arrow.focus();});
     senderPanel.insertBefore(item,senderClose);
    }
    positionMenu();
   };
   async function openSenders(){
    if(!canChooseSender()||deliveryBusy)return;if(!senderPanel.hidden){hidePanels();stable.arrow.focus();return;}
    panel.hidden=true;label.hidden=true;senderPanel.insertBefore(label,senderClose);senderPanel.hidden=false;stable.menu(true);senderStatus.hidden=senderChoices.length>0;senderStatus.textContent='送信元を確認中…';renderSenderMenu();
    if(recheckingConnection){senderPanel.querySelector('[aria-checked=true]')?.focus();return;}
    try{if(await loadSenders(confirmedSenders)&&!senderPanel.hidden){senderStatus.hidden=true;renderSenderMenu();senderPanel.querySelector('[aria-checked=true]')?.focus();}}
    catch{if(!disposed&&bridgeMode&&!recheckingConnection&&!senderPanel.hidden){select.disabled=true;senderStatus.hidden=false;senderStatus.textContent='送信元を確認できません。サーバー接続を確認してください。';positionMenu();}}
   }
   const outsideMenu=event=>{if(!senderPanel.hidden&&!senderPanel.contains(event.target)&&!stable?.arrow.contains(event.target))hidePanels();};
   doc.addEventListener('pointerdown',outsideMenu,true);doc.defaultView.addEventListener('resize',positionMenu);doc.defaultView.addEventListener('scroll',positionMenu,true);
   senderPanel.addEventListener('keydown',event=>{
    const items=[...senderPanel.querySelectorAll('[role=menuitemradio]')],index=items.indexOf(doc.activeElement);
    if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)&&items.length){event.preventDefault();items[event.key==='Home'?0:event.key==='End'?items.length-1:(index+(event.key==='ArrowDown'?1:-1)+items.length)%items.length].focus();}
    else if(event.key==='Escape'){event.preventDefault();hidePanels();stable.arrow.focus();}else if(event.key==='Tab')hidePanels();
   });

   try{
    review=GsbRealDraftReview.attach({view,root,uiRoot,select,guardState:guard});
    if(view.getBodyElement)prefetch=globalThis.GsbComposeSnapshot?.watch(view,root,()=>{
     return directMode()&&bridgeMode&&composeLimits?{id:directId()||null,limits:composeLimits,loadInline,prefetch:prefetchEnabled}:null;
    },value=>{
     const status=JSON.stringify(value);
     if(marker.dataset.gsbAttachmentPrefetch!==status)marker.dataset.gsbAttachmentPrefetch=status;
    });
    if(prefetch){
     registration.updatePrefetch=value=>{
      const enabled=value.attachmentPrefetch!==false;
      if(disposed||enabled===prefetchEnabled)return;
      prefetchEnabled=enabled;
      prefetch.sync();
     };
     Promise.resolve(readSendPreferences()).then(response=>{
      if(response?.ok)registration.updatePrefetch(response.value);
     }).catch(()=>{});
    }
    stable=GsbStableSendControls.mount({view,root,available:false,checkingAvailability:true,draftReady:false,canPrepareDraft:()=>!!pendingForwardId()||!!directId(),onReview:()=>{if(root.querySelector('[aria-label*="アップロード中"],[aria-label*="Uploading"],[aria-label^="添付ファイル "] [role="progressbar"],[aria-label^="Attachment "] [role="progressbar"]')){notify('添付ファイルを保存中です。完了してから送信してください。');return;}return openReview();},onMenu:openSenders,
     onConnect(){requestRuntime({type:'PRODUCT_OPEN_SETTINGS',profileBinding:GsbProductProfile.profileBinding}).catch(()=>notify('接続設定を開けません。拡張メニューから設定を開いてください。'));},
     onMode(value,{availabilityChange=false,preferenceOnly=false}={}){
      if(!restoringPreferences&&!availabilityChange){marker.dataset.gsbPreferenceSource='manual';preferencesTouched=true;modeTouched=true;}
      if(preferenceOnly){savePreferences();return;}
      bridgeMode=value;prefetch?.sync();invalidate();controller.selectSender(value?select.value:'gmail');review.setMode(value);notification.hide();if(!availabilityChange)savePreferences();if(directReply()){if(value)void syncDirectReply();else{directRouteRevision++;directRouteExpected=null;setDirectRouteState('pending');}}else if(!restoringPreferences&&materialEnabled&&view.isReply?.()&&!view.isForward?.()){if(value)syncReplyRoute();else{replyRouteSequence++;replyRouting=replyRouteFailed=false;stable?.busy(false);}}
      if(value&&sendingAvailable&&(preferenceReady||modeTouched)){
       const request=loadSenders(confirmedSenders),sequence=senderSequence;
       request.catch(()=>{if(!disposed&&bridgeMode&&sequence===senderSequence)notify('送信元を確認できません。サーバー接続を確認してください。');});
      }
     },
     onFault(){compatible=false;review.invalidate();hidePanels();notify('送信操作の互換性を確認できないためGMB送信を停止しました。');}});
    openComposes.add(registration);liveControls.add(stable);stable.color(bridgeColor);
    stable.smtpBusy(globalThis.GsbClosedSend?.sending()===true);
    globalThis.GsbRecipientRecovery?.onRestored(view,value=>{preferredSender=value.senderId;restoringPreferences=true;try{stable.mode(value.bridgeOn,{restore:true});}finally{restoringPreferences=false;}if(preferenceReady)savePreferences();});
    if(!compatible)stable.fail();
   }catch{prefetch?.destroy();panel.remove();senderPanel.remove();notify('この作成画面ではGMB送信を利用できません。Gmailの内容を保持しています。単独フォームを利用してください。');return;}
   if(session?.value){preferredSender=session.value.senderId;restoringPreferences=true;try{stable.mode(session.value.bridgeOn,{restore:true});}finally{restoringPreferences=false;}}
   if(view.getBodyElement&&view.getHTMLContent&&GsbReviewRuntime.NasDraftReader&&GsbProductProfile.gmailMailbox){
    const form=()=>({subject:view.getSubject(),html:view.getHTMLContent(),to:(view.getToRecipients?.()||[]).map(c=>c.emailAddress||c),cc:(view.getCcRecipients?.()||[]).map(c=>c.emailAddress||c),bcc:(view.getBccRecipients?.()||[]).map(c=>c.emailAddress||c),files:[...root.querySelectorAll('[aria-label^="添付ファイル "],[aria-label^="Attachment "]')].map(n=>n.querySelector('a')?.textContent?.replace(/\s*（[^）]*）\s*$/,'').trim()).filter(Boolean).sort(),uploading:!!root.querySelector('[role=progressbar],[aria-label*="アップロード中"],[aria-label*="Uploading"]')});
    const fingerprint=()=>{const value=form();return JSON.stringify({...value,html:GsbReviewRuntime.gmailComposeMeaning(value.html)});};
    const reader=new GsbReviewRuntime.NasDraftReader({account:GsbProductProfile.gmailMailbox,presentationOnly:true,onDiagnostic:({stage,code})=>{marker.dataset.gsbSaveCheck=JSON.stringify({stage,code});},readSnapshot:async draftId=>{
     const r=await chrome.runtime.sendMessage({type:'PRODUCT_API',profileBinding:GsbProductProfile.profileBinding,draftId,method:'GET',path:(view.isForward?.()?'/v1/gmail/forward-drafts/':'/v1/gmail/drafts/')+draftId});if(!r?.ok)throw Error('SAVE_CHECK_FAILED');return r.value;
    }});
    const installSaveStatus=()=>{
     const saveTrace=[];
     const readVersion=async draftId=>{
      const r=await chrome.runtime.sendMessage({type:'PRODUCT_API',profileBinding:GsbProductProfile.profileBinding,draftId,method:'GET',path:'/v1/gmail/draft-versions/'+draftId});
      if(!r?.ok||r.value?.draft_id!==draftId||typeof r.value.message_id!=='string')throw Error('SAVE_VERSION_CHECK_FAILED');
      return r.value.message_id;
     };
     saveStatus=GsbDraftSaveStatus.watch({view,root,fingerprint,onDiagnostic:entry=>{saveTrace.push(entry);if(saveTrace.length>16)saveTrace.shift();marker.dataset.gsbSaveTrace=JSON.stringify(saveTrace);},onState:value=>stable.saveState(value),readVersion,readSaved:async id=>{
      const mime=await reader.read(id);return {matches:mime.draftId===id,version:mime.messageId};
     }});
    };
    if(globalThis.GsbMaterialSend)materialCapability.then(()=>{if(disposed)return;if(materialEnabled)stable.materialMode?.();else if(directMode())stable.directMode?.();else installSaveStatus();});else installSaveStatus();
   }
   registration.acceptSendIntent=async(id,sender,onReady,{blankConfirmed=false}={})=>{
    // Gmail registers the popup before its draft ID becomes readable. Use the
    // popup's normal identity check once it has completed, never its first read.
    let timer;
    try{await Promise.race([preferenceTask,new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('SEND_HANDOFF_TIMEOUT')),25000);})]);}
    finally{clearTimeout(timer);}
    if(!preferenceReady||preferenceId!==id)throw Error('SEND_HANDOFF_ID_MISMATCH');
    await refreshAvailability();
    if(disposed||!guard()||sender&&preferredSender!==sender)throw Error('SEND_HANDOFF_NOT_READY');
    onReady?.();return openReview({displayCaptured:true,blankConfirmed});
   };
   registration.saveForwardIntent=async(id,sender,onReady,forward)=>{
    await session?.ready;
    const sameDraft=()=>view.isForward?.()&&!view.isInlineReplyForm?.()&&globalThis.GsbRecipientRecovery?.draftKey(view)===id;
    if(!sameDraft())throw Error('SEND_HANDOFF_ID_MISMATCH');
    await refreshAvailability();
    const prefs=await chrome.runtime.sendMessage({type:'PRODUCT_GET_UI_PREFERENCES',profileBinding:GsbProductProfile.profileBinding});
    if(!prefs?.ok||prefs.value?.debugMode!==false||!guard()||!await loadSenders()||!guard()||sender&&preferredSender!==sender)throw Error('SEND_HANDOFF_NOT_READY');
    if(!sameDraft())throw Error('SEND_HANDOFF_ID_MISMATCH');
    deliveryBusy=true;stable.busy(true,{lockMode:true});onReady?.();
    try{await GsbClosedSend.run({view,root,draftId:id,senderId:preferredSender,composeKind:'forward',profileBinding:GsbProductProfile.profileBinding,tracker:closedTracker,undoSendSeconds:prefs.value.undoSendSeconds??5,displayCaptured:true,saveForward:true,forward});}
    finally{deliveryBusy=false;stable?.busy(false);}
   };
   registration.deliveryReleased=id=>{
    if(id!==preferenceId||!recoveryRecord)return;
    recoveryRecord.closed.protection='released';stable.releaseRecovery();
   };
   preferenceTask=restorePreferences();refreshAvailability();const availabilityTimer=setInterval(refreshAvailability,15000);
   const availabilityFocus=()=>refreshAvailability();doc.defaultView.addEventListener('focus',availabilityFocus);
   select.addEventListener('change',()=>{preferencesTouched=true;senderTouched=true;preferredSender=select.value;savePreferences();invalidate();if(bridgeMode)controller.selectSender(select.value);notification.hide();});
   close.addEventListener('click',()=>panel.hidden=true);senderClose.addEventListener('click',hidePanels);
   const nativeBack=doc.createElement('button');nativeBack.type='button';nativeBack.textContent='Gmailの送信に戻す';nativeBack.addEventListener('click',()=>stable.mode(false));panel.append(nativeBack);
   const advanced=doc.createElement('details'),advancedTitle=doc.createElement('summary'),debugLabel=doc.createElement('label'),debug=doc.createElement('input');advancedTitle.textContent='詳細設定';debug.type='checkbox';debugLabel.append(debug,doc.createTextNode('デバッグ表示'));advanced.append(advancedTitle,debugLabel);panel.append(advanced);debug.addEventListener('change',()=>review.setDebug?.(debug.checked));
   const link=doc.createElement('a');link.href=chrome.runtime.getURL('compose.html');link.target='_blank';link.rel='noopener';link.textContent='メールを作成';advanced.append(link);
   const markManualRecipient=event=>{
    if(disposed||!event.isTrusted||composeKind()!=='reply'||!event.target.closest?.(recipientInput+',[role=option][data-name] .afX,.vR .vM'))return;
    directRouteRevision++;directRouteExpected=null;manualRecipients=true;
    setDirectRouteState('pending');invalidate();
    if(event.type==='input'&&!event.target.value?.trim())queueMicrotask(refreshManualRecipients);
   };
   const refreshManualRecipients=()=>{
    if(disposed||!directReply()||!manualRecipients)return;
    setDirectRouteState(committedManualRecipients()?'ready':'blocked');
    if(directRouteState==='ready')notification.hide();
   };
   root.addEventListener('input',markManualRecipient,true);
   root.addEventListener('paste',markManualRecipient,true);
   root.addEventListener('click',event=>{if(event.target.closest?.('[role=option][data-name] .afX,.vR .vM'))markManualRecipient(event);},true);
   view.on('recipientsChanged',()=>{
    if(disposed||!directReply())return;
    if(manualRecipients)refreshManualRecipients();
    else if(directRouteState==='ready'&&!directRecipientsReady()&&bridgeMode)void syncDirectReply();
   });
   view.on('responseTypeChanged',()=>{
    if(disposed)return;
    invalidate();
    if(directMode()&&bridgeMode){
     manualRecipients=false;automaticRoute=null;directRouteExpected=null;
     if(directReply())void syncDirectReply();
     else{directRouteRevision++;setDirectRouteState('ready');}
    }else if(materialEnabled&&bridgeMode)syncReplyRoute();
   });
   const escape=e=>{if(e.key==='Escape')hidePanels();};doc.addEventListener('keydown',escape);
   view.on('destroy',()=>{disposed=true;prefetch?.destroy();saveStatus?.destroy();quoteFold?.destroy();generation++;senderSequence++;availabilitySequence++;clearInterval(availabilityTimer);doc.defaultView.removeEventListener('focus',availabilityFocus);openComposes.delete(registration);liveControls.delete(stable);stable.destroy();doc.removeEventListener('keydown',escape);doc.removeEventListener('pointerdown',outsideMenu,true);doc.defaultView.removeEventListener('resize',positionMenu);doc.defaultView.removeEventListener('scroll',positionMenu,true);panel.remove();senderPanel.remove();notification.remove();});
  });
 }).catch(()=>{const notification=GsbNotices.create({className:'gsb-cancel-notice'});notification.box.dataset.gsbSdkLoadFailed='true';notification.show(location.pathname.endsWith('/popout')?'この独立ウィンドウは現在のInboxSDKでは未対応です。元のGmailへ戻してGMBを利用してください。':'Gmail連携を起動できません。拡張の単独フォームを利用してください。',{kind:'error'});});
})();
