(()=>{
 const active=new Map();
 const request=async(type,extra={})=>{const r=await chrome.runtime.sendMessage({type,profileBinding:GsbProductProfile.profileBinding,...extra});if(!r?.ok)throw Error(r?.error||'MATERIAL_CHECK_UNAVAILABLE');return r.value;};
 function track(task){
  if(active.has(task.operationId))return;const card=GsbNotices.create({layout:'send'});let timer,finished=false;
  const args={draftId:task.draftId,operationId:task.operationId};active.set(task.operationId,card);
  const button=(text,fn)=>{const b=document.createElement('button');b.type='button';b.textContent=text;b.onclick=async()=>{b.disabled=true;try{await fn();}catch{card.set('処理を確認できません。再送せず、時間を置いて送信状況を確認してください。');}finally{b.disabled=false;}};card.actions.append(b);};
  const render=row=>{
   task=row;clearTimeout(timer);const state=row.status?.state;
   card.actions.replaceChildren();
   if(state==='COMPLETED'){card.show(row.status.material_stage==='COMPLETED'?'外部サーバーから送信し、Gmailへの履歴保存も完了しました。': '送信と履歴保存は完了しました。素材メールの片付けは確認できないため残しています。再送は不要です。',{kind:'success'});finished=true;setTimeout(()=>{card.remove();active.delete(row.operationId);},8000);return;}
   const issue=row.status?.issue;
   const reason={SMTP_CONNECT_FAILED:'送信サーバーに接続できませんでした。',SMTP_AUTH_FAILED:'送信サーバーの認証に失敗しました。',SMTP_RECIPIENT_REJECTED:'送信先が拒否されました。',SMTP_MESSAGE_TOO_LARGE:'送信サーバーの容量上限を超えています。',SMTP_REJECTED:'送信サーバーがメールを拒否しました。'}[issue]||'外部送信が完了しませんでした。';
   const text=state==='FAILED'?reason+' 設定を確認し、「下書きに戻す」から編集・送信し直せます。':state==='UNKNOWN'?'送信サーバーが受け付けたか不明です。二重送信を防ぐため再送しません。受信先で到着を確認してください。':state==='REVIEW'?'送信受付の結果を確認できません。再送せず、元の素材メールと送信状況を確認してください。':state==='CANCELLED'?row.status?.edit_draft?'元の宛先と本文で下書きを作成しました。下書きから開いて送信できます。':'送信依頼を終了しました。素材メールは残しています。':state==='WAITING'?'自分宛ての素材メールを確認しています。外部送信はまだ行っていません。':'外部サーバーから送信しています。';
   card.show(text,{kind:['FAILED','UNKNOWN','REVIEW'].includes(state)?'warning':state==='CANCELLED'?'info':'busy'});
   button('送信状況を確認',async()=>render(await request('PRODUCT_MATERIAL_CHECK',args)));
   if(row.status?.message_id){const link=document.createElement('a');link.textContent='素材メールを確認';link.href=location.pathname+'#all/'+row.status.message_id;link.target='_blank';link.rel='noopener';card.actions.append(link);}
   if(state==='FAILED'||state==='CANCELLED'&&!row.status?.edit_draft)button('下書きに戻す',async()=>render(await request('PRODUCT_MATERIAL_REEDIT',args)));
   if(row.status?.edit_draft){const link=document.createElement('a');link.textContent='下書き一覧を開く';link.href=location.pathname+'#drafts';link.target='_blank';link.rel='noopener';card.actions.append(link);}
   if(['WAITING','REVIEW','ACCEPTED','PREPARED','PENDING'].includes(state))button('送信依頼を終了',async()=>{const value=await request('PRODUCT_MATERIAL_CANCEL',args);await GsbRecipientRecovery.restoreDraft(task.draftId);render(value);});
   if(!['FAILED','UNKNOWN','CANCELLED','REVIEW'].includes(state))timer=setTimeout(check,3000);
  };
  const check=async()=>{if(finished)return;try{const rows=await request('PRODUCT_MATERIAL_LIST');const row=rows.find(r=>r.operationId===task.operationId);if(row)render(row);}catch{card.show('サーバーとの接続を確認中です。素材と元の宛先は保管しています。再送しないでください。',{kind:'warning'});timer=setTimeout(check,15000);}};
  render(task);
 }
 globalThis.GsbMaterialSend=Object.freeze({track,async resume(){try{for(const row of await request('PRODUCT_MATERIAL_LIST'))if(row.armed&&row.status?.state!=='COMPLETED'&&!(row.status?.state==='CANCELLED'&&row.status.edit_draft))track(row);}catch{}}});
})();
