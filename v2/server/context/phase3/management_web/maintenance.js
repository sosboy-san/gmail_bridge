(()=>{
 const root=document.createElement('div');root.className='dialog-backdrop';root.hidden=true;
 const dialog=document.createElement('section');dialog.className='setup-dialog';dialog.setAttribute('role','dialog');dialog.setAttribute('aria-modal','true');dialog.setAttribute('aria-label','保守操作の確認');root.append(dialog);
 const title=document.createElement('h2'),text=document.createElement('p'),progress=document.createElement('p'),actions=document.createElement('div'),run=document.createElement('button'),cancel=document.createElement('button');
 progress.setAttribute('role','status');
 actions.className='client-actions';run.type=cancel.type='button';run.textContent='実行する';cancel.textContent='キャンセル';cancel.className='secondary';actions.append(cancel,run);dialog.append(title,text,progress,actions);document.body.append(root);let plan=null,pending=false,unconfirmed=false;
 const close=()=>{root.hidden=true;document.querySelector('main').inert=false;document.querySelector('.sidebar').inert=false;plan=null;};cancel.onclick=close;
 let localEnabled=false;
 let pendingExtensionClient=null;
 let pendingHttps=null;
 let pendingCertificate=null;
 function showLocalLogin(enabled){
   localEnabled=enabled===true;
   $('local-login-status').textContent=localEnabled?'ローカルログインはONです。':'ローカルログインはOFFです。';
   $('local-login-toggle').setAttribute('aria-checked',String(localEnabled));
   $('local-login-toggle-value').textContent=localEnabled?'ON':'OFF';
 }
 const resultCards={
   '/access-settings':'access-settings','/https-change':'https-maintenance',
   '/local-subnets':'local-base-network-settings','/local-base-networks':'local-base-network-settings',
   '/backup':'backup-settings','/export':'backup-settings','/password':'local-login-settings',
   '/local-username':'local-login-settings','/local-login':'local-login-settings',
   '/duckdns-token':'https-maintenance','/extension-client':'extension-client-maintenance',
   '/extension-sessions':'extension-session-settings','/legacy':'legacy-panel'
 };
 function report(card,text,error=false){
   if(loginLocked||!card){message(text,error);return;}
   showResult(actionResult($(card)),text,error);
 }
 const request=async(path,body,card=resultCards[path])=>{
   if(pending)return;
   if(body&&unconfirmed){
     const text='前の操作の結果が未確認です。「状態を更新」で確認してください。';
     if(path!=='/execute')report(card,text,true);
     throw Error(text);
   }
   pending=true;
   if(body&&card)report(card,'処理しています…');
   try{return await api('maintenance'+path,body);}
   catch(e){
     if(body&&e.uncertain&&path!=='/export'&&path!=='/prepare')unconfirmed=true;
     if(path!=='/execute')report(card,e.message,true);
     throw e;
   }
   finally{pending=false;}
 };
 function showExtensionSessions(state){
   const card=$('extension-session-settings');
   card.hidden=!state||location.protocol!=='https:';
   if(card.hidden)return;
   $('extension-session-retention').value=state.retention;
   const list=$('extension-session-devices');
   list.replaceChildren();
   if(!state.sessions.length){
     list.textContent='接続を許可した端末はありません。';
     return;
   }
   const formatDate=value=>new Date(value*1000).toLocaleString();
   for(const session of state.sessions){
     const row=document.createElement('div'),label=document.createElement('p'),revoke=document.createElement('button');
     label.textContent='端末 '+session.id.slice(-8)+' · 登録 '+formatDate(session.created)
       +(session.expires===null?' · 解除するまで':' · 期限 '+formatDate(session.expires));
     revoke.type='button';
     revoke.textContent='接続を解除';
     revoke.setAttribute('aria-label','端末 '+session.id.slice(-8)+' の接続を解除');
     revoke.onclick=async()=>{
       revoke.disabled=true;
       try{
         const updated=await request('/extension-sessions',{revoke:session.id});
         if(updated){showExtensionSessions(updated);report('extension-session-settings','端末の接続を解除しました。');}
       }catch{}finally{revoke.disabled=false;}
     };
     row.append(label,revoke);
     list.append(row);
   }
 }
 $('extension-session-save').onclick=async()=>{
   const button=$('extension-session-save');
   button.disabled=true;
   try{
     const value=await request('/extension-sessions',{retention:$('extension-session-retention').value});
     if(value){showExtensionSessions(value);report('extension-session-settings','ログイン保持期間を保存しました。');}
   }catch{}finally{button.disabled=false;}
 };
 const MB_PER_MIB=1.048576;  // The API stores the limit in whole MiB.
 const displayMB=mib=>Number((mib*MB_PER_MIB).toFixed(1));
 function showAccessSettings(state){
   $('request-limit-settings').hidden=!state;
   if(!state)return;
   $('outside-https').checked=state.outside_https;
   const limit=$('request-mib');
   limit.max=Math.max(Math.round(state.max_request_mib*MB_PER_MIB),displayMB(state.max_request_mib));
   limit.value=displayMB(state.request_mib);
   $('request-limit-help').textContent='約2〜'+limit.max+' MBで指定できます。本文と変換後のデータを含みます。メールの配送には送信サーバー側の上限も適用されます。';
 }
 function showExtensionClient(state){
   $('extension-client-maintenance').hidden=!state;
   pendingExtensionClient=state?.pending??null;
   if(!state)return;
   $('extension-client-current').textContent=state.current;
   $('extension-client-next').value=pendingExtensionClient??'';
   $('extension-client-pending').hidden=!pendingExtensionClient;
   $('extension-client-apply').disabled=!state.verified;
   $('extension-client-progress').textContent=state.verified?'新しいIDでGmailに接続できました。切り替えると、他の端末の拡張にも新しいIDを入力する必要があります。':'新しいIDを別のブラウザーや端末の拡張に入力して接続し、「利用するGmail」が出たらこの画面の「状態を更新」を押してください。現在のIDでも引き続き接続できます。';
 }
 function showHttpsChange(state){
   $('https-change-controls').hidden=!state||location.protocol!=='https:';
   pendingHttps=state?.pending??null;
   if(!state)return;
   const onCandidate=pendingHttps?.origin===location.origin;
   const method=$('https-change-certificate');
   for(const option of method.options)option.disabled=option.value!=='external'&&!state.managed;
   const base=$('https-base-link');base.href=state.base+'/manage/#maintenance';
   $('https-base-note').hidden=!state.active;
   const certificate=state.certificate;
   pendingCertificate=certificate?.pending??null;
   $('https-certificate-swap').hidden=!certificate||!!pendingHttps||location.origin!==(state.active?.origin??state.base);
   $('https-certificate-files').hidden=!!pendingCertificate;
   $('https-certificate-pending').hidden=!pendingCertificate;
   if(pendingCertificate){
     $('https-certificate-swap').open=true;
     const expiry=new Date(pendingCertificate.expires).toLocaleString('ja-JP');
     $('https-certificate-proof').textContent='新しい証明書でTLS接続を確認しました。有効期限は'+expiry+'です。';
   }
   $('https-change-form').hidden=!!pendingHttps||!!pendingCertificate;
   $('https-change-pending').hidden=!pendingHttps;
   if(!pendingHttps)return;
   const candidate=$('https-candidate-link');
   candidate.href=pendingHttps.origin+'/manage/#maintenance';
   candidate.textContent=pendingHttps.origin;
   $('https-candidate-pocket').hidden=onCandidate;
   $('https-candidate-callback').textContent=pendingHttps.callback;
   $('https-candidate-instructions').textContent=onCandidate
     ?'このURLでPocket IDのログインが完了しました。接続を確認したら、切り替えできます。'
     :'Pocket IDに戻り先を追加してから、新しいURLを開いてログインします。切り替えるまでは現在のURLが使えます。';
   $('https-change-verify').hidden=!onCandidate||pendingHttps.verified;
   $('https-change-apply').hidden=!onCandidate||!pendingHttps.verified;
   $('https-change-cancel').hidden=onCandidate;
   $('https-change-ca').hidden=onCandidate||pendingHttps.certificate!=='private_ca';
 }
 const certificateMethod=$('https-change-certificate');
 const certificateHelp={
   external:'新しいドメインから、このGMBにHTTPSで転送できるように設定してください。',
   private_ca:'新しいURLを開く端末には、GMBの認証局証明書を信頼する設定が必要です。',
   public_http:'新しいドメインをGMBに向け、証明書の発行時は外部からポート80に到達できるようにしてください。',
   public_duckdns:'DuckDNSで登録した名前と、その名前の更新に使うトークンを入力してください。'
 };
 certificateMethod.onchange=()=>{
   const duck=certificateMethod.value==='public_duckdns';
   $('https-change-token-field').hidden=!duck;
   $('https-change-token').required=duck;
   if(!duck)$('https-change-token').value='';
   $('https-change-help').textContent=certificateHelp[certificateMethod.value];
 };
 certificateMethod.onchange();
 $('https-candidate-copy').onclick=async()=>{
   if(!pendingHttps)return;
   try{await navigator.clipboard.writeText(pendingHttps.callback);report('https-maintenance','Pocket IDに追加するURLをコピーしました。');}
   catch{report('https-maintenance','画面に表示された戻り先URLを選んでコピーしてください。',true);}
 };
 async function changeHttps(body,notice){
   try{
     const result=await request('/https-change',body);
     if(result){await load();if(!loginLocked)report('https-maintenance',notice);}
   }catch{}
 }
 $('https-change-stage').onclick=()=>{
   const origin=$('https-change-origin'),token=$('https-change-token');
   if(!origin.reportValidity()||!token.reportValidity())return;
   const body={action:'stage',origin:origin.value.trim().replace(/\/$/,''),certificate:certificateMethod.value,token:token.value};
   token.value='';
   void changeHttps(body,'候補を準備しました。新しいURLを別のタブで開いてください。');
 };
 $('https-change-ca').onclick=async()=>{
   if(!pendingHttps)return;
   try{
     const result=await request('/https-change',{action:'ca',expected:pendingHttps.origin});
     if(!result)return;
     const link=document.createElement('a');
     link.href=URL.createObjectURL(new Blob([result.certificate],{type:'application/x-pem-file'}));
     link.download='gmail-bridge-local-ca.crt';
     link.click();
     report('https-maintenance','認証局証明書をダウンロードしました。');
     setTimeout(()=>URL.revokeObjectURL(link.href),30000);
   }catch{}
 };
 $('https-certificate-stage').onclick=async()=>{
   const fields=['chain','key','ca'].map(name=>$('https-certificate-'+name));
   const [certificate,key,ca]=fields.map(field=>field.files?.[0]);
   if(!certificate||!key||certificate.size>65536||key.size>24576||(ca&&ca.size>32768)){
     report('https-maintenance','証明書と秘密鍵のPEMファイルを選んでください。',true);return;
   }
   try{
     const body={action:'certificate-stage',certificate:await certificate.text(),key:await key.text(),ca:ca?await ca.text():''};
     fields.forEach(field=>field.value='');
     await changeHttps(body,'証明書を確認しました。交換するまで、現在の証明書を引き続き使います。');
   }catch{report('https-maintenance','証明書のファイルを読み込めませんでした。',true);}
 };
 for(const [action,notice] of [
   ['apply','同じURLで新しい証明書に交換しました。'],
   ['cancel','証明書の交換を取り消しました。']
 ]){
   $('https-certificate-'+action).onclick=()=>{if(pendingCertificate)void changeHttps(
     {action:'certificate-'+action,expected:pendingCertificate.sha256},notice);};
 }
 for(const [action,notice] of [
   ['verify','新しいURLで接続を確認しました。'],
   ['apply','新しいURLに切り替えました。元のURLからも引き続き管理できます。'],
   ['cancel','HTTPSの変更を取り消しました。']
 ]){
   $('https-change-'+action).onclick=()=>{if(pendingHttps)void changeHttps({action,expected:pendingHttps.origin},notice);};
 }
 $('access-settings-save').onclick=async()=>{
   try{
     const saved=await request('/access-settings',{outside_https:$('outside-https').checked});
     if(saved){$('outside-https').checked=saved.outside_https;report('access-settings','HTTPSの接続範囲を保存しました。');}
   }catch{}
 };
 $('request-limit-save').onclick=async()=>{
   const limit=$('request-mib');
   if(!limit.reportValidity())return;
   try{
     const saved=await request('/access-settings',{request_mib:Math.round(limit.valueAsNumber/MB_PER_MIB)},'request-limit-settings');
     if(saved){limit.value=displayMB(saved.request_mib);report('request-limit-settings','送信データの上限を保存しました。');}
   }catch{}
 };
 function showSubnets(subnets){
   const list=$('local-subnet-list');list.replaceChildren();
   for(const cidr of subnets){
     const row=document.createElement('li'),button=document.createElement('button');
     row.textContent=cidr+' ';button.type='button';button.className='secondary';button.textContent='削除';
     button.setAttribute('aria-label',cidr+' を許可対象から削除');
     button.onclick=()=>editSubnet('remove',cidr);
     row.append(button);list.append(row);
   }
 }
 async function editSubnet(action,cidr){
   try{
     const result=await request('/local-subnets',{action,cidr});if(!result)return;
     showSubnets(result.subnets);
     if(action==='add')$('local-subnet-cidr').value='';
     report('local-base-network-settings',action==='add'?'サブネットを追加しました。':'サブネットを削除しました。');
   }catch{}
 }
 $('local-subnet-add').onclick=()=>editSubnet('add',$('local-subnet-cidr').value.trim());
 $('local-subnet-cidr').onkeydown=event=>{
   if(event.key==='Enter'){event.preventDefault();$('local-subnet-add').click();}
 };
 const confirm=async(operation,argument)=>{
  const card=operation==='restore'?'backup-settings':'reset-settings';
  if(dirty){report(card,'編集中の設定を保存するか、キャンセルしてください。',true);return;}
  try{plan=await request('/prepare',{operation,argument},card);if(!plan)return;report(card,'');title.textContent=operation==='restore'?'バックアップから設定を復元':'初期化の確認';text.textContent=impact(argument)+' '+plan.impact;progress.textContent='';root.hidden=false;document.querySelector('main').inert=true;document.querySelector('.sidebar').inert=true;cancel.focus();}catch{}
 };
 run.onclick=async()=>{
  if(!plan||pending)return;
  const selected=plan;
  run.disabled=cancel.disabled=true;
  progress.textContent=selected.operation==='restore'?'バックアップから復元しています。':'バックアップを作成し、初期化しています。';
  try{
   const result=await request('/execute',{id:selected.id,confirmation:'実行する'});
   close();
   if(result.needs_setup){location.replace('/setup/');return;}
   await refresh();
   report(selected.operation==='restore'?'backup-settings':'reset-settings','完了しました。送受信はOFFです。必要な設定を確認してからONにしてください。');
   await load();
  }catch(e){
   if(loginLocked)close();else progress.textContent=e.message;
  }finally{
   run.disabled=cancel.disabled=false;
  }
 };
 function impact(value){return ({receive:'受信の取り込み開始を設定し直します。Gmail上のメールは消しません。',settings:'外部メール設定と通知設定を初期化します。Gmailとの接続は残します。',installation:'メール設定とGoogle接続の登録をやり直します。LAN専用で初期設定した場合は管理用パスワードも初期値の admin に戻り、次のログインで変更が必要です。'})[value]||'バックアップ時の設定を復元します。送信・受信の処理記録は巻き戻しません。';}
 async function load(checkedByUser=false){
  try{const state=await request('');if(!state)return;const list=$('backup-list');list.replaceChildren();
   $('maintenance-backup-heading').hidden=false;$('backup-settings').hidden=false;$('reset-settings').hidden=false;
   showAccessSettings(state.access_settings);
   $('access-settings').hidden=!state.access_settings||!state.local_login_management_url;
   $('outside-https-options').hidden=$('access-settings').hidden;
   showExtensionClient(state.extension_clients);
   const https=state.https;
   $('https-maintenance').hidden=!https;
   $('duckdns-maintenance').hidden=!https?.can_rotate_duckdns;
   if(https){
     $('https-active-origin').textContent=https.origin;
     $('https-certificate-method').textContent=({public_duckdns:'DuckDNSで証明書を取得',public_http:'公開証明書を取得',private_ca:'GMBの証明書を利用',external:'HTTPSの入口側で証明書を管理',imported:'取り込んだ証明書を使用中',managed_current:'現在の証明書を使用中'})[https.certificate]??'';
   }
   showHttpsChange(https?.change);
   const hasBaseNetworks=Array.isArray(state.local_base_networks);
   $('local-base-network-settings').hidden=!hasBaseNetworks&&!state.local_subnets_available;
   $('local-base-network-fields').hidden=!hasBaseNetworks;
   $('local-base-networks').value=state.local_base_networks?.join(', ')??'';
   if(!state.backups.length)paragraph(list,'バックアップはまだありません。');
   for(const b of state.backups){const row=document.createElement('div'),label=document.createElement('span'),button=document.createElement('button');label.textContent=new Date(b.created_at*1000).toLocaleString('ja-JP');button.type='button';button.className='secondary';button.textContent='↶ 復元';button.onclick=()=>confirm('restore',b.id);const download=document.createElement('button');download.type='button';download.className='secondary';download.textContent='↓ 保存';download.onclick=async()=>{try{const value=await request('/export',{id:b.id});const data=Uint8Array.from(atob(value.archive),c=>c.charCodeAt(0)),url=URL.createObjectURL(new Blob([data],{type:'application/zip'}));const link=document.createElement('a');link.href=url;link.download=value.filename;link.click();report('backup-settings','バックアップをダウンロードしました。');setTimeout(()=>URL.revokeObjectURL(url),30000);}catch{}};const tools=document.createElement('div');tools.className='client-actions';tools.append(download,button);row.append(label,tools);list.append(row);}
   const legacy=state.legacy;
   $('legacy-panel').hidden=!legacy.detected||legacy.account_registered===true;
   $('legacy-status').textContent=legacy.valid?legacy.address+' の旧受信設定を取り込めます。受信をONにした後の新着から取り込みます。':'旧configを読み取れません。config.iniの受信サーバー・ユーザー・パスワードを確認してください。';
   $('legacy-import').hidden=!legacy.valid||legacy.account_registered===true;
   $('local-login-settings').hidden=!state.local_password_available;
   $('local-password-save').disabled=!state.local_password_available;
   $('local-username-settings').hidden=!state.local_username;
   $('local-username').value=state.local_username??'';
   $('local-login-controls').hidden=!state.local_password_available;
   const canSwitch=!localManagement&&location.protocol==='https:';
   $('local-login-toggle').hidden=!canSwitch;
   $('local-login-status').hidden=canSwitch;
   const help=$('local-login-switch-help'),link=$('local-login-switch-link');
   const switchUrl=state.local_login_management_url;
   help.hidden=canSwitch;
   help.textContent=switchUrl?'ON/OFFを切り替えるには、HTTPS管理画面にPocket IDでログインし、「保守」の「ローカルログイン」を開いてください。':'このGMBはローカルログインで管理しています。ON/OFFを切り替えるには、HTTPSとPocket IDで管理画面にログインできる状態が必要です。';
   link.hidden=canSwitch||!switchUrl;
   if(!link.hidden)link.href=switchUrl;else link.removeAttribute('href');
   showLocalLogin(state.local_login_enabled);
   $('local-subnet-controls').hidden=!state.local_subnets_available;
   showSubnets(state.local_subnets??[]);
   showExtensionSessions(state.extension_sessions);
   $('maintenance-connection-heading').hidden=['local-login-settings','local-base-network-settings',
     'access-settings','https-maintenance','extension-client-maintenance','extension-session-settings'].every(id=>$(id).hidden);
   if(checkedByUser)unconfirmed=false;
   return true;
  }catch{return false;}
 }
 $('backup-create').onclick=async()=>{try{if(await request('/backup',{})){await load();if(!loginLocked)report('backup-settings','バックアップを作成しました。');}}catch{}};
 $('legacy-import').onclick=async()=>{try{await request('/legacy',{});await refresh();message('旧受信設定を引き継ぎました。受信をONにすると今後の新着から取り込みます。');await load();}catch{}};
 $('local-password-save').onclick=async()=>{const current=$('local-current-password').value,newPassword=$('local-new-password').value;$('local-current-password').value=$('local-new-password').value='';try{const value=await request('/password',{current,new:newPassword});if(!value)return;if(localManagement){location.reload();return;}report('local-login-settings','パスワードを変更しました。ローカル接続では新しいパスワードでログインしてください。');}catch{}};
 $('local-username-save').onclick=async()=>{
   const field=$('local-username');
   if(!field.reportValidity())return;
   try{
     const value=await request('/local-username',{username:field.value});
     if(!value)return;
     if(value.changed&&localManagement){location.reload();return;}
     report('local-login-settings',value.changed?'ユーザー名を変更しました。':'このユーザー名はすでに使用中です。');
   }catch{}
 };
 $('local-base-networks-save').onclick=async()=>{
   const field=$('local-base-networks');
   if(!field.reportValidity())return;
   try{
     const value=await request('/local-base-networks',{networks:field.value.trim()});
     if(!value)return;
     field.value=value.networks.join(', ');
     report('local-base-network-settings','LANの範囲を反映しました。');
   }catch{}
 };
 $('duckdns-token-save').onclick=async()=>{
   const field=$('duckdns-token-next');
   if(!field.reportValidity())return;
   const token=field.value.trim();field.value='';
   try{if(await request('/duckdns-token',{token}))report('https-maintenance','DuckDNSのトークンを更新しました。');}catch{}
 };
 async function editExtensionClient(body){
   try{
     const state=await request('/extension-client',body);
     if(!state)return;
     showExtensionClient(state);
     report('extension-client-maintenance',{stage:'新しいIDの接続を確認できるようにしました。',apply:'新しい公開クライアントIDに切り替えました。',cancel:'公開クライアントIDの変更を取り消しました。'}[body.action]);
   }catch{}
 }
 $('extension-client-stage').onclick=()=>{
   const field=$('extension-client-next');
   if(field.reportValidity())return editExtensionClient({action:'stage',client_id:field.value.trim()});
 };
 $('extension-client-apply').onclick=()=>editExtensionClient({action:'apply',expected:pendingExtensionClient});
 $('extension-client-cancel').onclick=()=>editExtensionClient({action:'cancel',expected:pendingExtensionClient});
 $('local-login-toggle').onclick=async()=>{
  const button=$('local-login-toggle');button.disabled=true;
  try{const value=await request('/local-login',{enabled:!localEnabled});if(value){showLocalLogin(value.enabled);report('local-login-settings','ローカルログインの設定を保存しました。');}}catch{}
  finally{button.disabled=false;}
 };
 $('maintenance-reset-target').onchange=()=>{$('maintenance-reset-impact').textContent=impact($('maintenance-reset-target').value);};$('maintenance-reset-target').onchange();
 $('maintenance-reset').onclick=()=>confirm('reset',$('maintenance-reset-target').value);
 globalThis.GsbMaintenance={load};
})();
