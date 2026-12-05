import {request,translator,icon,openExtensionPage} from './product-menu-model.js';
import {displayPreferences} from './product-display-preferences.js';
import {applyTheme,translatePage} from './product-display-editor.js';
import {productProfile} from './product-profile.js';
const $=id=>document.getElementById(id);let prefs=displayPreferences(),profile=null,checking=false,connectionKey='unchecked',sendKey='unknown',receiveKey=null,checkedAt=null;
const t=key=>translator(prefs.language)(key);const error=key=>$('error').textContent=t(key);
function paint(){
 applyTheme(prefs);translatePage(prefs);
 $('connection').textContent=t(connectionKey);
 $('connection-target').textContent=profile?.origin||'';
 $('send-state').textContent=t(sendKey);
 $('receive-state').hidden=!receiveKey;
 $('receive-state').textContent=receiveKey?t(receiveKey):'';
 $('checked-at').textContent=checkedAt?t('checked')+checkedAt.toLocaleTimeString():'';
 const loginRequired=connectionKey==='login';
 const canRetry=['offline','refreshUnavailable'].includes(connectionKey);
 $('check').hidden=!canRetry;
 $('check').textContent=t('retryConnection');
 $('setup').hidden=!loginRequired&&!['offline','unconfigured'].includes(connectionKey);
 $('setup').textContent=t(loginRequired?'openLoginSettings':'setup');
 const fault=loginRequired||canRetry||sendKey==='sendingError'||receiveKey==='receivingError';
 document.querySelector('header img').src=`icons/bridge-${fault?'error':connectionKey==='connected'?'on':'off'}-32.png`;
}
for(const n of document.querySelectorAll('[data-icon]'))n.replaceWith(icon(n.dataset.icon));
function connected(status,time){
 connectionKey='connected';sendKey=status.sending_state==='error'?'sendingError':status.sending_state==='ready'?'enabled':'disabled';
 receiveKey=({error:'receivingError',ready:'receivingReady',disabled:'receivingOff',unknown:'receivingUnknown'})[status.receiving_state]??null;
 checkedAt=new Date(time);$('connection').dataset.state='success';paint();
}
async function check(){if(checking||!profile)return;checking=true;$('check').disabled=true;
 if(connectionKey==='unchecked'){connectionKey='checking';$('connection').removeAttribute('data-state');paint();}
 try{const {capabilities:cap}=await request({type:'PRODUCT_STATUS'});
  const sending_state=cap.sending_state==='error'?'error':cap.send_enabled===true&&cap.commit_enabled===true&&cap.senders?.length>0?'ready':'disabled';
  connected({sending_state,receiving_state:cap.receiving_state},Date.now());
 }
 catch(e){
  $('connection').dataset.state='error';
  connectionKey=({AUTH_REQUIRED:'login',AUTH_REFRESH_UNCONFIRMED:'login',AUTH_REFRESH_UNAVAILABLE:'refreshUnavailable'})[e.message]??'offline';
  sendKey='unknown';receiveKey=null;checkedAt=null;
 }
 finally{checking=false;$('check').disabled=false;paint();}}
$('check').addEventListener('click',check);
for(const [id,page,section] of [['settings','connection.html','nas'],['setup','connection.html','nas'],['help','connection.html','help'],['compose','compose.html','']])$(id).addEventListener('click',()=>openExtensionPage(page,section).catch(()=>error('loadError')));
let openingManagement=false;
$('manage').addEventListener('click',async()=>{
 if(openingManagement)return;openingManagement=true;$('manage').disabled=true;
 try{const info=await request({type:'PRODUCT_INFO'});profile=productProfile(info.profile);paint();
  await chrome.tabs.create({url:new URL('/manage/',profile.origin).href});
 }catch{error('loadError');}
 finally{openingManagement=false;$('manage').disabled=!profile;}
});
const loadDisplay=request({type:'PRODUCT_DISPLAY_GET'}).then(value=>{prefs=displayPreferences(value);paint();}).catch(()=>error('loadError'));
try{const info=await request({type:'PRODUCT_INFO'});if(info.profile)profile=productProfile(info.profile);
 if(profile){
  $('manage').disabled=false;
  const status=info.connection_status;
  if(status)connected(status,status.checkedAt);
  if(!status||Date.now()-status.checkedAt>30000)await check();
 }else{connectionKey='unconfigured';paint();}
}catch{error('loadError');$('check').disabled=true;}
await loadDisplay;
chrome.storage.onChanged.addListener((changes,area)=>{if(area!=='local'||!changes['product-display-v1'])return;const value=displayPreferences(changes['product-display-v1'].newValue);prefs=value;paint();});
