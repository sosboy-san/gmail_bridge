import {productProfile,productServer,serverBinding} from './product-profile.js';
const $=id=>document.getElementById(id);
const controls='#settings button:not(#device-cancel),#settings input,#settings select';
const setResult=text=>{$('result').textContent=text;};
async function request(message){
  const response=await chrome.runtime.sendMessage(message);
  if(!response?.ok)throw Error(response?.error||'PRODUCT_REQUEST_UNCONFIRMED');
  return response.value;
}
let busy=false,loaded=false,savedProfiles=[],authorizedResume=null;
const errors={
  AUTH_REQUIRED:'ログインが必要です。「GMBに接続」からやり直してください。',
  EXTENSION_SESSION_UNAVAILABLE:'GMBにログインを保存できませんでした。接続が戻ってから「GMBに接続」を押してください。',
  EXTENSION_SESSION_REVOKE_UNAVAILABLE:'GMBに接続できないため、この端末のログアウトを確認できませんでした。接続が戻ってからログアウトしてください。',
  AUTH_REFRESH_UNCONFIRMED:'Pocket IDのログイン更新を確認できませんでした。「GMBに接続」で再ログインしてください。',
  LOGIN_DISCOVERY_FAILED:'サーバーに接続できません。接続先URLとネットワークを確認してください。',
  LOGIN_AUTHORIZE_FAILED:'Pocket IDのログインが完了しませんでした。画面が開かない場合は「ログインの管理」で通常タブを選んで接続してください。',
  LOGIN_API_FAILED:'Pocket IDの認証後に、GMBの接続情報を取得できませんでした。管理画面でGMBの初期設定が完了しているか、拡張機能用の接続が設定されているか確認してください。',
  LOGIN_DEVICE_UNAVAILABLE:'通常タブでのログインを開始できませんでした。GMBとPocket IDの接続設定を確認してください。',
  LOGIN_DEVICE_EXPIRED:'ログインの有効時間が過ぎました。「GMBに接続」からやり直してください。',
  LOGIN_DEVICE_DENIED:'Pocket IDで接続が承認されませんでした。「GMBに接続」からやり直せます。',
  LOGIN_DEVICE_CANCELLED:'Pocket IDのログインを中止しました。',
  LOGIN_LOCAL_CANCELLED:'GMBへのログインを中止しました。',
  LOGIN_LOCAL_UNAVAILABLE:'GMBのパスワードログインを開けません。GMBの初期設定が済んでいるか、管理設定でローカルログインが許可されているか確認してください。',
  LOGIN_LOCAL_NETWORK:'GMBに接続できません。接続先URLとネットワークを確認してください。',
  PROFILE_CHANGED:'別の画面で設定が変わりました。この画面を開き直してください。',
  GMAIL_CONFIRMATION_EXPIRED:'接続先の確認に時間がかかりました。「GMBに接続」を押してください。',
  SERVER_GMAIL_CHANGED:'サーバーに登録されたGmailが変わりました。「GMBに接続」からやり直してください。',
  NOT_FOUND:'このURLでGMBの接続情報を取得できません。GMBのURLを確認してください。',
  SETUP_CLOSED:'GMBで初期設定を完了してから「GMBに接続」を押してください。',
  PROFILE_ARCHIVE_FULL:'保存済み接続先が上限に達したため、切り替えできません。',
  PROFILE_CHANGE_BLOCKED:'処理中の送信があるため、接続先を変更できません。',
  HOST_PERMISSION_REQUIRED:'Chromeでこの接続先へのアクセスを許可してください。',
  PROFILE_SAVE_UNCONFIRMED:'設定の保存結果を確認できませんでした。この画面を開き直して状態を確認してください。'
};
function enableControls(enabled){
  document.querySelectorAll(controls).forEach(control=>{control.disabled=!enabled;});
}
async function act(work){
  if(busy||!loaded)return;
  busy=true;
  enableControls(false);
  try{await work();}
  catch(e){
    const code=/^[A-Z_]{1,80}$/.test(e.message)?e.message:'REQUEST_FAILED';
    setResult(errors[code]||'接続を確認できませんでした（'+code+'）。');
  }
  finally{busy=false;enableControls(true);}
}
function showProfile(profile){
  $('origin').value=profile.origin;
  $('client').value=profile.clientId;
}
function showCurrent(info){
  $('current-connection').hidden=!info.profile;
  $('current-mailbox').textContent=info.profile?.gmailMailbox||'';
  $('current-origin').textContent=info.profile?.origin||'';
}
function showSavedProfiles(info){
  const previous=[...(info.saved_profiles||[])].reverse();
  savedProfiles=[...(info.profile?[info.profile]:[]),...previous].map(productProfile)
    .filter((profile,index,profiles)=>profiles.findIndex(other=>other.origin===profile.origin)===index);
  const select=$('saved-profiles');
  const placeholder=document.createElement('option');
  placeholder.value='';
  placeholder.textContent='接続先を選択';
  select.replaceChildren(placeholder);
  for(const [i,p] of savedProfiles.entries()){
    const option=document.createElement('option');
    option.value=String(i);
    option.textContent=p.origin;
    select.append(option);
  }
  $('saved-profiles-section').hidden=savedProfiles.length<2;
}
async function confirmGmail(selected,server){
  const saved=await request({type:'PRODUCT_CONFIRM_GMAIL',confirmationId:selected.confirmationId});
  const info=await request({type:'PRODUCT_INFO'});
  const profile=productProfile(info.profile);
  if(serverBinding(profile)!==serverBinding(server)||profile.gmailMailbox!==selected.gmailMailbox||saved.gmailMailbox!==profile.gmailMailbox)throw Error('PROFILE_SAVE_UNCONFIRMED');
  showCurrent(info);
  showSavedProfiles(info);
  setResult('GMBに接続済みです。利用するGmailを開いてください。すでに開いている場合はGmail画面を再読み込みしてください。');
}
async function loginInTab(server,local=false){
  const route=local?'PRODUCT_LOCAL':'PRODUCT_DEVICE';
  const challenge=await request({type:route+'_BEGIN',server});
  const link=$('device-link'),approval=$('device-approval'),cancel=$('device-cancel');
  link.href=challenge.url;
  $('device-code-section').hidden=local;
  $('device-code').textContent=challenge.userCode||'';
  approval.hidden=false;
  const stop=new AbortController();
  cancel.onclick=()=>stop.abort();
  setResult(local?'開いたタブでGMBにログインしてください。完了後、自動でGmailを読み込みます。':'Pocket IDで接続を承認してください。承認後、自動でGmailを読み込みます。');
  try{
    // Some mobile browsers only support opening the link directly from a click.
    try{await chrome.tabs.create({url:challenge.url});}catch{}
    while(!stop.signal.aborted){
      const result=await request({type:route+'_POLL',server});
      if(result.authenticated)return;
      if(stop.signal.aborted)break;
      await new Promise(resolve=>{
        const visible=()=>{if(!document.hidden)done();};
        const done=()=>{
          clearTimeout(timer);
          document.removeEventListener('visibilitychange',visible);
          stop.signal.removeEventListener('abort',done);
          resolve();
        };
        const timer=setTimeout(done,result.retryIn);
        document.addEventListener('visibilitychange',visible);
        stop.signal.addEventListener('abort',done,{once:true});
      });
    }
    await request({type:route+'_CANCEL',server});
    throw Error(local?'LOGIN_LOCAL_CANCELLED':'LOGIN_DEVICE_CANCELLED');
  }finally{
    cancel.onclick=null;
    approval.hidden=true;
    link.removeAttribute('href');
    $('device-code').textContent='';
  }
}
async function getGmail(server,pocket){
  if(!pocket){
    if(!(await request({type:'PRODUCT_LOCAL_STATUS',server})).authenticated)await loginInTab(server,true);
    setResult('利用するGmailを確認しています…');
    return request({type:'PRODUCT_DISCOVER_GMAIL',server});
  }
  try{return await request({type:'PRODUCT_DISCOVER_GMAIL',server});}
  catch(e){
    if(!['AUTH_REQUIRED','AUTH_REFRESH_UNAVAILABLE','AUTH_REFRESH_UNCONFIRMED'].includes(e.message))throw e;
    setResult('Pocket IDでログインしてください。');
    if($('device-login').checked)await loginInTab(server);
    else await request({type:'PRODUCT_LOGIN',server});
    setResult('利用するGmailを確認しています…');
    return await request({type:'PRODUCT_DISCOVER_GMAIL',server});
  }
}
$('saved-profiles').addEventListener('change',()=>{
  if(!$('saved-profiles').value)return;
  const selected=savedProfiles[Number($('saved-profiles').value)];
  if(selected){
    showProfile(selected);
    $('auth-method').value=selected.clientId?'pocket':'local';
    renderAuthMethod();
    setResult('「GMBに接続」を押すと、この接続先を確認します。');
  }
});
$('settings').addEventListener('submit',event=>{
  event.preventDefault();
  if(busy||!loaded)return;
  let profile,permission;
  let url;
  const enteredUrl=$('origin').value.trim();
  try{
    url=new URL(enteredUrl);
    if(url.username||url.password||url.search||url.hash||!['/','/setup','/setup/','/manage','/manage/'].includes(url.pathname))throw Error();
  }catch{
    setResult('GMBのURLを確認してください。例：http://192.168.0.1:18080');
    return;
  }
  const origin=url.origin;
  const pocket=$('auth-method').value==='pocket'&&!origin.startsWith('http:');
  try{
    const clientId=pocket?$('client').value.trim():'';
    if(pocket&&!clientId)throw Error();
    profile=productServer({version:1,origin,clientId,legacyExtensionsDisabled:true});
  }catch{
    setResult(pocket?'接続先URLと公開クライアントIDを確認してください。':'HTTPSのURL、またはLAN・VPN内のIPアドレスを指定したHTTPのURLを入力してください。');
    return;
  }
  try{
    permission=authorizedResume===profile.origin||chrome.permissions.request({origins:[profile.origin+'/*']});
    authorizedResume=null;
  }
  catch{setResult(errors.HOST_PERMISSION_REQUIRED);return;}
  act(async()=>{
    setResult('接続先を確認しています…');
    if(!await permission)throw Error('HOST_PERMISSION_REQUIRED');
    $('pocket-permission').hidden=true;
    let confirmed=false;
    try{
      const value=await getGmail(profile,pocket);
      if(!value.registered){
        setResult('GMBにGmailが登録されていません。GMBの初期設定または管理設定で登録してください。');
        return;
      }
      if(!value.applied){
        setResult('サーバーのGmail設定が反映待ちです。管理設定で反映してから「GMBに接続」を押してください。');
        return;
      }
      await confirmGmail(value,profile);
      confirmed=true;
    }catch(e){
      if(e.message!=='LOGIN_ISSUER_PERMISSION_REQUIRED')throw e;
      const {issuer}=await request({type:'PRODUCT_POCKET_ISSUER',server:profile});
      $('pocket-permission-origin').textContent=issuer;
      $('pocket-permission').hidden=false;
      $('pocket-permission-allow').onclick=async()=>{
        if($('origin').value.trim()!==enteredUrl||
           $('client').value.trim()!==profile.clientId||$('auth-method').value!=='pocket'){
          $('pocket-permission').hidden=true;return;
        }
        try{
          if(!await chrome.permissions.request({origins:[issuer+'/*']})){
            setResult('Pocket IDに接続するにはアクセスの許可が必要です。');return;
          }
          authorizedResume=origin;
          $('settings').requestSubmit();
        }catch{setResult('Pocket IDへのアクセス許可を確認できませんでした。');}
      };
      setResult('このGMBで使うPocket IDへのアクセスを許可してください。');
      return;
    }finally{
      if(!confirmed)void request({type:'PRODUCT_CANCEL_GMAIL',server:profile}).catch(()=>{});
    }
    showProfile(profile);
    if(!pocket){$('auth-method').value='local';renderAuthMethod();}
    await chrome.storage?.local?.set({'product-connection-auth-method':pocket?'pocket':'local'}).catch(()=>{});
  });
});
$('logout').addEventListener('click',()=>act(async()=>{
  await request({type:'PRODUCT_LOGOUT'});
  setResult('ログアウトしました。再開するには「GMBに接続」を押してください。');
}));

