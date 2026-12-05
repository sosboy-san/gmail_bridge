'use strict';
let state=null;
let candidate=null;
let lanCandidate=null;
let showWebFallback=false;
let localSetupLogin=false;
let wizardStep=null;
let finishing=false;
let navigating=false;
const $=selector=>document.querySelector(selector);
$('#local-password-form').addEventListener('submit',async event=>{
 event.preventDefault();const f=event.currentTarget,b=f.querySelector('button');b.disabled=true;
 try{await api('password',{current:f.elements.current.value,new:f.elements.next.value});f.reset();$('#message').textContent='ローカル管理パスワードを変更しました。次回のIPアドレスからのログインで使います。';}
 catch(e){f.reset();$('#message').textContent=e.message==='LOCAL_LOGIN_INVALID'?'現在のパスワードを確認してください。':'パスワードを変更できませんでした。12文字以上で入力してください。';}finally{b.disabled=false;}
});
const messages={SETUP_TLS_NOT_VERIFIED:'証明書を確認できません。取得中なら少し待って再確認してください。ドメインの接続先と、選んだ取得方法の条件を確認してください。',SETUP_DNS_CREDENTIAL_REQUIRED:'この名前のDuckDNSトークンを入力して保存してください。',SETUP_DNS_TOKEN_INVALID:'DuckDNSからコピーした36文字のトークンを確認してください。',SETUP_DNS_UPDATE_FAILED:'DuckDNSが更新を受け付けませんでした。登録した名前とトークンを確認してください。',SETUP_DNS_UNAVAILABLE:'DuckDNSに接続できません。通信を確認してから保存してください。',GMAIL_DRIVE_AUTHORIZATION_REQUIRED:'添付の退避に必要なGoogle Driveの権限がありません。Gmail登録画面で必要な権限を確認して接続し直してください。',SETUP_RECEIVE_INITIALIZATION_REQUIRED:'外部メールの画面で取り込み範囲を選び、受信の初期設定を完了してください。',SETUP_NEW_INSTALLATION_NOT_CONFIRMED:'先に新規導入の選択と確認を完了してください。',SETUP_CHECK_NOT_CONNECTED:'この工程の接続確認はまだ利用できません。設定は保持されています。',SETUP_HTTPS_REQUIRED:'HTTPSの管理画面へ移動してから続けてください。',SETUP_HTTPS_NOT_VERIFIED:'先にHTTPSの接続を確認してください。',SETUP_IDENTITY_REQUIRED:'先に本人登録とログインの確認を完了してください。',SETUP_LOGIN_REQUIRED:'ログインして再開してください。',SETUP_NORMAL_START_NOT_READY:'通常運用の準備を確認できません。初期設定は保持されています。',SETUP_STEPS_INCOMPLETE:'まだ確認が完了していない工程があります。',SETUP_REVISION_CONFLICT:'別の画面で設定が変わりました。状態を読み直してから操作してください。'};
Object.assign(messages,{
 SETUP_INITIAL_LOGIN_CLOSED:'ログイン方法が変わりました。ページを再読み込みしてください。',
 SETUP_LOGIN_THROTTLED:'少し時間を置いてから、もう一度ログインしてください。',
 SETUP_FLOW_ALREADY_SELECTED:'設定の確定が始まっています。現在の手順から続けてください。',
 SETUP_LEGACY_TOKEN_UNAVAILABLE:'V1のtoken.jsonを読み込めません。/configのマウントとファイルを確認してください。',
 SETUP_LEGACY_NOT_FOUND:'V1の受信設定が見つかりません。旧configを読み取り専用でマウントし、内容を確認してください。',
 SETUP_LEGACY_STOP_REQUIRED:'V1を停止し、停止を確認してから続けてください。',
 V1_STATE_COPY_REQUIRED:'V1の data/state.db が見つかりません。停止後のV1の設定フォルダーを確認してください。',
 V1_STATE_COPY_INVALID:'V1の受信記録を読み込めません。停止後のデータベースを確認してください。',
 V1_STATE_RECORD_REVIEW_REQUIRED:'V1に取り込み結果を確定できない記録があります。V1の記録を確認してから続けてください。',
 V1_RECEIVE_START_ALREADY_SAVED:'V1移行の受信開始位置はすでに保存されています。保存済みの選択で続けてください。',
 GOOGLE_SCOPE_MISMATCH:'V1の認可に必要な権限が足りません。Web用OAuthで認可し直せます。',
 GOOGLE_CONFIRMATION_EXPIRED:'Gmailの確認の有効期限が切れました。「導入方法を選び直す」からGmailをもう一度確認してください。',
 SETUP_GMAIL_ALREADY_REGISTERED:'統合先Gmailはすでに登録済みです。',
 SETUP_GOOGLE_WEB_CLIENT_REQUIRED:'Google Cloudで「ウェブ アプリケーション」として作成したcredentials.jsonを選んでください。',
 SETUP_GOOGLE_DESKTOP_CLIENT_REQUIRED:'Google Cloudで「デスクトップ アプリ」として作成したJSONを選んでください。',
 SETUP_GOOGLE_CLIENT_CALLBACK_INVALID:'JSONの戻り先URLを確認してください。画面に表示されたURLをGoogle Cloudに登録し、JSONをもう一度取得してください。',
 LOCAL_LAN_ONLY:'GMBサーバーのLAN内IPで初期設定画面を開いてください。',
 SETUP_GOOGLE_EXTENSION_REQUIRED:'GMBのChrome拡張機能が見つかりません。拡張機能を入れ、このページを開き直してください。',
 SETUP_GOOGLE_AUTH_BUSY:'別のGoogle認可画面が開いています。その画面を完了するか閉じてからやり直してください。',
 GOOGLE_ATTEMPT_INVALID:'認可の有効期限が切れたか、別のブラウザーで開きました。元のブラウザーで認可ツールをダウンロードし直してください。',
 GOOGLE_CONSENT_NOT_COMPLETED:'Googleでの許可が完了しませんでした。再開する場合は認可ツールをダウンロードし直してください。',
 LOCAL_PASSWORD_TOO_SHORT:'管理用パスワードを12文字以上で入力してください。',
 LOCAL_PASSWORD_MISMATCH:'2つの欄に同じパスワードを入力してください。',
 LOCAL_LOGIN_INVALID:'ユーザー名とパスワードを確認してください。',
 LOCAL_LOGIN_THROTTLED:'少し時間を置いてから、ユーザー名とパスワードを確認してください。',
});
async function api(path,body){const r=await fetch('/v1/setup/'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const data=await r.json();if(!r.ok)throw new Error(data.error||'SETUP_REQUEST_FAILED');return data;}
function renderFlow(){
 const flow=state.setup_flow;
 const lan=state.setup_access==='lan';
 const guided=location.protocol==='http:'&&!state.choices.https&&state.setup_access!=='https';
 const ready=state.secrets_registered||Boolean(state.lan_candidate_mailbox);
 if(wizardStep===null)wizardStep=!flow?1:!lan?2:ready?4:3;
 if(guided&&wizardStep===4&&!ready)wizardStep=3;
 const select=guided&&wizardStep===2;
 $('#lan-steps').hidden=!guided;
 [...$('#lan-steps ol').children].forEach((step,index)=>{
  if(index===wizardStep-1)step.setAttribute('aria-current','step');
  else step.removeAttribute('aria-current');
 });
 $('#setup-flow').hidden=guided?wizardStep!==1:Boolean(flow);
 $('#setup-steps').hidden=guided?wizardStep===1:!flow;
 $('#wizard-actions').hidden=!guided&&Boolean(flow);
 $('#setup-back').disabled=finishing||navigating||!guided||wizardStep===1||(wizardStep<=3&&state.setup_flow_change_available===false);
 $('#setup-next').textContent=guided&&wizardStep===4?'完了':'次へ';
 $('#setup-next').disabled=finishing||navigating||(guided&&wizardStep===3&&!ready&&!lanCandidate?.confirmation_id);
 $('#setup-progress').hidden=guided;
 $('#setup-access').hidden=!select;
 $('#lan-google').hidden=!lan||wizardStep!==3;
 $('#lan-review').hidden=!lan||wizardStep!==4||!ready;
 $('#secure-setup').hidden=guided||!flow;
 if(!flow)return;
 if(lan){
  const v1=flow==='v1';
  const available=Boolean(state.lan_web_callback);
  const configuring=!v1&&!ready&&!lanCandidate?.confirmation_id;
  $('#lan-v1-token').hidden=!v1||ready||Boolean(lanCandidate?.confirmation_id);
  $('#lan-web-setup').hidden=!available||!configuring;
  $('#lan-web-redirect').value=state.lan_web_callback||'';
  $('#lan-web-client-state').textContent=state.lan_web_client_saved?'Web用OAuthのJSONを読み込み済みです。':'';
  $('#lan-web-authorize').disabled=!state.lan_web_client_saved;
  $('#lan-desktop-fallback').hidden=!configuring;
  $('#setup-progress').textContent=ready
   ?'LAN内IPで使う ／ 次の工程：'+(state.setup_local_login?'利用開始':'管理用パスワード')
   :'LAN内IPで使う ／ 次の工程：統合先Gmail';
  $('#lan-client-form').hidden=ready||v1;
  $('#lan-confirmation').hidden=ready||!lanCandidate?.confirmation_id;
  $('#lan-mailbox').textContent=lanCandidate?.mailbox||'';
  $('#lan-google-state').textContent=state.lan_candidate_mailbox?'選択したGmail：'+state.lan_candidate_mailbox:
   ready?'登録済みのGmail：'+(state.verified.google?.mailbox||'確認済み'):'';
  $('#lan-change-gmail').hidden=!ready||state.setup_flow_change_available!==true;
  $('#review-flow').textContent=v1?'V1から引き継ぐ':'新しく始める';
  $('#review-origin').textContent=location.origin;
  $('#review-gmail').textContent=state.lan_candidate_mailbox||state.verified.google?.mailbox||'';
  $('#lan-v1-receive').hidden=!v1;
  $('#lan-v1-receive').disabled=!v1;
  $('#lan-finish-password').hidden=state.setup_local_login;
  for(const input of document.querySelectorAll('#lan-finish-password input'))input.disabled=state.setup_local_login;
  return;
 }
 const steps=[['https','接続先・HTTPS'],['pocket','本人登録'],['google','統合先Gmail'],['migration','受信設定']];
 const next=steps.find(([key])=>!Object.hasOwn(state.verified,key));
 $('#setup-progress').textContent=(flow==='v1'?'V1から引き継ぐ':'新しく始める')+' ／ 次の工程：'+(next?.[1]||'利用開始');
 const legacy=state.connections?.legacy;
 const secure=location.protocol==='https:'&&Boolean(state.verified.pocket);
 const v1=flow==='v1';
 $('#v1-token-section').hidden=!v1;
 $('#v1-token-status').textContent=state.verified.google?'引き継いだGmail：'+state.verified.google.mailbox:
   'V1の設定フォルダーを /config に読み取り専用でマウントしてください。認可を確認し、見つかったGmailを表示します。';
 $('#v1-token-check').disabled=!secure||Boolean(state.verified.google)||Boolean(state.secrets_registered);
 $('#v1-token-confirmation').hidden=!candidate?.confirmation_id;
 $('#v1-token-mailbox').textContent=candidate?.mailbox||'';
 $('#web-oauth-section').hidden=v1&&!showWebFallback&&state.choices.google?.mode!=='new';
 const migration=$('[data-choice="migration"]');
 migration.elements.mode.value=v1?'existing':'new';
 $('#https-v1-receive').hidden=!v1;
 $('#https-v1-receive').disabled=!v1;
 $('#migration-detected').textContent=v1
   ?(legacy?.valid?'旧サービスの受信設定を確認しました。受信を再開する位置を選んでください。':'V1の受信設定を確認できません。/configのマウントと内容を確認してください。')
   :'管理画面で追加した外部メール設定を使います。';
}
async function restoreCandidate(){
 if(state?.setup_flow==='v1'&&state.verified.pocket&&location.protocol==='https:'){
  try{candidate=await api('v1-token');renderFlow();}catch{}
 }
}
async function resumeLan(){
 if(state?.setup_access!=='lan'||state.secrets_registered||state.lan_candidate_mailbox)return;
 if(location.hash.startsWith('#desktop=')){
  const params=Object.fromEntries(new URLSearchParams(location.hash.slice(9)));
  history.replaceState(null,'',location.pathname+location.search);
  await run(async()=>{lanCandidate=await api('lan/callback',params);renderFlow();},'Gmailを確認しました。アドレスを確認して登録してください。');
 }else{
  try{lanCandidate=await api('lan/pending');renderFlow();}catch{}
 }
}
function render(value){state=value;$('#login').hidden=true;$('#wizard').hidden=false;for(const s of document.querySelectorAll('[data-step]'))s.dataset.confirmed=String(Object.hasOwn(value.verified,s.dataset.step));for(const form of document.querySelectorAll('[data-choice]')){const choice=value.choices[form.dataset.choice];if(choice){form.elements.mode.value=choice.mode;for(const key of ['origin','issuer','certificate'])if(form.elements[key])form.elements[key].value=choice[key]||(key==='certificate'?'private_ca':'');}}
$('#google-callback').value=value.callbacks.google||'';$('#client-state').textContent=value.secrets_registered?'クライアント情報：登録済み（値は表示しません）':'クライアント情報：未登録';$('#gmail-state').textContent=value.verified.google?'本人確認済み：'+value.verified.google.mailbox:'Gmail本人確認：未完了';const origin=value.choices.https?.origin;$('#secure-link').hidden=!origin||location.protocol==='https:';if(origin){$('#secure-link').href=origin+'/setup/';$('#secure-link').textContent='HTTPSの初期設定に進む';}for(const b of document.querySelectorAll('[data-verify],#client-form button,#finish'))b.disabled=location.protocol!=='https:'&&b.dataset.verify!=='https';renderFlow();registrationLink();connectedControls();identityFields();protectInputs();certificateFields();}
async function run(action,success='操作結果を保存しました。確認できた工程から続けられます。'){try{const result=await action();if(result?.revision!==undefined)render(result);$('#message').textContent=result?.loginMessage||success;}catch(e){
 if(e.message==='SETUP_REVISION_CONFLICT'){
  try{render(await api('status'));}catch{}
 }
 if(['SETUP_DNS_CREDENTIAL_REQUIRED','SETUP_DNS_TOKEN_INVALID','SETUP_DNS_UPDATE_FAILED'].includes(e.message))$('#duckdns-guide input').focus();
 $('#message').textContent=messages[e.message]||'確認できませんでした。設定を保持しています。詳細：'+e.message;
}}
function connectedControls(){const connected=state?.connections?.gateway===true;for(const section of document.querySelectorAll('[data-connected-only]'))section.hidden=!connected;for(const button of document.querySelectorAll('.secure-action'))button.disabled=location.protocol!=='https:';if(connected){const ready=state?.connections?.receive_initialization===true;for(const e of document.querySelectorAll('[data-mail-connected]'))e.hidden=!ready;for(const e of document.querySelectorAll('[data-mail-offline]'))e.hidden=ready;for(const p of document.querySelectorAll('[data-step="pocket"] p,[data-step="google"] p'))if(p.textContent.includes('連携先と権限の自動登録は準備段階')||p.textContent.includes('認可開始ボタンの接続は未実装'))p.hidden=true;}}
function changePrompt(show){
 $('#setup-password-change').hidden=!show;
 for(const field of document.querySelectorAll('#setup-password-change input'))field.required=show;
 $('#setup-login-button').textContent=show?'パスワードを変更':'ログイン';
}
async function loadLoginMethod(){
 const method=await api('login-method');
 $('#login-form').hidden=Boolean(method.pocket);
 $('#resume').hidden=!method.pocket;
 if(method.pocket){
  $('#message').textContent='登録済みの管理者アカウントで初期設定を再開します。';
  return;
 }
 if(!method.local){
  $('#message').textContent='初期パスワードでログインしてください。';
  return;
 }
 localSetupLogin=true;
 $('#setup-username-field').hidden=false;
 $('#setup-username').required=true;
 $('#setup-username').value=method.username;
 $('#setup-password-label').textContent='パスワード';
 $('#setup-login-help').textContent=method.initial
  ?'初回はユーザー名 '+method.username+'、パスワード admin でログインし、管理用パスワードを変更します。'
  :'設定した管理用パスワードでログインします。';
 $('#message').textContent=location.protocol==='https:'
  ?'LANで設定したユーザー名と管理用パスワードで、初期設定を続けてください。'
  :'ユーザー名とパスワードを入力してください。';
}
$('#login-form').addEventListener('submit',event=>{
 event.preventDefault();
 run(async()=>{
  const body={password:$('#password').value};
  if(localSetupLogin)body.username=$('#setup-username').value;
  if(!$('#setup-password-change').hidden){
   body.new_password=$('#setup-new-password').value;
   if(body.new_password!==$('#setup-new-repeat').value)throw new Error('LOCAL_PASSWORD_MISMATCH');
  }
  let result;
  try{result=await api('login',body);}catch(error){
   if(error.message!=='LOCAL_PASSWORD_CHANGE_REQUIRED')throw error;
   changePrompt(true);
   $('#setup-new-password').focus();
   return {loginMessage:'新しい管理用パスワードを設定してください。'};
  }
  $('#password').value='';
  if(result.login_required){
   $('#setup-new-password').value='';
   $('#setup-new-repeat').value='';
   changePrompt(false);
   $('#setup-login-help').textContent='設定した管理用パスワードでログインします。';
   $('#password').focus();
   return {loginMessage:'パスワードを変更しました。新しいパスワードでログインしてください。'};
  }
  render(await api('status'));
 }).then(resumeLan);
});
function resumePocket(){
 return run(async()=>{
  const resumed=await api('resume',{});
  if(resumed.authorization_url){
   location.assign(resumed.authorization_url);
   return {loginMessage:'Pocket IDに移動しています。'};
  }
  if(resumed.login_required){
   $('#resume-unlinked').hidden=false;
   return {loginMessage:'先にPocket IDでパスキー認証を行ってください。'};
  }
  render(await api('status'));
  await restoreCandidate();
 });
}
$('#resume').addEventListener('click',()=>resumePocket());
for(const form of document.querySelectorAll('[data-choice]'))form.addEventListener('submit',event=>{
 event.preventDefault();
 const button=form.querySelector('button[type="submit"],button:not([type])');
 if(button?.disabled)return;
 if(button)button.disabled=true;
 run(async()=>{
  if(!state)throw new Error('SETUP_LOGIN_REQUIRED');
  const value={};
  for(const key of ['origin','issuer'])if(form.elements[key])value[key]=form.elements[key].value.trim();
  const section=form.dataset.choice,mode=form.elements.mode.value;
  if(section==='https'&&mode==='new')value.certificate=form.elements.certificate.value;
  if(section==='migration'&&mode==='existing'){
   value.legacy_receive=form.elements.legacy_receive.value;
   value.legacy_stopped=form.elements.legacy_stopped.checked;
  }
  const body={section,mode,value,revision:state.revision};
  if(value.certificate==='public_duckdns'){
   const token=form.elements.duckdns_token;
   if(token.value.trim())body.duckdns_token=token.value.trim();
   token.value='';
   $('#message').textContent='DuckDNSと接続先を確認しています。';
  }
  const result=await api('choice',body);
  return section==='migration'?api('verify',{section:'migration',revision:result.revision}):result;
 }).finally(()=>{if(button)button.disabled=false;});
});
for(const button of document.querySelectorAll('[data-verify]'))button.addEventListener('click',()=>run(()=>api('verify',{section:button.dataset.verify,revision:state.revision})));
$('#copy-callback').addEventListener('click',()=>run(async()=>{if(!$('#google-callback').value)throw new Error('SETUP_CHOICE_REQUIRED');await navigator.clipboard.writeText($('#google-callback').value);},'Google Cloudに登録するURLをコピーしました。'));
$('#copy-pocket-callback').addEventListener('click',()=>run(async()=>{if(!$('#pocket-callback').value)throw new Error('SETUP_CHOICE_REQUIRED');await navigator.clipboard.writeText($('#pocket-callback').value);},'Pocket IDに登録するURLをコピーしました。'));
function clearGmailChoice(){
 lanCandidate=null;
 $('#lan-finish-form').reset();
}
function showStep(step){
 wizardStep=step;
 if(step===1)$('input[name="setup-flow"][value="'+(state.setup_flow||'new')+'"]').checked=true;
 if(step===2)$('input[name="setup-access"][value="'+(state.setup_access||'lan')+'"]').checked=true;
 showChangeNotes();
 renderFlow();
 const panel=['#setup-flow','#setup-access','#lan-google','#lan-review'][step-1];
 const heading=$(panel+' h2');
 if(!$(panel).hidden){heading.tabIndex=-1;heading.focus();}
}
function showChangeNotes(){
 const hasGmail=Boolean(state.lan_candidate_mailbox||lanCandidate?.confirmation_id);
 $('#flow-change-note').hidden=!hasGmail||$('input[name="setup-flow"]:checked').value===state.setup_flow;
 $('#access-change-note').hidden=!hasGmail||$('input[name="setup-access"]:checked').value===state.setup_access;
}
for(const field of document.querySelectorAll('input[name="setup-flow"],input[name="setup-access"]')){
 field.addEventListener('change',showChangeNotes);
}
$('#setup-back').addEventListener('click',()=>showStep(wizardStep-1));
$('#setup-next').addEventListener('click',()=>{
 if(navigating||finishing)return;
 if(wizardStep===4){$('#lan-finish-form').requestSubmit();return;}
 navigating=true;renderFlow();
 run(async()=>{
  if(wizardStep===1||!state.setup_flow){
   const flow=$('input[name="setup-flow"]:checked').value;
   if(flow!==state.setup_flow){
    const result=await api('flow',{flow,revision:state.revision});
    clearGmailChoice();render(result);
   }
   showStep(2);
  }else if(wizardStep===2){
   const access=$('input[name="setup-access"]:checked').value;
   if(access!==state.setup_access){
    const result=await api('lan/access',{access,revision:state.revision});
    clearGmailChoice();render(result);
   }
   showStep(3);
  }else if(wizardStep===3){
   if(lanCandidate?.confirmation_id&&!state.lan_candidate_mailbox){
    const result=await api('lan/confirm',{confirmation_id:lanCandidate.confirmation_id,confirmed:true});
    lanCandidate=null;render(result);
   }
   showStep(4);
  }
 },'').finally(()=>{navigating=false;renderFlow();});
});
$('#lan-change-gmail').addEventListener('click',()=>run(async()=>{
 const result=await api('flow',{flow:state.setup_flow,revision:state.revision,restart:true});
 clearGmailChoice();
 return result;
},'Gmailを選び直せます。'));
$('#lan-client-form').addEventListener('submit',event=>{
 event.preventDefault();
 run(async()=>{
  const input=$('#lan-client-file');let client;
  try{
   const file=input.files[0];
   if(!file||file.size>32768)throw new Error('SETUP_GOOGLE_DESKTOP_CLIENT_REQUIRED');
   try{client=JSON.parse(await file.text());}catch{throw new Error('SETUP_GOOGLE_DESKTOP_CLIENT_REQUIRED');}
   if(!client||Object.keys(client).length!==1||!Object.hasOwn(client,'installed'))throw new Error('SETUP_GOOGLE_DESKTOP_CLIENT_REQUIRED');
  }finally{input.value='';}
  const result=await api('lan/start',{client,revision:state.revision});
  const url=URL.createObjectURL(new Blob([result.helper_source],{type:'application/octet-stream'}));
  const link=document.createElement('a');link.href=url;link.download='gmail-bridge-setup-google.py';link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
 },'認可ツールをダウンロードしました。PCでこのファイルを開き、同じブラウザーでGoogleの認可を続けてください。');
});
$('#lan-web-copy').addEventListener('click',()=>run(async()=>{
 if(navigator.clipboard?.writeText){
  try{await navigator.clipboard.writeText(state.lan_web_callback);return;}
  catch{}
 }
 const input=$('#lan-web-redirect');
 input.focus();input.select();
 if(document.execCommand?.('copy'))return;
 return {loginMessage:'戻り先URLを選択しました。Ctrl+Cでコピーしてください。'};
},'戻り先URLをコピーしました。'));
$('#lan-web-client-form').addEventListener('submit',event=>{
 event.preventDefault();
 run(async()=>{
  const input=$('#lan-web-client-file');
  let client;
  try{
   const file=input.files[0];
   if(!file||file.size>32768)throw new Error('SETUP_GOOGLE_WEB_CLIENT_REQUIRED');
   try{client=JSON.parse(await file.text());}catch{throw new Error('SETUP_GOOGLE_WEB_CLIENT_REQUIRED');}
  }finally{input.value='';}
  return api('lan/web-client',{client,revision:state.revision});
 },'JSONを読み込みました。「Googleで許可する」を押してください。');
});
function extensionMessage(body){
 return new Promise((resolve,reject)=>{
  const runtime=globalThis.chrome?.runtime;
  if(!runtime?.sendMessage){reject(new Error('SETUP_GOOGLE_EXTENSION_REQUIRED'));return;}
  runtime.sendMessage(state.lan_extension_id,body,result=>{
   if(runtime.lastError||!result){reject(new Error('SETUP_GOOGLE_EXTENSION_REQUIRED'));return;}
   if(result.error){reject(new Error(result.error));return;}
   resolve(result);
  });
 });
}
$('#lan-web-authorize').addEventListener('click',event=>{
 const button=event.currentTarget;
 button.disabled=true;
 run(async()=>{
  const extension=await extensionMessage({type:'GMB_SETUP_AVAILABLE'});
  if(extension.callback!==state.lan_web_callback)throw new Error('SETUP_GOOGLE_EXTENSION_REQUIRED');
  $('#message').textContent='Googleの画面で、登録するGmailを選んで許可してください。';
  const attempt=await api('lan/web-start',{revision:state.revision});
  const reply=await extensionMessage({type:'GMB_SETUP_GOOGLE',url:attempt.authorization_url});
  lanCandidate=await api('lan/web-callback',{query:reply.query});
  renderFlow();
 },'アドレスを確認して「次へ」を押してください。')
 .finally(()=>{button.disabled=!state.lan_web_client_saved;});
});
$('#lan-v1-check').addEventListener('click',()=>run(async()=>{
 lanCandidate=await api('lan/v1-token',{revision:state.revision});
 renderFlow();
},'引き継ぐGmailを確認してください。'));
$('#lan-finish-form').addEventListener('submit',event=>{
 event.preventDefault();const form=event.currentTarget;
 if(finishing)return;
 finishing=true;renderFlow();
 run(async()=>{
  const body={revision:state.revision};
  if(state.setup_flow==='v1'){
   body.legacy_receive=form.elements.legacy_receive.value;
   body.legacy_stopped=form.elements.legacy_stopped.checked;
  }
  if(!state.setup_local_login){
   body.password=form.elements.password.value;
   if(body.password!==form.elements.repeat.value)throw new Error('LOCAL_PASSWORD_MISMATCH');
  }
  const result=await api('lan/finish',body);
  form.reset();
  if(result.mode==='normal')location.assign('/manage/');
  return result;
 }).finally(()=>{finishing=false;renderFlow();});
});
$('#v1-token-fallback').addEventListener('click',()=>{showWebFallback=true;renderFlow();});
$('#v1-token-check').addEventListener('click',()=>run(async()=>{
 try{candidate=await api('v1-token',{revision:state.revision});}
 finally{render(await api('status'));}
},'V1の認可を確認しました。表示されたGmailを確認して引き継いでください。'));
$('#v1-token-confirm').addEventListener('click',()=>run(async()=>{
 const result=await api('v1-token/confirm',{confirmation_id:candidate.confirmation_id,confirmed:true});
 candidate=null;
 return result;
}));
$('#client-form').addEventListener('submit',event=>{
 event.preventDefault();
 run(async()=>{
  const input=$('#client-json-file');
  let client;
  try{
   if(location.protocol!=='https:'||!state?.verified.https)throw new Error('SETUP_HTTPS_REQUIRED');
   if(!state.owner_registered||!state.verified.pocket)throw new Error('SETUP_IDENTITY_REQUIRED');
   const file=input.files[0];
   if(!file||file.size>32768)throw new Error('SETUP_GOOGLE_WEB_CLIENT_REQUIRED');
   try{client=JSON.parse(await file.text());}catch{throw new Error('SETUP_GOOGLE_WEB_CLIENT_REQUIRED');}
   if(!client||Object.keys(client).length!==1||!Object.hasOwn(client,'web'))throw new Error('SETUP_GOOGLE_WEB_CLIENT_REQUIRED');
  }finally{input.value='';}
  if(state.choices.google?.mode!=='new'){
   render(await api('choice',{section:'google',mode:'new',value:{},revision:state.revision}));
  }
  return api('google-client',{client,revision:state.revision});
 });
});
$('#finish').addEventListener('click',()=>run(async()=>{const result=await api('finish',{revision:state.revision});if(result.mode==='normal')location.assign('/manage/');return result;}));
const registrationLink=()=>{const link=$('#pocket-register');link.hidden=location.protocol!=='https:'||state?.choices.pocket?.mode!=='new'||state?.owner_registered;};
const identityFields=()=>{const form=$('[data-choice="pocket"]');const bundled=form.elements.mode.value==='new';form.elements.issuer.readOnly=bundled;if(bundled&&state?.choices.https?.origin)form.elements.issuer.value=state.choices.https.origin;$('#pocket-callback').value=state?.callbacks.management||'';const existing=$('[data-existing-identity]');existing.hidden=!state?.connections?.pocket||state?.choices.pocket?.mode!=='existing';};
$('[data-choice="pocket"] select').addEventListener('change',identityFields);
$('#identity-client-form').addEventListener('submit',event=>{event.preventDefault();run(async()=>{const form=event.currentTarget;if(location.protocol!=='https:'||!state?.verified.https){form.elements.client_secret.value='';throw new Error('SETUP_HTTPS_REQUIRED');}const value=Object.fromEntries(new FormData(form));form.elements.client_secret.value='';await api('identity-client',value);return api('status');});});
$('#identity-login').addEventListener('click',()=>run(async()=>{const result=await api('identity/login',{});location.assign(result.authorization_url);}));
api('status').then(async value=>{
 render(value);
 await restoreCandidate();
 $('#message').textContent=location.protocol==='http:'&&value.setup_access!=='https'&&!value.choices.https?''
  :value.setup_flow?'保存した工程から再開できます。':'新しく始めるか、V1から引き継ぐかを選んでください。';
 await resumeLan();
}).catch(async()=>{
 if(location.protocol==='https:'){
  try{await loadLoginMethod();}catch{$('#message').textContent='ログイン方法を確認できません。ページを再読み込みしてください。';}
  return;
 }
 try{
  const result=await api('resume-url');
  if(result.url){
   $('#resume-https').href=result.url;
   $('#resume-https').hidden=false;
   $('#login-form').hidden=true;
   $('#message').textContent='HTTPSの管理画面から、保存した工程を再開できます。';
  }else await loadLoginMethod();
 }catch{$('#message').textContent='ログイン方法を確認できません。ページを再読み込みしてください。';}
});
const protectInputs=()=>{const secure=location.protocol==='https:'&&Boolean(state?.verified.https);for(const input of document.querySelectorAll('#identity-client-form input,#identity-client-form button'))input.disabled=!secure;for(const input of document.querySelectorAll('#client-form input,#client-form textarea,#client-form button'))input.disabled=!secure||!state?.owner_registered||!state?.verified.pocket;};
protectInputs();

const certificateFields=()=>{
 const form=$('[data-choice="https"]');
 form.elements.certificate.disabled=form.elements.mode.value!=='new';
 const duckdns=form.elements.mode.value==='new'&&form.elements.certificate.value==='public_duckdns';
 $('#duckdns-guide').hidden=!duckdns;
 form.elements.duckdns_token.disabled=!duckdns;
 if(!duckdns)form.elements.duckdns_token.value='';
 const choice=state?.choices.https;
 const existing=choice?.mode==='existing';
 const privateCA=choice?.mode==='new'&&(choice.certificate||'private_ca')==='private_ca';
 $('[data-private-certificate]').hidden=!state?.connections?.gateway||!(existing||privateCA);
 $('#gateway-certificate-help').textContent=existing
  ?'既存のHTTPSで転送先の証明書を検証する場合は、このCA証明書をリバースプロキシへ登録します。'
  :'このCA証明書を、GMBの管理画面を開く端末に信頼する証明書として登録してください。';
};
for(const select of document.querySelectorAll('[data-choice="https"] select'))select.addEventListener('change',certificateFields);certificateFields();


