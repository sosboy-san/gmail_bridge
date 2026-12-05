'use strict';
// Only the existing management API is used. No credential values or tokens are stored.
const $ = id => document.getElementById(id);
const modeNames = {receive_only:'受信のみ',send_only:'送信のみ',both:'受信と送信'};
const pages = {
  home:['ホーム','受信・送信とGmailの接続状態を確認できます。'],
  gmail:['Gmail設定','Gmailとの接続を管理します。'],
  accounts:['外部メール設定','Gmailとの接続を確認した後、必要な受信・送信機能を追加します。'],
  notifications:['通知','新しいメールや、対応が必要なエラーのお知らせを設定します。'],
  maintenance:['保守','バックアップ・復元とログイン設定を管理します。'],
  debug:['デバッグ','調査用の内部情報を確認します。'],
  delivery:['確認が必要なメール','メールごとの状態と、次にできる操作を確認します。']
};
let senderControl=null,senderControlBusy=false;
let receiverControl=null,receiverControlBusy=false,receiverMonitor=null;
let sendReview={available:false,items:[]},sendReviewBusy=false;
let reviewTarget=null,reviewRead=0;
const reviewFragment=/^delivery\/([0-9a-f]{32})$/;
let loginReviewTarget=null;
if(!location.hash)try{loginReviewTarget=sessionStorage.getItem('gsb-review-after-login');sessionStorage.removeItem('gsb-review-after-login');}catch{}
let debugMode=false;
let localManagement=false;
let loginLocked=true;
let base=null,busy=false,dirty=false,activePage='accounts',wizardStep=1,wizardFocus=null,saveUncertain=false,applyUncertain=false;
let googleConnection={available:false,accounts:{}};
let mailConnection={available:false};
let googleClientState={available:false},googleClientDirty=false,googleClientBusy=false,googleClientUncertain=false;
let receiveInitialization={available:false};
const applyReasons={APPLY_PENDING:'設定を保存しました。送信サービスが次の安全な処理区切りで反映します。',CONSUMER_NOT_CONNECTED:'送受信サービスの設定連携が未構成です。配備設定の確認が必要です。',NETWORK_CONFIGURATION_REQUIRED:'このメールサーバーには現在接続できません。サーバー名を確認するか、サーバーのネットワーク設定を確認してください。技術的な情報は「保守」の「診断」で確認できます。',RECEIVER_STATE_REBIND_REQUIRED:'受信サーバーまたはGmailの変更には受信記録との対応確認が必要です。既存のUID・既読記録はそのままです。',GMAIL_REAUTHORIZATION_REQUIRED:'選択した機能のGoogle権限が不足しているか期限切れです。「Gmailアカウント」で接続状態を確認してください。',REFERENCE_UNAVAILABLE:'パスワードまたは認可情報の保護保存を確認できません。',APPLY_FAILED:'設定の反映を確認できません。'};
applyReasons.SETUP_GOOGLE_CLIENT_BINDING_REQUIRED='Google認可情報と登録クライアントの対応を確認できません。Gmailの接続状態と設定の反映状況を確認してください。';
let otherEdits=false,notificationDirty=false,notificationState=null,notificationOtherDirty=false; 
function showLogin(session){
  if(Object.hasOwn(session,'local'))localManagement=session.local===true;
  const authenticated=!!session.authenticated,locked=session.available&&!authenticated;
  loginLocked=locked;
  if(!authenticated)setDebugMode(false);
  if(locked){renderReceiverMonitor({available:false});renderSendControl({available:false});renderReceiveControl({available:false});}
  $('management-login').disabled=!session.available;$('management-login').hidden=authenticated||session.local===true;
  $('local-login-fields').hidden=authenticated||session.local!==true||session.local_enabled===false;
  $('management-logout').hidden=!authenticated;$('login-session').hidden=!authenticated;if(!authenticated)$('login-session').open=false;
  $('login-session-label').textContent=session.demo?'模擬ログイン中':localManagement?'ローカルアカウントでログイン中':'Pocket IDでログイン中';
  $('login-panel').hidden=authenticated;$('login-panel').open=true;
  $('login-state').textContent=session.local?(session.local_enabled===false?'ローカルログインはOFFです。HTTPSの管理画面を開いてください。':'GMBのユーザー名とパスワードでログインしてください。'):session.available?'Pocket IDでログインしてください。':'この環境ではログイン機能が未構成です。';
  $('login-summary').textContent='ログイン';
  $('settings').hidden=locked||!base;document.querySelector('nav').hidden=locked;
  renderPageHeading();
}
function firstLocalPassword(show){
  $('local-login-first-change').hidden=!show;
  $('local-login-new-password').disabled=!show;
  $('local-login-new-password').required=show;
  $('local-login-submit').textContent=show?'パスワードを変更':'ログイン';
}
$('local-login-fields').addEventListener('submit',async event=>{
 event.preventDefault();
 const username=$('local-login-username').value,password=$('local-login-password'),newPassword=$('local-login-new-password');
 const body={username,password:password.value,...(!newPassword.disabled?{new_password:newPassword.value}:{})};
 const submit=$('local-login-submit');if(submit.disabled)return;
 submit.disabled=true;password.value=newPassword.value='';
 try{
   const result=await fetch('/v1/local/login',{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',body:JSON.stringify(body)});
   const data=await result.json();
   if(data.error==='LOCAL_PASSWORD_CHANGE_REQUIRED'){
     firstLocalPassword(true);
     $('login-state').textContent='初回ログインです。現在のパスワードを入力し直し、新しいパスワードを設定してください。';
     password.focus();return;
   }
   if(data.error==='LOCAL_LOGIN_DISABLED'){showLogin({local:true,available:true,local_enabled:false});return;}
   if(!result.ok)throw Error(data.error==='LOCAL_PASSWORD_TOO_SHORT'?'新しいパスワードは12文字以上にしてください。':'ユーザー名とパスワードを確認してください。繰り返し失敗した場合は、しばらく待ってください。');
   if(data.login_required){
     firstLocalPassword(false);
     $('login-state').textContent='パスワードを変更しました。新しいパスワードでログインしてください。';
     password.focus();return;
   }
   location.reload();
 }catch(e){message(e.message,true);}
 finally{submit.disabled=false;}
});
async function managementLogin(){
  if((dirty||googleClientDirty)&&!confirm('Google認可や外部メール設定の未保存入力を破棄し、管理者ログインへ進みますか？'))return;
  try{const result=await api('session/login',{}),target=new URL(result.authorization_url,location.href);
    if(result.demo?target.origin!==location.origin||target.pathname!=='/auth/manage/demo':target.protocol!=='https:'||target.pathname!=='/authorize'||target.username||target.password)throw new Error('Pocket IDの接続先を確認できませんでした。');
    if(reviewTarget)try{sessionStorage.setItem('gsb-review-after-login','delivery/'+reviewTarget);}catch{}
    dirty=false;location.assign(target.href);
  }catch(e){message(e.message+' ログインを自動で繰り返しません。',true);}
}
let messageTimer, pendingSaveRevision;
function clearMessage(){clearTimeout(messageTimer);pendingSaveRevision=null;showResult($('notice'),'');}
function showResult(result,text,error=false){
  result.textContent=text;result.hidden=!text;result.classList.toggle('error',error);
  const needsRefresh=error&&text.includes('状態を更新');
  let retry=result.nextElementSibling?.matches('[data-refresh-result]')?result.nextElementSibling:null;
  if(needsRefresh&&!retry){
    retry=document.createElement('button');retry.type='button';retry.className='secondary';retry.dataset.refreshResult='';
    retry.textContent='状態を更新';retry.addEventListener('click',()=>{if(!busy)void refresh(true);});
    result.after(retry);
  }
  if(retry)retry.hidden=!needsRefresh||loginLocked;
}
function message(text,error=false){
  clearMessage();showResult($('notice'),text,error);
  if(!error&&text==='状態を更新しました。')messageTimer=setTimeout(clearMessage,4000);
}
function actionResult(container){
  let result=container.querySelector(':scope > .action-result');
  if(!result){result=paragraph(container,'','notice action-result');result.hidden=true;result.setAttribute('role','status');}
  return result;
}
function canonical(value){if(Array.isArray(value))return value.map(canonical);if(value&&typeof value==='object')return Object.fromEntries(Object.keys(value).sort().map(key=>[key,canonical(value[key])]));return value;}
function renderPageHeading(){
  $('page-title').textContent=loginLocked?'管理画面にログイン':pages[activePage][0];
  $('page-description').textContent=loginLocked?'':pages[activePage][1];
  $('page-description').hidden=loginLocked||['home','gmail','accounts','maintenance'].includes(activePage);
}
function navigate(page,focus=false){
  const target=reviewFragment.exec(page)?.[1]||null;
  if(target!==reviewTarget){reviewTarget=target;reviewRead++;$('send-review-items').replaceChildren();}
  $('all-send-reviews').hidden=!reviewTarget;
  if(target)page='delivery';
  page=page==='home'?'accounts':page==='advanced'?'maintenance':page;activePage=page==='debug'&&!debugMode?'maintenance':Object.hasOwn(pages,page)?page:'accounts';
  document.querySelectorAll('[data-panel]').forEach(el=>{el.hidden=el.dataset.panel!==activePage;});
  document.querySelectorAll('[data-nav]').forEach(el=>{if(el.dataset.nav===activePage)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');});
  renderPageHeading();
  if(focus&&!loginLocked)clearMessage();
  if(activePage==='accounts'&&base)syncGmailChoices();
  if(activePage==='notifications'&&base&&!notificationState)loadNotifications();
  if(activePage==='delivery'&&base)refreshSendReview();
  document.querySelector('footer').hidden=true;
  if(focus)$('page-title').focus();
  if(location.origin!=='null')history.replaceState(null,'','#'+activePage+(reviewTarget?'/'+reviewTarget:''));
  if(activePage==='maintenance'&&base)return globalThis.GsbMaintenance?.load();
}
function setDebugMode(enabled){
  debugMode=enabled===true;$('debug-mode').checked=debugMode;
  document.querySelector('[data-nav=debug]').hidden=!debugMode;
  if(!debugMode&&activePage==='debug')navigate('maintenance',true);
  renderDebugInfo();
}
function renderDebugInfo(){
  $('debug-accounts').replaceChildren();$('debug-services').textContent='';
  if(!debugMode)return;
  for(const [id,a]of Object.entries(base?.settings?.mail_accounts||{})){
    const section=document.createElement('section'),title=document.createElement('h3');title.textContent=a.address;section.append(title);
    paragraph(section,'アカウントID：'+id);
    if(a.smtp)paragraph(section,'SMTP資格情報の参照ID：'+a.smtp.credential_ref);
    if(a.receive){paragraph(section,'受信設定の参照：'+a.receive.authority+' / '+a.receive.profile_ref);if(a.receive.imap)paragraph(section,'IMAP資格情報の参照ID：'+a.receive.imap.credential_ref);}
    $('debug-accounts').append(section);
  }
  for(const [id,g]of Object.entries(base?.settings?.gmail_accounts||{}))paragraph($('debug-accounts'),'Gmail ID：'+id+' ／ '+g.mailbox+' ／ 認可の参照ID：'+g.authorization_ref);
  const safe=v=>Object.fromEntries(['available','enabled','phase','error','reason','epoch','ready','code','supervisor_available','sender_connected'].filter(k=>v?.[k]!==undefined).map(k=>[k,v[k]]));
  $('debug-services').textContent=JSON.stringify({send:safe(senderControl),receive:safe(receiverControl),monitor:safe(receiverMonitor)},null,2);
}
$('debug-mode').addEventListener('change',()=>setDebugMode($('debug-mode').checked));
$('debug-exit').addEventListener('click',()=>setDebugMode(false));
const reviewReasons={UNKNOWN:'送信完了を確認できませんでした。送り直す前に「送信状況を確認」を押してください。',FAILED:'送信できませんでした。原因を解消して再試行するか、下書きに戻せます。',PENDING:'送信前の確認で止まっています。下書きに戻すと、内容を編集してから送信できます。',HISTORY_PENDING:'SMTPサーバーはメールを受け付けました。Gmailに送信履歴を保存しています。',ENDED_DELETE_UNKNOWN:'作成メールを破棄できたか確認できません。状態を再確認するか、Gmailで下書きの有無を確認してください。',ENDED_DRAFT_CHANGED:'元のメールが編集されているため、破棄していません。Gmailで内容を確認してください。',ENDED_DELETE_INTENT:'作成メールの破棄を確認しています。繰り返さず、状態を再確認してください。'};
function renderSendReview(value){
  sendReview=value;$('send-review-items').replaceChildren();
  for(const box of $('accounts').querySelectorAll(':scope > fieldset')){const button=box.querySelector('[data-feature-review]');if(button)button.hidden=!accountNeedsReview(base?.settings?.mail_accounts?.[box.dataset.id]);}
  const items=value.items||[],count=value.total??items.length;
  document.querySelector('[data-nav=delivery]').hidden=!reviewTarget&&(!value.available||!count);
  $('open-send-review').hidden=!value.available||(!reviewTarget&&!count);
  if(!value.available){paragraph($('send-review-items'),'確認待ちメールの情報を取得できません。状態を更新してください。');return;}
  if(!count)paragraph($('send-review-items'),reviewTarget?'この送信依頼に確認待ちの処理はありません。':'対応が必要なメールはありません。');
  for(const item of items){
    const card=document.createElement('section');card.className='card review-card';
    const header=document.createElement('div');header.className='review-heading';
    const title=document.createElement('h2');title.textContent=item.subject;header.append(title);
    const status=document.createElement('span');status.className='review-status';
    status.textContent=item.eml&&item.state==='UNKNOWN'?'送信失敗':item.issue==='HISTORY_REVIEW'?'送信完了・履歴は確認待ち':({UNKNOWN:'送信結果が不明',FAILED:'送信できませんでした',HISTORY_PENDING:'送信済み・履歴を確認中',COMPLETED:'送信済み・後処理の確認'})[item.state]||'確認待ち';header.append(status);card.append(header);
    const facts=document.createElement('dl');facts.className='review-facts';
    for(const [label,value]of [['送信元',item.address],['宛先',item.to.join('、')]]){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=label;dd.textContent=value;facts.append(dt,dd);}card.append(facts);
    const issueText={SMTP_CONNECT_FAILED:'送信サーバーに接続できず、メールは送信していません。送信設定を確認し、依頼を下書きに戻してから再送できます。',SMTP_AUTH_FAILED:'送信元の認証に失敗し、メールは送信していません。アカウントをOFFにして編集し、パスワードと接続を確認してください。',SMTP_RECIPIENT_REJECTED:'宛先が拒否され、メールは送信していません。下書きに戻して宛先を直してください。',SMTP_MESSAGE_TOO_LARGE:'送信サーバーの容量上限を超えています。下書きに戻し、添付を減らすかDriveリンクに差し替えてください。',SMTP_REJECTED:'送信サーバーがメールを拒否しました。下書きに戻して内容や容量を確認してください。',HISTORY_PREPARATION_FAILED:'Gmailの履歴保存先を確認できず、送信前に停止しました。Gmailの接続を確認してから、下書きに戻して再送できます。'};
    const reason=document.createElement('p');reason.className='review-reason';reason.textContent=item.eml&&item.state==='UNKNOWN'?'メールサーバーの受付を確認できませんでした。Gmailの下書きは残っています。':item.issue==='HISTORY_REVIEW'?'メールは送信サーバーに受け付けられました。GMBがGmailの送信済みを照合しています。「状態を再確認」で表示を更新するか、Gmailの送信済みを開いて確認できます。':(['CHECK_REQUESTED','CHECKING'].includes(item.sent_copy_state)?'送信元の送信済みを確認中です。結果をお待ちください。':reviewReasons[item.source_state]||issueText[item.issue]||reviewReasons[item.state]||(item.state==='COMPLETED'?'送信は完了しています。Gmailで元のメールを確認し、確認を終了してください。':'このメールの処理状況を確認してください。'));card.append(reason);
    const tools=document.createElement('div');tools.className='review-tools';card.append(tools);
    const check=document.createElement('button');check.type='button';check.className='secondary';check.textContent=item.state==='UNKNOWN'?'送信状況を確認':'状態を再確認';check.disabled=sendReviewBusy;check.addEventListener('click',()=>reviewAction(item,'check'));tools.append(check);
    const actions=document.createElement('div');actions.className='review-resolution';
    if(['SMTP_CONNECT_FAILED','SMTP_AUTH_FAILED','HISTORY_PREPARATION_FAILED'].includes(item.issue)){const settings=document.createElement('button');settings.type='button';settings.textContent=item.issue==='HISTORY_PREPARATION_FAILED'?'Gmail設定を確認':'送信設定を確認';settings.addEventListener('click',()=>{navigate(item.issue==='HISTORY_PREPARATION_FAILED'?'gmail':'accounts',true);if(item.issue!=='HISTORY_PREPARATION_FAILED')for(const box of $('accounts').querySelectorAll(':scope > fieldset'))if(box.querySelector('[data-key=address]').value===item.address){box.querySelector('[data-feature=send]').open=true;box.scrollIntoView?.({block:'center'});}});tools.append(settings);}
    const gmail=document.createElement('a');gmail.className='review-gmail';gmail.textContent=item.state==='HISTORY_PENDING'?'Gmailの送信済みを確認 ↗':'Gmailでメールを確認 ↗';gmail.href=item.gmail_url;gmail.target='_blank';gmail.rel='noopener';tools.append(gmail);
    if(item.can_waive_history){
      const finish=document.createElement('button');finish.type='button';finish.className='secondary';
      finish.textContent='履歴なしで完了';finish.disabled=sendReviewBusy;
      finish.addEventListener('click',()=>reviewAction(item,'waive_history'));tools.append(finish);
    }
    if(item.can_end){
      const copy=document.createElement('div'),label=document.createElement('h3'),choices=document.createElement('div');
      const ended=item.source_state.startsWith('ENDED_'),sent=item.state==='COMPLETED';
      label.textContent=ended||sent?'確認を終える':'下書きからの対応';copy.append(label);
      paragraph(copy,ended?'この依頼を確認待ちの一覧から外します。':sent?'この依頼の確認を終了し、Gmailに残っているメールは保持します。':Number.isSafeInteger(item.retry_generation)?'再試行すると同じメールをもう一度送ります。下書きに戻すと、今回の依頼を終了して編集できます。':'下書きに戻すと、今回の依頼を終了して編集できます。');
      choices.className='review-tools';actions.append(copy,choices);
      const choice=(caption,action,primary=false)=>{
        const button=document.createElement('button');button.type='button';button.className=primary?'review-primary':'secondary';
        button.textContent=caption;button.disabled=sendReviewBusy;button.addEventListener('click',()=>reviewAction(item,action));choices.append(button);
      };
      if(ended||sent)choice('確認を終了','keep',true);
      else{if(Number.isSafeInteger(item.retry_generation))choice('再試行','retry',item.state!=='UNKNOWN');choice('下書きに戻す','keep',item.state==='UNKNOWN');}
      card.append(actions);
    }
    $('send-review-items').append(card);
  }
  if(senderControl)renderSendControl(senderControl);
}
const reviewRoute=()=>reviewTarget?'send-review/'+reviewTarget:'send-review';
async function refreshSendReview(){
  if(sendReviewBusy)return;
  const read=++reviewRead;
  try{const value=await api(reviewRoute());if(read===reviewRead&&!sendReviewBusy)renderSendReview(value);}
  catch{if(read===reviewRead&&!sendReviewBusy)renderSendReview({available:false,items:[]});}
}
let pendingReview=null;
function closeReviewConfirmation(){pendingReview=null;$('review-confirm').hidden=true;document.querySelector('main').inert=false;document.querySelector('.sidebar').inert=false;}
$('review-confirm-cancel').addEventListener('click',closeReviewConfirmation);
$('review-confirm-run').addEventListener('click',()=>{const selected=pendingReview;closeReviewConfirmation();if(selected)reviewAction(selected.item,selected.action,true);});
async function reviewAction(item,action,confirmed=false){
  if(sendReviewBusy)return;
  const waive=action==='waive_history';
  if(action!=='check'&&!confirmed&&(waive||item.state==='UNKNOWN'||item.state==='COMPLETED'||item.source_state.startsWith('ENDED_'))){
    const ending=item.state==='UNKNOWN'?'相手に届いている可能性があります。送信済みのメールは取り消せません。':'';
    const text=waive?'Gmailの送信履歴の確認を終了します。メールは再送されません。':action==='retry'?'同じメールをもう一度送ります。':item.state==='COMPLETED'||item.source_state.startsWith('ENDED_')?'この依頼の確認を終了します。':'この送信依頼を終了します。Gmailの下書きは残ります。';
    pendingReview={item,action};$('review-confirm-message').textContent=item.subject+'\n'+text+(ending?'\n'+ending:'');
    $('review-confirm-run').textContent=waive?'履歴なしで完了':action==='retry'?'再試行':item.state==='COMPLETED'||item.source_state.startsWith('ENDED_')?'確認を終了':'下書きに戻す';$('review-confirm').hidden=false;document.querySelector('main').inert=true;document.querySelector('.sidebar').inert=true;$('review-confirm-cancel').focus();return;
  }
  const target=reviewTarget;let refreshNeeded=false;
  sendReviewBusy=true;renderSendReview(sendReview);
  try{const latest=await api(reviewRoute(),{operation_id:item.operation_id,expected_state:item.state,action,confirmed:true,...(action==='retry'?{generation:item.retry_generation}:{})});
    if(target===reviewTarget)renderSendReview(latest);await refreshSendControl();
    const remaining=latest.items?.find(v=>v.operation_id===item.operation_id);
    if(waive){message('送信履歴の確認を終了しました。');return;}
    if(action==='retry'){message('再試行を受け付けました。');return;}
    if(action==='check'){
      const status=remaining?.sent_copy_state;
      message(remaining?.state==='UNKNOWN'?['CHECK_REQUESTED','CHECKING'].includes(status)?'送信元の送信済みを確認しています。':'送信完了を確認できませんでした。再試行するか、下書きに戻せます。':'最新の状態を確認しました。');
    }else message(remaining?'依頼の終了後に確認が必要な処理があります。下の案内を確認してください。':item.state==='COMPLETED'||item.source_state.startsWith('ENDED_')?'この依頼の確認を終了しました。':'送信依頼を終了しました。Gmailの下書きは残っています。');
  }catch(e){refreshNeeded=true;message(e.message,true);}
  finally{sendReviewBusy=false;if(refreshNeeded||target!==reviewTarget)await refreshSendReview();else renderSendReview(sendReview);}
}
$('open-send-review').addEventListener('click',()=>navigate('delivery',true));
$('all-send-reviews').addEventListener('click',()=>navigate('delivery',true));
const featureOn=(a,role)=>!!a?.[role==='send'?'smtp':'receive']&&(a[role+'_enabled']??a.enabled);
let featureStates={};
function featureStopped(id,role){
 const a=base?.settings?.mail_accounts?.[id];if(!a)return true;if(featureOn(a,role))return false;
 const c=role==='send'?senderControl:receiverControl;
 if(c?.phase==='PROCESSING'||failedConsumers(base).some(([key])=>key===role||key==='api'))return false;
 return base.consumers?.[role]?.applied_revision===base.saved_revision||!!c?.available&&['WAITING','STOPPED','ERROR'].includes(c.phase)&&(c.supervisor_available===true||!c.enabled);
}
function accountStopped(id){return featureStopped(id,'send')&&featureStopped(id,'receive');}
function accountNeedsReview(account){return !!account?.smtp&&sendReview.available&&(sendReview.items||[]).some(item=>item.address?.toLowerCase()===account.address.toLowerCase());}
function serviceStatus(role,control){
 if(!control?.available)return {text:'稼働状態を確認できません。',problem:false};
 const label=role==='send'?'送信':'受信',monitor=role==='receive'?receiverMonitor:null;
 if(control.recovery_pending)return {text:label+'サービスを復帰中です。',problem:false};
 if(control.phase==='ERROR'||control.error||control.recovery_blocked||['ERROR','HELD','STOPPED'].includes(monitor?.code)){
  return {text:label+'サービスは停止中です。'+(control.can_recover?'「復帰」で再開できます。':'管理画面で状態を確認してください。'),problem:true};
 }
 if(!control.enabled||control.phase==='STOPPED')return {text:label+'サービスは停止中です。',problem:true};
 if(role==='send'&&control.ready!==true)return {text:control.reason==='WORKER_STALE'?'送信サービスから応答がありません。':'送信を開始できる状態か確認できません。',problem:true};
 if(role==='send')return {text:control.phase==='PROCESSING'?'送信処理中':'送信できます',problem:false};
 if(['STALE','CYCLE_OVERRUN','BOOT_CHANGED','STATUS_UNAVAILABLE','RETRY_WAIT'].includes(monitor?.code)){
  return {text:monitor.code==='RETRY_WAIT'?'受信できないため再接続を待っています。':'受信チェックが正常に完了していません。',problem:true};
 }
 if(control.phase==='PROCESSING'||monitor?.code==='RUNNING')return {text:'受信をチェック中',problem:false};
 if(['OK','WAITING_INTERVAL'].includes(monitor?.code))return {text:'受信は稼働中',problem:false};
 if(monitor?.code==='WAITING_INITIALIZATION')return {text:'受信の初期設定を確認してください。',problem:true};
 return {text:'受信の稼働状態を確認中',problem:false};
}
function accountEditControls(){
 for(const box of $('accounts').querySelectorAll(':scope > fieldset')){
  const editing=box.dataset.editing==='true',feature=box.dataset.editFeature||'common',a=base?.settings?.mail_accounts?.[box.dataset.id];
  const common=box.querySelector('[data-common]');if(common)common.hidden=!(editing&&feature==='common');
  for(const input of box.querySelectorAll('input:not([type=hidden]),select,textarea,button[data-connection-test]')){
   if(input.dataset.intrinsicDisabled===undefined)input.dataset.intrinsicDisabled=String(input.disabled);
   const role=input.closest('[data-feature]')?.dataset.feature;
   input.disabled=!editing||feature!=='common'&&feature!==role||input.dataset.intrinsicDisabled==='true'||busy;
  }
  const edit=box.querySelector('[data-account-edit]'),cancel=box.querySelector('[data-account-cancel]'),toggle=box.querySelector('[data-account-toggle]'),hint=box.querySelector('[data-edit-hint]');
  edit.hidden=editing;edit.disabled=busy||dirty||saveUncertain||!accountStopped(box.dataset.id);edit.title=accountStopped(box.dataset.id)?'メールアドレスなどの共通設定を編集':'受信・送信をOFFにすると編集できます';
  cancel.hidden=!editing;cancel.disabled=busy;toggle.hidden=true;
  hint.textContent=editing?(box.dataset.new==='true'?'編集中です。保存してから利用する機能をONにできます。':'編集中です。変更は保存ボタンで確定します。'):edit.disabled&&!dirty&&!busy?'共通設定を編集するには、受信と送信をOFFにしてください。':'';hint.hidden=!hint.textContent;
  for(const role of ['send','receive']){
   const sw=box.querySelector(`[data-feature-toggle=${role}]`),ed=box.querySelector(`[data-feature-edit=${role}]`),state=box.querySelector(`[data-feature-status=${role}]`);
   const on=featureOn(a,role),stopped=featureStopped(box.dataset.id,role),configured=!!a?.[role==='send'?'smtp':'receive'];
   const operation=featureStates[box.dataset.id]?.[role],unavailable=operation?.available===false;
   sw.setAttribute('aria-checked',String(on));sw.querySelector('strong').textContent=on?'ON':'OFF';sw.disabled=busy||dirty||saveUncertain||editing||!configured||(!on&&unavailable);
   ed.hidden=editing&&feature===role;ed.disabled=busy||dirty||saveUncertain||!stopped;ed.title=stopped?'設定を編集':'OFFにすると編集できます';
   const c=role==='send'?senderControl:receiverControl;const recover=box.querySelector(`[data-feature-recover=${role}]`);recover.hidden=!c?.can_recover;recover.disabled=busy||dirty;
   const label=role==='send'?'送信':'受信';
   const deferred=base?.consumers?.[role]?.applied_revision!==base?.saved_revision;
   const failed=configured&&failedConsumers(base).some(([key])=>key==='api'||key===role);
   const serviceFault=configured&&c?.available&&(c.recovery_pending||c.phase==='ERROR'||c.can_recover);
   const status=failed?{text:'設定の反映に失敗しました。'+(on?'':'停止を確認できるまで編集できません。'),problem:true}
     :on&&deferred?{text:'ON設定を反映中です。',problem:false}
     :on||serviceFault?serviceStatus(role,c):{text:'',problem:false};
   const stateText=unavailable?'このGMBでは'+label+'サービスを利用できません。':status.text||
     (!configured?'未設定':!stopped?label+'を停止中です。':editing&&feature===role?'停止中・編集中':label+'停止中・編集できます');
   if(state.textContent!==stateText)state.textContent=stateText;
   state.classList.toggle('service-problem',status.problem);state.hidden=!state.textContent;
   const meta=box.querySelector(`[data-feature-check=${role}]`),stamp=featureStates[box.dataset.id]?.[role]?.last_check??(role==='send'?c?.last_check:null);
   if(meta)meta.textContent=(role==='send'?'送信サービスの最終稼働確認：':'受信の最終チェック：')+(typeof stamp==='number'?new Date(stamp*1000).toLocaleString('ja-JP'):'未確認');
   const review=box.querySelector('[data-feature-review]');if(review)review.hidden=!accountNeedsReview(a);
  }
 }
}
function beginAccountEdit(box,feature='common'){
 if(busy||dirty||!(feature==='common'?accountStopped(box.dataset.id):featureStopped(box.dataset.id,feature)))return;
 if([...$('accounts').querySelectorAll(':scope > fieldset')].some(b=>b!==box&&b.dataset.editing==='true')){message('先に編集中の設定を保存するか、キャンセルしてください。',true);return;}
 box.dataset.editing='true';box.dataset.editFeature=feature;
 const existing=base?.settings?.mail_accounts?.[box.dataset.id];
 if(existing&&(feature==='send'&&existing.receive&&!existing.smtp||feature==='receive'&&existing.smtp&&!existing.receive)){
  box.dataset.mode='both';box.querySelector('[data-key=account_mode]').value='both';showAccountFeatures(box);
 }
 const section=box.querySelector(`[data-feature=${feature}]`);if(section)section.open=true;
 accountEditControls();(section?.querySelector('input:not([type=hidden]):not(:disabled)')||box.querySelector('[data-key=address]')).focus();
}
function cancelAccountEdit(box){
 const id=box.dataset.id,marker=document.createComment('account');box.before(marker);box.remove();
 if(base.settings.mail_accounts[id]){accountRow(id,base.settings.mail_accounts[id]);marker.replaceWith($('accounts').lastElementChild);}else marker.remove();
 dirty=notificationDirty||googleClientDirty;otherEdits=false;clearMessage();controls();
}
async function toggleFeature(id,role){
 if(busy||dirty||saveUncertain)return;
 const a=base.settings.mail_accounts[id],enabled=!featureOn(a,role);
 const status=()=>actionResult([...$('accounts').children].find(box=>box.dataset.id===id).querySelector('[data-feature-header='+role+']'));
 let result=status();busy=true;controls();showResult(result,'切り替えを確認しています…');
 try{
   const changed=await api('account-operations',{account_id:id,role,enabled,expected_revision:base.saved_revision});
   render(changed.configuration);featureStates=changed.operations?.accounts||{};result=status();
   await refreshInitializations();await refreshReceiverMonitor();await refreshSendControl();
   if(!loginLocked)showResult(result,'');
 }catch(e){if(e.uncertain)saveUncertain=true;if(loginLocked)message(e.message,true);else showResult(result,e.message,true);}
 finally{busy=false;controls();}
}
let accountRefreshPending=false;
async function refreshAccountStops(){
 if(!base||busy||dirty||accountRefreshPending)return;
 const previous=base;
 accountRefreshPending=true;
 try{
   const [current,operations]=await Promise.all([api('settings'),api('account-operations')]);
   if(base!==previous||busy||dirty)return;
   if(current.saved_revision!==base.saved_revision){
     if(saveUncertain||activePage!=='accounts'||googleClientDirty||$('accounts').querySelector('[data-editing=true]'))return;
     render(current);
   }else{
     base.consumers=current.consumers;
     base.requested_revision=current.requested_revision;
   }
   featureStates=operations.accounts||{};
   renderReflection(base);controls();
   if(pendingSaveRevision===base.saved_revision){
     const state=reflection(base);
     if(state.label==='適用済み')message('設定の反映が完了しました。');
     if(state.label==='失敗')message('設定を保存しましたが、反映に失敗しました。「設定の反映状況」で理由を確認してください。',true);
   }
 }catch{}
 finally{accountRefreshPending=false;}
}
setInterval(refreshAccountStops,3000);
function relevantConsumers(value){
  const mode=value.settings?.operating_mode;
  return Object.entries(value.consumers).filter(([key,v])=>key==='api'||v.applied_revision>0||(key==='send'&&mode!=='receive_only')||(key==='receive'&&mode!=='send_only'));
}
function failedConsumers(value){
  if(!value?.consumers)return [];
  return value.saved_revision===value.requested_revision?relevantConsumers(value).filter(([,v])=>v.error&&v.attempted_revision===value.requested_revision):[];
}
function reflection(value){
  if(!value?.saved_revision)return {label:'未設定',style:'neutral',text:'初期設定から、利用する機能を選んでください。'};
  const relevant=relevantConsumers(value),failed=failedConsumers(value).length>0;
  if(failed)return {label:'失敗',style:'error',text:'設定の反映に失敗しました。前の設定を引き続き使っています。'};
  if(value.requested_revision!==value.saved_revision)return {label:'保存済み',style:'neutral',text:'保存した変更はまだ使われていません。内容を確認して「保存した変更を反映」を押すと、各サービスへ反映を依頼します。'};
  if(relevant.length&&relevant.every(([,v])=>v.applied_revision===value.saved_revision))return {label:'適用済み',style:'',text:'利用する機能の設定が反映されています。サービスの稼働状況とは別の確認です。'};
  return {label:'反映待ち',style:'pending',text:'各サービスの確認を待っています。反映が完了するまでは、前の適用済み設定を保持します。'};
}
function gmailEditingAllowed(){
  if(!hasSavedGmail()||!Object.keys(base?.settings?.mail_accounts||{}).length)return true;
  return [senderControl,receiverControl].every(v=>v?.available&&!v.enabled&&['WAITING','STOPPED'].includes(v.phase)&&!v.error&&!v.recovery_pending&&!v.recovery_blocked);
}
const driveSharingScope='https://www.googleapis.com/auth/drive';
function driveSharingAuthorized(scopes){return Array.isArray(scopes)&&scopes.includes(driveSharingScope);}
function updateGmailGuard(){
  const allowed=gmailEditingAllowed();
  $('google-registration-stop').hidden=allowed;
  $('google-registration-stop').textContent='認可情報を更新するには、外部メール設定ですべての受信・送信をOFFにしてください。別のGmailへ変更する場合は、処理中・要確認の送信依頼も先に完了・終了してください。';
  $('google-client-edit').disabled=!allowed||busy||googleClientBusy||googleClientUncertain;
  for(const input of $('google-client-editor').querySelectorAll('input'))input.disabled=!allowed;
  if(allowed)$('google-client-copy').disabled=!googleClientState.redirect_uri;
  if(!allowed)for(const button of $('google-client-editor').querySelectorAll('button'))button.disabled=true;
  document.querySelectorAll('[data-google-connect]').forEach(b=>{b.disabled=!allowed||busy||googleClientBusy||googleClientUncertain||!(googleConnection.available||googleClientState.available&&(googleClientState.registered||googleClientState.pending));});
  document.querySelectorAll('[data-drive-authorize]').forEach(b=>{b.disabled=busy||googleClientBusy||googleClientUncertain;});
}
function controls(){
  $('settings').hidden=loginLocked||!base;
  $('apply-saved-settings').hidden=!base?.saved_revision||(base.requested_revision===base.saved_revision&&!failedConsumers(base).length);
  $('apply-help').hidden=$('apply-saved-settings').hidden;
  $('apply-saved-settings').disabled=busy||!base?.saved_revision||!mailConnection.available||dirty||saveUncertain||applyUncertain||reflection(base).label==='適用済み';
  $('editor').disabled=busy||!base;$('reload').disabled=busy;
  $('savebar').hidden=!dirty||(notificationDirty&&!notificationOtherDirty);$('save').disabled=busy||!base||saveUncertain;
  $('edit-status').textContent=busy?'設定を確認しています…':saveUncertain?'保存結果の確認が必要です':'変更内容を確認してください';
  $('edit-impact').textContent=saveUncertain?'再保存せず、状態を更新して結果を確認してください。':'保存時に検証し、利用開始に必要な確認まで進めます。受付済みメールの配送先は自動変更しません。';
  $('setup-next').disabled=busy||!base||!document.querySelector('[name=setup-mode]:checked');
  document.querySelectorAll('[data-google-connect]').forEach(button=>{button.disabled=busy||googleClientBusy||googleClientUncertain||!(googleConnection.available||googleClientState.available&&(googleClientState.registered||googleClientState.pending));});
  updateGoogleClientSave();$('google-verified-confirm').disabled=busy||googleClientBusy||googleClientUncertain||
    (googleConnection.verification?.drive_sharing_update===true&&!gmailEditingAllowed());
  $('google-verified-discard').disabled=busy||googleClientBusy||googleClientUncertain;$('google-desktop-download').disabled=busy||googleClientBusy;
  $('google-client-edit').disabled=busy||googleClientBusy||googleClientUncertain;$('google-client-cancel').disabled=googleClientBusy;
  updateGmailGuard();
  if(receiverControl)$('receiver-control-toggle').disabled=receiverControlBusy||!receiverControl.available||(!receiverControl.enabled&&(receiverControl.can_enable===false||dirty||saveUncertain));
  accountEditControls();
  $('add-account').disabled=busy||!base||!hasSavedGmail();
  $('add-account').textContent=hasSavedGmail()?(mailConnection.available?'メールアカウントを追加':'外部メールを準備'):'先にGmailアカウントを登録';
}
function hasSavedGmail(){return Object.keys(base?.settings?.gmail_accounts??{}).length>0;}
function markDirty(){dirty=true;controls();}
function field(parent,label,key,value,type='text'){
  const wrap=document.createElement('label'),input=document.createElement('input');
  wrap.textContent=label;input.type=type;input.dataset.key=key;
  if(type==='checkbox'){input.checked=!!value;input.setAttribute('role','switch');wrap.className='setting-toggle';}else input.value=value??'';
  if(type==='number'){input.min='1';input.max='65535';}
  wrap.append(input);parent.append(wrap);return input;
}
function choice(parent,label,key,options,value){const wrap=document.createElement('label'),select=document.createElement('select');wrap.textContent=label;select.dataset.key=key;for(const [v,name]of options){const o=document.createElement('option');o.value=v;o.textContent=name;select.append(o);}select.value=value??options[0][0];wrap.append(select);parent.append(wrap);return select;}
function passwordField(parent,protocol,id){
  const registered=mailConnection.credentials?.[id]?.[protocol]?.registered===true;
  const input=field(parent,registered?'パスワード（変更するときだけ入力）':'パスワード',protocol+'_password','','password');
  input.autocomplete='new-password';input.placeholder=registered?'登録済み・値は表示しません':'サーバーの保護領域に保存します';
  paragraph(parent,registered?'パスワード登録済み。空欄なら変更しません。':'パスワード未登録。既存の秘密値は読み戻しません。','secret-state');
}
function detail(parent,title){const box=document.createElement('details'),summary=document.createElement('summary');summary.textContent=title;box.append(summary);parent.append(box);return box;}
function paragraph(parent,text,cls='hint'){const p=document.createElement('p');p.className=cls;p.textContent=text;parent.append(p);return p;}
function grid(parent){const el=document.createElement('div');el.className='grid';parent.append(el);return el;}
function featureHeader(box,id,role,label){
 const row=document.createElement('div');row.className='feature-header';row.dataset.featureHeader=role;
 const sw=document.createElement('button');sw.type='button';sw.className='operation-switch';sw.setAttribute('role','switch');sw.setAttribute('aria-label',label);sw.dataset.featureToggle=role;
 sw.innerHTML='<span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span><span>'+label+' <strong>OFF</strong></span>';
 sw.addEventListener('click',()=>toggleFeature(id,role));
 const ed=document.createElement('button');ed.type='button';ed.className='secondary';ed.textContent=label+'設定を編集';ed.setAttribute('aria-label',label+'設定を編集');ed.dataset.featureEdit=role;ed.addEventListener('click',()=>beginAccountEdit(box,role));
 const last=document.createElement('p');last.className='hint feature-check';last.dataset.featureCheck=role;box.append(last);
 if(role==='send'){const review=document.createElement('button');review.type='button';review.className='text-action';review.textContent='⚠ 確認が必要なメール';review.dataset.featureReview='';review.hidden=true;review.onclick=()=>navigate('delivery',true);box.append(review);}
 const status=document.createElement('span');status.className='hint';status.dataset.featureStatus=role;const recover=document.createElement('button');recover.type='button';recover.className='secondary';recover.textContent='↻ 復帰';recover.dataset.featureRecover=role;recover.hidden=true;recover.onclick=async()=>{const c=role==='send'?senderControl:receiverControl;try{await api(role+'-control/recover',{expected_epoch:c.epoch});await refreshReceiverMonitor();await refreshSendControl();}catch(e){message(e.message,true);}};row.append(sw,status,recover,ed);box.insertBefore(row,last);
}
function accountRow(id,a){
  const box=document.createElement('fieldset');box.className='card account';box.dataset.id=id;
  box.dataset.mode=a.setupMode??(a.receive?(a.smtp?'both':'receive_only'):'send_only');
  box.dataset.new=a.isNew?'true':'false';box.dataset.editing=a.isNew?'true':'false';
  const head=document.createElement('div');head.className='account-head';const title=document.createElement('div'),h=document.createElement('h2');
  h.textContent=a.address||'メールアカウントを追加';title.append(h);head.append(title);
  
  const edit=document.createElement('button'),cancel=document.createElement('button'),toggle=document.createElement('button');
  for(const button of [edit,cancel,toggle])button.type='button';edit.textContent='✎ 共通設定';edit.dataset.accountEdit='true';cancel.textContent='編集をキャンセル';cancel.dataset.accountCancel='true';toggle.dataset.accountToggle='true';head.append(toggle,edit,cancel);box.append(head);
  const hint=document.createElement('p');hint.className='hint';hint.dataset.editHint='true';box.append(hint);
  edit.addEventListener('click',()=>beginAccountEdit(box));cancel.addEventListener('click',()=>cancelAccountEdit(box));
  const common=grid(box);common.dataset.common='true';const addressInput=field(common,'メールアドレス','address',a.address);addressInput.placeholder='user@example.com';addressInput.addEventListener('input',()=>{h.textContent=addressInput.value.trim()||'メールアカウントを追加';const label=box.querySelector('[data-key=imap_label_name]');if(label?.dataset.addressDefault==='true')label.value=addressInput.value.trim();});
  const enabled=field(common,'このアカウントを利用する','enabled',a.enabled,'checkbox');enabled.parentElement.hidden=true;
  const modeLabel=document.createElement('label'),mode=document.createElement('select');modeLabel.textContent='このアカウントで使う機能';mode.dataset.key='account_mode';
  for(const [key,name]of Object.entries(modeNames)){const option=document.createElement('option');option.value=key;option.textContent=name;mode.append(option);}mode.value=box.dataset.mode;modeLabel.append(mode);common.append(modeLabel);
  const gid=integratedGmail(base?.settings),target=base?.settings?.gmail_accounts?.[gid];
  paragraph(common,target?'統合先Gmail：'+target.mailbox:'既存の分離構成を保持しています。統合先の移行確認が必要です。');
  const binding=document.createElement('input');binding.type='hidden';binding.dataset.key='gmail_account_id';binding.value=gid;common.append(binding);
  
  featureHeader(box,id,'send','送信');const smtp=detail(box,'送信設定');smtp.dataset.feature='send';
  const sg=grid(smtp);field(sg,'送信サーバー名','host',a.smtp?.host);field(sg,'ポート番号','port',a.smtp?.port??465,'number');field(sg,'ログインするユーザー名','username',a.smtp?.username);
  choice(sg,'通信の保護','tls',[['implicit','SSL/TLS（接続時から暗号化）'],['starttls','STARTTLS（暗号化してから認証）']],a.smtp?.tls);choice(sg,'認証方式','auth',[['password','パスワード認証']],a.smtp?.auth);
  if(mailConnection.available)passwordField(smtp,'smtp',id);
  else paragraph(smtp,'パスワードの登録状態：未確認。サーバーへの接続を確認してください。','secret-state');
  const history=document.createElement('section');smtp.append(history);const historyTitle=document.createElement('h3');historyTitle.textContent='送信履歴';history.append(historyTitle);
  const hg=grid(history);choice(hg,'送信控えを保存する場所','sent_copy',[['gmail_only','統合先Gmailのみ（従来どおり）'],['source_and_gmail','統合先Gmailと送信元サーバー']],a.sent_copy??'gmail_only');paragraph(history,'送信元サーバーにも保存する場合は、このアカウントの受信サーバー設定を使用します。サーバーに同じ送信控えがある場合は重ねて保存しません。');field(hg,'送信履歴の追加ラベル（任意）','label_name',a.history?.label_name??'');paragraph(history,'未指定、またはGmailにラベルがない場合は、通常の送信済みに保存します。');
  featureHeader(box,id,'receive','受信');const receive=detail(box,'受信設定');receive.dataset.feature='receive';const interval=field(receive,'受信チェック間隔（秒）','receive_interval_seconds',a.receive_interval_seconds??60,'number');interval.min='10';interval.max='3600';
  if(mailConnection.available){
    const rg=grid(receive),r=a.receive?.imap;field(rg,'受信サーバー名','imap_host',r?.host);field(rg,'受信ポート番号','imap_port',r?.port??993,'number');
    field(rg,'受信のユーザー名','imap_username',r?.username);choice(rg,'受信の通信保護','imap_tls',[['implicit','SSL/TLS（接続時から暗号化）'],['starttls','STARTTLS（暗号化してから認証）']],r?.tls??'implicit');
    choice(rg,'受信の認証方式','imap_auth',[['password','パスワード認証']],r?.auth);field(rg,'取り込むフォルダー','imap_mailbox',r?.mailbox??'INBOX');passwordField(receive,'imap',id);
    const label=field(rg,'取り込んだメールに付けるGmailラベル','imap_label_name',a.receive?.label_name??a.address);label.dataset.addressDefault=String(!a.receive?.label_name);label.addEventListener('input',()=>{label.dataset.addressDefault='false';});paragraph(receive,'ラベルを空欄にすると、メールアドレスを使います。');
    paragraph(receive,'暗号化なしの接続は使いません。SSL/TLSは通常993番、STARTTLSは通常143番です。サーバー・ユーザー・フォルダー変更は受信記録との対応確認が必要です。');
  }else paragraph(receive,a.receive?'既存の受信設定との対応を保持しています。編集機能は未接続です。':'このアカウントには受信設定がまだありません。受信設定の編集機能は未接続です。');
  bindTransportPort(box,'tls','port',465,587);
  bindTransportPort(box,'imap_tls','imap_port',993,143);
  for(const [protocol,parent] of [['smtp',smtp],['imap',receive]]){
    const button=document.createElement('button');button.type='button';button.textContent=protocol==='smtp'?'送信サーバーの接続を確認':'受信サーバーの接続を確認';
    button.disabled=!mailConnection.connection_test_available;
    button.dataset.connectionTest=protocol;parent.append(button);
    const result=paragraph(parent,'','notice');result.dataset.connectionResult=protocol;result.setAttribute('role','status');result.hidden=true;
    button.addEventListener('click',()=>testMailConnection(id,protocol,button,result));
    const keys=protocol==='smtp'?['host','port','tls','auth','username','smtp_password']:
      ['imap_host','imap_port','imap_tls','imap_auth','imap_username','imap_mailbox','imap_password'];
    parent.addEventListener('input',event=>{
      if(keys.includes(event.target.dataset.key)){result.hidden=true;result.textContent='';}
    });
    paragraph(parent,mailConnection.connection_test_available?'入力中の設定で接続・暗号化・認証だけを確認します。保存は行いません。メールの取り込み・配送は開始しません。':'接続確認は未構成です。サーバー側の接続許可を準備するまで実行できません。');
  }
  const retention=document.createElement('section');receive.append(retention);const retentionTitle=document.createElement('h3');retentionTitle.textContent='取り込み後の処理';retention.append(retentionTitle);
  const oldProfile=base?.settings?.receive_profiles?.[a.receive?.profile_ref],opts=oldProfile?.options?.imap??{};
  const deletion=field(retention,'取り込み成功後に、元サーバーのメールを削除する','delete_after_import',['true','yes','on','1'].includes((opts.delete_after_import??'false').toLowerCase()),'checkbox');
  const days=field(retention,'取り込み成功から削除までの日数','delete_delay_days',opts.delete_delay_days??'7','number');days.min='1';days.max='36500';
  deletion.disabled=!mailConnection.available;days.disabled=!mailConnection.available;
  const syncRetention=()=>{days.parentElement.hidden=!deletion.checked;};deletion.addEventListener('change',syncRetention);syncRetention();
  paragraph(retention,'元サーバーのメールだけが対象です。Gmail側のメールは削除しません。');
  if(mailConnection.available){
    const advanced=document.createElement('details'),summary=document.createElement('summary');
    summary.textContent='GmailとDriveへの取り込み設定';advanced.append(summary);receive.append(advanced);
    const gmail=oldProfile?.options?.gmail??{},drive=oldProfile?.options?.drive??{};
    field(advanced,'通常のラベルを付けられない場合のGmailラベル','fallback_label',gmail.fallback_label??'').maxLength=256;
    field(advanced,'取り込んだメールを迷惑メールにしない','force_not_spam',['true','yes','on','1'].includes((gmail.force_not_spam??'false').toLowerCase()),'checkbox');
    field(advanced,'添付を退避するときのGoogle Driveフォルダー','drive_folder',drive.folder??'').maxLength=256;
    paragraph(advanced,'空欄の項目には標準の名前を使います。Driveへの退避が必要になったときにこのフォルダーを使います。');
  }
  const init=document.createElement('section');init.dataset.initialization=id;init.dataset.feature='receive';receive.append(init);renderInitialization(init,id);
  const secretRef=document.createElement('input');secretRef.type='hidden';secretRef.dataset.key='credential_ref';secretRef.value=a.smtp?.credential_ref||'';box.append(secretRef);
  paragraph(box,'','setting-note').hidden=true;
  mode.addEventListener('change',()=>{box.dataset.mode=mode.value;box.dataset.featureChanged='true';showAccountFeatures(box);});
  showAccountFeatures(box);
  $('accounts').append(box);accountEditControls();
}
function bindTransportPort(box,modeKey,portKey,implicit,starttls){
  const mode=box.querySelector(`[data-key=${modeKey}]`),port=box.querySelector(`[data-key=${portKey}]`);
  if(!mode||!port)return;
  mode.addEventListener('change',()=>{if([implicit,starttls].includes(Number(port.value)))port.value=mode.value==='implicit'?implicit:starttls;});
}
async function testMailConnection(id,protocol,button,result){
  if(busy)return;
  busy=true;controls();
  const show=(text,error=false)=>{
    result.classList.toggle('error',error);
    result.hidden=false;
    result.textContent=text;
  };
  show('接続を確認しています…');
  try{
    const body={account_id:id,protocol,expected_revision:base.saved_revision};
    const box=[...$('accounts').querySelectorAll(':scope > fieldset')].find(b=>b.dataset.id===id);
    if(dirty||box.dataset.new==='true'){
      const prefix=protocol==='imap'?'imap_':'',value=k=>box.querySelector(`[data-key=${prefix+k}]`).value.trim();
      const old=base.settings.mail_accounts[id],prior=protocol==='imap'?old?.receive?.imap:old?.smtp;
      body.server={host:value('host'),port:Number(value('port')),tls:value('tls'),auth:value('auth'),username:value('username'),credential_ref:prior?.credential_ref||'pending',...(protocol==='imap'?{mailbox:value('mailbox')}:{})};
      const password=box.querySelector(`[data-key=${protocol}_password]`).value;if(password)body.password=password;
    }
    const r=await api('mail-settings/test',body);
    const stages={CONNECT:'サーバーへの接続',TLS:'通信の暗号化',AUTHENTICATE:'ログイン認証'};
    if(r.status==='VERIFIED')show('接続確認に成功しました。接続・暗号化・ログイン認証を確認しました。');
    else show('接続確認に失敗しました。'+(stages[r.stage]??'接続')+'を確認できませんでした。',true);
  }catch(e){show('接続確認に失敗しました。'+e.message,true);}
  finally{busy=false;controls();}
}
function renderInitialization(region,id){
  region.replaceChildren();const state=receiveInitialization.accounts?.find(a=>a.id===id);
  const labels={INITIALIZED:'受信の初期設定は完了しています。既存の受信記録はそのまま使います。',NOT_INITIALIZED:'取り込み方を選んでください。',PLANNED:'取り込み方は保存済みです。受信ONで開始します。',QUEUED:'初期設定を受け付けました。受信サービスでの確認を待っています。',COMPLETED:'受信の初期設定が完了しました。受信開始の許可とは別です。',UNKNOWN:'初期設定の結果を確認できません。自動では繰り返しません。',RESULT_UNCONFIRMED:'初期設定の結果を確認してください。処理が継続中か停止したかは未確認で、自動では繰り返しません。',REVIEW_REQUIRED:'既存の初期設定記録を確認してください。作り直しは行いません。',REJECTED:'設定が変わったため初期設定を開始しませんでした。記録を確認してください。'};
  if(state?.initial_policy_fixed&&['NOT_INITIALIZED','PLANNED'].includes(state.state)){
    paragraph(region,state.initial_policy==='v1_continue'?'受信をONにすると、V1の続きから取り込みます。':'これから届くメールだけ取り込みます。受信をONにすると開始します。');return;
  }
  if(state?.error?.startsWith('V1_STATE_')){
    const reason={V1_STATE_UIDVALIDITY_MISMATCH:'メールボックスのUIDVALIDITYがV1の記録と一致しないため、受信を開始していません。',V1_STATE_COPY_REQUIRED:'引き継いだV1の受信記録が見つかりません。',V1_STATE_COPY_INVALID:'引き継いだV1の受信記録を読み込めません。',V1_STATE_RECORD_REVIEW_REQUIRED:'V1に取り込み結果を確定できない記録があります。',V1_STATE_SOURCE_MISMATCH:'外部メールまたは取り込み先GmailがV1の記録と一致しないため、受信を開始していません。'};
    paragraph(region,reason[state.error]??labels.UNKNOWN);return;
  }
  paragraph(region,receiveInitialization.available?(labels[state?.state]??'先にアカウントの受信設定を保存してください。'):'受信の初期設定機能は未接続です。既存の受信記録は変更しません。');
  if(!receiveInitialization.available||!receiveInitialization.worker_connected)return;
  if(state&&!['NOT_INITIALIZED','PLANNED'].includes(state.state))return;
  const section=region.closest('details');if(section&&region.closest('fieldset')?.dataset.editing==='true')section.open=true;
  const wrap=document.createElement('label'),select=document.createElement('select');wrap.textContent='受信ON時に取り込むメール';select.dataset.initPolicy='true';
  for(const[value,label]of [['','取り込み方を選択'],['from_now','これから届くメールだけ'],['all','すでにあるメールもすべて'],['since','指定日以降のメール'],['latest','最新の指定件数']]){const o=document.createElement('option');o.value=value;o.textContent=label;select.append(o);}wrap.append(select);region.append(wrap);
  const dateWrap=document.createElement('label'),date=document.createElement('input');dateWrap.textContent='取り込みの開始日';date.type='date';date.dataset.initDate='true';dateWrap.append(date);region.append(dateWrap);
  const countWrap=document.createElement('label'),count=document.createElement('input');countWrap.textContent='取り込む最新の件数';count.type='number';count.min='1';count.max='1000000';count.dataset.initCount='true';countWrap.append(count);region.append(countWrap);
  const policy=state?.initial_policy;select.value=typeof policy==='string'?policy:policy?.mode||'';date.value=policy?.date||'';count.value=policy?.count||'';
  const sync=()=>{dateWrap.hidden=select.value!=='since';countWrap.hidden=select.value!=='latest';};sync();
  for(const input of [select,date,count])input.addEventListener(input===select?'change':'input',()=>{sync();region.dataset.edited='true';otherEdits=true;markDirty();});
  paragraph(region,'取り込み方を選んで保存し、このアカウントの受信をONにしてください。');
}
async function refreshInitializations(){
  try{receiveInitialization=await api('receive-initialization');}catch{receiveInitialization={available:false};}
  for(const region of document.querySelectorAll('[data-initialization]'))renderInitialization(region,region.dataset.initialization);accountEditControls();
}
function showAccountFeatures(box){
  for(const section of box.querySelectorAll('[data-feature]'))section.hidden=box.dataset.mode!=='both'&&section.dataset.feature!==(box.dataset.mode==='receive_only'?'receive':'send');
  for(const section of box.querySelectorAll('[data-feature-header],[data-feature-check]'))section.hidden=box.dataset.new==='true'&&box.dataset.mode!=='both'&&(section.dataset.featureHeader||section.dataset.featureCheck)!==(box.dataset.mode==='receive_only'?'receive':'send');
  box.querySelector('.setting-note').textContent=box.dataset.mode==='receive_only'?'受信設定の変更は、利用開始後の受信処理に影響します。過去のメールや受信記録を初期化する操作ではありません。':'送信設定や保存先の変更は、反映後の処理に影響します。受付済みメールの配送先を自動で振り替えることはありません。';
  if(box.dataset.new==='true')for(const d of box.querySelectorAll('details[data-feature]'))d.open=!d.hidden;
}
function gmailRow(id,g){
  const box=document.createElement('fieldset');box.className='gmail-account';box.dataset.id=id;
  const registered=!!base?.settings?.gmail_accounts?.[id],evidence=gmailEvidence(id,g);
  const address=document.createElement('input');address.type='hidden';address.dataset.key='mailbox';address.value=g.mailbox||'';box.append(address);
  if(registered){paragraph(box,'接続するGmail','hint');paragraph(box,g.mailbox,'gmail-address');}
  if(registered&&evidence.kind==='reconnect')paragraph(box,'Googleへの再接続が必要です。','card-alert');
  if(registered&&evidence.kind==='unconfirmed')paragraph(box,'Googleの接続状態を確認できません。','hint');
  if(googleConnection.demo)paragraph(box,'模擬本人確認済み（実Google未接続）。実際のGoogle接続は行っていません。','hint');
  if(registered&&googleConnection.account_change_pending){
    paragraph(box,'変更先のGmailを確認しました。「Gmailの変更を反映」で送受信先を切り替えてください。受信は、その後に外部メール設定で開始設定が必要です。','card-alert');
    const apply=document.createElement('button');apply.type='button';apply.textContent='Gmailの変更を反映';apply.disabled=!mailConnection.available;
    apply.addEventListener('click',async()=>{
      if(busy||otherEdits||googleClientDirty||notificationDirty){message('先に編集中の設定を保存するか、キャンセルしてください。',true);return;}
      busy=true;controls();
      try{const result=await api('mail-settings/apply',{revision:base.saved_revision});
        render(result.configuration);googleConnection=await api('google');renderGmailAccounts();
        applicationMessage(result);
      }catch(e){message(e.message+' 結果が不明な場合は繰り返さず、状態を更新してください。',true);}
      finally{busy=false;controls();}
    });box.append(apply);
  }
  const canConnect=googleConnection.available||googleClientState.available&&(googleClientState.registered||googleClientState.pending);
  const action=document.createElement('div');action.className='gmail-connect-action';
  const connect=document.createElement('button');connect.type='button';connect.dataset.googleConnect='true';connect.textContent='Gmailに接続';
  connect.disabled=busy||googleClientBusy||!canConnect;
  if(registered&&!googleClientState.pending){const more=detail(action,'Gmailの接続をやり直す（送受信の停止が必要）');more.append(connect);}else action.append(connect);
  let includeDrive;
  const driveAvailable=googleClientState.client_type==='web'||(!googleClientState.client_type&&googleConnection.drive_sharing_available===true);
  if(driveAvailable){
    includeDrive=document.createElement('input');includeDrive.type='checkbox';
    includeDrive.checked=driveSharingAuthorized(evidence.proof?.scopes);
    const option=document.createElement('label');option.className='check';
    option.append(includeDrive,document.createTextNode('送信前にDriveファイルの共有を確認する'));
    const hint=document.createElement('p');hint.className='hint';
    hint.textContent='Googleで許可する範囲は、このアカウントのDrive全体です。';
    connect.before(option,hint);
  }
  action.hidden=!$('google-client-editor').hidden||!!googleConnection.verification||!['web',undefined].includes(googleClientState.client_type);box.append(action);
  connect.addEventListener('click',()=>startGoogle(box,{driveSharing:includeDrive?.checked===true}));
  if(registered&&!googleConnection.verification){
    const drive=document.createElement('section');
    const title=document.createElement('h3');title.textContent='Driveの共有確認';drive.append(title);
    const authorized=driveSharingAuthorized(evidence.proof?.scopes);
    paragraph(drive,authorized?'許可済み':'未許可');
    if(!authorized){
      paragraph(drive,'許可すると、送信前にメール内のDriveファイルを確認し、必要なときだけ共有方法を選べます。Googleが求める許可は、このアカウントのDrive全体が対象です。','hint');
      if(driveAvailable&&canConnect){
        const authorize=document.createElement('button');authorize.type='button';authorize.dataset.driveAuthorize='true';authorize.textContent='GoogleでDriveへのアクセスを許可';
        authorize.addEventListener('click',()=>startGoogle(box,{driveSharing:true,sameAccount:true}));
        drive.append(authorize);
      }else paragraph(drive,'管理画面で許可するには、Web用のGoogle接続情報が必要です。','hint');
    }
    box.append(drive);
  }
  $('gmails').append(box);
}
function beginGmailRegistration(){
  if(busy||!base)return;navigate('gmail',true);
  const address=$('gmails').querySelector('[data-key=mailbox]');
  if(address?.type!=='hidden')address?.focus();else $('gmails').querySelector('summary,button')?.focus();
}
function clearGoogleClientInput(){
  googleClientFileVersion++;$('google-client-url').hidden=false;
  $('google-client-kind').textContent='';$('google-token-file').value='';$('google-desktop-token').value='';document.querySelector('[name=google-registration-route][value=credentials]').checked=true;$('google-client-file').value='';$('google-client-id').value='';$('google-client-secret').value='';document.querySelector('[name=google-client-method][value=file]').checked=true;$('google-client-url').open=false;$('google-client-copy-status').textContent='';googleClientDirty=false;
}
function updateGoogleClientSave(){
  const route=document.querySelector('[name=google-registration-route]:checked')?.value||'credentials';
  $('google-token-fields').hidden=route!=='token';$('google-credentials-fields').hidden=route!=='credentials';
  $('google-token-verify').disabled=busy||googleClientBusy||googleClientUncertain||!$('google-token-file').files?.length;
  $('google-desktop-verify').disabled=busy||googleClientBusy||googleClientUncertain||!$('google-desktop-token').files?.length;
  const manual=document.querySelector('[name=google-client-method]:checked')?.value==='manual';
  if(manual)$('google-client-url').hidden=false;
  $('google-client-file-fields').hidden=manual;$('google-client-manual-fields').hidden=!manual;
  const ready=manual?!!$('google-client-id').value.trim()&&!!$('google-client-secret').value:!!$('google-client-file').files?.length;
  $('google-client-save').disabled=busy||googleClientBusy||googleClientUncertain||!googleClientState.available||!ready;
}
function renderGoogleClient(){
  const state=googleClientState;
  $('gmails').hidden=!hasSavedGmail()&&!state.registered&&!state.pending;
  $('google-client-state').hidden=hasSavedGmail()&&state.registered&&!state.pending;
  $('google-client-state').textContent=!state.available?'この環境では接続情報の登録機能が未接続です。':state.pending?'Googleへの接続待ち':state.registered?'登録済み':'未登録';
  $('google-client-edit').hidden=!state.available||!(state.registered||state.pending)||googleClientBusy;
  $('google-client-editor').hidden=!state.available||state.registered||state.pending;
  $('google-client-pending').hidden=!state.pending||!!googleConnection.verification;
  $('google-desktop-fields').hidden=state.client_type!=='installed';$('google-client-next').textContent=state.client_type==='installed'?'デスクトップ用の接続情報を受け付けました。':'Googleでアカウントを選択してください。戻ってきたアドレスを確認してから登録します。';
  updateGmailGuard();
  const verified=googleConnection.verification;$('google-verified').hidden=!verified;
  if(verified){
    $('google-client-editor').hidden=true;$('google-client-edit').hidden=true;$('google-verified-mailbox').textContent=verified.mailbox;
    $('google-verified-confirm').textContent=verified.drive_sharing_update?'Driveの許可を保存':verified.account_change?'このGmailへ変更して登録':'このGmailで登録';
    const impact=verified.account_change?'現在の '+verified.previous_mailbox+' から変更します。登録後に変更を反映し、受信開始を設定し直してください。自動では再開しません。':verified.drive_sharing_update?'このGmailにDriveの共有確認を追加します。外部メール設定で送受信を停止してから、許可を保存してください。':'このアカウントで登録します。確認前の設定はまだ変更していません。';
    $('google-verified-impact').textContent=impact+(driveSharingAuthorized(verified.scopes)&&!verified.drive_sharing_update?' Driveの共有確認も有効にします。':'');
  }
  $('google-client-discard').disabled=googleClientBusy||googleClientUncertain;
  $('google-client-redirect').textContent=state.redirect_uri||'';$('google-client-copy').disabled=!state.redirect_uri;document.querySelectorAll('.gmail-connect-action').forEach(n=>{n.hidden=!$('google-client-editor').hidden||!!googleConnection.verification||!['web',undefined].includes(state.client_type);});updateGoogleClientSave();
}
function renderGmailAccounts(){
  const draft=$('gmails').querySelector('[data-key=mailbox]')?.value;
  $('gmails').replaceChildren();const accounts=base?.settings?.gmail_accounts||{};
  for(const [id,g]of Object.entries(accounts))gmailRow(id,g);
  if(!Object.keys(accounts).length)gmailRow('gmail-1',{mailbox:draft||''});
}
async function saveGoogleClient(){
  if(!gmailEditingAllowed())return;
  if(busy||googleClientBusy||googleClientUncertain||$('google-client-save').disabled)return;
  if(otherEdits||notificationDirty){message('先に他の設定の編集を保存するか、状態を更新してください。',true);return;}
  let client;
  try{
    const manual=document.querySelector('[name=google-client-method]:checked').value==='manual';
    if(manual)client={web:{client_id:$('google-client-id').value.trim(),client_secret:$('google-client-secret').value,auth_uri:'https://accounts.google.com/o/oauth2/auth',token_uri:'https://oauth2.googleapis.com/token',redirect_uris:[googleClientState.redirect_uri]}};
    else{const file=$('google-client-file').files[0];if(!file||file.size>65536)throw Error('JSONファイルは64KB以内で選んでください。');try{client=JSON.parse(await file.text());}catch{throw Error('JSONファイルの内容を読み取れません。');}}
    const kind=client?.web?'web':client?.installed?'installed':null,w=kind&&client[kind];
    if(!w||Object.keys(client).length!==1||typeof w.client_id!=='string'||!w.client_id.endsWith('.apps.googleusercontent.com')||typeof w.client_secret!=='string'||!w.client_secret||w.auth_uri!=='https://accounts.google.com/o/oauth2/auth'||w.token_uri!=='https://oauth2.googleapis.com/token')throw Error('Web用またはデスクトップ用のcredentials.jsonを指定してください。');
    if(kind==='web'&&(!Array.isArray(w.redirect_uris)||!w.redirect_uris.includes(googleClientState.redirect_uri)))throw Error('Google側のリダイレクトURLに、この画面の登録URLを追加してください。');
    googleClientBusy=true;updateGoogleClientSave();
    const result=await api('google-client',{revision:googleClientState.revision,client});
    clearGoogleClientInput();googleClientState=result;renderGmailAccounts();renderGoogleClient();
    const button=$('gmails').querySelector('[data-google-connect]');button?.scrollIntoView?.({block:'center'});button?.focus();
    clearMessage();
  }catch(e){googleClientUncertain=!!e.uncertain;message(e.uncertain?'保存結果を確認できません。繰り返さず「状態を更新」で確認してください。':e.message,true);}
  finally{googleClientBusy=false;client=null;$('google-client-secret').value='';controls();$('google-client-discard').disabled=googleClientUncertain;$('google-client-edit').hidden=!googleClientState.available||!(googleClientState.registered||googleClientState.pending);updateGoogleClientSave();}
}
$('google-client-copy').addEventListener('click',async()=>{
  const url=googleClientState.redirect_uri;if(!url)return;
  try{await navigator.clipboard.writeText(url);$('google-client-copy-status').textContent='コピーしました';setTimeout(()=>{$('google-client-copy-status').textContent='';},2000);}
  catch{$('google-client-copy-status').textContent='コピーできませんでした。URLを選択してコピーしてください。';}
});
$('google-client-edit').addEventListener('click',()=>{if(!gmailEditingAllowed())return;$('google-client-editor').hidden=false;$('google-client-edit').hidden=true;document.querySelectorAll('.gmail-connect-action').forEach(n=>{n.hidden=true;});$('google-client-file').focus();});
$('google-client-cancel').addEventListener('click',()=>{clearGoogleClientInput();clearMessage();renderGoogleClient();});
for(const input of $('google-client-settings').querySelectorAll('input'))input.addEventListener(input.type==='file'||input.type==='radio'?'change':'input',()=>{googleClientDirty=!!$('google-client-file').files?.length||!!$('google-client-id').value||!!$('google-client-secret').value;updateGoogleClientSave();});
$('google-client-save').addEventListener('click',saveGoogleClient);
for(const input of [$('google-token-file'),$('google-desktop-token')])input.addEventListener('change',updateGoogleClientSave);
let googleClientFileVersion=0;
$('google-client-file').addEventListener('change',async()=>{
  const version=++googleClientFileVersion,file=$('google-client-file').files?.[0];$('google-client-kind').textContent='';
  $('google-client-url').hidden=false;
  if(!file)return;
  try{if(file.size>65536)throw Error();const value=JSON.parse(await file.text());if(version!==googleClientFileVersion)return;
    $('google-client-url').hidden=!!value.installed;
    $('google-client-kind').textContent=value.web?'Webアプリケーション用：この画面からGoogleで認可します。':value.installed?'デスクトップ用：認可済みのJSONが必要です。ブラウザーで認可する場合はWeb用のファイルを選んでください。':'Web用またはデスクトップ用のcredentials.jsonを選んでください。';
  }catch{if(version===googleClientFileVersion)$('google-client-kind').textContent='読み取れる64KB以内のJSONファイルを選んでください。';}
});
async function verifyGoogleToken(input,route){
  if(!gmailEditingAllowed())return;
  if(busy||googleClientBusy||googleClientUncertain)return;
  if(otherEdits||notificationDirty){message('先に他の設定の編集を保存するか、キャンセルしてください。',true);return;}
  const file=input.files?.[0];if(!file)return;
  googleClientBusy=true;controls();
  let token;
  try{
    if(file.size>65536)throw Error('JSONファイルは64KB以内で選んでください。');
    try{token=JSON.parse(await file.text());}catch{throw Error('JSONファイルの内容を読み取れません。');}
    if(!token?.refresh_token||!token.client_id||!token.client_secret)throw Error('認可済みのtoken.jsonを選んでください。クライアント情報と自動更新用トークンが必要です。');
    const accountId=Object.keys(base.settings?.gmail_accounts||{})[0]||'gmail-1';
    const result=await api('google/token-import',{client_revision:googleClientState.revision,expected_revision:base.saved_revision,account_id:accountId,route,token});
    googleConnection={...googleConnection,verification:result};clearGoogleClientInput();clearMessage();renderGmailAccounts();renderGoogleClient();$('google-verified-confirm').focus();
  }catch(e){googleClientUncertain=!!e.uncertain;message(e.message+(e.uncertain?' 結果を確認できません。再実行せず、状態を更新してください。':''),true);}
  finally{token=null;googleClientBusy=false;controls();}
}
$('google-token-verify').addEventListener('click',()=>verifyGoogleToken($('google-token-file'),'token'));
$('google-desktop-verify').addEventListener('click',()=>verifyGoogleToken($('google-desktop-token'),'credentials'));
$('google-desktop-download').addEventListener('click',async()=>{
  if(busy||googleClientBusy)return;googleClientBusy=true;controls();
  try{const result=await api('google/helper');const url=URL.createObjectURL(new Blob([result.source],{type:'text/x-python;charset=utf-8'}));
    const link=document.createElement('a');link.href=url;link.download='gmail-bridge-google-authorize.py';link.click();setTimeout(()=>URL.revokeObjectURL(url),10000);
  }catch(e){message(e.message,true);}finally{googleClientBusy=false;controls();}
});
for(const [id,action] of [['google-verified-confirm','confirm'],['google-verified-discard','discard']])$(id).addEventListener('click',async()=>{
  const verification=googleConnection.verification;if(!verification||busy||googleClientBusy||googleClientUncertain)return;
  busy=true;controls();
  try{
    await api('google/'+action,{confirmation_id:verification.confirmation_id,...(action==='confirm'?{confirmed:true}:{})});
    googleConnection={...googleConnection,verification:null};clearGoogleClientInput();await refresh(false);
    if(action==='confirm'){
      if(mailConnection.available){const result=await api('mail-settings/apply',{revision:base.saved_revision});render(result.configuration);await refreshInitializations();googleConnection=await api('google');renderGmailAccounts();}
      message(verification.drive_sharing_update
        ?(mailConnection.available?'Driveのアクセス許可を保存し、反映を依頼しました。反映後、外部メール設定で送受信を再開できます。':'Driveのアクセス許可を保存しました。「保存した変更を反映」で適用してください。')
        :'Gmailを登録しました。送信はホームでONにできます。受信は外部メール設定で取り込み方を選んで保存し、ONにしてください。');
    }
  }catch(e){googleClientUncertain=!!e.uncertain;message(e.message+' 結果が不明な場合は再実行せず、状態を更新してください。',true);}
  finally{busy=false;controls();}
});
$('google-client-discard').addEventListener('click',async()=>{
  if(googleClientBusy||googleClientUncertain)return;googleClientBusy=true;
  try{googleClientState=await api('google-client/discard',{revision:googleClientState.revision});clearGoogleClientInput();renderGmailAccounts();renderGoogleClient();}
  catch(e){googleClientUncertain=!!e.uncertain;message(e.message,true);}finally{googleClientBusy=false;renderGoogleClient();controls();}
});
async function startGoogle(box,{driveSharing=false,sameAccount=false}={}){
  if(!sameAccount&&!gmailEditingAllowed())return;
  if(busy||googleClientBusy||!(googleConnection.available||googleClientState.available&&(googleClientState.registered||googleClientState.pending)))return;
  if(googleClientDirty){message('接続情報を保存するか、キャンセルしてください。',true);return;}
  if(otherEdits||$('accounts').querySelector('[data-new=true]')){message('先に外部メールなどの編集を保存するか、状態を更新してください。',true);return;}
  busy=true;controls();
  try{
    const result=await api('google/start',{account_id:box.dataset.id,mode:'auto',
      expected_mailbox:sameAccount?box.querySelector('[data-key=mailbox]').value:'',
      select_account:!sameAccount,expected_revision:base.saved_revision,confirm_account_change:!sameAccount&&hasSavedGmail(),
      ...(driveSharing?{drive_sharing:true}:{})});
    const target=new URL(result.authorization_url,location.href);
    if(result.demo?target.origin!==location.origin||target.pathname!=='/oauth/demo':target.origin!=='https://accounts.google.com'||target.pathname!=='/o/oauth2/v2/auth')throw new Error('Google接続先を確認できませんでした。');
    dirty=false;location.assign(target.href);
  }catch(e){message(e.message+' 自動で再実行しません。状態を更新して確認してください。',true);}
  finally{busy=false;controls();}
}
function integratedGmail(settings){
  if(settings?.integrated_gmail_account_id)return settings.integrated_gmail_account_id;
  // Compatibility display only. Never select one Gmail out of multiple registrations.
  const ids=Object.keys(settings?.gmail_accounts??{});if(ids.length!==1)return '';
  const id=ids[0];
  return Object.values(settings?.mail_accounts??{}).every(a=>(!a.gmail_account_id||a.gmail_account_id===id)&&[a.receive,a.history].every(r=>!r?.gmail_account_id||r.gmail_account_id===id))?id:'';
}
function syncGmailChoices(){} // The integrated Gmail is shared; no per-account selector.
function gmailEvidence(id,g){
  const raw=googleConnection.accounts?.[id];
  const proof=raw?.authorization_verified===true&&raw.mailbox===g.mailbox?raw:null;
  if(!proof)return {proof:null,kind:'unconfirmed',label:'確認情報なし',connection:'この画面では未確認です。接続失敗を示すものではありません。',reconnect:'確認情報がないため判定できません。既存の認証は変更していません。'};
  if(googleConnection.demo)return {proof,kind:'demo',label:'模擬本人確認済み（実Google未接続）',connection:'ローカル模擬確認済み：実Google未接続',reconnect:'実際のGoogle接続は行っていません。'};
  if(proof.access_expired===true&&!proof.refresh_available)return {proof,kind:'reconnect',label:'Googleへの再接続が必要',connection:'保存済みのアクセス許可が期限切れで、更新用情報がありません。',reconnect:'Googleに再接続してください。'};
  return {proof,kind:'confirmed',label:'Googleで本人確認済み',connection:proof.access_expired===true?'登録時の有効期限を過ぎています。自動更新後の現在の接続状態は、この画面では未確認です。':proof.access_expired===false?'Google APIで本人確認済み。保存済みのアクセス許可は有効期限内です。':'Google APIで本人確認済み。現在の有効期限は未確認です。',reconnect:proof.refresh_available?'更新用情報を保存済み':'更新用情報なし（有効期限後はGoogleへの再接続が必要です）'};
}
function gmailOverview(settings){
  const rows=Object.entries(settings?.gmail_accounts??{}).map(([id,g])=>({id,mailbox:g.mailbox,...gmailEvidence(id,g)}));
  const total=kind=>rows.filter(r=>r.kind===kind).length,labels=[];
  if(total('confirmed'))labels.push('本人確認済み '+total('confirmed')+'件');
  if(total('demo'))labels.push('模擬確認 '+total('demo')+'件');
  if(total('unconfirmed'))labels.push('確認情報なし '+total('unconfirmed')+'件');
  if(total('reconnect'))labels.push('再接続が必要 '+total('reconnect')+'件');
  $('google-state').textContent=rows.length?labels.join(' ／ '):'未登録';
  let list=$('google-account-states');
  if(!list){list=document.createElement('div');list.id='google-account-states';$('google-state').after(list);}
  list.replaceChildren();
  for(const row of rows){const line=document.createElement('p');line.className='hint';line.textContent=row.kind==='confirmed'?row.mailbox:row.mailbox+'：'+row.label;list.append(line);}
  $('google-state').hidden=rows.length>0&&rows.every(row=>row.kind==='confirmed');
  $('gmail-settings-link').textContent=total('reconnect')?'Googleへ再接続 →':'Gmail設定 →';
  return rows;
}
function renderReflection(value){
  const state=reflection(value);
  $('configuration-state').textContent=state.label+'：'+state.text;
  $('configuration-settings').hidden=state.label==='適用済み'||!value.saved_revision;
  const names={api:'API',send:'送信サービス',receive:'受信サービス'};
  const reasons=failedConsumers(value).map(([key,v])=>`${names[key]??key}：${applyReasons[v.error]??applyReasons.APPLY_FAILED}`).join(' ／ ');
  $('attention-panel').hidden=!reasons;
  $('attention').textContent=reasons;
  $('reflection-refresh').hidden=state.label!=='失敗';
  for(const role of ['receive','send']){
    const card=$(role+'-configuration'),mode=value.settings?.operating_mode;
    const used=mode==='both'||mode===(role==='send'?'send_only':'receive_only');
    const affected=failedConsumers(value).filter(([key])=>key===role||key==='api');
    card.hidden=!used||!affected.length;
    card.querySelector('p').textContent=affected.map(([,v])=>applyReasons[v.error]??applyReasons.APPLY_FAILED).join(' ');
  }
}
function summary(value){
  renderReflection(value);
  const count=Object.keys(value.settings?.mail_accounts??{}).length;
  const gmailCount=Object.keys(value.settings?.gmail_accounts??{}).length;
  $('first-setup').hidden=gmailCount>0;
  $('gmail-prerequisite').hidden=!!gmailCount&&mailConnection.available;
  $('gmail-prerequisite-text').textContent=gmailCount
    ?'外部メールの設定を開けません。GMBのGoogle接続と、送受信サービスの状態を確認してください。'
    :'最初に「Gmail設定」で、メールのまとめ先にするGmailを登録してください。';
  const mode=value.settings?.operating_mode;
  for(const [role,title]of [['receive','受信'],['send','送信']]){
    const enabled=mode&&(mode==='both'||mode===(role==='send'?'send_only':'receive_only'));
    $(role+'-state').hidden=!!mode;$(role+'-description').hidden=true;
    $(role+'-state').textContent=!mode?'未設定':!enabled?'利用しない設定':'稼働状態は未確認';
    $(role+'-description').textContent=enabled?title+'を利用する設定です。稼働状態を確認しています。':'使い方は外部メール設定で変更できます。';
  }
  gmailOverview(value.settings);
  $('diagnostic').textContent='管理APIから設定を読み取りました。ここで表示する適用状態は、メール配送の成功や稼働状態を示すものではありません。';
}
function render(value){
  otherEdits=false;notificationDirty=false;notificationState=null;notificationOtherDirty=false;
  base=value;featureStates={};renderDebugInfo();dirty=false;saveUncertain=false;applyUncertain=false;$('accounts').replaceChildren();$('gmails').replaceChildren();$('label-summary').replaceChildren();
  const settings=value.settings??{operating_mode:'send_only',mail_accounts:{},gmail_accounts:{},reply_labels:{}};
  $('mode').value=settings.operating_mode;
  for(const [id,a]of Object.entries(settings.mail_accounts))accountRow(id,a);
  if(!Object.keys(settings.mail_accounts).length)paragraph($('accounts'),'メールアカウントはまだありません。「メールアカウントを追加」から始めてください。','empty account-empty');
  for(const [id,g]of Object.entries(settings.gmail_accounts))gmailRow(id,g);
  if(Object.keys(settings.gmail_accounts).length>1)paragraph($('gmails'),'開発時の分離構成（互換表示）です。既存の認可・保存先を保持しています。通常のβ構成は統合先Gmail 1件です。','notice');
  if(!Object.keys(settings.gmail_accounts).length)gmailRow('gmail-1',{});
  renderGoogleClient();
  for(const [,account]of Object.entries(settings.reply_labels)){
    const row=document.createElement('div');row.className='mapping-row';const label=document.createElement('span'),address=document.createElement('strong');
    label.textContent='登録済みラベル（名前未取得）';address.textContent=settings.mail_accounts[account]?.address??'対応先未確認';row.append(label,address);$('label-summary').append(row);
  }
  if(!Object.keys(settings.reply_labels).length)paragraph($('label-summary'),'返信元の提案はまだ設定されていません。');
  $('labels').value=Object.entries(settings.reply_labels).map(([k,v])=>`${k}=${v}`).join('\n');
  $('versions').replaceChildren();for(const [label,n]of [['保存済みの設定版',value.saved_revision],['反映を依頼した版',value.requested_revision]]){
    const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=label;dd.textContent=n||'未設定';$('versions').append(dt,dd);}
  const names={api:'API',send:'送信Worker',receive:'受信Worker'};
  $('consumers').textContent=Object.entries(value.consumers).map(([k,v])=>`${names[k]}：適用済み ${v.applied_revision||'なし'}${v.error?'（反映失敗・旧版を保持）':''}`).join(' ／ ');
  summary(value);controls();
}
function values(box){return Object.fromEntries([...box.querySelectorAll('input[data-key],select[data-key]')].map(i=>[i.dataset.key,i.type==='checkbox'?i.checked:i.type==='number'?Number(i.value):i.value.trim()]));}
function collect(){
  const data=structuredClone(base.settings??{schema_version:1,revision:0,operating_mode:'send_only',mail_accounts:{},gmail_accounts:{},reply_labels:{}});
  data.revision=base.saved_revision+1;data.operating_mode=$('mode').value;
  for(const box of $('gmails').querySelectorAll(':scope > fieldset')){
    const v=values(box),original=base.settings?.gmail_accounts?.[box.dataset.id];
    if(!original)throw new Error('Gmailの本登録にはGoogle OAuthによるアドレスと認可状態の確認が必要です。「Gmailに接続」から登録してください。入力を保持して停止しました。');
    if(v.mailbox!==original.mailbox)throw new Error('Gmailアドレス・認可情報はGoogle接続で確認する必要があります。既存情報は変更せず停止しました。');
    data.gmail_accounts[box.dataset.id]={...original,mailbox:v.mailbox};
  }
  for(const box of $('accounts').querySelectorAll(':scope > fieldset')){const v=values(box),old=data.mail_accounts[box.dataset.id];
    const editFeature=box.dataset.editFeature||'common';
    if(box.dataset.new==='true'&&!mailConnection.available)throw new Error('Gmailとの接続確認と外部メール設定APIの構成が必要です。入力を保持しています。');
    const receiving=box.dataset.mode!=='send_only',sending=box.dataset.mode!=='receive_only';
    const gid=integratedGmail(data);
    if(!gid)throw new Error('メールのまとめ先に使うGmailを確認してください。確認が済むと外部メールを変更できます。');
    v.gmail_account_id=gid;
    if(receiving&&!old?.receive&&!mailConnection.available)throw new Error('このアカウントの受信設定の登録機能は未接続です。入力は保持しています。');
    let receive=receiving?old?.receive:null;
    if(editFeature!=='send'&&receiving&&mailConnection.available&&(!old?.receive||old.receive.imap||v.imap_host)){receive={authority:'managed',profile_ref:old?.receive?.profile_ref??'receiver-'+box.dataset.id,
      imap:{host:v.imap_host,port:v.imap_port,tls:v.imap_tls,auth:v.imap_auth,username:v.imap_username,mailbox:v.imap_mailbox,credential_ref:old?.receive?.imap?.credential_ref??'mail-pending'},
      gmail_account_id:v.gmail_account_id,label_name:v.imap_label_name||v.address};}
    data.mail_accounts[box.dataset.id]={gmail_account_id:v.gmail_account_id,display_name:old?.display_name||v.address,address:v.address,enabled:v.enabled,delivery_revision:old?.delivery_revision??1,sent_copy:(editFeature==='receive'?old?.sent_copy:v.sent_copy)||'gmail_only',receive,
      smtp:editFeature==='receive'?old?.smtp??null:sending?{host:v.host,port:v.port,tls:v.tls,auth:v.auth,username:v.username,credential_ref:v.credential_ref||'mail-pending'}:null,
      history:editFeature==='receive'?old?.history??null:sending?{gmail_account_id:v.gmail_account_id,label_name:v.label_name}:null};
  }
  if(mailConnection.available)for(const box of $('accounts').querySelectorAll(':scope > fieldset')){
    if(box.dataset.editFeature==='send')continue;
    const account=data.mail_accounts[box.dataset.id];if(!account?.receive?.imap)continue;
    const v=values(box),ref=account.receive.profile_ref;
    data.receive_profiles??={};
    data.receive_profiles[ref]??={engine:'gmail_bridge_v1_1_1',oauth_ref:data.gmail_accounts[account.receive.gmail_account_id].authorization_ref,notification_token_ref:null,sender_filters:{},options:{notification:{enabled:'false'}}};
    const p=data.receive_profiles[ref];p.options.imap={...p.options.imap,delete_after_import:String(v.delete_after_import),delete_delay_days:String(v.delete_delay_days)};
    p.options.gmail={...p.options.gmail,force_not_spam:String(v.force_not_spam)};
    if(v.fallback_label)p.options.gmail.fallback_label=v.fallback_label;else delete p.options.gmail.fallback_label;
    if(v.drive_folder)p.options.drive={...p.options.drive,folder:v.drive_folder};else if(p.options.drive)delete p.options.drive.folder;
    if(!Number.isInteger(v.delete_delay_days)||v.delete_delay_days<1||v.delete_delay_days>36500)throw new Error('削除までの日数は1〜36500の整数で入力してください。');
  }
  for(const [id,a]of Object.entries(data.mail_accounts)){const old=base.settings?.mail_accounts?.[id];a.send_enabled=!!a.smtp&&(old?featureOn(old,'send'):false);a.receive_enabled=!!a.receive&&(old?featureOn(old,'receive'):false);const b=[...$('accounts').querySelectorAll(':scope > fieldset')].find(b=>b.dataset.id===id);a.receive_interval_seconds=Number(b?.querySelector('[data-key=receive_interval_seconds]')?.value??old?.receive_interval_seconds??60);a.enabled=a.send_enabled||a.receive_enabled;}data.operation_controls='accounts';
  { // Derive enabled features from external accounts; Gmail registration never chooses a mode.
    const active=Object.values(data.mail_accounts).filter(a=>a.enabled),receiving=active.some(a=>a.receive),sending=active.some(a=>a.smtp);
    if(receiving||sending)data.operating_mode=receiving&&sending?'both':receiving?'receive_only':'send_only';
  }
  const delivery=(d,a)=>JSON.stringify(canonical({address:a.address,smtp:a.smtp,history:a.history,sent_copy:a.sent_copy??'gmail_only',gmail:a.history?d.gmail_accounts[a.history.gmail_account_id]:null}));
  if(base.settings)for(const [id,old]of Object.entries(base.settings.mail_accounts)){
    if(delivery(base.settings,old)!==delivery(data,data.mail_accounts[id]))data.mail_accounts[id].delivery_revision=old.delivery_revision+1;
  }
  data.reply_labels={};for(const line of $('labels').value.split('\n').filter(x=>x.trim())){
    const pair=line.trim().split('=');if(pair.length!==2||!pair[0]||!pair[1]||Object.hasOwn(data.reply_labels,pair[0]))throw new Error('ラベル対応を確認してください。');
    data.reply_labels[pair[0]]=pair[1];
  }
  if(Object.values(data.reply_labels).some(id=>!data.mail_accounts[id]?.smtp))throw new Error('送信を使わないアカウントが返信元に指定されています。外部メール設定の送信・ラベルの対応を確認してください。');
  return data;
}

async function loadNotifications(){
  try{notificationState=await api('notifications');renderNotifications();return true;}
  catch(e){$('notification-settings').textContent=e.message;return false;}
}
function renderNotifications(){
  const root=$('notification-settings');root.replaceChildren();
  if(!notificationState?.available){paragraph(root,'通知設定を読み込めません。状態を更新して再確認してください。');return;}
  if(!notificationState.accounts.length){paragraph(root,'受信アカウントの登録・移行後に、通知先を設定できます。');return;}
  for(const a of notificationState.accounts){
    const box=document.createElement('fieldset');box.dataset.notificationAccount=a.id;box.className='card';
    const legend=document.createElement('legend');legend.className='sr-only';legend.textContent=a.address;box.append(legend);root.append(box);
    const heading=document.createElement('div');heading.className='notification-heading';box.append(heading);
    const title=document.createElement('h2');title.textContent=a.address;heading.append(title);
    const n=a.notification;
    const notifyInput=field(heading,'通知','enabled',n.enabled==='true','checkbox');
    const notifyState=document.createElement('strong');notifyState.textContent=notifyInput.checked?'ON':'OFF';notifyInput.before(notifyState);
    const g=grid(box),mailEnabled=n.notify_mail!=='false',errorEnabled=n.notify_errors!=='false';
    const eventModes=[['both','新着メールと障害・復旧'],['mail','新着メールのみ'],['errors','障害・復旧のみ']];
    const eventMode=choice(g,'通知する場面','event_mode',eventModes,mailEnabled?(errorEnabled?'both':'mail'):(errorEnabled?'errors':''));
    if(!mailEnabled&&!errorEnabled){
      const unset=new Option('選択してください','',true,true);unset.disabled=true;eventMode.prepend(unset);
      paragraph(box,'通知する場面が未設定です。通知を使うには、編集して通知する場面を選んでください。');
    }
    const preset=n.include_sender==='false'&&n.include_subject==='false'&&n.include_preview==='false'?'count':n.include_preview==='true'&&n.include_sender==='true'&&n.include_subject==='true'?'preview':n.include_sender==='true'&&n.include_subject==='true'&&n.include_preview==='false'?'headers':'custom';
    const presetInput=choice(g,'新着通知の内容','content_preset',[['count','新着のお知らせだけ'],['headers','差出人と件名'],['preview','差出人・件名・本文の一部'],['custom','個別に設定']],preset);
    field(g,'ntfyサーバーのURL','server_url',n.server_url,'url');field(g,'通知先（トピック）','topic',n.topic);
    paragraph(box,'通知先はntfyで登録したトピックです。メール情報を通知に含める場合は、閲覧できる人を確認してください。');
    const d=detail(box,'新着通知の詳細');
    for(const [key,label]of [['include_sender','差出人'],['include_subject','件名'],['include_preview','本文のプレビュー']])choice(d,label,key,[['false','含めない'],['true','含める']],n[key]);
    box.querySelector('[data-key=content_preset]').addEventListener('change',e=>{
      if(e.target.value==='custom')return;
      for(const key of ['include_sender','include_subject','include_preview'])box.querySelector('[data-key='+key+']').value=e.target.value==='count'?'false':key==='include_preview'?(e.target.value==='preview'?'true':'false'):'true';
    });
    for(const key of ['include_sender','include_subject','include_preview'])box.querySelector('[data-key='+key+']').addEventListener('change',()=>{box.querySelector('[data-key=content_preset]').value='custom';});
    paragraph(box,'本文の通知は短いプレビューです。全文や添付は通知しません。障害・復旧のみの場合、これらのメール情報は通知に含めません。');
    choice(d,'差出人による絞り込み','sender_filter_mode',[['off','すべて'],['allowlist','指定した差出人だけ'],['blocklist','指定した差出人を除く'],['combined','許可と除外を併用']],n.sender_filter_mode);
    for(const [kind,label]of [['allowlist','通知する'],['blocklist','除外する']])for(const [key,title]of [['addresses','アドレス'],['domains','ドメイン']]){
      const wrap=document.createElement('label'),input=document.createElement('textarea');wrap.textContent=label+title+'（1行に1件）';input.dataset.filter=kind+'.'+key;input.value=a.sender_filters[kind]?.[key]??'';wrap.append(input);d.append(wrap);
    }
    field(d,'古い通知を送らない期限（分・0は制限なし）','ttl_minutes',n.ttl_minutes,'number');
    const refreshFields=()=>{
      const mail=['both','mail'].includes(eventMode.value),custom=presetInput.value==='custom';
      presetInput.parentElement.hidden=!mail;d.hidden=!mail;
      for(const field of d.querySelectorAll('[data-key^=include_]'))field.parentElement.hidden=!custom;
    };
    eventMode.addEventListener('change',refreshFields);presetInput.addEventListener('change',()=>{refreshFields();if(presetInput.value==='custom')d.open=true;});refreshFields();
    const secret=detail(box,'ntfyの認証');paragraph(secret,'認証トークン：'+(a.token_registered?'登録済み':'未登録')+'。既存の値は表示しません。');
    choice(secret,'認証トークンの変更','token_action',[['keep','変更しない'],['replace','新しい値を登録'],['clear','登録を解除']], 'keep');
    field(secret,'新しい認証トークン','token','','password');const input=secret.querySelector('input[type=password]');input.autocomplete='new-password';
    const hint=paragraph(box,notifyInput.checked?'通知設定を編集するには、通知をOFFにしてください。':'');
    hint.hidden=!hint.textContent;
    const actions=document.createElement('div');actions.className='notification-actions';box.append(actions);
    const edit=document.createElement('button'),button=document.createElement('button'),cancel=document.createElement('button');
    for(const control of [edit,button,cancel])control.type='button';
    edit.className=cancel.className='secondary';edit.textContent='通知設定を編集';button.textContent='通知設定を保存';cancel.textContent='キャンセル';
    edit.disabled=notifyInput.checked;actions.append(edit,button,cancel);
    button.onclick=()=>saveNotifications(box,a);
    const lock=editing=>{
      for(const input of box.querySelectorAll('input,select,textarea'))if(input!==notifyInput)input.disabled=!editing;
      button.hidden=cancel.hidden=!editing;edit.hidden=editing;notifyInput.disabled=editing;
    };
    lock(false);edit.onclick=()=>{
      if(root.querySelector('[data-notification-editing]')){showResult(actionResult(box),'先に編集中の通知設定を保存するか、キャンセルしてください。',true);return;}
      box.dataset.notificationEditing='true';lock(true);eventMode.focus();
    };
    cancel.onclick=()=>{notificationDirty=false;dirty=otherEdits||notificationOtherDirty;renderNotifications();controls();};
    notifyInput.addEventListener('change',()=>{
      const enabled=notifyInput.checked;
      notifyInput.checked=n.enabled==='true';
      void saveNotifications(box,a,enabled);
    });
  }
}
async function saveNotifications(box,account,enabled){
  if(busy||saveUncertain)return;
  const resultFor=container=>actionResult(container.querySelector(enabled===undefined?'.notification-actions':'.notification-heading'));
  let result=resultFor(box);const report=(text,error=false)=>{if(loginLocked)message(text,error);else showResult(result,text,error);};
  if(otherEdits||notificationOtherDirty){report('先に外部メールなどの編集を保存するか、状態を更新してください。通知とは別に確認します。',true);return;}
  if([...$('notification-settings').querySelectorAll('fieldset[data-notification-editing]')].some(b=>b!==box)){report('複数の通知アカウントを同時に変更せず、1件ずつ保存してください。',true);return;}
  const get=key=>{const el=box.querySelector('[data-key='+key+']');return el.type==='checkbox'?String(el.checked):el.value;};
  const notification={provider:'ntfy'};for(const key of ['enabled','server_url','topic','include_sender','include_subject','include_preview','sender_filter_mode','ttl_minutes'])notification[key]=get(key);
  if(enabled!==undefined)notification.enabled=String(enabled);
  if(!['both','mail','errors'].includes(get('event_mode'))&&enabled!==false){report('通知する場面を選んで保存してください。',true);return;}
  notification.notify_mail=['both','mail'].includes(get('event_mode'))?'true':'false';
  notification.notify_errors=['both','errors'].includes(get('event_mode'))?'true':'false';
  const sender_filters={allowlist:{},blocklist:{}};for(const el of box.querySelectorAll('[data-filter]')){const [kind,key]=el.dataset.filter.split('.');sender_filters[kind][key]=el.value;}
  busy=true;controls();
  const controlsToLock=[...box.querySelectorAll('button,input,select,textarea')].filter(input=>!input.disabled);
  controlsToLock.forEach(input=>input.disabled=true);report('通知設定を確認しています…');
  try{const state=await api('notifications',{expected_revision:notificationState.saved_revision,account_id:account.id,notification,sender_filters,token_action:get('token_action'),token:get('token')});
    box.querySelector('input[type=password]').value='';
    const current=await api('settings');if(loginLocked)return;render(current);notificationState=state;renderNotifications();
    const savedBox=[...$('notification-settings').children].find(item=>item.dataset.notificationAccount===account.id);
    if(savedBox)result=resultFor(savedBox);
    if(state.receive.error&&state.receive.attempted_revision===state.saved_revision){report('通知設定は保存しましたが、反映を確認できません。前の設定を保持しています。'+(applyReasons[state.receive.error]??applyReasons.APPLY_FAILED),true);return;}
    report(state.receive.applied_revision===state.saved_revision?'通知設定を反映しました。':'通知設定を保存しました。次の受信処理で反映を確認します。受信サービスが停止中の場合は、再開後に確認します。');
  }catch(e){if(e.uncertain)saveUncertain=true;report(e.message+(e.uncertain?' 保存結果を確認するまで、もう一度保存しないでください。':''),true);}
  finally{busy=false;controls();if(!saveUncertain)controlsToLock.forEach(input=>input.disabled=false);}
}

async function api(path,body){
  let response,value;
  try{response=await fetch('../v1/manage/'+path,{method:body?'POST':'GET',credentials:'same-origin',redirect:'error',cache:'no-store',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});value=await response.json();}
  catch{const error=new Error('通信の結果を確認できませんでした。状態を更新して確認してください。');error.uncertain=true;throw error;}
  if(!response.ok&&path==='maintenance/password'&&value.error==='LOCAL_LOGIN_INVALID')throw Error('現在のパスワードが違います。');
  if(response.status===401&&['UNAUTHORIZED','MANAGEMENT_LOGIN_REQUIRED','MANAGEMENT_RELOGIN_REQUIRED','LOCAL_LOGIN_REQUIRED'].includes(value.error)){
    const text=localManagement?'ログイン期限が切れました。GMBのユーザー名とパスワードでログインしてください。':'ログインを確認できません。Pocket IDで入り直してください。';
    if(!loginLocked||$('login-panel').hidden){
      base=null;notificationState=null;showLogin({available:true,authenticated:false,local:localManagement});
      $('page-title').focus({preventScroll:true});
    }
    message(text,true);
    throw Error(text);
  }
  if(response.status===403&&value.error==='MANAGEMENT_ORIGIN_REJECTED')throw Error('このURLからは操作できません。通常使っているGMBの管理画面から開き直してください。');
  if(!response.ok&&path==='maintenance/local-username'&&value.error==='LOCAL_LOGIN_USERNAME_INVALID')throw Error('ユーザー名は半角英数字と「_ . @ -」で64文字まで入力できます。');
  if(!response.ok&&path==='maintenance/local-base-networks'){
    const text={LOCAL_LOGIN_NETWORKS_INVALID:'LANの範囲を 192.168.3.0/24 のように入力してください。',LOCAL_BASE_NETWORKS_DISCONNECT:'その範囲に変更すると現在の端末が接続できなくなります。変更後も使えるHTTPSまたはLANの管理画面から操作してください。',LOCAL_BASE_NETWORKS_UNAVAILABLE:'この接続からLANの設定を変更できません。'}[value.error];
    if(text)throw Error(text);
  }
  if(!response.ok&&path==='maintenance/access-settings'){
    const text={ACCESS_SETTINGS_USE_LAN:'HTTPSの接続範囲を狭めるには、LANまたは許可済みVPNから管理画面を開いてください。',ACCESS_SETTINGS_INVALID:'画面に表示された範囲内の整数で上限を指定してください。',ACCESS_SETTINGS_UNAVAILABLE:'初期設定を完了してから設定を変更してください。'}[value.error];
    if(text)throw Error(text);
  }
  if(!response.ok&&path==='maintenance/duckdns-token'){
    const text={SETUP_DNS_TOKEN_INVALID:'DuckDNSで表示された36文字のトークンを入力してください。',SETUP_DNS_UPDATE_FAILED:'DuckDNSが更新を受け付けませんでした。トークンを確認してください。',SETUP_DNS_UNAVAILABLE:'DuckDNSと通信できません。接続を確認してから試してください。',SETUP_GATEWAY_UNAVAILABLE:'HTTPSを管理するサービスに接続できません。現在の設定を確認してください。',SETUP_GATEWAY_UPDATE_FAILED:'HTTPSの設定を更新できませんでした。',DUCKDNS_MAINTENANCE_UNAVAILABLE:'このGMBは現在のHTTPSの構成ではDuckDNSトークンを管理できません。'}[value.error];
    if(text)throw Error(text);
  }
  if(!response.ok&&path==='maintenance/extension-client'){
    const text={SETUP_EXTENSION_CLIENT_REQUIRED:'Pocket IDの拡張機能用の公開クライアントIDを確認してください。',EXTENSION_CLIENT_CHANGE_INVALID:'現在とは別の公開クライアントIDを指定してください。すでに変更された場合は状態を更新してください。',EXTENSION_CLIENT_TEST_REQUIRED:'新しいIDで拡張を接続してから切り替えてください。',EXTENSION_CLIENT_CHANGE_BUSY:'変更を確認中です。状態を更新してから試してください。'}[value.error];
    if(text)throw Error(text);
  }
  if(!response.ok){
    const text={HTTPS_CERTIFICATE_INVALID:'新しい証明書を検証できません。ドメイン、有効期限、証明書のチェーンと秘密鍵を確認してください。',HTTPS_CERTIFICATE_OVERLAP:'この証明書は、GMBで別に使用中のドメインも対象にしています。この接続先用の証明書を選んでください。',HTTPS_CERTIFICATE_CHANGED:'証明書の確認状態が変わりました。状態を更新してください。',HTTPS_CERTIFICATE_UNAVAILABLE:'GMBが証明書を管理する現在のHTTPS接続から操作できます。',HTTPS_CERTIFICATE_CHANGE_IN_PROGRESS:'進行中の証明書の交換を先に完了するか、取り消してください。',HTTPS_CERTIFICATE_ROLLED_BACK:'新しい証明書で接続できなかったため、元の証明書に戻しました。',HTTPS_CERTIFICATE_RESULT_UNCONFIRMED:'証明書の交換結果を確認できません。現在の接続状態を確認してください。',HTTPS_CHANGE_BUSY:'HTTPSの設定を更新中です。状態を更新してから操作してください。',HTTPS_CHANGE_INVALID:'候補と入力内容を確認してください。進行中の変更がある場合は、先に完了か取り消しをしてください。',HTTPS_CHANGE_DISTINCT_DOMAIN:'接続を並行して確認できるよう、現在と異なるドメインを指定してください。',HTTPS_CHANGE_GATEWAY_UNAVAILABLE:'GMBで証明書を取得する場合は、現在のHTTPSと同じポートを指定してください。',HTTPS_CHANGE_NOT_VERIFIED:'新しいURLでログインし、「このURLの接続を確認」を押してください。',HTTPS_CHANGE_USE_CURRENT_URL:'現在の管理画面で変更を取り消してください。',HTTPS_CHANGE_USE_NEW_URL:'新しいURLの管理画面から接続を確認してください。',HTTPS_CHANGE_USE_GOOGLE_ADDRESS:'Googleの認可を更新する場合は、「保守」の元の管理画面へのリンクから開いてください。',HTTPS_CHANGE_PENDING:'切り替え候補の管理画面です。設定を変更するには、先に切り替えを完了するか、現在の管理画面を使ってください。',SETUP_TLS_NOT_VERIFIED:'証明書がまだ確認できません。発行を待ってから再度確認してください。',SETUP_TLS_ROUTE_NOT_VERIFIED:'新しいURLがこのGMBを指しているか確認してください。',SETUP_HTTPS_ADDRESS_INVALID:'HTTPSで始まるドメインのURLを入力してください。',SETUP_DNS_TOKEN_INVALID:'DuckDNSで表示された36文字のトークンを入力してください。',SETUP_DNS_UPDATE_FAILED:'DuckDNSが更新を受け付けませんでした。名前とトークンを確認してください。'}[value.error];
    if(text)throw Error(text);
  }
  if(!response.ok&&path==='maintenance/local-subnets'){
    const text={LOCAL_LOGIN_NETWORKS_INVALID:'接続元のサブネットを 192.168.10.0/24 のように入力してください。',LOCAL_SUBNET_SETUP_REQUIRED:'初期設定の完了後にサブネットを追加できます。',LOCAL_SUBNET_LIMIT:'追加できるサブネットは32件までです。'}[value.error];
    if(text)throw Error(text);
  }
  if(!response.ok&&value.error==='LOCAL_LOGIN_REQUIRES_HTTPS_ADMIN')throw Error('HTTPSの管理画面でPocket IDにログインしてください。');
  if(!response.ok&&value.error==='MAIL_SERVICE_UNAVAILABLE')throw Error('このGMBでは、選んだサービスを開始できません。');
  if(!response.ok){const descriptions={MAINTENANCE_STOP_REQUIRED:'すべてのアカウントの受信・送信をOFFにしてから実行してください。',MAINTENANCE_PROCESSING:'停止処理中です。各スイッチがOFFになり、編集できる状態になってから実行してください。',MAINTENANCE_SEND_REVIEW_REQUIRED:'受付済みの送信依頼が残っています。「確認が必要なメール」で処理を終えてから実行してください。',MAINTENANCE_EXPIRED:'確認画面の有効期限が切れました。画面を閉じて、操作を選び直してください。',BACKUP_DAMAGED:'バックアップが破損しています。設定は変えていません。別のバックアップを選んでください。',BACKUP_INSTALLATION_MISMATCH:'この環境のバックアップではありません。この環境で作成したバックアップを選んでください。',MAINTENANCE_RESULT_UNCONFIRMED:'保守操作の結果が未確定です。同じ操作を繰り返さず、デバッグ画面で確認してください。',NOTIFICATION_STOP_REQUIRED:'通知をOFFにしてから設定を編集してください。',ACCOUNT_SWITCH_USE_FEATURE:'各アカウントの受信・送信スイッチを使ってください。',MAINTENANCE_STOP_REQUIRED:'すべてのアカウントの受信・送信をOFFにしてください。',MAINTENANCE_PROCESSING:'停止処理の完了を待ってから実行してください。',MAINTENANCE_SEND_REVIEW_REQUIRED:'先に確認待ちの送信へ対処してください。',MAINTENANCE_RESULT_UNCONFIRMED:'操作結果が未確認です。繰り返さず、バックアップと現在の状態を確認してください。',BACKUP_DAMAGED:'バックアップを検証できません。別のバックアップを選んでください。',MAIL_FEATURE_STOP_REQUIRED:'編集する機能をOFFにしてください。',LOCAL_PASSWORD_TOO_SHORT:'新しいパスワードは12文字以上にしてください。',LEGACY_CONFIG_INVALID:'旧config.iniの受信設定を確認してください。',MAIL_ACCOUNT_STOP_REQUIRED:'このアカウントをOFFにしてから編集してください。',MAIL_ACCOUNT_STOP_PENDING:'停止を反映しています。反映後に編集してください。',SEND_REVIEW_ALREADY_SENT:'このメールは送信済みです。Gmailへの履歴保存を確認してください。',SEND_REVIEW_BUSY:'現在の処理が終わるまで、この依頼は終了できません。少し待って状態を再確認してください。',SEND_REVIEW_NOT_FOUND:'対象の送信依頼を確認できません。状態を更新してください。',SEND_REVIEW_CHANGED:'メールの状態が変わりました。最新の状態を確認して選び直してください。',SEND_REVIEW_DELETE_UNCONFIRMED:'破棄の結果を確認中です。繰り返さず、状態を再確認するかGmailで確認してください。',GOOGLE_CONFIRMATION_PENDING:'先に確認中のGmailを登録するか、登録せず戻ってください。',GOOGLE_CONFIRMATION_EXPIRED:'Gmail確認の期限が切れたか、結果を再確認する必要があります。状態を更新してください。',GOOGLE_CONFIRMATION_INVALID:'登録するGmailを確認してから確定してください。',GOOGLE_TOKEN_IMPORT_INVALID:'クライアント情報と自動更新用トークンを含む認可済みtoken.jsonを指定してください。',GOOGLE_TOKEN_CLIENT_MISMATCH:'認可結果が今回のcredentials.jsonと一致しません。同じJSONで補助ツールの認可を行ってください。',GOOGLE_SCOPE_MISMATCH:'必要なGoogleの権限を確認できません。利用する機能に必要な権限で認可し直してください。',GOOGLE_REQUEST_FAILED:'Googleで認可情報を確認できませんでした。通信状況と認可の有効性を確認してください。',GOOGLE_DESKTOP_HELPER_REQUIRED:'デスクトップ用JSONはPC用の認可補助ツールで認可し、結果を読み込んでください。',GMAIL_SWITCH_APPLY_REQUIRED:'先にGmail設定で変更を反映してください。送受信はまだ再開できません。',GMAIL_SWITCH_STOP_REQUIRED:'すべてのアカウントの受信・送信をOFFにし、処理の終了を待ってください。エラーや確認待ちがある間はGmailを変更できません。',GMAIL_SWITCH_SEND_PENDING:'処理中または結果未確認の送信があります。先に送信状況を確認してください。',GMAIL_SWITCH_GUARD_REQUIRED:'この環境ではGmail変更の停止確認に対応していません。',GMAIL_SWITCH_RECEIVE_REVIEW_REQUIRED:'受信開始の処理結果を確認してからGmailを変更してください。',GOOGLE_CLIENT_CONFLICT:'別の接続情報変更を検出しました。状態を更新してください。',GOOGLE_CLIENT_OAUTH_PENDING:'Googleへの接続処理中です。完了してから変更してください。',GOOGLE_CLIENT_NOT_CONFIGURED:'この環境では接続情報の登録機能が未接続です。',GOOGLE_CLIENT_INVALID:'クライアント情報の形式を確認してください。',SETUP_GOOGLE_WEB_CLIENT_REQUIRED:'Webアプリケーション用のJSONを指定してください。',SETUP_GOOGLE_CLIENT_CALLBACK_INVALID:'クライアント情報とリダイレクトURLを確認してください。',NOTIFICATION_TOKEN_DESTINATION_CHANGED:'通知先サーバーを変える場合は、トークンの再登録または登録解除を選んでください。',NOTIFICATION_TOKEN_REQUIRES_TLS:'認証トークンを使う通知先にはhttpsのURLを指定してください。',NOTIFICATION_SETTINGS_INVALID:'通知先・トピック・絞り込みを確認してください。',MAIL_PASSWORD_REQUIRED:'パスワードを登録してください。',REFERENCE_UNAVAILABLE:'接続先やユーザー名を変更した場合はパスワードを再入力してください。',SMTP_PASSWORD_ENCODING_UNSUPPORTED:'現在の送信処理ではこのパスワードの文字に対応していません。値は変更せず保持しています。',IMAP_PASSWORD_ENCODING_UNSUPPORTED:'現在の受信処理ではこのパスワードの文字に対応していません。値は変更せず保持しています。',MAIL_SERVER_USERNAME_ENCODING_UNSUPPORTED:'現在の接続処理ではこのユーザー名の文字に対応していません。値を変更せず保持してください。',GMAIL_REGISTRATION_REQUIRED:'先にGmailアカウントをGoogleで接続・本人確認してください。',MAIL_PASSWORD_INVALID:'パスワードの形式を確認してください。改行は使用できません。'};const error=new Error(descriptions[value.error]??receiveSetupReasons[value.error]??(response.status===403?'この操作を実行する権限を確認できません。':response.status===409?'別の保存・反映が先に行われました。状態を更新してください。':'設定を確認できませんでした。入力内容を確認してください。'));error.uncertain=response.status>=500||['MAINTENANCE_RESULT_UNCONFIRMED','HTTPS_CERTIFICATE_RESULT_UNCONFIRMED'].includes(value.error);throw error;}
  return value;
}
async function refresh(manual=false){
  if((dirty||googleClientDirty)&&!confirm('未保存の編集を破棄し、保存済みの設定を読み直しますか？'))return;
  busy=true;controls();
  try{const session=await api('session');showLogin(session);
    if(session.available&&!session.authenticated){base=null;clearMessage();return;}
    try{googleClientState=await api('google-client');googleClientUncertain=false;clearGoogleClientInput();}catch{googleClientState={available:false};}
    const settings=await api('settings');try{googleConnection=await api('google');}catch{googleConnection={available:false,accounts:{}};}
    try{mailConnection=await api('mail-settings');}catch{mailConnection={available:false};}render(settings);await refreshInitializations();await refreshReceiverMonitor();await refreshSendControl();const pageLoaded=activePage==='notifications'?await loadNotifications():activePage==='maintenance'?await globalThis.GsbMaintenance?.load(manual):true;
    if(!loginLocked&&pageLoaded!==false){if(manual)message('状態を更新しました。');else clearMessage();}}
  catch(e){renderReceiverMonitor({available:false});message(e.message,true);$('diagnostic').textContent='設定の読取りを確認できません。認証・接続を確認してから状態を更新してください。';}
  finally{busy=false;controls();}
}
function renderReceiverMonitor(value){
  const retryText='接続できないため再接続を待っています';
  const labels={SETUP_WAITING:'初期設定の完了を待っています',WAITING_INITIALIZATION:'アカウントの受信初期設定が必要です',OK:'正常にチェックしています',RUNNING:'受信をチェック中です',WARMING_UP:'起動後の初回チェックを待っています',STARTING:'起動を確認しています',STOPPED:'受信サービスが停止しています',HELD:'確認が必要なため受信を停止しています',STALE:'正常なチェックが一定時間ありません',CYCLE_OVERRUN:'受信チェックに時間がかかっています',BOOT_CHANGED:'サーバー再起動後の起動確認が必要です',STATUS_UNAVAILABLE:'受信状態を確認できません',PENDING:'受信または通知の保留があります',RETRY_PENDING:'受信の保留処理があります',DISABLED:'受信を利用しない設定です'};
  labels.WAITING_INTERVAL='次の受信チェックを待っています';
  labels.RETRY_WAIT=retryText;
  const code=Object.hasOwn(labels,value?.code)?value.code:'STATUS_UNAVAILABLE';
  receiverMonitor=value;renderDebugInfo();accountEditControls();
  const stamp=value?.last_success_at;
  $('receiver-last-success').textContent=typeof stamp==='number'&&Number.isFinite(stamp)?new Date(stamp*1000).toLocaleString('ja-JP'):'未確認';
  const notice={SENT:'通知済み',UNKNOWN:'通知結果が不明です。自動再送しません。',NOT_SENT:'通知はまだありません',UNAVAILABLE:'通知の状態を確認できません'};
  $('receiver-monitor-notification').textContent=value?.available?(value.notification_enabled?'監視通知：'+(notice[value.notification_result]??notice.UNAVAILABLE):'設定で通知を無効にしています。'):'監視通知は未接続、または取得できません。';
  if(value?.available&&value.sending_enabled===false)$('receiver-monitor-notification').textContent='監視通知の送信はサーバー設定で停止しています。受信メールの既存通知は変更しません。';
  if(value?.notification_event==='recovery'&&value.notification_result==='SENT')$('receiver-monitor-notification').textContent='受信チェックの復旧を通知しました。';
  if(value?.phase==='CONTINUING')$('receiver-monitor-notification').textContent+=' 障害継続中です。同じ障害の追加通知はしません。';
  if(!value?.available){$('receive-state').textContent='受信状態を確認できません';$('receive-description').textContent='サーバーへの接続と「保守」の「診断」を確認してください。';}
  if(value?.available){$('receive-state').textContent=labels[code];$('receive-description').textContent=code==='OK'?'新着メールがなくても、正常チェックが続いていれば正常です。':'最終正常チェック時刻と監視の状態を確認してください。';}
  const d=value?.diagnostic;
  const services={IMAP:'外部メールの受信サーバー',GOOGLE:'Google認証',GMAIL:'Gmail API',DRIVE:'Google Drive',NTFY:'通知先',LOCAL:'サーバー内部'};
  const stages={AUTHENTICATE:'認証確認',PROFILE:'Gmailアカウント確認',CONNECT_TLS_LOGIN:'接続・暗号化・ログイン',SELECT:'受信フォルダー確認',SEARCH:'新着確認',FETCH:'メール取得',FLAGS:'既読状態の確認',CLOSE:'接続終了',IMPORT:'Gmailへの取り込み',LABEL:'Gmailラベル設定',UPLOAD:'添付の退避',NOTIFY:'通知',PROCESS:'受信処理'};
  const categories={TIMEOUT:'応答が時間内にありませんでした',DNS:'サーバー名を解決できませんでした',DISCONNECTED:'接続が切れたか接続できませんでした',TEMPORARY_SERVER:'接続先が一時的なエラーを返しました',CERTIFICATE:'証明書の確認に失敗しました',AUTHENTICATION:'認証が拒否されました',PROTOCOL:'メールサーバーが要求を受け付けませんでした',RESULT_UNKNOWN:'処理結果が不明です。自動でやり直しません',UNKNOWN:'原因の確認が必要です',LOCAL_ERROR:'サーバー内部の確認が必要です'};
  if(value?.available&&services[d?.service]&&stages[d?.stage]&&categories[d?.category]){
    const account=base?.settings?.mail_accounts?.[d.account_id];
    const source=d.service==='IMAP'&&account?.receive?.imap?.host?'（'+account.receive.imap.host+'）':'';
    $('receive-description').textContent=services[d.service]+source+'：'+stages[d.stage]+'中に、'+categories[d.category]+'。'+(code==='RETRY_WAIT'?'自動で再接続します。':'設定と接続状態を確認してください。');
  }
  if(receiverControl?.available&&(!receiverControl.enabled||receiverControl.phase==='ERROR'||receiverControl.recovery_pending)){
    $('receive-state').textContent=receiveOperationText(receiverControl);
    if(!receiverControl.enabled&&receiverControl.phase!=='ERROR')$('receive-description').textContent='新しい受信処理は停止しています。取り込み済みメールと受信記録は保持しています。';
  }
  const intentionallyOff=receiverControl?.available&&!receiverControl.enabled&&receiverControl.phase!=='ERROR'&&!receiverControl.recovery_pending&&!receiverControl.recovery_blocked&&['OK','RUNNING','WAITING_INTERVAL','STOPPED','DISABLED'].includes(code);
  const quiet=value?.available&&['OK','RUNNING','WAITING_INTERVAL','DISABLED'].includes(code)&&!receiverControl?.recovery_pending&&receiverControl?.phase!=='ERROR'&&!receiverControl?.recovery_blocked;
  $('receive-state').hidden=!!(quiet||intentionallyOff);
  $('receive-description').hidden=!!(quiet||intentionallyOff);
  const reasons={LEGACY_RECEIVER_STILL_ACTIVE:'旧受信サービスとの同時起動を確認してください。',RECEIVE_UIDVALIDITY_CHANGED:'受信フォルダーの識別情報が変わっています。既存記録との照合が必要です。',RECEIVER_STATE_REBIND_REQUIRED:'受信設定と受信記録の対応確認が必要です。',RECEIVE_REVIEW_REQUIRED:'受信設定と認可情報の確認が必要です。'};
  reasons.RECEIVE_RESULT_UNKNOWN='取り込み結果が不明なメールがあります。自動で取り込み直さず、Gmailと受信記録の照合が必要です。';
  reasons.RECEIVE_PERMISSION_REQUIRED='反映を依頼した設定と受信アカウントの対応を確認できません。初期化せず、設定の反映状況とアカウントの対応を確認してください。';
  if(value?.code==='DISABLED'&&receiverControl?.enabled){$('receive-state').textContent='受信するアカウントがOFFです。';$('receive-description').textContent='外部メール設定で、利用するアカウントをONにしてください。';$('receive-state').hidden=false;$('receive-description').hidden=false;}
  if($('receiver-monitor-detail'))$('receiver-monitor-detail').textContent='受信監視：'+(value?.available?code:'未接続')+'。'+(reasons[value?.reason]??'')+'通知の応答不明時は再送しません。';
}
async function refreshReceiverMonitor(){
  await refreshReceiveControl();
  try{renderReceiverMonitor(await api('receiver-status'));}catch{renderReceiverMonitor({available:false});}
}
async function applySavedSettings(){
  if($('apply-saved-settings').disabled)return;
  const revision=base.saved_revision;busy=true;controls();
  try{
    const result=await api('mail-settings/apply',{revision});render(result.configuration);
    await refreshReceiverMonitor();await refreshSendControl();
    message(result.application?.reason&&result.application.reason!=='APPLY_PENDING'?
      (applyReasons[result.application.reason]??applyReasons.APPLY_FAILED):'保存済み設定の反映を依頼しました。各サービスの適用状態を確認してください。',
      !!result.application?.reason&&result.application.reason!=='APPLY_PENDING');
  }catch(error){applyUncertain=!!error.uncertain;message('反映依頼の結果を確認できません。繰り返さず、状態を更新してください。',true);}
  finally{busy=false;controls();}
}
$('apply-saved-settings').addEventListener('click',applySavedSettings);
function collectInitialPolicies(data){
  const policies={};
  if(!receiveInitialization.available||!receiveInitialization.worker_connected)return policies;
  for(const [id,a]of Object.entries(data.mail_accounts)){
    if(!a.receive?.imap||a.mode==='send_only')continue;
    const state=receiveInitialization.accounts?.find(v=>v.id===id);
    if(state&&!['NOT_INITIALIZED','PLANNED'].includes(state.state))continue;
    if(state?.initial_policy_fixed){policies[id]=state.initial_policy??'from_now';continue;}
    const region=[...document.querySelectorAll('[data-initialization]')].find(r=>r.dataset.initialization===id);
    const box=region?.closest('fieldset');if(box?.dataset.new!=='true'&&region?.dataset.edited!=='true'&&!(box?.dataset.editing==='true'&&['receive','common',undefined].includes(box.dataset.editFeature)))continue;
    const select=region?.querySelector('[data-init-policy]');
    if(!select?.value)throw Error(a.address+'：取り込み方を選んでから保存してください。');
    const mode=select.value,date=region.querySelector('[data-init-date]'),count=region.querySelector('[data-init-count]');
    if(mode==='since'&&(!date.value||!date.validity.valid)||mode==='latest'&&(!count.value||!count.validity.valid))throw Error(a.address+'：取り込み日または件数を入力してください。');
    policies[id]=mode==='since'?{mode,date:date.value}:mode==='latest'?{mode,count:Number(count.value)}:mode;
  }
  return policies;
}
function applicationMessage(result){
  const app=result.application;
  if(app.complete){message(app.mode==='local-config-only'?'ローカル設定に反映しました。送受信処理・外部通信は実行していません。':'設定を保存しました。');return;}
  if(app.reason==='APPLY_PENDING'){message('設定を保存しました。各サービスへの反映を待っています。');pendingSaveRevision=result.configuration.saved_revision;return;}
  message('設定は保存されています。前の適用済み設定を保持しています。'+(applyReasons[app.reason]??applyReasons.APPLY_FAILED),true);
}
async function saveSettings(){
  if(busy||!base||saveUncertain||!dirty)return;
  if(googleClientDirty){message('先にGoogle接続情報を保存するか、キャンセルしてください。',true);return;}
  if(notificationDirty){message('通知の編集は「通知設定を保存」で保存してください。他の設定とは別に確認します。',true);return;}
  busy=true;controls();message('設定を確認して保存しています…');let recorded=false;
  try{
    const data=collect(),initial_policies=collectInitialPolicies(data);
    if(mailConnection.available){
      const passwords={};for(const box of $('accounts').querySelectorAll(':scope > fieldset')){
        for(const protocol of ['smtp','imap']){const field=box.querySelector(`[data-key=${protocol}_password]`);const used=protocol==='smtp'?box.dataset.mode!=='receive_only':box.dataset.mode!=='send_only';
          if(used&&field?.value){passwords[box.dataset.id]??={};passwords[box.dataset.id][protocol]=field.value;}}
      }
      let deletion_confirmed=false;
      const activated=Object.entries(data.mail_accounts).filter(([id,a])=>{
        const ref=a.receive?.profile_ref,oldref=base.settings?.mail_accounts?.[id]?.receive?.profile_ref;
        const before=base.settings?.receive_profiles?.[oldref]?.options?.imap?.delete_after_import??'false';
        return data.receive_profiles?.[ref]?.options?.imap?.delete_after_import==='true'&&!['true','yes','on','1'].includes(before.toLowerCase());
      });
      if(activated.length){
        if(!confirm(activated.map(([,a])=>a.address).join('、')+' の元サーバーのメール削除を有効にします。取り込み成功したメールが対象です。以前の削除予定があれば、その再開も含みます。Gmail側は削除しません。設定を保存しますか？')){clearMessage();return;}
        deletion_confirmed=true;
      }
      const result=await api('mail-settings',{expected_revision:base.saved_revision,settings:data,passwords,editing_features:Object.fromEntries([...$('accounts').querySelectorAll(':scope > fieldset[data-editing=true]')].map(b=>[b.dataset.id,[b.dataset.editFeature||'common']])),...(Object.keys(initial_policies).length?{initial_policies}:{}),...(deletion_confirmed?{deletion_confirmed:true}:{})});recorded=true;
      for(const input of $('accounts').querySelectorAll('input[type=password]'))input.value='';
      try{mailConnection=await api('mail-settings');}catch{mailConnection={...mailConnection,credentials:{}};}
      render(result.configuration);
      if(result.configuration.saved_revision!==data.revision){message('別の設定変更を検出しました。状態を確認してください。',true);return;}
      await refreshInitializations();
      applicationMessage(result);
      await refreshReceiveControl();
      return;
    }
    const saved=await api('settings',{expected_revision:base.saved_revision,settings:data});
    recorded=true;render(saved);
    if(saved.saved_revision!==data.revision){message('別の設定変更を検出しました。利用開始の確認は行わず停止しました。内容を確認してください。',true);return;}
    // The existing API only queues an apply request. It does NOT apply settings.
    await api('apply-request',{revision:data.revision});
    const checked=await api('settings');render(checked);
    if(checked.saved_revision!==data.revision){message('別の設定変更を検出しました。変更完了とは確認できません。内容を確認してください。',true);return;}
    const state=reflection(checked);
    if(state.label==='適用済み')message('設定の変更が完了しました。');
    else if(state.label==='失敗')message('設定は記録されましたが、利用できる状態にできませんでした。前の設定を保持しています。設定の反映状況で原因を確認してください。',true);
    else message('設定を記録しました。利用開始はまだ確認できません。各サービスの反映結果を確認してください。',true);
  }catch(e){
    if(!recorded&&e.uncertain)saveUncertain=true;
    message((recorded?'設定は記録されていますが、利用開始を確認できません。':'')+e.message+((recorded||e.uncertain)?' 結果が不明な場合は繰り返さず、状態を更新してください。':''),true);
  }finally{busy=false;controls();}
}
function nextId(prefix,container){let n=1;const ids=[...container.querySelectorAll(':scope > fieldset')].map(e=>e.dataset.id);while(ids.includes(prefix+'-'+n))n++;return prefix+'-'+n;}
function openSetup(){
  if(!base||busy)return;wizardFocus=document.activeElement;wizardStep=1;
  if(!hasSavedGmail()){navigate('gmail',true);message('最初にGmailアカウントを登録してください。外部メールの設定は接続確認後に進みます。',true);return;}
  document.querySelectorAll('[name=setup-mode]').forEach(el=>{el.checked=false;});
  $('setup').hidden=false;document.querySelector('main').inert=true;document.querySelector('.sidebar').inert=true;updateWizard();$('setup-close').focus();
}
function closeSetup(){$('setup').hidden=true;document.querySelector('main').inert=false;document.querySelector('.sidebar').inert=false;wizardFocus?.focus();}
function updateWizard(){
  const mode=document.querySelector('[name=setup-mode]:checked')?.value;
  $('setup-support').textContent=mailConnection.available?'パスワードは保護領域へ保存します。保存後に設定を検証し、反映できない場合は理由を表示して旧設定を維持します。':'新しい受信設定の登録・秘密情報登録は、まだ未接続です。受信設定が登録できるまで保存はできません。';
  document.querySelectorAll('[data-step]').forEach(el=>{el.hidden=Number(el.dataset.step)!==wizardStep;});
  $('setup-progress').textContent=`ステップ ${wizardStep} / 3`;
  $('setup-title').textContent=wizardStep===1?'このアカウントをどう使いますか？':wizardStep===2?'必要な設定を確認しましょう':'アカウントの入力へ進みます';
  $('setup-back').disabled=wizardStep===1;
  $('setup-next').textContent=wizardStep===3?'アカウントの設定へ':'次へ';
  $('setup-requirements').textContent=(mailConnection.available?'登録済みGmailと連携する外部メールを設定します。':'Gmailとの接続確認と、外部メール設定APIへの接続が必要です。')+(mode==='receive_only'?'必要なもの：受信サーバー（IMAP）。受信だけなら送信設定やChrome拡張は不要です。':mode==='send_only'?'必要なもの：送信サーバー（SMTP）と送信に使うChrome拡張。受信設定は省略できます。':'必要なもの：受信・送信サーバーと、送信に使うChrome拡張。');
  $('setup-review').textContent='このアカウントの使い方：'+(modeNames[mode]??'選択してください')+'。メールアドレスは次の画面で設定できます。';
  controls();
}
document.querySelectorAll('[data-nav]').forEach(el=>el.addEventListener('click',()=>navigate(el.dataset.nav,true)));
document.querySelector('.brand').addEventListener('click',e=>{e.preventDefault();navigate('home',true);});
document.querySelectorAll('[data-go]').forEach(el=>el.addEventListener('click',async event=>{
  event.preventDefault();await navigate(el.dataset.go,true);
  if(el.dataset.featureTarget){
    const sections=[...document.querySelectorAll('#accounts details[data-feature="'+el.dataset.featureTarget+'"]')].filter(n=>!n.hidden);
    for(const section of sections)section.open=true;
    const target=sections[0]?.querySelector('summary')||$('add-account');target.scrollIntoView?.({block:'center'});target.focus();
  }else if(el.dataset.target){const target=$(el.dataset.target);if(target.hidden)return;target.scrollIntoView?.({block:'start'});if(!target.hasAttribute('tabindex'))target.tabIndex=-1;target.focus();}
}));
document.querySelectorAll('[data-open-setup]').forEach(el=>el.addEventListener('click',openSetup));
for(const name of ['input','change'])$('settings').addEventListener(name,event=>{if(event.target.closest('[data-initialization],#google-client-settings,#gmails,#debug-mode,[data-panel=maintenance]'))return;if(event.target.closest('#notification-settings')){if(event.target.dataset.key==='enabled')return;notificationDirty=true;event.target.closest('fieldset').dataset.edited='true';dirty=true;controls();return;}notificationOtherDirty=true;if(!event.target.closest('#gmails'))otherEdits=true;markDirty();});
$('settings').addEventListener('submit',async event=>{
  event.preventDefault();await saveSettings();
});
$('add-account').addEventListener('click',openSetup);
document.querySelectorAll('[data-register-gmail]').forEach(el=>el.addEventListener('click',beginGmailRegistration));
$('setup-close').addEventListener('click',closeSetup);
$('setup-back').addEventListener('click',()=>{wizardStep--;updateWizard();});
$('setup-next').addEventListener('click',()=>{
  const mode=document.querySelector('[name=setup-mode]:checked')?.value;if(!mode)return;
  if(wizardStep<3){wizardStep++;updateWizard();return;}
  const id=nextId('mail',$('accounts'));$('accounts').querySelector('.account-empty')?.remove();
  accountRow(id,{display_name:'',address:'',enabled:false,isNew:true,setupMode:mode});
  closeSetup();markDirty();navigate('accounts',true);$('accounts').lastElementChild.querySelector('[data-key=address]').focus();
  message(mailConnection.available?'外部メールの設定を入力してください。保存後に安全性と適用状態を確認します。この操作からメール配送は行いません。':'外部メール設定APIは未接続です。入力準備だけで、本登録・接続開始は行いません。',!mailConnection.available);
});
document.querySelectorAll('[name=setup-mode]').forEach(el=>el.addEventListener('change',updateWizard));
$('setup').addEventListener('keydown',e=>{
  if(e.key==='Escape'){e.preventDefault();closeSetup();return;}
  if(e.key!=='Tab')return;
  const items=[...$('setup').querySelectorAll('button:not(:disabled),input')].filter(el=>!el.closest('[data-step][hidden]'));
  const first=items[0],last=items.at(-1);
  if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
});
for(const id of ['reload','reflection-refresh'])$(id).addEventListener('click',()=>{if(!busy)void refresh(true);});
document.addEventListener('click',event=>{const menu=$('login-session');if(menu.open&&!menu.contains(event.target))menu.open=false;});
$('login-session').addEventListener('keydown',event=>{
 if(event.key==='Escape'&&$('login-session').open){$('login-session').open=false;$('login-session').querySelector('summary').focus();}
});

setInterval(()=>{if(base&&document.visibilityState==='visible')refreshReceiverMonitor();},30000);
$('management-login').addEventListener('click',managementLogin);
$('management-logout').addEventListener('click',async()=>{
  if((dirty||googleClientDirty)&&!confirm('未保存の入力を破棄し、管理画面からログアウトしますか？'))return;
  try{await api('session/logout',{});dirty=false;clearGoogleClientInput();base=null;controls();showLogin({available:true,authenticated:false,local:localManagement});clearMessage();}catch(e){message(e.message,true);}
});
window.addEventListener('beforeunload',e=>{if(dirty||googleClientDirty){e.preventDefault();e.returnValue='';}});
navigate(location.hash.slice(1)||loginReviewTarget||'accounts');refresh();

function renderOperationSwitch(kind,value,busy){
  const button=$(kind+'-control-toggle');
  button.setAttribute('aria-checked',String(value?.available===true&&value.enabled===true));
  button.setAttribute('aria-busy',String(busy));
  $(kind+'-control-onoff').textContent=busy?'変更中…':!value?.available?'未確認':value.enabled?'ON':'OFF';
}
const receiveSetupReasons={RECEIVE_INIT_POLICY_REQUIRED:'外部メール設定で対象アカウントをOFFにし、「編集」から取り込み方を選んで保存してください。',RECEIVE_NOT_ENABLED:'外部メール設定で受信するメールアカウントを追加・有効にしてください。',SETTINGS_REVISION_CONFLICT:'保存した設定の反映を確認してください。',RECEIVER_STATE_REBIND_REQUIRED:'受信サーバーの変更と既存の受信記録の対応確認が必要です。',RECEIVE_INIT_REVIEW_REQUIRED:'初回取り込みの処理結果を確認してください。自動では繰り返しません。'};
function receiveOperationText(value){return !value?.available?'この環境の受信運転制御は未接続です。':value.recovery_pending?'受信サービスの復帰を確認しています。':value.phase==='ERROR'?'受信はエラーで停止しています。下の理由・接続先を確認してください。':!value.enabled?(value.phase==='PROCESSING'?'受信停止を依頼しました。処理中の結果を確認して停止します。':'受信は停止中です。'):value.phase==='PROCESSING'?'受信を確認しています。':'受信は有効です。';}
function renderReceiveControl(value){
  receiverControl=value;accountEditControls();renderDebugInfo();updateGoogleClientSave();updateGmailGuard();
  $('receiver-control-toggle').disabled=receiverControlBusy||!value?.available||(!value.enabled&&(value.can_enable===false||dirty||saveUncertain));
  renderOperationSwitch('receiver',value,receiverControlBusy);
  $('receiver-control-recover').disabled=receiverControlBusy||value?.can_recover!==true||value?.recovery_pending===true;
  renderReceiverMonitor(receiverMonitor||{available:false});
  $('receiver-control-recover').hidden=!value?.can_recover&&!value?.recovery_pending;
  $('receiver-control-help').hidden=!value?.setup_required&&!value?.recovery_blocked&&!value?.can_recover&&!value?.recovery_pending;
  $('receiver-control-help').textContent=value?.setup_required?(receiveSetupReasons[value.setup_reason]||'受信設定を確認してください。'):value?.recovery_blocked?'UID・アカウント対応、または取り込み結果の確認が必要です。復帰操作で初期化や再取り込みはしません。':value?.can_recover?'受信処理を開き直します。復帰後は受信停止なので、状態確認後に有効にしてください。':'ON/OFFで既存UIDや取り込み記録は消しません。一時的な通信障害は自動再接続を待ちます。';
}
async function refreshReceiveControl(){
  if(receiverControlBusy)return;
  try{renderReceiveControl(await api('receive-control'));if(receiverControl.enabled&&!dirty&&!saveUncertain)await refreshInitializations();}catch{renderReceiveControl({available:false});}
}
async function changeReceiveControl(recover){
  if(receiverControlBusy||!receiverControl?.available)return;
  if(recover){
    if(!receiverControl.can_recover||receiverControl.recovery_pending)return;
    if(!confirm('受信サービスを復帰しますか？ UIDと結果不明記録は保持します。復帰後は受信停止のままです。'))return;
  }else if(!receiverControl.enabled&&(receiverControl.can_enable===false||dirty||saveUncertain))return;
  const body=recover?{expected_epoch:receiverControl.epoch}:{enabled:!receiverControl.enabled,expected_epoch:receiverControl.epoch};
  receiverControlBusy=true;renderReceiveControl(receiverControl);
  try{renderReceiveControl(await api('receive-control'+(recover?'/recover':''),body));await refreshInitializations();}
  catch(e){if(e.uncertain){receiverControl=null;renderReceiveControl({available:false});message('受信の変更結果を確認できません。繰り返さず、「状態を更新」で確認してください。',true);}else message(e.message,true);}
  finally{receiverControlBusy=false;if(receiverControl)renderReceiveControl(receiverControl);}
}
$('receiver-control-toggle').addEventListener('click',()=>changeReceiveControl(false));
$('receiver-control-recover').addEventListener('click',()=>changeReceiveControl(true));
setInterval(()=>{if(base&&document.visibilityState==='visible')refreshReceiveControl();},5000);
function renderSendControl(value){
  senderControl=value;accountEditControls();renderDebugInfo();updateGoogleClientSave();updateGmailGuard();
  const button=$('sender-control-toggle');
  button.disabled=senderControlBusy||!value?.available||(!value.enabled&&value.can_enable===false);
  renderOperationSwitch('sender',value,senderControlBusy);
  $('sender-control-recover').hidden=!value?.can_recover&&!value?.recovery_pending;
  $('sender-recovery-help').hidden=!value?.can_recover&&!value?.recovery_pending;
  $('sender-control-recover').disabled=senderControlBusy||value?.can_recover!==true||value?.recovery_pending===true;
  $('sender-recovery-help').textContent=value?.recovery_pending?'復帰を受け付けました。状態を確認しています。':value?.can_recover?'エラーで停止した送信処理を開き直します。過去の依頼は再送せず、復帰後は送信停止のままです。':value?.sender_connected===false?'送信機能が未接続のため、この環境ではまだ復帰操作を利用できません。':value?.supervisor_available?'送信処理の管理機能は動作中です。エラーで停止したときはここから復帰できます。':'送信処理の管理機能を確認できません。現在、この画面からの復帰は利用できません。';
  const labels={API_ACCEPT_DISABLED:'送信受付が安全設定で停止されています。',DISABLED:'送信は停止中です。',WORKER_STOPPED:'送信サービスが停止しています。',WORKER_STALE:'送信サービスの正常確認が途切れています。',SETTINGS_NOT_ALIGNED:'APIと送信サービスの設定が一致していません。',SETTINGS_APPLY_FAILED:'設定を反映できませんでした。旧設定を保持しています。',SEND_CYCLE_FAILED:'送信サービスでエラーが発生しました。再送せず状態を確認してください。'};
  const text=!value?.available?'送信の運転制御は未接続です。':value.sender_connected===false?'この環境の送信機能は未接続です。現在は有効にできません。':value.recovery_pending?'送信サービスの復帰を確認しています。':value.phase==='ERROR'?'エラー：'+(labels[value.error]||'詳細を確認してください。'):value.phase==='PROCESSING'&&value.reason!=='WORKER_STALE'?(value.enabled?'処理中':'処理中の結果を確認して停止します。'):value.ready?'送信できます':labels[value.reason]||'停止中：状態の確認が必要です。';
  $('send-state').textContent=text;
  const stages=$('sender-delivery-stages');stages.replaceChildren();
  const stageMessages={
    REQUEST_REJECTED:'受付・内容照合で停止。SMTP配送前です。依頼内容・設定を確認してください。自動再送はしません。',
    REQUEST_HELD:'SMTP開始前に保留。停止・設定変更前の依頼を自動配送しません。状況を確認し、送る場合は新しく操作してください。',
    SMTP_CONNECT_FAILED:'SMTP接続・本文送信前に失敗。未配送です。サーバー・通信状態を確認し、直った後に新しく送信してください。',
    SMTP_CONNECT_TIMEOUT:'SMTPサーバーへの接続がタイムアウトしました。',
    SMTP_SEND_TIMEOUT:'SMTPサーバーとの通信が途中でタイムアウトしました。',
    SMTP_DATA_TIMEOUT:'SMTP通信がタイムアウトし、メールの受付を確認できませんでした。',
    SMTP_AUTH_FAILED:'SMTP認証に失敗。未配送です。認証設定を確認してください。自動再送はしません。',
    SMTP_RECIPIENT_REJECTED:'SMTPが宛先を拒否。本文は送っていません。宛先を確認して新しく送信してください。',
    SMTP_MESSAGE_TOO_LARGE:'送信サーバーの容量上限を超えています。添付を減らすかDriveリンクに差し替えてください。',
    SMTP_REJECTED:'SMTPが配送を拒否。未配送です。設定・内容を確認してください。自動再送はしません。',
    SMTP_RESULT_UNKNOWN:'SMTP配送結果が不明。サービスを復帰しても再送しません。受信先・送信サーバーの記録を確認してください。',
    HISTORY_PENDING:'SMTP受付済みでGmail履歴の確認待ち。Gmail側の登録結果を照合し、履歴処理だけを継続します。SMTPは再送しません。',
    HISTORY_REVIEW:'SMTP受付済みですがGmail履歴が不一致、または保存内容を検証できません。確認が済むまで保留し、SMTPは再送しません。'
  };
  for(const [code,count]of Object.entries(value?.attention?.breakdown??{})){
    if(!stageMessages[code]||!Number.isInteger(count)||count<=0)continue;
    const item=document.createElement('li');item.textContent=`${count}件：${stageMessages[code]}`;stages.append(item);
  }
  if(!value?.available){$('send-state').textContent='送信状態を確認できません';$('send-description').textContent='サーバーへの接続と「保守」の「診断」を確認してください。';}
    const servicePhase={WAITING:'待機中',PROCESSING:'処理中',STOPPED:'停止',ERROR:'エラー'}[value?.phase]||'状態未確認';
    if(value?.available)$('send-description').textContent='送信サービス：'+servicePhase+'。'+(value.enabled?'送信許可と設定の一致を確認して処理します。':'新しい送信は受け付けません。');
    if(value?.available){$('send-state').textContent=text;$('send-description').textContent='送信サービス：'+servicePhase+'。'+(value.attention?.count?' '+({SMTP_RESULT_UNKNOWN:'配送結果が不明です。自動再送しません。',HISTORY_PENDING:'履歴保存の確認待ちです。SMTPは再送しません。',DELIVERY_HELD:'依頼を保留しています。新しい本人操作が必要です。'}[value.attention.reason]||'状態を確認してください。'):'');}
  stages.hidden=!stages.children.length;
  $('sender-last-check').textContent=value?.available&&typeof value.last_check==='number'?new Date(value.last_check*1000).toLocaleString('ja-JP'):'未確認';
  $('sender-attention-count').textContent=value?.available?(value.attention?.count??0)+'件':'未確認';
  const quiet=value?.available&&(value.ready||!value.enabled&&value.reason==='DISABLED')&&!value.recovery_pending&&value.phase!=='ERROR';
  $('send-state').hidden=!!quiet;
  $('send-description').hidden=value?.available===true;
  const attentionVisible=value?.available&&value.attention?.count>0;
  if(sendReview.available){
    const count=sendReview.total??sendReview.items.length;$('sender-attention-count').textContent=count+'件';
    $('sender-attention-count').hidden=!count;$('sender-attention-label').hidden=!count;stages.hidden=true;
    if(count&&value?.ready){$('send-state').textContent='新しいメールは送信できます。確認待ちのメールは下から対処できます。';$('send-state').hidden=false;}
    return;
  }
  $('sender-attention-count').hidden=!attentionVisible;$('sender-attention-label').hidden=!attentionVisible;
}
async function refreshSendControl(){
  try{renderSendControl(await api('send-control'));if(!sendReviewBusy)await refreshSendReview();}catch{renderSendControl({available:false});}
}

$('sender-control-recover').addEventListener('click',async()=>{
  if(senderControlBusy||senderControl?.can_recover!==true||senderControl?.recovery_pending)return;
  if(!confirm('送信サービスを復帰しますか？ 過去の依頼は再送しません。復帰後は送信停止のままなので、状態を確認してから送信を有効にしてください。'))return;
  const request={expected_epoch:senderControl.epoch};
  senderControlBusy=true;renderSendControl(senderControl);
  try{renderSendControl(await api('send-control/recover',request));message('復帰を依頼しました。処理が戻ったことを状態表示で確認してください。');}
  catch{senderControl=null;renderSendControl({available:false});message('復帰依頼の結果を確認できません。再実行せず、「状態を更新」で確認してください。',true);}
  finally{senderControlBusy=false;if(senderControl)renderSendControl(senderControl);}
});
$('sender-control-toggle').addEventListener('click',async()=>{
  if(senderControlBusy||!senderControl?.available||(!senderControl.enabled&&senderControl.can_enable===false))return;
  const request={enabled:!senderControl.enabled,expected_epoch:senderControl.epoch};
  senderControlBusy=true;renderSendControl(senderControl);
  try{renderSendControl(await api('send-control',request));}
  catch{senderControl=null;renderSendControl({available:false});message('変更結果を確認できません。繰り返さず、「状態を更新」で確認してください。',true);}
  finally{senderControlBusy=false;if(senderControl)renderSendControl(senderControl);}
});
setInterval(()=>{if(base&&document.visibilityState==='visible'&&!senderControlBusy)refreshSendControl();},5000);

