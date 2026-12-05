(()=>{
 const root=document.createElement('div');root.className='dialog-backdrop';root.hidden=true;
 const dialog=document.createElement('section');dialog.className='setup-dialog';dialog.setAttribute('role','dialog');dialog.setAttribute('aria-modal','true');dialog.setAttribute('aria-label','保守操作の確認');root.append(dialog);
 const title=document.createElement('h2'),text=document.createElement('p'),progress=document.createElement('p'),actions=document.createElement('div'),run=document.createElement('button'),cancel=document.createElement('button');
 progress.setAttribute('role','status');
 actions.className='client-actions';run.type=cancel.type='button';run.textContent='実行する';cancel.textContent='キャンセル';cancel.className='secondary';actions.append(cancel,run);dialog.append(title,text,progress,actions);document.body.append(root);let plan=null,pending=false;
 const close=()=>{root.hidden=true;document.querySelector('main').inert=false;document.querySelector('.sidebar').inert=false;plan=null;};cancel.onclick=close;
 let localEnabled=false;
 function showLocalLogin(enabled){
   localEnabled=enabled===true;
   $('local-login-status').textContent=localEnabled?'ローカルログインはONです。':'ローカルログインはOFFです。';
   $('local-login-toggle').textContent=localEnabled?'ローカルログインをOFFにする':'ローカルログインをONにする';
 }
 const request=async(path,body)=>{if(pending)return;pending=true;try{return await api('maintenance'+path,body);}catch(e){message(e.message,true);throw e;}finally{pending=false;}};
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
     message(action==='add'?'サブネットを追加しました。':'サブネットを削除しました。');
   }catch{}
 }
 $('local-subnet-add').onclick=()=>editSubnet('add',$('local-subnet-cidr').value.trim());
 $('local-subnet-cidr').onkeydown=event=>{
   if(event.key==='Enter'){event.preventDefault();$('local-subnet-add').click();}
 };
 const confirm=async(operation,argument)=>{
  if(dirty){message('編集中の設定を保存するか、キャンセルしてください。',true);return;}
  try{plan=await request('/prepare',{operation,argument});title.textContent=operation==='restore'?'バックアップから設定を復元':'初期化の確認';text.textContent=impact(argument)+' '+plan.impact;progress.textContent='';root.hidden=false;document.querySelector('main').inert=true;document.querySelector('.sidebar').inert=true;cancel.focus();}catch{}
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
   message('完了しました。送受信はOFFです。必要な設定を確認してからONにしてください。');
   await load();
  }catch(e){
   progress.textContent=e.message;
  }finally{
   run.disabled=cancel.disabled=false;
  }
 };
 function impact(value){return ({receive:'受信の取り込み開始を設定し直します。Gmail上のメールは消しません。',settings:'外部メール設定と通知設定を初期化します。Gmailとの接続は残します。',installation:'メール設定とGoogle接続の登録をやり直します。LAN専用で初期設定した場合は管理用パスワードも初期値の admin に戻り、次のログインで変更が必要です。'})[value]||'バックアップ時の設定を復元します。送信・受信の処理記録は巻き戻しません。';}
 async function load(){
  try{const state=await request('');if(!state)return;const list=$('backup-list');list.replaceChildren();
   if(!state.backups.length)paragraph(list,'バックアップはまだありません。');
   for(const b of state.backups){const row=document.createElement('div'),label=document.createElement('span'),button=document.createElement('button');label.textContent=new Date(b.created_at*1000).toLocaleString('ja-JP');button.type='button';button.className='secondary';button.textContent='↶ 復元';button.onclick=()=>confirm('restore',b.id);const download=document.createElement('button');download.type='button';download.className='secondary';download.textContent='↓ 保存';download.onclick=async()=>{try{const value=await request('/export',{id:b.id});const data=Uint8Array.from(atob(value.archive),c=>c.charCodeAt(0)),url=URL.createObjectURL(new Blob([data],{type:'application/zip'}));const link=document.createElement('a');link.href=url;link.download=value.filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),30000);}catch{}};const tools=document.createElement('div');tools.className='client-actions';tools.append(download,button);row.append(label,tools);list.append(row);}
   $('legacy-status').textContent=state.legacy.detected?state.legacy.valid?state.legacy.address+' の旧受信設定を検出しました。ラベル・通知・受信周期を引き継ぎ、今後の新着だけ取り込みます。':'旧configを読み取れません。config.iniの受信サーバー・ユーザー・パスワードを確認してください。':'旧configは検出されていません。';
   $('legacy-import').hidden=!state.legacy.detected||!state.legacy.valid;$('legacy-import').textContent='続ける';
   $('local-password-save').disabled=!state.local_password_available;
   $('local-login-controls').hidden=!state.local_password_available||localManagement||location.protocol!=='https:';
   showLocalLogin(state.local_login_enabled);
   $('local-subnet-controls').hidden=!state.local_subnets_available;
   showSubnets(state.local_subnets??[]);
  }catch{}
 }
 $('backup-create').onclick=async()=>{try{await request('/backup',{});message('バックアップを作成しました。');await load();}catch{}};
 $('legacy-import').onclick=async()=>{try{await request('/legacy',{});await refresh();message('旧受信設定を引き継ぎました。受信をONにすると今後の新着から取り込みます。');await load();}catch{}};
 $('local-password-save').onclick=async()=>{const current=$('local-current-password').value,newPassword=$('local-new-password').value;$('local-current-password').value=$('local-new-password').value='';try{const value=await request('/password',{current,new:newPassword});if(!value)return;if(localManagement){location.reload();return;}message('パスワードを変更しました。ローカル接続では新しいパスワードでログインしてください。');}catch{}};
 $('local-login-toggle').onclick=async()=>{
  const button=$('local-login-toggle');button.disabled=true;
  try{const value=await request('/local-login',{enabled:!localEnabled});if(value)showLocalLogin(value.enabled);}catch{}
  finally{button.disabled=false;}
 };
 $('maintenance-reset-target').onchange=()=>{$('maintenance-reset-impact').textContent=impact($('maintenance-reset-target').value);};$('maintenance-reset-target').onchange();
 $('maintenance-reset').onclick=()=>confirm('reset',$('maintenance-reset-target').value);
 globalThis.GsbMaintenance={load};
})();
