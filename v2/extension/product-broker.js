import {PROFILE_KEY,SERVER_KEY,productProfile,productServer,profileServer,serverBinding,serverGmail,productBinding,gmailSender,extensionPage} from './product-profile.js';
import {pocketConnection,productLogin,productRedirect} from './product-login.js';
import {localLogin} from './product-local-login.js';
import {persistentLogin,persistentToken} from './product-persistent-login.js';
import {capabilities} from './product-capabilities.js';
import {httpsTransport,MAX_REQUEST} from './https-transport.js';
import {packEml} from './product-eml.js';
import {largeUploadFetch} from './product-large-upload.js';
import {receipt,validateDraft} from './protocol.js';
import {checkpointCleanupJournal,bindCleanupReceipt,cleanupEvidence,claimCleanupJournal} from './draft-cleanup-evidence.js';
import {UI_PREFERENCES_KEY,uiPreferences,updateUiPreferences} from './product-ui-preferences.js';
import {DISPLAY_KEY,displayPreferences,updateDisplay} from './product-display-preferences.js';
import {refreshGmailNative} from './product-native-refresh.js';
import {acceptedSend,publicOperationStatus} from './product-accepted-send.js';
import {recipientVault} from './product-recipient-vault.js';
import {materialTasks} from './product-material-tasks.js';

const hex=/^[a-f0-9]{32}$/;
const viewReceiptPath=/^\/v1\/operations\/([a-f0-9]{32})\/view-receipt$/;
const errors=new Set(['REPLY_CONTEXT_INVALID','REPLY_DRAFT_CHANGED','REPLY_CONTEXT_UNSUPPORTED','REPLY_TARGET_INVALID','REPLY_PARENT_NOT_UNIQUE','REPLY_SUBJECT_MISMATCH','SOURCE_MISSING','SOURCE_CHANGED','SOURCE_CHECK_UNAVAILABLE','CLOSED_SEND_UNAVAILABLE','ATTACHMENT_SIZE','BODY_SIZE','SUBJECT_INVALID','RECIPIENT_COUNT','RECIPIENT_NOT_ALLOWED','MIME_STRUCTURE_UNSUPPORTED','MIME_MULTIPLE_TEXT_PARTS','MIME_UNNAMED_PART_UNSUPPORTED','CLOSE_FAILED','AUTH_REQUIRED','AUTH_REFRESH_UNAVAILABLE','AUTH_REFRESH_UNCONFIRMED','PRODUCT_PROFILE_INVALID',
  'PROFILE_CHANGE_BLOCKED','PROFILE_ARCHIVE_FULL','AUTHORITY_CONFLICT','PROFILE_CHANGED','QUERY_EXISTING_OPERATION','CAPABILITIES_REJECTED',
  'EXTENSION_SESSION_UNAVAILABLE','EXTENSION_SESSION_REVOKE_UNAVAILABLE',
  'TOO_LATE_TO_CANCEL','CANCEL_UNCONFIRMED','ROUTE_REJECTED','BUSY','RECEIPT_CHANGED','JOURNAL_ARCHIVE_FULL','DRAFT_CLEANUP_UNAVAILABLE',
  'ACCESS_DENIED','NOT_FOUND','CONFLICT','RATE_LIMITED','API_UNAVAILABLE','CONNECTION_UNCONFIRMED','RESPONSE_INVALID','UI_PREFERENCES_INVALID','DISPLAY_INVALID','DISPLAY_CHANGED','DRAFT_CAPACITY_EXCEEDED','DRAFT_VERSION_CHANGED','DRAFT_GOOGLE_AUTH_REQUIRED','DRAFT_GOOGLE_ACCESS_DENIED','DRAFT_NOT_FOUND','DRAFT_RATE_LIMITED','DRAFT_PROVIDER_UNAVAILABLE','DRAFT_READ_FAILED','ATTACHMENT_SIZE','MIME_SIZE','INLINE_MIME_UNSUPPORTED','MIME_ATTACHMENT_AMBIGUOUS','MIME_CID_UNRESOLVED','MIME_CID_AMBIGUOUS']);
