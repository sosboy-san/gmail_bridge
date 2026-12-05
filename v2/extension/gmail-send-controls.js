// Attach outside the review renderer's root. No implicit prepare/commit on display.
const messages={REVIEW_CHANGED_CONFIRM_AGAIN:'内容が変わりました。確認画面からやり直してください。',
  DRAFT_CLEANUP_UNAVAILABLE:'送信した版との対応を確認できないため、下書きは残しています。送信結果を確認してGmailで片付けてください。',
  DRAFT_CLEANUP_UNCONFIRMED:'下書きの削除結果を確認できません。Gmailで確認してください。自動再実行はしません。',
  REPLY_CONTEXT_UNSUPPORTED:'返信先メールとスレッドを確認できないため、GMBへ登録していません。',
  QUERY_EXISTING_OPERATION:'既存の操作の結果を確認してください。新しい依頼は作りません。',
  NAS_RECIPIENT_REJECTED:'確認内容の宛先は、現在のNAS試験設定では利用できません。',
  NAS_CAPACITY_UNCONFIRMED:'NASの受付可能数を確認できません。依頼は登録していません。',
  NATIVE_SEND_CONFLICT:'Gmail送信を検出したため、GMB送信を停止しています。',
  LIVE_COMMIT_DISABLED:'今回の試験では送信確定は利用できません。',
  INLINE_MIME_UNSUPPORTED:'本文内で使うCID添付・埋め込み添付は、この段階では登録できません。',
  MIME_ATTACHMENT_AMBIGUOUS:'添付のMIME構造を確定できないため、登録前に停止しました。',
  ATTACHMENT_CONTENT_TYPE_UNSUPPORTED_BY_API:'接続先APIが元の添付形式に未対応のため、登録前に停止しました。',
  RESULT_UNCONFIRMED:'受付結果が不明です。同じ操作の結果だけを確認してください。自動再送はしません。'};