enableControls(false);
const renderAuthMethod=()=>{
  const http=$('origin').value.trim().startsWith('http:');
  const https=$('origin').value.trim().startsWith('https:');
  const method=$('auth-method');
  method.querySelector('[value="pocket"]').disabled=http;
  if(http)method.value='local';
  const pocket=method.value==='pocket';
  $('auth-method-field').hidden=!https;
  $('https-login-note').hidden=!https;
  $('local-login-note').hidden=https;
  $('pocket-client').hidden=!pocket;
  $('pocket-details').hidden=!pocket;
  $('device-login').closest('label').hidden=!pocket;
};
$('auth-method').addEventListener('change',renderAuthMethod);
$('origin').addEventListener('input',renderAuthMethod);
async function useNormalTab(){
  if(/Android/i.test(navigator.userAgent)||navigator.userAgentData?.platform==='Android')return true;
  if(chrome.runtime.id&&typeof chrome.identity?.launchWebAuthFlow!=='function')return true;
  const publicKey=chrome.runtime.getManifest?.().key;
  if(!publicKey||!chrome.runtime.id)return false;
  // The built-in redirect is registered for the ZIP's public identity. A CRX signer
  // can give the package a different ID, so default to device authorization there.
  const hash=await crypto.subtle.digest('SHA-256',Uint8Array.from(atob(publicKey),character=>character.charCodeAt(0)));
  const registeredId=Array.from(new Uint8Array(hash,0,16),byte=>String.fromCharCode(97+(byte>>4),97+(byte&15))).join('');
  return chrome.runtime.id!==registeredId;
}
if($('device-login')){
  const savedMode=(await chrome.storage?.local?.get('product-login-in-tab').catch(()=>({})))?.['product-login-in-tab'];
  $('device-login').checked=savedMode??await useNormalTab().catch(()=>true);
  $('device-login').addEventListener('change',()=>{
    chrome.storage.local.set({'product-login-in-tab':$('device-login').checked}).catch(()=>{});
  });
}
try{
  const info=await request({type:'PRODUCT_INFO'});
  $('callback').textContent=info.callback;
  $('extension-id').textContent=info.extensionId;
  if(info.server||info.profile)showProfile(info.server||info.profile);
  const storedMethod=(await chrome.storage?.local?.get('product-connection-auth-method').catch(()=>({})))?.['product-connection-auth-method'];
  $('auth-method').value=storedMethod??((info.server||info.profile)?.clientId?'pocket':'local');
  renderAuthMethod();
  showCurrent(info);
  showSavedProfiles(info);
  loaded=true;
  setResult('');
  enableControls(true);
}catch{setResult('接続設定を読み込めません。拡張機能の設定画面を開き直してください。');}