const sourceStates=new Set(['ENDED_KEEP','ENDED_DISCARDED','ENDED_DELETE_INTENT','ENDED_DELETE_UNKNOWN','ENDED_DRAFT_CHANGED','RETRY_RELEASED','PREPARING','NOT_PREPARED','BOUND','MISSING','CHANGED','DELETED','DIRECT_DONE','CLEANUP_HOLD','CLEANUP_SCOPE','DELETE_INTENT','CLEANUP_UNKNOWN']);
const loginErrors=new Set(["LOGIN_API_FAILED", "LOGIN_AUTHORIZE_FAILED", "LOGIN_CALLBACK_FAILED", "LOGIN_CALLBACK_REJECTED", "LOGIN_DISCOVERY_FAILED", "LOGIN_IN_PROGRESS", "LOGIN_TOKEN_FAILED", "LOGIN_VALIDATION_ACCESS_DURATION_FAILED", "LOGIN_VALIDATION_ACCESS_EXPIRED_FAILED", "LOGIN_VALIDATION_ACCESS_FUTURE_FAILED", "LOGIN_VALIDATION_ACCESS_HEADER_FAILED", "LOGIN_VALIDATION_ACCESS_SIGNATURE_FAILED", "LOGIN_VALIDATION_ACCESS_TIME_FAILED", "LOGIN_VALIDATION_AUDIENCE_FAILED", "LOGIN_VALIDATION_CLIENT_FAILED", "LOGIN_VALIDATION_HASH_FAILED", "LOGIN_VALIDATION_ID_HEADER_FAILED", "LOGIN_VALIDATION_ID_SIGNATURE_FAILED", "LOGIN_VALIDATION_ID_TIME_FAILED", "LOGIN_VALIDATION_LIFETIME_FAILED", "LOGIN_VALIDATION_SCOPE_FAILED", "LOGIN_VALIDATION_SESSION_FAILED", "LOGIN_VALIDATION_TOKEN_ID_FAILED", "USER_GESTURE_REQUIRED", "LOGIN_CALLBACK_TRANSACTION_FAILED", "LOGIN_CALLBACK_URL_FAILED", "LOGIN_CALLBACK_PARAMETERS_FAILED", "LOGIN_CALLBACK_ISSUER_FAILED", "LOGIN_CALLBACK_DENIED_FAILED", "LOGIN_CALLBACK_CODE_FAILED"]);
const fail=code=>{throw Error(code);};
const deviceRoutes=new Set(['PRODUCT_DEVICE_BEGIN','PRODUCT_DEVICE_POLL','PRODUCT_DEVICE_CANCEL']);
const localRoutes=new Set(['PRODUCT_LOCAL_STATUS','PRODUCT_LOCAL_BEGIN','PRODUCT_LOCAL_POLL','PRODUCT_LOCAL_CANCEL','PRODUCT_LOCAL_LOGOUT']);
const authScopeKey='product-auth-scope-v1';
const connectionRoutes=new Set([...localRoutes,...deviceRoutes,'PRODUCT_LOGIN','PRODUCT_DISCOVER_GMAIL','PRODUCT_POCKET_ISSUER']);
errors.add('LOGIN_ISSUER_PERMISSION_REQUIRED');
errors.add('LOGIN_DISCOVERY_FAILED');
for(const code of ['LOGIN_LOCAL_UNAVAILABLE','LOGIN_LOCAL_NETWORK'])loginErrors.add(code);
for(const code of ['LOGIN_DEVICE_UNAVAILABLE','LOGIN_DEVICE_EXPIRED','LOGIN_DEVICE_DENIED'])loginErrors.add(code);
errors.add('RECIPIENT_RECOVERY_REQUIRED');
errors.add('MATERIAL_INTERNAL_RECIPIENT');
for(const code of ['DELIVERY_ACTION_CHANGED','DELIVERY_ACTION_BUSY','DELIVERY_ACTION_UNAVAILABLE'])errors.add(code);
const exact=(v,keys)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).sort().join(',')===keys;
export function registerProductBroker(chromeAPI,{loginFactory=productLogin,pocketDiscovery=pocketConnection,transportFactory=httpsTransport,installGmail=async()=>{}}={}){
  const logins=new Map();
  let tail=Promise.resolve(),gmailCandidate;
  let displayTail=Promise.resolve();
  const uploadFetcher=largeUploadFetch(chromeAPI);
  let iconState,iconRevision=0,spinnerTimer,iconWrite=Promise.resolve(),connectionCheck,confirmedConnection;
  const sendingAvailable=cap=>cap.send_enabled===true&&cap.commit_enabled===true&&cap.senders.length>0;
  const iconSizes=[16,32,48,128];
  function connectionIcon(state,frame=0){
    if(typeof OffscreenCanvas!=='function'||state!=='checking'){
      const icon=state==='checking'?'off':state.endsWith('Fault')?'error':state;
      return {path:Object.fromEntries(iconSizes.map(size=>[size,`icons/bridge-${icon}-${size}.png`]))};
    }
    const imageData=Object.fromEntries(iconSizes.map(size=>{
      const context=new OffscreenCanvas(size,size).getContext('2d');
      context.scale(size/32,size/32);
      context.fillStyle='#20252b';context.beginPath();context.roundRect(0,0,32,32,7);context.fill();
      context.lineWidth=5;context.lineCap='round';
      context.strokeStyle='#566475';context.beginPath();context.arc(16,16,11,0,2*Math.PI);context.stroke();
      const angle=frame*Math.PI/4;
      context.strokeStyle='#a8dbff';context.beginPath();context.arc(16,16,11,angle,angle+Math.PI*1.2);context.stroke();
      return [size,context.getImageData(0,0,size,size)];
    }));
    return {imageData};
  }
  const showConnection=state=>{
    if(iconState===state)return iconWrite;
    iconState=state;
    const revision=++iconRevision;
    clearInterval(spinnerTimer);
    let frame=0,framePending=false;
    const write=first=>{
      if(framePending&&!first)return iconWrite;
      framePending=true;
      iconWrite=iconWrite.then(async()=>{
        if(revision!==iconRevision)return;
        try{
          await chromeAPI.action?.setIcon?.(connectionIcon(state,frame++));
          if(first){
            const label={off:'未接続',checking:'接続を確認中',on:'GMBに接続済み',error:'GMBに接続できません',sendFault:'GMBに接続済み・送信サービスに異常',receiveFault:'GMBに接続済み・受信サービスに異常',bothFault:'GMBに接続済み・送受信サービスに異常'};
            await chromeAPI.action?.setTitle?.({title:'Gmail Bridge 2.0 — '+label[state]});
            const badge={error:{text:'!',color:'#B3261E'},on:{text:'✓',color:'#146C43'}};
            if(state.endsWith('Fault'))badge[state]=badge.error;
            if(state==='checking'&&typeof OffscreenCanvas!=='function')badge.checking={text:'↻',color:'#1D5681'};
            if(badge[state])await chromeAPI.action?.setBadgeBackgroundColor?.({color:badge[state].color});
            await chromeAPI.action?.setBadgeText?.({text:badge[state]?.text??''});
          }
        }catch{} // An icon failure must not alter sending or connection results.
      }).finally(()=>{framePending=false;});
      return iconWrite;
    };
    if(state==='checking'&&typeof OffscreenCanvas==='function')spinnerTimer=setInterval(()=>write(false),120);
    return write(true);
  };
  const toolbarKey='product-toolbar-connection-v1';
  const popupStatusKey='product-popup-status-v1';
  const connectionSummary=cap=>({
    sending_state:cap.sending_state==='error'?'error':sendingAvailable(cap)?'ready':'disabled',
    receiving_state:cap.receiving_state,
  });
  const resetConnection=()=>{
    connectionCheck=null;
    confirmedConnection=null;
    return Promise.all([chromeAPI.storage.session.remove([toolbarKey,popupStatusKey]).catch(()=>{}),showConnection('off')]);
  };
  const restoreConnectionIcon=async()=>{
    const saved=(await chromeAPI.storage.session.get(toolbarKey).catch(()=>({})))[toolbarKey];
    return showConnection(['on','error','sendFault','receiveFault','bothFault'].includes(saved)?saved:'off');
  };
  const ready=Promise.all([chromeAPI.storage.local.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'}),
    chromeAPI.storage.session.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'}),restoreConnectionIcon()]);
  const serial=work=>{const task=tail.then(work,work);tail=task.catch(()=>{});return task;};
  const publishProtection=async(p,id,mode)=>{
    try{const tabs=await chromeAPI.tabs.query({url:'https://mail.google.com/*'});await Promise.all(tabs.map(t=>chromeAPI.tabs.sendMessage(t.id,{type:'PRODUCT_DRAFT_PROTECTION',profileBinding:productBinding(p),draftId:id,mode},{frameId:0}).catch(()=>{})));}catch{}
  };
  const publishCompleted=async(p,id,operationId,historyWaived)=>{
    const tabs=await chromeAPI.tabs.query({url:'https://mail.google.com/*'});
    await Promise.all(tabs.map(t=>chromeAPI.tabs.sendMessage(t.id,{type:'PRODUCT_SEND_COMPLETED',profileBinding:productBinding(p),draftId:id,operationId,...(historyWaived?{historyWaived:true}:{})},{frameId:0}).catch(()=>{})));
  };
  const storedProfile=async()=>productProfile((await chromeAPI.storage.local.get(PROFILE_KEY))[PROFILE_KEY]);
  const server=async()=>{const value=(await chromeAPI.storage.local.get(SERVER_KEY))[SERVER_KEY];return value?productServer(value):profileServer(await storedProfile());};
  const profile=async()=>{
    const data=await chromeAPI.storage.local.get([PROFILE_KEY,SERVER_KEY]);
    const p=productProfile(data[PROFILE_KEY]);
    const active=data[SERVER_KEY]?productServer(data[SERVER_KEY]):profileServer(p);
    if(serverBinding(p)!==serverBinding(active))fail('PROFILE_CHANGED');
    return p;
  };
  function authChrome(scope){
    if(!scope)return chromeAPI;
    const scoped=area=>({
      get:async key=>({[key]:(await area.get(scope+key))[scope+key]}),
      set:values=>area.set(Object.fromEntries(Object.entries(values).map(([key,value])=>[scope+key,value]))),
      remove:keys=>area.remove([keys].flat().map(key=>scope+key)),
    });
    return {runtime:chromeAPI.runtime,identity:chromeAPI.identity,storage:{
      local:scoped(chromeAPI.storage.local),session:scoped(chromeAPI.storage.session),
    }};
  }
  const scopeFor=s=>'product-server-auth:'+serverBinding(s)+':';
  const serverState=async()=>{
    const data=await chromeAPI.storage.local.get([SERVER_KEY,PROFILE_KEY,authScopeKey]);
    let active=null;
    try{active=data[SERVER_KEY]?productServer(data[SERVER_KEY]):profileServer(data[PROFILE_KEY]);}catch{}
    const binding=active?serverBinding(active):null;
    return {active,binding,scope:active&&data[authScopeKey]===binding?scopeFor(active):''};
  };
  const scopeForRequest=async s=>{
    const active=await serverState();
    return active.binding===serverBinding(s)?active.scope:scopeFor(s);
  };
  const loginKey=(s,scope)=>JSON.stringify([serverBinding(s),scope]);
  const serverAuth=async (s,scope)=>{
    if(s.origin.startsWith('http:'))fail('AUTH_REQUIRED');
    const key=loginKey(s,scope);
    if(!logins.has(key)){
      const pending=(async()=>{
        const identity=loginFactory===productLogin?await pocketDiscovery(s):undefined;
        if(identity&&identity.issuer!==s.origin&&!await chromeAPI.permissions.contains({origins:[identity.issuer+'/*']}))
          fail('LOGIN_ISSUER_PERMISSION_REQUIRED');
        return loginFactory(s,authChrome(scope),scope,identity);
      })();
      logins.set(key,pending);
      pending.catch(()=>{if(logins.get(key)===pending)logins.delete(key);});
    }
    return logins.get(key);
  };
  const accessAuth=async (s,scope)=>{
    scope??=await scopeForRequest(s);
    const local=localLogin(s,authChrome(scope));
    if(await local.token())return {
      sessions:{requireToken:async()=>await local.token()||fail('AUTH_REQUIRED'),invalidate:local.invalidate},
      continuity:async()=>null,
    };
    const saved=persistentLogin(s,authChrome(scope).storage.local);
    const row=await saved.load();
    if(row){
      if(!persistentToken(row))fail('AUTH_REQUIRED');
      return {
        sessions:{requireToken:async()=>persistentToken(await saved.load())||fail('AUTH_REQUIRED'),invalidate:saved.invalidate},
        continuity:async()=>null,
      };
    }
    if(!s.clientId)fail('AUTH_REQUIRED');
    return serverAuth(s,scope);
  };
  const retainLogin=async(s,scope,auth)=>{
    if(!auth.persistentSession)return;
    const persistent=persistentLogin(s,authChrome(scope).storage.local);
    await persistent.issue(await auth.sessions.requireToken());
    await auth.logout();
  };
  const connectionInfo=async (s,scope)=>{
    const auth=await accessAuth(s,scope);await auth.sessions.requireToken();
    const wire=transportFactory({origin:s.origin,sessions:auth.sessions,apiPrefix:'/beta',allowLocalHttp:true});
    return serverGmail(await wire('GET','/v1/connection'));
  };
  const authFor=async p=>{
    const auth=await accessAuth(profileServer(p));await auth.sessions.requireToken();return auth;
  };
  const connection=async p=>{
    const auth=await authFor(p);
    return transportFactory({origin:p.origin,sessions:auth.sessions,apiPrefix:'/beta',maxRequestBytes:MAX_REQUEST,uploadFetcher,allowLocalHttp:true});
  };
  const scopedCapabilities=(cap,p)=>{
    if(!cap.sender_bindings)return cap;
    const bindings=cap.sender_bindings.filter(b=>b.gmail_mailbox.toLowerCase()===p.gmailMailbox);
    const ready=bindings.length>0&&cap.send_enabled&&cap.commit_enabled;
    const value={...cap,senders:bindings.map(b=>b.id),sender_bindings:bindings,send_enabled:!!ready,commit_enabled:!!ready};
    if(!bindings.length)value.sending_state=cap.sending_state==='error'?'error':'disabled';
    delete value.sender_address;delete value.history_account_id;
    if(bindings.length===1)Object.assign(value,{sender_address:bindings[0].address,history_account_id:bindings[0].history_account_id});
    return capabilities(value);
  };
  const checkConnection=(p,{animate=false,reuse=false}={})=>{
    const binding=productBinding(p);
    if(connectionCheck?.binding===binding)return connectionCheck.task;
    const age=confirmedConnection?.binding===binding?Date.now()-confirmedConnection.checkedAt:Infinity;
    if(reuse&&age>=0&&age<15000)return Promise.resolve(confirmedConnection.cap);
    const check={binding};connectionCheck=check;
    if(animate||!iconState||['off','error'].includes(iconState))void showConnection('checking');
    const publish=async(state,cap)=>{
      if(connectionCheck!==check)return;
      const checkedAt=Date.now();
      confirmedConnection=cap?{binding,checkedAt,cap}:null;
      await Promise.all([
        chromeAPI.storage.session.set({[toolbarKey]:state,[popupStatusKey]:cap?{binding,checkedAt,...connectionSummary(cap)}:null}).catch(()=>{}),
        showConnection(state),
      ]);
    };
    check.task=(async()=>{
      try{
        const transport=await connection(p);
        const cap=scopedCapabilities(capabilities(await transport('GET','/v1/capabilities')),p);
        const sendFault=cap.sending_state==='error',receiveFault=cap.receiving_state==='error';
        await publish(sendFault?(receiveFault?'bothFault':'sendFault'):receiveFault?'receiveFault':'on',cap);
        return cap;
      }catch(error){
        await publish('error');
        throw error;
      }finally{if(connectionCheck===check)connectionCheck=null;}
    })();
    return check.task;
  };
  const journalKey=async(p,id)=>{
    if(typeof id!=='string'||! /^[\w-]{1,160}$/.test(id))fail('ROUTE_REJECTED');
    const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(productBinding(p)+'\0'+id));
    return 'product-operation-v1-'+Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
  };
  const accepted=chromeAPI.alarms?acceptedSend({chromeAPI,serial,ready,profile,binding:productBinding,connection,journalKey,publish:publishProtection,publishCompleted}):null;
  const metadataKey=async(prefix,binding,id)=>{
    if(typeof id!=='string'||! /^[\w-]{1,160}$/.test(id))fail('ROUTE_REJECTED');
    const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(binding+'\0'+id));
    return prefix+Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
  };
  const recovery=recipientVault({storage:chromeAPI.storage.local,
    keyFor:(binding,id)=>metadataKey('product-recipient-v1-',binding,id),
    preferenceKeyFor:(binding,id)=>metadataKey('product-draft-preferences-v1-',binding,id)});
  const materials=chromeAPI.alarms?materialTasks({chromeAPI,serial,ready,profile,binding:productBinding,connection,recovery}):null;
  async function clearAuthentication({active,scope}){
    if(!active)return;
    try{
      await localLogin(active,authChrome(scope)).logout();
      const {local,session}=authChrome(scope).storage;
      const persistent=await persistentLogin(active,local).logout();
      if(!persistent&&active.clientId&&active.origin.startsWith('https:'))await (await serverAuth(active,scope)).logout();
      await session.remove(['product-auth:bridge-api-session-v1','product-auth:pending-oidc-v1','product-auth:pending-device-oidc-v1']);
      await local.remove('product-auth:bridge-oidc-refresh-v1');
    }finally{logins.delete(loginKey(active,scope));}
  }
  async function saveProfile(p,old,preserve,active,scope){
    if(!await chromeAPI.permissions.contains({origins:[p.origin+'/*']}))fail('ROUTE_REJECTED');
    const changingServer=active.binding!==serverBinding(p);
    let retained=null;
    if(old&&productBinding(old)!==productBinding(p)){
      const all=await chromeAPI.storage.local.get(null);
      // Keep operation records associated with their original Gmail profile.
      const operations=Object.entries(all).filter(([key])=>key.startsWith('product-operation-v1-'));
      if(operations.length&&!preserve||changingServer&&operations.some(([,row])=>
        row?.closed?.protection==='sending'||row?.closed?.accepted?.state==='WAITING'))fail('PROFILE_CHANGE_BLOCKED');
      retained=(all['product-saved-profiles-v1']||[]).map(productProfile);
      if(!retained.some(item=>productBinding(item)===productBinding(old)))retained.push(old);
      if(retained.length>16)fail('PROFILE_ARCHIVE_FULL');
    }
    // The selected profile and its authorization scope become active together.
    // A failed connection or storage write leaves the previous selection usable.
    await chromeAPI.storage.local.set({[PROFILE_KEY]:p,[SERVER_KEY]:profileServer(p),
      ...(scope||active.scope?{[authScopeKey]:scope?serverBinding(p):null}:{}),
      ...(retained?{'product-saved-profiles-v1':retained}:{})});
    await resetConnection();
    if(changingServer)await clearAuthentication(active).catch(()=>{});
  }
  async function route(m,sender,timing){
    await ready;
    const gmail=gmailSender(sender,chromeAPI.runtime.id),settings=extensionPage(sender,chromeAPI,'connection.html'),
      compose=extensionPage(sender,chromeAPI,'compose.html'),popup=extensionPage(sender,chromeAPI,'popup.html');
    if(!gmail&&!settings&&!compose&&!popup||sender.frameId!==undefined&&sender.frameId!==0)fail('ROUTE_REJECTED');
    if(gmail){
      const tab=await chromeAPI.tabs.get(sender.tab.id);
      if(!gmailSender({...sender,url:tab.url},chromeAPI.runtime.id)
        ||new URL(tab.url).pathname!==new URL(sender.url).pathname)fail('ROUTE_REJECTED');
    }
    if((settings||compose||popup)&&exact(m,'type')&&m.type==='PRODUCT_DISPLAY_GET')return displayPreferences((await chromeAPI.storage.local.get(DISPLAY_KEY))[DISPLAY_KEY]);
    if(settings&&exact(m,'expectedRevision,preferences,type')&&m.type==='PRODUCT_DISPLAY_SAVE'){
      const value=updateDisplay((await chromeAPI.storage.local.get(DISPLAY_KEY))[DISPLAY_KEY],m.preferences,m.expectedRevision);
      await chromeAPI.storage.local.set({[DISPLAY_KEY]:value});
      // Public presentation values only. Never forward storage events or auth data.
      try{const p=await profile(),tabs=await chromeAPI.tabs.query({url:'https://mail.google.com/*'});await Promise.all(tabs.map(t=>chromeAPI.tabs.sendMessage(t.id,{type:'PRODUCT_DISPLAY_CHANGED',profileBinding:productBinding(p),preferences:value},{frameId:0}).catch(()=>{})));}catch{}
      return value;
    }
    if((settings||compose)&&exact(m,'type')&&m.type==='PRODUCT_GET_UI_PREFERENCES')return uiPreferences((await chromeAPI.storage.local.get(UI_PREFERENCES_KEY))[UI_PREFERENCES_KEY]);
    if(settings&&exact(m,'preferences,type')&&m.type==='PRODUCT_SAVE_UI_PREFERENCES'){
      const value=updateUiPreferences((await chromeAPI.storage.local.get(UI_PREFERENCES_KEY))[UI_PREFERENCES_KEY],m.preferences);
      await chromeAPI.storage.local.set({[UI_PREFERENCES_KEY]:value});
      try{
        const p=await profile(),tabs=await chromeAPI.tabs.query({url:'https://mail.google.com/*'});
        await Promise.all(tabs.map(t=>chromeAPI.tabs.sendMessage(t.id,{type:'PRODUCT_UI_PREFERENCES_CHANGED',profileBinding:productBinding(p),preferences:value},{frameId:0}).catch(()=>{})));
      }catch{}
      return value;
    }
    if((settings||popup)&&exact(m,'type')&&m.type==='PRODUCT_INFO'){
      let p=null,s=null;try{p=await storedProfile();}catch{}try{s=await server();}catch{}
      if(popup){
        const snapshot=(await chromeAPI.storage.session.get(popupStatusKey).catch(()=>({})))[popupStatusKey];
        const matching=p&&s&&snapshot?.binding===productBinding(p)&&serverBinding(p)===serverBinding(s);
        const age=matching?Date.now()-snapshot.checkedAt:Infinity;
        return {profile:p,connection_status:age>=0&&age<=90000?snapshot:null};
      }
      const saved=(await chromeAPI.storage.local.get('product-saved-profiles-v1'))['product-saved-profiles-v1']||[];
      return {profile:p,server:s,saved_profiles:saved.map(productProfile),callback:productRedirect(chromeAPI),extensionId:chromeAPI.runtime.id};
    }
    if(settings&&connectionRoutes.has(m.type)&&(exact(m,'type')||exact(m,'server,type'))){
      const s=m.server?productServer(m.server):await server();
      if(m.server&&!await chromeAPI.permissions.contains({origins:[s.origin+'/*']}))fail('ROUTE_REJECTED');
      if(m.type==='PRODUCT_POCKET_ISSUER')return {issuer:(await pocketDiscovery(s)).issuer};
      const active=await serverState();
      const scope=active.binding===serverBinding(s)?active.scope:scopeFor(s);
      const local=localLogin(s,authChrome(scope));
      if(m.type==='PRODUCT_DISCOVER_GMAIL'){
        gmailCandidate=null;
        let previous=null;try{previous=await storedProfile();}catch{}
        if(s.clientId&&!await local.token()){
          const saved=await persistentLogin(s,authChrome(scope).storage.local).load();
          if(!saved&&(await serverAuth(s,scope)).persistentSession)fail('AUTH_REQUIRED');
        }
        const value=await connectionInfo(s,scope);
        if(!value.gmail)return {registered:false};
        const p=productProfile({...s,gmailMailbox:value.gmail.mailbox}),id=crypto.randomUUID();
        gmailCandidate={id,server:s,scope,profile:p,metadata:value,active:active.binding,
          previous:previous?productBinding(previous):null,deadline:Date.now()+300000};
        return {registered:true,confirmationId:id,gmailMailbox:p.gmailMailbox,currentMailbox:previous?.gmailMailbox||null,applied:value.applied};
      }
      if(m.type==='PRODUCT_LOCAL_STATUS')return {authenticated:await local.status()};
      if(m.type==='PRODUCT_LOCAL_BEGIN')return local.begin();
      if(m.type==='PRODUCT_LOCAL_POLL')return local.poll();
      if(m.type==='PRODUCT_LOCAL_LOGOUT'){await local.logout();return {};}
      if(m.type==='PRODUCT_LOCAL_CANCEL'){await local.cancel();return {};}
      const auth=await serverAuth(s,scope);
      if(m.type==='PRODUCT_LOGIN'){
        await local.logout();await auth.login({interactive:true});
        await retainLogin(s,scope,auth);
        return {authenticated:true};
      }
      if(m.type==='PRODUCT_DEVICE_BEGIN'){await local.logout();return auth.beginDevice();}
      if(m.type==='PRODUCT_DEVICE_POLL'){
        const result=await auth.pollDevice();
        if(result.authenticated)await retainLogin(s,scope,auth);
        return result;
      }
      await auth.cancelDevice();return {};
    }
    if(settings&&exact(m,'confirmationId,type')&&m.type==='PRODUCT_CONFIRM_GMAIL'){
      const candidate=gmailCandidate;
      if(!candidate||candidate.id!==m.confirmationId||candidate.deadline<Date.now())fail('GMAIL_CONFIRMATION_EXPIRED');
      gmailCandidate=null;
      const active=await serverState();
      let previous=null;try{previous=await storedProfile();}catch{}
      if(candidate.active!==active.binding||candidate.previous!==(previous?productBinding(previous):null))fail('PROFILE_CHANGED');
      const current=await connectionInfo(candidate.server,candidate.scope);
      if(!current.applied||JSON.stringify(current)!==JSON.stringify(candidate.metadata))fail('SERVER_GMAIL_CHANGED');
      await saveProfile(candidate.profile,previous,true,active,candidate.scope);
      return {saved:true,gmailMailbox:candidate.profile.gmailMailbox};
    }
    if(settings&&m.type==='PRODUCT_CANCEL_GMAIL'&&(exact(m,'type')||exact(m,'server,type'))){
      if(!m.server){gmailCandidate=null;return {cancelled:true};}
      const s=productServer(m.server),binding=serverBinding(s);
      if(gmailCandidate&&serverBinding(gmailCandidate.server)===binding)gmailCandidate=null;
      if((await serverState()).binding!==binding&&await chromeAPI.permissions.contains({origins:[s.origin+'/*']})){
        await clearAuthentication({active:s,scope:scopeFor(s)}).catch(()=>{});
      }
      return {cancelled:true};
    }
    if(settings&&exact(m,'type')&&m.type==='PRODUCT_LOGOUT'){
      const active=await serverState();
      if(!active.active)fail('AUTH_REQUIRED');
      await clearAuthentication(active);
      gmailCandidate=null;await resetConnection();return {authenticated:false};
    }
    if(settings&&(exact(m,'profile,type')||exact(m,'expectedProfileBinding,preserveRecords,profile,type'))&&m.type==='PRODUCT_SAVE_PROFILE'){
      const preserve=Object.hasOwn(m,'preserveRecords');
      if(preserve&&(m.preserveRecords!==true||typeof m.expectedProfileBinding!=='string'))fail('ROUTE_REJECTED');
      const p=productProfile(m.profile);
      let old=null;try{old=await storedProfile();}catch{}
      if(preserve&&(!old||m.expectedProfileBinding!==productBinding(old)))fail('PROFILE_CHANGED');
      const active=await serverState();
      await saveProfile(p,old,preserve,active,active.binding===serverBinding(p)?active.scope:'');
      return {saved:true};
    }
    const p=await profile();
    if(gmail&&m?.type==='PRODUCT_NATIVE_REFRESH'&&exact(m,'messageId,profileBinding,threadId,type,url')){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      const tab=await chromeAPI.tabs.get(sender.tab.id);
      const saved=(await chromeAPI.storage.session.get('product-sdk-grant-'+sender.tab.id))['product-sdk-grant-'+sender.tab.id];
      if(!sender.documentId||saved?.state!=='ready'||saved.documentId!==sender.documentId||saved.profileBinding!==m.profileBinding||m.url!==tab.url)fail('ROUTE_REJECTED');
      if(m.threadId!==null&&!(typeof m.threadId==='string'&&/^[a-f0-9]{1,32}$/.test(m.threadId))||m.messageId!==null&&!(typeof m.messageId==='string'&&/^[a-f0-9]{1,32}$/.test(m.messageId)))fail('ROUTE_REJECTED');
      const results=await chromeAPI.scripting.executeScript({target:{tabId:sender.tab.id,documentIds:[sender.documentId]},world:'MAIN',func:refreshGmailNative,args:[{url:m.url,mailbox:p.gmailMailbox,threadId:m.threadId,messageId:m.messageId}]});
      const value=results?.[0]?.result;
      if(!value||value.version!==1||typeof value.code!=='string'||!/^[A-Z_]{1,50}$/.test(value.code))fail('RESPONSE_INVALID');
      return {version:1,code:value.code,thread:value.thread===true,list:value.list===true,editorsPreserved:value.editorsPreserved===true,...(['REDRAWN','UNAVAILABLE','AMBIGUOUS','CONTEXT_CHANGED'].includes(value.countView)?{countView:value.countView}:{})};
    }
    if(gmail&&exact(m,'profileBinding,type')&&m.type==='PRODUCT_DISPLAY_GET'){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      return displayPreferences((await chromeAPI.storage.local.get(DISPLAY_KEY))[DISPLAY_KEY]);
    }
    if(gmail&&exact(m,'profileBinding,type')&&m.type==='PRODUCT_GET_UI_PREFERENCES'){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      return uiPreferences((await chromeAPI.storage.local.get(UI_PREFERENCES_KEY))[UI_PREFERENCES_KEY]);
    }
    if(gmail&&m?.type==='PRODUCT_COMPOSE_REPLY'&&exact(m,'messageId,profileBinding,type')){
      if(m.profileBinding!==productBinding(p)||typeof m.messageId!=='string'||! /^[a-f0-9]{1,40}$/.test(m.messageId))fail('ROUTE_REJECTED');
      const wire=await connection(p),cap=scopedCapabilities(capabilities(await wire('GET','/v1/capabilities')),p);
      const gids=[...new Set((cap.sender_bindings||[]).map(b=>b.history_account_id))];
      if(!cap.compose_direct_send||gids.length!==1)fail('ROUTE_REJECTED');
      const value=await wire('GET','/v1/gmail/accounts/'+gids[0]+'/compose-reply/'+m.messageId);
      if(value?.target!==m.messageId||typeof value.context!=='string'||!value.context.startsWith('reply-compose-v1.')||value.context.length>16000)fail('RESPONSE_INVALID');
      return value.context;
    }
    if(gmail&&m?.type==='PRODUCT_REPLY_SOURCE'&&exact(m,'messageId,profileBinding,type')){
      if(m.profileBinding!==productBinding(p)||typeof m.messageId!=='string'||! /^[a-f0-9]{1,40}$/.test(m.messageId))fail('ROUTE_REJECTED');
      const wire=await connection(p),cap=scopedCapabilities(capabilities(await wire('GET','/v1/capabilities')),p);
      if(!cap.sent_material_send)return {available:false};
      const gids=[...new Set((cap.sender_bindings||[]).map(b=>b.history_account_id))];if(gids.length!==1)fail('ROUTE_REJECTED');
      const value=await wire('GET','/v1/gmail/accounts/'+gids[0]+'/reply-source/'+m.messageId);
      const mail=v=>typeof v==='string'&& /^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(v);
      if(value.message_id!==m.messageId||!mail(value.sender)||['to','cc','reply_to'].some(k=>!Array.isArray(value[k])||value[k].length>100||!value[k].every(mail)))fail('RESPONSE_INVALID');
      return {available:true,message_id:m.messageId,sender:value.sender,...Object.fromEntries(['to','cc','reply_to'].map(k=>[k,value[k]]))};
    }
    if(gmail&&['PRODUCT_MATERIAL_BEGIN','PRODUCT_MATERIAL_ARM','PRODUCT_MATERIAL_LIST','PRODUCT_MATERIAL_CHECK','PRODUCT_MATERIAL_CANCEL','PRODUCT_MATERIAL_REEDIT'].includes(m?.type)){
      if(m.profileBinding!==productBinding(p)||!materials)fail('PROFILE_CHANGED');
      const keys=m.type==='PRODUCT_MATERIAL_LIST'?'profileBinding,type':m.type==='PRODUCT_MATERIAL_BEGIN'?'draftId,profileBinding,type':'draftId,operationId,profileBinding,type';
      if(!exact(m,keys)||m.type!=='PRODUCT_MATERIAL_LIST'&&(typeof m.draftId!=='string'||! /^[\w-]{1,160}$/.test(m.draftId))||m.operationId!==undefined&&!hex.test(m.operationId))fail('ROUTE_REJECTED');
      return materials.route(p,m);
    }
    if(gmail&&['PRODUCT_RECIPIENT_LOAD','PRODUCT_RECIPIENT_PREPARE','PRODUCT_RECIPIENT_TRANSITION'].includes(m?.type)){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      const binding=productBinding(p);
      if(m.type==='PRODUCT_RECIPIENT_LOAD'&&exact(m,'draftId,profileBinding,type'))return recovery.load(binding,m.draftId);
      if(m.type==='PRODUCT_RECIPIENT_PREPARE'&&exact(m,'draftId,profileBinding,snapshot,type'))return recovery.prepare(binding,m.draftId,m.snapshot);
      if(m.type==='PRODUCT_RECIPIENT_TRANSITION'&&exact(m,'draftId,operationId,phase,profileBinding,revision,type')){
        const current=await recovery.load(binding,m.draftId);
        if(current?.phase==='DISPATCHED'&&m.phase==='RESTORING'){
          const task=(await chromeAPI.storage.local.get('product-material-v1-'+current.operationId))['product-material-v1-'+current.operationId];
          if(task?.status?.state!=='CANCELLED')fail('RECIPIENT_RECOVERY_REQUIRED');
          return recovery.transition(binding,m.draftId,m.operationId,m.revision,m.phase,{cancelled:true});
        }
        return recovery.transition(binding,m.draftId,m.operationId,m.revision,m.phase);
      }
      fail('ROUTE_REJECTED');
    }
    if(gmail&&['PRODUCT_DRAFT_PREFERENCES_GET','PRODUCT_DRAFT_PREFERENCES_SAVE'].includes(m?.type)){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      const saving=m.type==='PRODUCT_DRAFT_PREFERENCES_SAVE';
      if(!exact(m,saving?'draftId,preferences,profileBinding,type':'draftId,profileBinding,type'))fail('ROUTE_REJECTED');
      const key=(await journalKey(p,m.draftId)).replace('product-operation-v1-','product-draft-preferences-v1-');
      const valid=v=>exact(v,'bridgeOn,senderId')&&typeof v.bridgeOn==='boolean'&&(v.senderId===null||typeof v.senderId==='string'&&/^[a-z0-9_-]{1,64}$/.test(v.senderId));
      if(saving){if(!valid(m.preferences))fail('ROUTE_REJECTED');await chromeAPI.storage.local.set({[key]:m.preferences});return m.preferences;}
      const value=(await chromeAPI.storage.local.get(key))[key];
      if(value===undefined)return null;
      if(!valid(value))fail('ROUTE_REJECTED');return value;
    }
    if((settings||compose||popup)&&exact(m,'type')&&m.type==='PRODUCT_STATUS'){
      const cap=await checkConnection(p,{animate:true}),auth=await accessAuth(profileServer(p));
      return {authenticated:true,capabilities:cap,gmailMailbox:p.gmailMailbox,profileBinding:productBinding(p),
        continuity:await auth.continuity()};
    }
    if(gmail&&exact(m,'type')&&m.type==='PRODUCT_BOOTSTRAP')return {gmailMailbox:p.gmailMailbox,profileBinding:productBinding(p)};
    const composeStatus=m.type==='PRODUCT_SENDING_STATE'&&m.includeSenders===true&&exact(m,'includeSenders,profileBinding,type');
    if(gmail&&(composeStatus||exact(m,'profileBinding,type')&&['PRODUCT_SENDERS','PRODUCT_REGISTERED_SENDERS','PRODUCT_SENDING_STATE'].includes(m.type))){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      const cap=await checkConnection(p,{reuse:composeStatus}),available=sendingAvailable(cap);
      const bindings=cap.sender_bindings??cap.senders.map(id=>({id,address:cap.sender_address}));
      if(m.type==='PRODUCT_SENDING_STATE'){
        const reason=available?null:cap.sending_state==='error'?'SEND_ERROR':!cap.send_enabled||!cap.commit_enabled?'SEND_DISABLED':'SENDER_UNAVAILABLE';
        if(!composeStatus)return {available,reason};
        return {available,reason,senders:available?bindings.map(({id,address})=>({id,address})):[],
          capabilities:{sender_bindings:cap.sender_bindings,sent_material_send:cap.sent_material_send,
            closed_draft_send:cap.closed_draft_send,compose_direct_send:cap.compose_direct_send,attachment_limits:cap.attachment_limits}};
      }
      return {senders:available||m.type==='PRODUCT_REGISTERED_SENDERS'?bindings.map(({id,address})=>({id,address})):[]};
    }
    if(gmail&&exact(m,'profileBinding,type')&&m.type==='PRODUCT_OPEN_SETTINGS'){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      await chromeAPI.runtime.openOptionsPage();return {opened:true};
    }
    if(gmail&&exact(m,'profileBinding,type')&&m.type==='PRODUCT_START'){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      void checkConnection(p).catch(()=>{});
      await installGmail(sender,p);return {gmailMailbox:p.gmailMailbox};
    }
    if(gmail&&m?.type==='inboxsdk__injectPageWorld'&&exact(m,'type')){
      await installGmail(sender,p,{pageWorld:true});return true;
    }
    if(gmail&&m?.type==='PRODUCT_CLOSED_LIST'&&exact(m,'profileBinding,type')){
      if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
      const all=await chromeAPI.storage.local.get(null),rows=[];
      for(const [key,row] of Object.entries(all))if(key.startsWith('product-operation-v1-')&&row?.closed?.profileBinding===m.profileBinding&&hex.test(row.operation_id||'')){
        const finished=row.closed.phase==='FINISHED';
        const source=row.closed.observedStatus;
        if(finished&&(source?.state!=='COMPLETED'||source.source_state!=='DELETED'||source.delivery_issue!=='HISTORY_WAIVED'))continue;
        if(key!==await journalKey(p,row.closed.draftId))continue;
        rows.push({operationId:row.operation_id,draftId:row.closed.draftId,phase:row.closed.phase,...(row.closed.protection?{protection:row.closed.protection}:{}),...(row.closed.accepted?{accepted:{state:row.closed.accepted.state,deadline:row.closed.accepted.deadline}}:{})});
      }
      // Released historical entries must not crowd unresolved protected drafts
      // out of restoration. The server's active-operation limit is 100.
      return [...rows.filter(r=>r.phase==='FINISHED').slice(-128),
        ...rows.filter(r=>r.phase!=='FINISHED'&&r.protection==='released').slice(-25),
        ...rows.filter(r=>r.phase!=='FINISHED'&&r.protection!=='released').slice(-100)];
    }
    if(settings||popup)fail('ROUTE_REJECTED');
    if(!['PRODUCT_API','PRODUCT_JOURNAL_LOAD','PRODUCT_JOURNAL_SAVE','PRODUCT_JOURNAL_BEGIN_REVISION','PRODUCT_CLEANUP_CLAIM','PRODUCT_CLOSED_BEGIN','PRODUCT_CLOSED_CHECKPOINT','PRODUCT_CLOSED_RELEASE','PRODUCT_CLOSED_ACCEPT','PRODUCT_CLOSED_CANCEL','PRODUCT_CLOSED_STATUS','PRODUCT_HISTORY_WATCH','PRODUCT_OPEN_DELIVERY_REVIEW','PRODUCT_DELIVERY_ACTION','PRODUCT_RETRY_CLEANUP'].includes(m?.type))fail('ROUTE_REJECTED');
    const id=m?.draftId;
    if(typeof id!=='string'||! /^[\w-]{1,160}$/.test(id)||(!gmail&&!id.startsWith('standalone-')))fail('ROUTE_REJECTED');
    // Every request binds the immutable connection profile. An old page may not
    // submit its in-memory message to a newly selected NAS or Gmail mailbox.
    if(m.profileBinding!==productBinding(p))fail('PROFILE_CHANGED');
    const key=await journalKey(p,id),saved=(await chromeAPI.storage.local.get(key))[key];
    if(gmail&&m.type==='PRODUCT_RETRY_CLEANUP'&&exact(m,'draftId,operationId,profileBinding,type')){
      const closed=saved?.closed,observed=closed?.observedStatus;
      if(!hex.test(m.operationId||'')||m.operationId!==saved?.operation_id||closed?.draftId!==id||
         closed.profileBinding!==m.profileBinding||observed?.state!=='COMPLETED'||
         observed.source_state!=='CLEANUP_UNKNOWN')fail('DELIVERY_ACTION_CHANGED');
      const wire=await connection(p);
      const result=await wire('POST','/v1/operations/'+m.operationId+'/retry-cleanup',
        {draft_id:id,gmail_account_id:closed.gmailId});
      if(result?.accepted!==true)fail('RESPONSE_INVALID');
      return null;
    }
    if(gmail&&m.type==='PRODUCT_DELIVERY_ACTION'&&exact(m,'action,draftId,generation,operationId,profileBinding,type')){
      const closed=saved?.closed,observed=closed?.observedStatus;
      if(!hex.test(m.operationId||'')||m.operationId!==saved?.operation_id||closed?.draftId!==id||
         closed.profileBinding!==m.profileBinding||!['keep','retry'].includes(m.action)||
         !Number.isSafeInteger(m.generation)||m.generation<0||observed?.retry_generation!==m.generation||
         !['FAILED','UNKNOWN'].includes(observed?.state))fail('DELIVERY_ACTION_CHANGED');
      const wire=await connection(p);
      const result=await wire('POST','/v1/operations/'+m.operationId+'/delivery-action',
        {draft_id:id,gmail_account_id:closed.gmailId,generation:m.generation,action:m.action});
      if(result?.accepted!==true)fail('RESPONSE_INVALID');
      const protection=m.action==='retry'?'sending':'released';
      const accepted=closed.accepted?{accepted:{...closed.accepted,state:m.action==='retry'?'REVIEW':'CANCELLED'}}:{};
      const terminal=m.action==='keep'?{phase:'FINISHED',observedStatus:{...observed,state:'CANCELLED',source_state:'ENDED_KEEP'}}:{};
      await chromeAPI.storage.local.set({[key]:{...saved,closed:{...closed,...accepted,...terminal,protection}}});
      await publishProtection(p,id,protection);
      return null;
    }
    if(gmail&&m.type==='PRODUCT_OPEN_DELIVERY_REVIEW'&&exact(m,'draftId,profileBinding,type')){
      if(!hex.test(saved?.operation_id||'')||saved.closed?.draftId!==id||saved.closed.profileBinding!==m.profileBinding||
         (saved.closed.protection!=='review'&&saved.closed.observedStatus?.state!=='FAILED'))fail('QUERY_EXISTING_OPERATION');
      await chromeAPI.tabs.create({url:new URL('/manage/#delivery/'+saved.operation_id,p.origin).href});
      return null;
    }
    if(gmail&&m.type==='PRODUCT_CLOSED_STATUS'&&exact(m,'draftId,operationId,profileBinding,type')){
      if(!hex.test(m.operationId||'')||saved?.operation_id!==m.operationId||!saved.closed)fail('QUERY_EXISTING_OPERATION');
      if(saved.closed.protection==='review')return {cached:false};
      return saved.closed.accepted&&accepted?accepted.status(key,saved):{cached:false};
    }
    if(gmail&&m.type==='PRODUCT_HISTORY_WATCH'&&exact(m,'draftId,operationId,profileBinding,type')){
      if(!hex.test(m.operationId||'')||saved?.operation_id!==m.operationId||!saved.closed||!accepted)fail('QUERY_EXISTING_OPERATION');
      return accepted.checkHistory(key,saved);
    }
    if(m.type==='PRODUCT_JOURNAL_LOAD'&&exact(m,'draftId,profileBinding,type'))return saved||null;
    if(gmail&&m.type==='PRODUCT_CLOSED_RELEASE'&&exact(m,'draftId,profileBinding,type')){
      const safe=!saved?.closed||saved.closed.protection==='released'||!saved.closed.accepted&&['STARTING','CLOSED','PREPARE_INTENT','PREPARED'].includes(saved.closed.phase);
      const mode=safe?'released':'review';
      if(saved?.closed)await chromeAPI.storage.local.set({[key]:{...saved,closed:{...saved.closed,protection:mode}}});
      await publishProtection(p,id,mode);return {mode,operationId:saved?.operation_id||null};
    }
    if(m.type==='PRODUCT_JOURNAL_SAVE'&&['draftId,operationId,profileBinding,type','cleanupEvidence,draftId,operationId,profileBinding,type'].includes(Object.keys(m).sort().join(','))){
      if(!hex.test(m.operationId||''))fail('ROUTE_REJECTED');
      const value=checkpointCleanupJournal(saved,{operation_id:m.operationId,
        ...(m.cleanupEvidence?{cleanup_evidence:cleanupEvidence(m.cleanupEvidence)}:{})});
      await chromeAPI.storage.local.set({[key]:value});return {operation_id:value.operation_id};
    }
    if(gmail&&m.type==='PRODUCT_CLOSED_ACCEPT'&&exact(m,'deadline,digest,draftId,operationId,profileBinding,revision,type')){
      if(!accepted||saved?.operation_id!==m.operationId||saved?.closed?.phase!=='PREPARED')fail('ROUTE_REJECTED');
      const row=saved.closed.observedStatus?.state==='PREPARED'&&saved.closed.observedStatus.operation_id===m.operationId
        ?saved.closed.observedStatus
        :receipt(await (await connection(p))('GET','/v1/operations/'+m.operationId),m.operationId);
      if(row.state!=='PREPARED'||row.revision!==m.revision||row.digest!==m.digest)fail('RECEIPT_CHANGED');
      // Closing before durable acceptance must not create a queued send.
      const tab=await chromeAPI.tabs.get(sender.tab.id);
      if(!gmailSender({...sender,url:tab.url},chromeAPI.runtime.id)||new URL(tab.url).pathname!==new URL(sender.url).pathname)fail('ROUTE_REJECTED');
      return accepted.accept(p,key,saved,m,async()=>{
        const current=await chromeAPI.tabs.get(sender.tab.id);
        // Gmail tray/thread changes alter only the route. Keep accepting on the
        // same account and live document; a closed/reloaded tab must still fail.
        if(!gmailSender({...sender,url:current.url},chromeAPI.runtime.id)||new URL(current.url).pathname!==new URL(tab.url).pathname)fail('ROUTE_REJECTED');
        if(sender.documentId){
          const live=await chromeAPI.scripting.executeScript({target:{tabId:sender.tab.id,documentIds:[sender.documentId]},world:'ISOLATED',func:()=>true});
          if(live.length!==1||live[0].documentId!==sender.documentId||live[0].result!==true)fail('ROUTE_REJECTED');
        }
      });
    }
    if(gmail&&m.type==='PRODUCT_CLOSED_CANCEL'&&exact(m,'draftId,operationId,profileBinding,type')){
      if(!accepted||saved?.operation_id!==m.operationId)fail('ROUTE_REJECTED');
      return accepted.cancel(p,key,saved);
    }
    if(gmail&&m.type==='PRODUCT_CLOSED_CHECKPOINT'&&exact(m,'draftId,operationId,profileBinding,type')){
      if(saved?.operation_id!==m.operationId||saved?.closed?.phase!=='STARTING')fail('QUERY_EXISTING_OPERATION');
      await chromeAPI.storage.local.set({[key]:{...saved,closed:{...saved.closed,phase:'CLOSED'}}});return null;
    }
    const display=m.type==='PRODUCT_API'&&viewReceiptPath.exec(m.path||'');
    if(display){
      if(!gmail||m.method!=='GET'||!exact(m,'draftId,method,path,profileBinding,type')||saved?.operation_id!==display[1]||!saved.closed)fail('QUERY_EXISTING_OPERATION');
      const transport=await connection(p);
      const value=await transport('GET',m.path),valid=s=>typeof s==='string'&&/^[\w-]{1,160}$/.test(s);
      if(m.profileBinding!==productBinding(await profile()))fail('PROFILE_CHANGED');
      if(value.operation_id!==display[1]||!valid(value.history_message_id)||!valid(value.thread_id)||!Array.isArray(value.message_ids)||value.message_ids.length>1000||!value.message_ids.every(valid)||!value.message_ids.includes(value.history_message_id)||new Set(value.message_ids).size!==value.message_ids.length)fail('RESPONSE_INVALID');
      const counts=value.draft_counts;
      if(counts!==undefined&&(!exact(counts,'messagesTotal,threadsTotal')||!Object.values(counts).every(n=>Number.isSafeInteger(n)&&n>=0)))fail('RESPONSE_INVALID');
      return {operation_id:display[1],history_message_id:value.history_message_id,thread_id:value.thread_id,message_ids:value.message_ids,...(counts?{draft_counts:counts}:{})};
    }
    const transport=await connection(p);
    const closedStatus=gmail&&m.type==='PRODUCT_API'&&m.method==='GET'&&saved?.closed&&
      m.path==='/v1/operations/'+saved.operation_id&&!Object.hasOwn(m,'body');
    const emlUpload=gmail&&m.type==='PRODUCT_API'&&m.method==='POST'&&saved?.closed?.emlSend===true&&
      m.path==='/v1/operations/'+saved.operation_id+'/send-eml';
    const closedBegin=gmail&&m.type==='PRODUCT_CLOSED_BEGIN'&&exact(m,'composeKind,draftId,profileBinding,senderId,type');
    // A new EML can use the selected account from this connection's last status.
    // The upload still checks the current sender, account and sending state at the NAS.
    const cachedEml=closedBegin&&!saved?.operation_id&&confirmedConnection?.binding===productBinding(p)&&confirmedConnection.cap.eml_send===true;
    const cap=closedStatus||emlUpload?null:cachedEml?confirmedConnection.cap:scopedCapabilities(capabilities(await transport('GET','/v1/capabilities')),p);
    if(timing)timing.capabilitiesAt=Date.now();
    if(gmail&&m.type==='PRODUCT_CLOSED_BEGIN'&&exact(m,'composeKind,draftId,profileBinding,senderId,type')){
      if(!cap.closed_draft_send||!['new','reply','forward'].includes(m.composeKind))fail('CLOSED_SEND_UNAVAILABLE');
      const returnedToDraft=saved?.closed?.emlSend===true
        &&saved.closed.observedStatus?.source_state==='RETRY_RELEASED'
        &&['FAILED','CANCELLED'].includes(saved.closed.observedStatus?.state);
      if(saved?.operation_id&&!returnedToDraft){
        if(!saved.closed||!sendingAvailable(cap))return {existingOperationId:saved.operation_id};
        const requireResult=saved.closed.emlSend===true&&saved.closed.phase!=='STARTING';
        const decision=await transport('POST','/v1/operations/'+saved.operation_id+'/retry-closed',{
          draft_id:id,gmail_account_id:saved.closed.gmailId,...(cap.eml_ram===true?{require_result:requireResult}:{})});
        if(typeof decision.retry!=='boolean')fail('RESPONSE_INVALID');
        if(!decision.retry){
          if(decision.existing_operation_id){
            if(!hex.test(decision.existing_operation_id))fail('RESPONSE_INVALID');
            await chromeAPI.storage.local.set({[key]:{...saved,operation_id:decision.existing_operation_id,previous_operations:[...(saved.previous_operations||[]),saved.operation_id]}});
          }
          return {existingOperationId:decision.existing_operation_id||saved.operation_id};
        }
      }
      if(!sendingAvailable(cap))fail('CLOSED_SEND_UNAVAILABLE');
      const selected=cap.sender_bindings?.find(b=>b.id===m.senderId);if(!selected)fail('ROUTE_REJECTED');
      const operation=crypto.randomUUID().replaceAll('-','');
      const eml=cap.eml_send===true;
      await chromeAPI.storage.local.set({[key]:{...(saved||{}),...(saved?.operation_id?{previous_operations:[...(saved.previous_operations||[]),saved.operation_id]}:{}),operation_id:operation,closed:{profileBinding:m.profileBinding,draftId:id,senderId:m.senderId,gmailId:selected.history_account_id,composeKind:m.composeKind,phase:'STARTING',protection:'sending',...(eml?{emlSend:true}:{})}}});
      if(timing)timing.journalAt=Date.now();
      await publishProtection(p,id,'sending');
      return {operationId:operation,gmailId:selected.history_account_id,...(eml?{eml:true,address:selected.address}:{})};
    }
    if(m.type==='PRODUCT_JOURNAL_BEGIN_REVISION'&&exact(m,'draftId,previousOperationId,profileBinding,type')){
      if(saved?.operation_id!==m.previousOperationId)fail('QUERY_EXISTING_OPERATION');
      const row=receipt(await transport('GET','/v1/operations/'+saved.operation_id),saved.operation_id);
      if(row.state!=='CANCELLED')fail('QUERY_EXISTING_OPERATION');
      const previous=[...(saved.previous_operations||[]),saved.operation_id];if(previous.length>128)fail('JOURNAL_ARCHIVE_FULL');
      await chromeAPI.storage.local.set({[key]:{operation_id:null,previous_operations:previous,
        previous_cleanup_evidence:{...(saved.previous_cleanup_evidence||{}),
          ...(saved.cleanup_evidence?{[saved.operation_id]:saved.cleanup_evidence}:{})}}});return null;
    }
    if(gmail&&m.type==='PRODUCT_CLEANUP_CLAIM'&&exact(m,'draftId,evidence,operationId,profileBinding,type')){
      if(!hex.test(m.operationId||'')||saved?.operation_id!==m.operationId)fail('QUERY_EXISTING_OPERATION');
      const row=receipt(await transport('GET','/v1/operations/'+m.operationId),m.operationId);
      await chromeAPI.storage.local.set({[key]:claimCleanupJournal(saved,m.operationId,m.evidence,row)});return null;
    }
    if(m.type!=='PRODUCT_API'||!['draftId,method,path,profileBinding,type','body,draftId,method,path,profileBinding,type'].includes(Object.keys(m).sort().join(',')))fail('ROUTE_REJECTED');
    if(m.method==='GET'&&m.path==='/v1/capabilities'&&!Object.hasOwn(m,'body'))return cap;
    const driveConfirm=/^\/v1\/operations\/([a-f0-9]{32})\/(drive-check|drive-confirm)$/.exec(m.path||'');
    if(driveConfirm){
      if(!gmail||!saved?.closed||saved.closed.phase!=='PREPARED'||saved.operation_id!==driveConfirm[1])fail('ROUTE_REJECTED');
      const id=value=>typeof value==='string'&&/^[\w-]{1,160}$/.test(value);
      if(driveConfirm[2]==='drive-check'){
        if(m.method!=='GET'||Object.hasOwn(m,'body'))fail('ROUTE_REJECTED');
        const value=await transport('GET',m.path);
        if(!Array.isArray(value.files)||value.files.length>10||value.files.some(f=>!id(f?.file_id)||typeof f.name!=='string'||typeof f.can_share!=='boolean'||!['verified','sharing_unverified','file_access_required'].includes(f.state)))fail('RESPONSE_INVALID');
        if(value.recipients!==undefined&&(!Array.isArray(value.recipients)||value.recipients.some(address=>
          typeof address!=='string'||address.length>254||!/^[^\s@]+@[^\s@]+$/.test(address))))fail('RESPONSE_INVALID');
        return {files:value.files.map(f=>({file_id:f.file_id,name:f.name.slice(0,200),can_share:f.can_share,
          can_share_recipients:f.can_share_recipients===true,state:f.state})),recipients:value.recipients??[]};
      }
      if(m.method!=='POST'||!exact(m.body,'choices,digest')||! /^[a-f0-9]{64}$/.test(m.body.digest)||!m.body.choices||Array.isArray(m.body.choices)||typeof m.body.choices!=='object'||Object.entries(m.body.choices).some(([file,choice])=>!id(file)||typeof choice!=='string'||! /^(?:keep|(?:recipients:)?(?:reader|commenter|writer))$/.test(choice)))fail('ROUTE_REJECTED');
      const result=await transport('POST',m.path,m.body);
      if(result.confirmed!==true)fail('RESPONSE_INVALID');
      return {confirmed:true};
    }
    if(gmail&&m.method==='GET'&&!Object.hasOwn(m,'body')&&['/v1/gmail/drafts/','/v1/gmail/forward-drafts/'].some(prefix=>m.path===prefix+id)){
      let target=m.path;
      if(cap.sender_bindings){
        const gids=[...new Set(cap.sender_bindings.map(b=>b.history_account_id))];
        if(gids.length!==1)fail('ROUTE_REJECTED');
        target='/v1/gmail/accounts/'+gids[0]+(m.path.startsWith('/v1/gmail/forward-drafts/')?'/forward-drafts/':'/drafts/')+id;
      }
      const value=await transport('GET',target);
      if(value.snapshot_version===2&&(!cap.attachment_limits||Object.keys(cap.attachment_limits).some(k=>value.attachment_limits?.[k]!==cap.attachment_limits[k])))fail('CAPABILITIES_REJECTED');
      if(value.profile?.emailAddress?.toLowerCase()!==p.gmailMailbox)fail('ROUTE_REJECTED');
      return {...Object.fromEntries(['raw','full','attachmentBodies','replyContext','forwardContext','snapshot_version','attachment_limits'].filter(k=>Object.hasOwn(value,k)).map(k=>[k,value[k]])),
        profile:{emailAddress:value.profile.emailAddress}};
    }
    if(gmail&&m.method==='GET'&&m.path==='/v1/gmail/draft-versions/'+id&&!Object.hasOwn(m,'body')){
      if(!cap.closed_draft_send)fail('CLOSED_SEND_UNAVAILABLE');
      const gids=[...new Set((cap.sender_bindings||[]).map(b=>b.history_account_id))];if(gids.length!==1)fail('ROUTE_REJECTED');
      const value=await transport('GET','/v1/gmail/accounts/'+gids[0]+'/draft-versions/'+id);
      if(value.draft_id!==id||typeof value.message_id!=='string'||! /^[\w-]{1,160}$/.test(value.message_id))fail('RESPONSE_INVALID');
      return {draft_id:id,message_id:value.message_id};
    }
    const match=/^\/v1\/operations\/([a-f0-9]{32})(?:\/(prepare|prepare-closed|send-eml|commit|cancel))?$/.exec(m.path||'');
    if(!match||saved?.operation_id!==match[1])fail('QUERY_EXISTING_OPERATION');
    let outgoing=m.body;
    if(match[2]){
      if(m.method!=='POST')fail('ROUTE_REJECTED');
      if(match[2]==='send-eml'){
        const c=saved.closed,reply=c?.composeKind==='reply';
        if(!emlUpload||c.phase!=='STARTING'||!exact(m.body,reply?'bcc,cc,eml,reply_context,to':'bcc,cc,eml,to')||
           typeof m.body.eml!=='string'||m.body.eml.length>MAX_REQUEST||
           !['to','cc','bcc'].every(key=>Array.isArray(m.body[key])&&m.body[key].length<=20&&m.body[key].every(address=>typeof address==='string'&&address.length<=320)))fail('ROUTE_REJECTED');
        if(reply&&(typeof m.body.reply_context!=='string'||m.body.reply_context.length>16000||!m.body.reply_context.startsWith('reply-compose-v1.')))fail('ROUTE_REJECTED');
        const {eml,to,cc,bcc}=m.body;
        outgoing=packEml({draft_id:id,sender_account_id:c.senderId,gmail_account_id:c.gmailId,to,cc,bcc,
          ...(reply?{reply_context:m.body.reply_context}:{})},eml);
        await chromeAPI.storage.local.set({[key]:{...saved,closed:{...c,phase:'COMMIT_INTENT'}}});
      }
      if(match[2]==='prepare-closed'){
        const c=saved.closed;
        const reply=c?.composeKind==='reply';
        const direct=exact(m.body,reply?'compose_kind,draft_id,gmail_account_id,reply_context,sender_account_id,snapshot':'compose_kind,draft_id,gmail_account_id,sender_account_id,snapshot');
        if(!gmail||!cap.closed_draft_send||!sendingAvailable(cap)||c?.phase!=='CLOSED')fail('ROUTE_REJECTED');
        if(direct){
          if(!cap.compose_direct_send||!exact(m.body.snapshot,'attachments,bcc,cc,html,subject,text,to')||reply&&(typeof m.body.reply_context!=='string'||m.body.reply_context.length>16000||!m.body.reply_context.startsWith('reply-compose-v1.')))fail('ROUTE_REJECTED');
          validateDraft({...m.body.snapshot,sender_account_id:c.senderId,history_account_id:c.gmailId},cap.attachment_limits);
        }else if(!exact(m.body,'compose_kind,draft_id,gmail_account_id,message_id,sender_account_id')||typeof m.body.message_id!=='string'||! /^[\w-]{1,160}$/.test(m.body.message_id))fail('ROUTE_REJECTED');
        if(m.body.draft_id!==id||m.body.gmail_account_id!==c.gmailId||m.body.sender_account_id!==c.senderId||m.body.compose_kind!==c.composeKind)fail('ROUTE_REJECTED');
        await chromeAPI.storage.local.set({[key]:{...saved,closed:{...c,phase:'PREPARE_INTENT'}}});
      }
      if(match[2]==='commit'&&saved.closed){
        if(saved.closed.accepted||saved.closed.phase!=='PREPARED')fail('QUERY_EXISTING_OPERATION');
        await chromeAPI.storage.local.set({[key]:{...saved,closed:{...saved.closed,phase:'COMMIT_INTENT'}}});
      }
      if(match[2]==='prepare'){
        validateDraft(m.body,cap.attachment_limits);
        const bindings=cap.sender_bindings||[{id:cap.senders[0],history_account_id:cap.history_account_id}];
        if(!cap.send_enabled||!bindings.some(b=>b.id===m.body.sender_account_id&&b.history_account_id===m.body.history_account_id))fail('ROUTE_REJECTED');
      }
      if(match[2]==='commit'&&(!cap.send_enabled||!cap.commit_enabled||!exact(m.body,'digest,revision')||m.body.revision!==1||! /^[a-f0-9]{64}$/.test(m.body.digest)))fail('ROUTE_REJECTED');
      if(match[2]==='cancel'&&saved.closed?.accepted)fail('ROUTE_REJECTED');
      if(match[2]==='cancel'&&!exact(m.body,''))fail('ROUTE_REJECTED');
    }else if(m.method!=='GET'||Object.hasOwn(m,'body'))fail('ROUTE_REJECTED');
    let result;
    try{
      if(emlUpload&&timing){timing.journalAt=Date.now();result=await transport(m.method,m.path,outgoing,timing);}
      else result=await transport(m.method,m.path,outgoing);
    }
    catch(error){
      if(match[2]==='send-eml'&&error.code==='SEND_BUSY'){
        await chromeAPI.storage.local.set({[key]:{...saved,closed:{...saved.closed,phase:'STARTING',protection:'released'}}});
        await publishProtection(p,id,'released');
      }
      throw error;
    }
    const row=receipt(result,match[1]);
    if(match[2]==='prepare'&&saved.cleanup_evidence)await chromeAPI.storage.local.set({[key]:bindCleanupReceipt(saved,row)});
    let projectedProtection;
    if(saved.closed){
      if(row.source_state!==undefined&&!sourceStates.has(row.source_state))fail('RESPONSE_INVALID');
      const ended=['ENDED_KEEP','ENDED_DISCARDED'].includes(row.source_state);
      const phase=ended||row.state==='COMPLETED'&&['DELETED','DIRECT_DONE'].includes(row.source_state)?'FINISHED':match[2]==='prepare-closed'?'PREPARED':['commit','send-eml'].includes(match[2])?'SUBMITTED':saved.closed.phase;
      const protection=phase==='FINISHED'?'done':['FAILED','CANCELLED','REJECTED'].includes(row.state)||['MISSING','CHANGED'].includes(row.source_state)&&row.state!=='COMPLETED'?'released':row.state==='UNKNOWN'||['CLEANUP_HOLD','CLEANUP_SCOPE','CLEANUP_UNKNOWN'].includes(row.source_state)||['FAILED','UNKNOWN','CHECK_FAILED'].includes(row.sent_copy_state)||row.delivery_issue==='HISTORY_REVIEW'?'review':row.state==='PREPARED'&&m.method==='GET'?saved.closed.accepted?.state==='WAITING'?'sending':saved.closed.phase==='COMMIT_INTENT'?'review':'released':'sending';
      projectedProtection=ended||phase==='FINISHED'&&row.source_state==='DIRECT_DONE'?'released':protection;
      const acceptedState=ended&&saved.closed.accepted?{accepted:{...saved.closed.accepted,state:'CANCELLED'}}:{};
      await chromeAPI.storage.local.set({[key]:{...saved,closed:{...saved.closed,...acceptedState,phase,protection:projectedProtection,observedStatus:publicOperationStatus(row)}}});
      if(saved.closed.protection!==projectedProtection)await publishProtection(p,id,projectedProtection);
    }
    const sharing={};
    if(saved.closed&&row.job_id===row.operation_id)sharing.eml=true;
    if(saved.closed&&row.drive_confirmation_required===true)sharing.drive_confirmation_required=true;
    for(const field of ['drive_shared','drive_unconfirmed'])if(saved.closed&&Number.isSafeInteger(row[field])&&row[field]>=0)sharing[field]=row[field];
    if(saved.closed&&Number.isSafeInteger(row.retry_generation)&&row.retry_generation>=0)sharing.retry_generation=row.retry_generation;
    if(saved.closed&&typeof row.display_subject==='string')sharing.display_subject=row.display_subject.slice(0,200);
    return {...sharing,...(projectedProtection?{protection:projectedProtection}:{}),...Object.fromEntries(['operation_id','job_id','revision','digest','state'].map(k=>[k,row[k]])),...(row.source_state?{source_state:row.source_state}:{}),...(['','REQUEST_REJECTED','REQUEST_HELD','REQUEST_INTERRUPTED','HISTORY_PREPARATION_FAILED','SMTP_CONNECT_FAILED','SMTP_CONNECT_TIMEOUT','SMTP_SEND_TIMEOUT','SMTP_DATA_TIMEOUT','SMTP_AUTH_FAILED','SMTP_RECIPIENT_REJECTED','SMTP_REJECTED','SMTP_MESSAGE_TOO_LARGE','SMTP_RESULT_UNKNOWN','HISTORY_PENDING','HISTORY_REVIEW','HISTORY_WAIVED'].includes(row.delivery_issue)?{delivery_issue:row.delivery_issue}:{}),...(typeof row.retry_safe==='boolean'?{retry_safe:row.retry_safe}:{}),...(['','PENDING','NOT_REQUIRED','CHECK_REQUESTED','CHECKING','SAVING','APPEND_INTENT','VERIFIED','FAILED','UNKNOWN','CHECK_FAILED','NOT_FOUND'].includes(row.sent_copy_state)?{sent_copy_state:row.sent_copy_state}:{}),...(['','SMTP_RESULT_UNKNOWN','SENT_FOLDER_UNAVAILABLE','SENT_CHECK_FAILED','SENT_COPY_REVIEW','SENT_NOT_CONFIGURED','SENT_CONNECTION_FAILED','SENT_AUTH_FAILED','SENT_WRITE_NOT_APPROVED','SENT_SAVE_REJECTED','SENT_SAVE_UNKNOWN'].includes(row.sent_copy_issue)?{sent_copy_issue:row.sent_copy_issue}:{})};
  }
  const statusAlarm='product-service-status';
  if(chromeAPI.alarms?.onAlarm&&chromeAPI.alarms.create){
    chromeAPI.alarms.onAlarm.addListener(alarm=>{
      if(alarm.name!==statusAlarm)return;
      void ready.then(profile).then(value=>checkConnection(value)).catch(()=>{});
    });
    const ensureAlarm=async()=>{
      try{
        if(!await chromeAPI.alarms.get?.(statusAlarm))await chromeAPI.alarms.create(statusAlarm,{periodInMinutes:1});
      }catch{} // Status is also checked when the menu or compose is opened.
    };
    void ensureAlarm();
  }
  chromeAPI.runtime.onMessage.addListener((m,sender,respond)=>{
    if(sender?.id!==chromeAPI.runtime.id)return false;
    const readComposePreferences=gmailSender(sender,chromeAPI.runtime.id)&&m?.type==='PRODUCT_GET_UI_PREFERENCES'&&exact(m,'profileBinding,type');
    const timing=sender.tab&&(readComposePreferences||m?.type==='PRODUCT_CLOSED_BEGIN'||m?.type==='PRODUCT_API'&&m.method==='POST'&&/^\/v1\/operations\/[a-f0-9]{32}\/send-eml$/.test(m.path||''))?{messageAt:Date.now()}:null;
    const dispatch=()=>{if(timing)timing.routeAt=Date.now();return route(m,sender,timing);};
    // SDK's MAIN-world handshake can arrive while injection is awaited. It must
    // not queue behind that same injection; its own tab/document grant is checked.
    const display=m?.type==='PRODUCT_NATIVE_REFRESH'||m?.type==='PRODUCT_API'&&m.method==='GET'&&viewReceiptPath.test(m.path||'');
    let run;
    if(display){
      // UI work must not hold up another tab's send or cancellation.
      run=displayTail.then(()=>route(m,sender));
      displayTail=run.catch(()=>{});
    }else if(readComposePreferences||(m?.type==='PRODUCT_LOGIN'&&m.server)||(
      ['PRODUCT_INFO','PRODUCT_DISPLAY_GET'].includes(m?.type)&&extensionPage(sender,chromeAPI,'popup.html')
    ))run=dispatch();
    else run=m?.type==='inboxsdk__injectPageWorld'?route(m,sender):serial(dispatch);
    run.then(value=>respond({ok:true,value,...(timing?{timing}: {})}),e=>{
      const code=e?.code||e?.message;respond({ok:false,error:errors.has(code)||['GMAIL_CONFIRMATION_EXPIRED','SERVER_GMAIL_CHANGED'].includes(code)||((m?.type==='PRODUCT_LOGIN'||deviceRoutes.has(m?.type)||localRoutes.has(m?.type))&&loginErrors.has(code))?code:'PRODUCT_REQUEST_UNCONFIRMED'});
    });return true;
  });
  return {ready};
}