export function operationStatusText(state) {
  return '操作の状態：'+state+(state==='PREPARED'?'（まだ送信していません）':state==='COMPLETED'?'（GMB送信・履歴保存は完了しています。同じ内容を再送しないでください。）':'');
}
export function mountGmailSendControls(root,session,{compact=false,autoStatus=false,schedule=setTimeout,unschedule=clearTimeout}={}) {
  const doc=root.ownerDocument,prepare=doc.createElement('button'),status=doc.createElement('button'),result=doc.createElement('p');
  prepare.type=status.type='button';prepare.textContent='確認した内容を準備登録';status.textContent='同じ操作の結果を確認';
  if(compact){prepare.textContent='送信内容を確定';status.textContent='送信状況を確認';}
  result.setAttribute('role','status');root.replaceChildren(prepare,status,result);
  let busy=false,commit=null,cancel=null,cleanup=null,cleanupArmed=false,armedVersion=null,failure=null;
  const cleanupLabel='送信済み下書きの片付けを確認';
  let inspect=null,inspection=null,inspectionVersion=null;
  const inspectionResult=doc.createElement('p');inspectionResult.setAttribute('role','status');
  if(typeof session.inspectCleanup==='function'){
    inspect=doc.createElement('button');inspect.type='button';inspect.textContent='片付け可否を照合（削除なし）';
    root.append(inspect,inspectionResult);
  }
  const revise=doc.createElement('button');revise.type='button';revise.textContent='取消済み依頼を残して、編集した内容を再確認';root.append(revise);
  if(typeof session.discardDraft==='function'){
    cleanup=doc.createElement('button');cleanup.type='button';cleanup.textContent=cleanupLabel;root.append(cleanup);
  }
  if(['prepare-cancel-only','beta-full'].includes(session.mode)){
    cancel=doc.createElement('button');cancel.type='button';cancel.textContent='登録をキャンセル（配送なし）';root.append(cancel);
  }
  if(['mock-full','beta-full'].includes(session.mode)){
    commit=doc.createElement('button');commit.type='button';commit.textContent=session.mode==='beta-full'?'確認した内容をGMBで送信':'モックの送信確定';root.append(commit);
  }
  let pollTimer=null,pollCount=0,pollOperation=null,pollStopped=false,disposed=false;
  const processing=new Set(['ACCEPTED','PENDING','SENDING','SMTP_ACCEPTED','HISTORY_PENDING']);
  const armStatus=()=>{
    if(pollTimer!==null){unschedule(pollTimer);pollTimer=null;}
    const state=session.summary();
    if(state.operationId!==pollOperation){pollOperation=state.operationId;pollCount=0;pollStopped=false;}
    if(!autoStatus||disposed||busy||pollStopped||!root.isConnected||!state.operationId||!processing.has(state.state))return;
    if(pollCount>=60){pollStopped=true;failure={code:'STATUS_CHECK_LIMIT',text:'完了確認に時間がかかっています。「送信状況を確認」で同じ依頼の結果を確認してください。再送しないでください。'};result.textContent=failure.text;return;}
    const operation=state.operationId;
    pollTimer=schedule(()=>{
      pollTimer=null;
      if(disposed||!root.isConnected||session.summary().operationId!==operation)return;
      if(busy){armStatus();return;}
      pollCount++;
      // Read the existing operation only. Never prepare, commit, retry SMTP or delete a draft.
      act(()=>session.status(),true);
    },2000);
    pollTimer?.unref?.();
  };
  let debugMode=false;const diagnostics=doc.createElement('p');diagnostics.dataset.gsbOperationDebug='true';diagnostics.hidden=true;if(compact)root.append(diagnostics);
  const describe=state=>!compact?operationStatusText(state):({PREPARED:'送信準備ができました。「この内容で送信」で送信します。',ACCEPTED:'送信処理中です。繰り返し送信しないでください。',COMPLETED:'送信しました。元の下書きは残しています。再送しないでください。',UNKNOWN:'配送結果を確認できません。自動再送はしません。状況を確認してください。',HISTORY_PENDING:'配送済みです。履歴保存を確認中です。再送しないでください。',CANCELLED:'送信準備を取り消しました。',FAILED:'送信処理で問題が発生しました。再送せず状況を確認してください。'}[state]||'送信状況を確認してください。');
  const show=()=>{
    const state=session.summary();prepare.disabled=busy||!!state.operationId||!session.review.candidate;
    if(!state.canCleanup||armedVersion!==state.cleanupVersion){
      cleanupArmed=false;armedVersion=null;if(cleanup)cleanup.textContent=cleanupLabel;
    }
    revise.hidden=!state.canRevise;revise.disabled=busy||!state.canRevise;
    if(state.state==='COMPLETED')result.textContent=state.draftDisposition==='DISCARD_REQUESTED'
      ?'送信記録を保持したまま、この下書きの削除をGmailへ依頼しました。'
      :state.draftDisposition==='UNCONFIRMED'?'下書きの削除結果を確認できません。Gmailで確認してください。自動再実行はしません。':describe(state.state);
    else if(compact)result.textContent=state.operationId?describe(state.state):'';
    if(failure){result.dataset.failureCode=failure.code;result.textContent=failure.text;}
    if(cleanup)cleanup.disabled=busy||!state.canCleanup;
    if(inspect)inspect.disabled=busy||!state.operationId;
    if(inspection&&inspectionVersion!==state.cleanupVersion){inspection=null;inspectionResult.textContent='内容が変わったため、片付け可否は未確認です。';delete inspectionResult.dataset.cleanupCheck;}
    status.disabled=busy||!state.operationId;if(commit)commit.disabled=busy||!state.canCommit;
    if(cancel)cancel.disabled=busy||!['PREPARED','ACCEPTED'].includes(state.state);
    if(compact){
      prepare.hidden=!!state.operationId||!session.review.candidate;
      if(commit){commit.textContent='この内容で送信';commit.hidden=!state.canCommit;}
      status.hidden=!state.operationId||['PREPARED','COMPLETED'].includes(state.state);
      if(cancel){cancel.textContent='送信準備を取り消す';cancel.hidden=state.state!=='PREPARED';}
      if(inspect)inspect.hidden=state.state!=='COMPLETED';if(cleanup)cleanup.hidden=state.state!=='COMPLETED';
      diagnostics.hidden=!debugMode;diagnostics.textContent=debugMode?'操作ID：'+(state.operationId||'なし')+' / 状態：'+(state.state||'未登録'):'';
    }
    armStatus();
  };
  const act=async (work,automatic=false)=>{
    if(busy||disposed)return;if(!automatic){pollCount=0;pollStopped=false;}busy=true;failure=null;delete result.dataset.failureCode;show();
    try{const row=await work();result.textContent=describe(row.state);
      if(row.cleanupCheck){
        inspection=row.cleanupCheck;inspectionVersion=session.summary().cleanupVersion;
        const reasons={MATCHED:'保存済み指紋と現在のMIMEが一致しました。削除は実行していません。',
          MISSING_EVIDENCE:'保存済み指紋がないため、片付け不可です。下書きを残します。',
          VERSION_MISMATCH:'送信した版と異なるため、片付け不可です。編集内容を残します。',
          CLEANUP_ALREADY_ATTEMPTED:'片付けの開始記録があるため、再削除しません。',
          RECEIPT_MISMATCH:'完了記録との対応が一致しないため、下書きを残します。'};
        inspectionResult.textContent=reasons[inspection.reason]||'現在の下書きと完了記録を確定できないため、片付け不可です。';
        inspectionResult.dataset.cleanupCheck=JSON.stringify(inspection);
      }
    }
    catch(error){
      if(automatic)pollStopped=true;
      failure={code:Object.hasOwn(messages,error.message)?error.message:'OPERATION_UNCONFIRMED',
        text:messages[error.message]||'処理を確認できません。状態を確認し、自動再送しないでください。'};
    }
    finally{busy=false;show();}
  };
  prepare.addEventListener('click',()=>act(()=>session.prepare()));status.addEventListener('click',()=>act(()=>session.status()));
  commit?.addEventListener('click',()=>act(()=>session.commit()));show();
  cancel?.addEventListener('click',()=>act(()=>session.cancel()));
  revise.addEventListener('click',()=>act(()=>session.revise()));
  cleanup?.addEventListener('click',()=>{
    const state=session.summary();if(busy||!state.canCleanup){show();return;}
    if(!cleanupArmed||armedVersion!==state.cleanupVersion){cleanupArmed=true;armedVersion=state.cleanupVersion;
      failure=null;delete result.dataset.failureCode;cleanup.textContent='内容を再照合して、この送信済み下書きを片付ける';
      result.textContent='送信済みの版と現在の下書きを再照合してから削除します。新しい編集があれば残します。もう一度押すと実行します。';return;}
    act(()=>session.cleanup({confirmed:true}));
  });
  inspect?.addEventListener('click',()=>act(()=>session.inspectCleanup()));
  return {dispose(){disposed=true;if(pollTimer!==null)unschedule(pollTimer);pollTimer=null;},refresh:show,setDebug(value){debugMode=value===true;show();}};
}
