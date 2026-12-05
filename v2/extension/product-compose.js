import {productClient} from './product-client.js';
import {standaloneSession} from './product-standalone-session.js';
import {recipients} from './protocol.js';
import {renderGmailReview} from './gmail-review.js';
import {mountGmailSendControls} from './gmail-send-controls.js';
import {nasSenderBindings} from './gmail-send-session.js';
const $=id=>document.getElementById(id),scopeKey='product-active-compose-v1';
const result=await chrome.runtime.sendMessage({type:'PRODUCT_STATUS'});
if(!result?.ok){$('fields').disabled=true;$('notice').textContent='サーバーへの接続を設定してください。送信依頼は作成していません。';}
else if(result.value.capabilities.senders.length===0){$('fields').disabled=true;$('notice').textContent='利用可能な外部送信設定がありません。管理設定で送信設定と稼働状態を確認してください。受信のみの場合はGmailをそのまま利用できます。';}
else{
  const state=result.value,bindings=nasSenderBindings(state.capabilities);
  for(const binding of bindings){const option=document.createElement('option');option.value=binding.id;option.textContent=binding.address;$('sender').append(option);}
  let scope=(await chrome.storage.local.get(scopeKey))[scopeKey],controller,controls,files=[],uploading=false,fileGeneration=0;
  if(!scope){scope='standalone-'+crypto.randomUUID().replaceAll('-','');await chrome.storage.local.set({[scopeKey]:scope});}
  const client=productClient(scope,state.profileBinding);
  const readForm=()=>{
    if(uploading)throw Error('ATTACHMENT_UPLOAD_IN_PROGRESS');
    return {to:recipients($('to').value),cc:recipients($('cc').value),bcc:recipients($('bcc').value),
      subject:$('subject').value,text:$('text').value,html:$('html').value||null,attachments:structuredClone(files)};
  };
  controller=standaloneSession({scope,account:state.gmailMailbox,capability:state.capabilities,readForm,client,
    lock:work=>navigator.locks.request('product-compose-'+scope,{ifAvailable:true},async held=>{
      if(!held)throw Error('COMPOSE_BUSY');const saved=await client.journal.load();
      if((saved?.operation_id||null)!==controller.session.composer.operation)throw Error('QUERY_EXISTING_OPERATION');return work();}),
    onChange:s=>{renderGmailReview($('review'),s,document,{bridgeSending:true});controls?.refresh();}});
  controller.review.selectSender($('sender').value);await controller.session.restore();
  controls=mountGmailSendControls($('send'),controller.session,{autoStatus:true});
  $('compose').addEventListener('input',()=>{controller.edit();$('new').disabled=true;});
  $('sender').addEventListener('change',()=>controller.review.selectSender($('sender').value));
  $('files').addEventListener('change',async()=>{
    const generation=++fileGeneration;uploading=true;files=[];controller.edit();
    try{
      const selected=Array.from($('files').files);
      if(selected.length>10||selected.reduce((n,f)=>n+f.size,0)>(state.capabilities.attachment_limits?.attachment_bytes??512*1024))throw Error('ATTACHMENT_SIZE');
      const loaded=await Promise.all(selected.map(async f=>{
        const data=new Uint8Array(await f.arrayBuffer());let raw='';for(const b of data)raw+=String.fromCharCode(b);
        return {name:f.name,data_b64:btoa(raw),content_type_header:f.type||'application/octet-stream'};
      }));if(generation!==fileGeneration)return;
      files=loaded;$('notice').textContent='添付'+files.length+'件を読み込みました。';
    }catch(error){if(generation===fileGeneration){files=[];$('notice').textContent=error.message==='ATTACHMENT_SIZE'?'添付が容量・件数上限を超えています（最大10件）。添付を減らしてください。':'添付を読み込めません。選び直してください。';$('files').value='';}}
    finally{if(generation===fileGeneration){uploading=false;controller.edit();}}
  });
  $('compose').addEventListener('submit',async event=>{event.preventDefault();await controller.review.review();controls.refresh();});
  const observer=new MutationObserver(()=>{$('new').disabled=!['COMPLETED','FAILED','CANCELLED'].includes(controller.session.composer.state);});
  observer.observe($('send'),{subtree:true,childList:true,characterData:true});
  $('new').disabled=!['COMPLETED','FAILED','CANCELLED'].includes(controller.session.composer.state);
  $('new').addEventListener('click',async()=>{
    if(!['COMPLETED','FAILED','CANCELLED'].includes(controller.session.composer.state))return;
    // New blank scope only on this explicit action. The previous journal is retained.
    await chrome.storage.local.remove(scopeKey);location.reload();
  });
  if(controller.session.composer.operation)$('notice').textContent='既存の操作IDを復元しました。本文は復元しません。状態照会から確認してください。';
}