// Independent of server settings/auth; applies to the next explicit Gmail send.
const uiPrefsLoading=request({type:'PRODUCT_GET_UI_PREFERENCES'});
try{const prefs=await uiPrefsLoading;$('debug-mode').checked=prefs.debugMode===true;$('debug-mode').disabled=false;}
catch{$('debug-mode-result').textContent='確認画面の設定を読み込めません。';}
$('debug-mode').addEventListener('change',async()=>{
 const field=$('debug-mode'),desired=field.checked;field.disabled=true;
 try{const prefs=await request({type:'PRODUCT_SAVE_UI_PREFERENCES',preferences:{debugMode:desired}});field.checked=prefs.debugMode;$('debug-mode-result').textContent='保存しました。次の送信から適用します。';}
 catch{field.checked=!desired;$('debug-mode-result').textContent='設定を保存できませんでした。';}finally{field.disabled=false;}
});

const undoField=$('undo-send-seconds'),undoResult=$('undo-send-result');
if(undoField){
 try{const prefs=await uiPrefsLoading;undoField.value=String(prefs.undoSendSeconds??5);undoField.disabled=false;}
 catch{undoResult.textContent='取り消し時間を読み込めません。';}
 undoField.addEventListener('change',async()=>{const desired=Number(undoField.value);undoField.disabled=true;
  try{const prefs=await request({type:'PRODUCT_SAVE_UI_PREFERENCES',preferences:{undoSendSeconds:desired}});undoField.value=String(prefs.undoSendSeconds);undoResult.textContent='保存しました。次の送信から適用します。';}
  catch{undoResult.textContent='設定を保存できませんでした。開き直して確認してください。';}finally{undoField.disabled=false;}
 });
}

const autoRefresh=$('automatic-display-refresh'),autoRefreshResult=$('automatic-display-refresh-result');
if(autoRefresh){
 try{const prefs=await uiPrefsLoading;autoRefresh.checked=prefs.automaticDisplayRefresh!==false;autoRefresh.disabled=false;}
 catch{autoRefreshResult.textContent='表示更新の設定を読み込めません。';}
 autoRefresh.addEventListener('change',async()=>{const desired=autoRefresh.checked;autoRefresh.disabled=true;
  try{const prefs=await request({type:'PRODUCT_SAVE_UI_PREFERENCES',preferences:{automaticDisplayRefresh:desired}});autoRefresh.checked=prefs.automaticDisplayRefresh;autoRefreshResult.textContent='保存しました。Gmailを更新すると適用されます。';}
  catch{autoRefresh.checked=!desired;autoRefreshResult.textContent='保存できませんでした。';}finally{autoRefresh.disabled=false;}
 });
}

const attachmentPrefetch=$('attachment-prefetch'),attachmentPrefetchResult=$('attachment-prefetch-result');
if(attachmentPrefetch){
  const show=prefs=>{attachmentPrefetch.querySelector(prefs.attachmentPrefetch===false?'[value="on-send"]':'[value="before"]').checked=true;};
  try{show(await uiPrefsLoading);attachmentPrefetch.disabled=false;}
  catch{attachmentPrefetchResult.textContent='添付の設定を読み込めません。';}
  attachmentPrefetch.addEventListener('change',async()=>{
    const enabled=attachmentPrefetch.querySelector(':checked').value==='before';
    attachmentPrefetch.disabled=true;
    try{
      show(await request({type:'PRODUCT_SAVE_UI_PREFERENCES',preferences:{attachmentPrefetch:enabled}}));
      attachmentPrefetchResult.textContent='保存しました。次に開く作成画面から適用します。';
    }catch{
      show({attachmentPrefetch:!enabled});
      attachmentPrefetchResult.textContent='設定を保存できませんでした。';
    }finally{attachmentPrefetch.disabled=false;}
  });
}
