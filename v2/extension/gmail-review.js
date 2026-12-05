// Per-compose review only. No Composer/prepare/commit dependency or delivery capability.
const clone=value=>structuredClone(value);
const freeze=value=>{if(value&&typeof value==='object'){Object.values(value).forEach(freeze);Object.freeze(value);}return value;};
export class GmailReview {
  constructor({adapter,reader,senders,onChange=()=>{},timeoutMs=10000}) {
    if(!Number.isFinite(timeoutMs)||timeoutMs<1||timeoutMs>15000)throw Error('REVIEW_TIMEOUT_INVALID');
    this.timeoutMs=timeoutMs;
    this.adapter=adapter;this.reader=reader;this.senders=new Map(senders.map(s=>[s.id,freeze(clone(s))]));
    this.sender='gmail';this.generation=0;this.ticket=0;this.active=null;this.candidate=null;
    this.closed=false;this.reason='EDITING';this.onChange=onChange;
    this.unsubscribe=adapter.subscribe(event=>{
      if(event==='destroy')this.closed=true;
      if(event==='sending'||event==='sent'||event==='cancelFailed')this.nativeConflict=true;
      this.invalidate(event==='destroy'?'COMPOSE_CLOSED':'REVIEW_REQUIRED');
    });
  }
  state(){return {sender:this.sender,generation:this.generation,reason:this.reason,candidate:this.candidate,
    integratedSendEnabled:false,bridgeJobs:0,prepareCalls:0,commitCalls:0};}
  publish(reason){this.reason=reason;this.onChange(this.state());return this.state();}
  invalidate(reason='REVIEW_REQUIRED'){this.generation++;this.ticket++;this.active=null;this.candidate=null;this.publish(reason);}
  selectSender(id){
    if(id!=='gmail'&&!this.senders.has(id))throw Error('SENDER_INVALID');
    if(this.closed)return;
    if(id!==this.sender){this.sender=id;this.invalidate('SENDER_CHANGED_REVIEW_REQUIRED');}
  }
  review(){
    if(this.active)return this.active;
    const ticket=++this.ticket,generation=this.generation,sender=this.sender;
    const run=async()=>{
      try {
        if(this.closed)throw Error('COMPOSE_CLOSED');
        if(sender==='gmail')throw Error('USE_GMAIL_NATIVE_SEND');
        if(this.nativeConflict)throw Error('NATIVE_SEND_CONFLICT');
        const before=this.adapter.observe();
        if(!before.compatible||!before.cancelRegistered)throw Error('GMAIL_COMPATIBILITY_FAILED');
        if(before.uploading!==false)throw Error('WAIT_ATTACHMENT_UPLOAD');
        if(!before.saved)throw Error('WAIT_SAVED_DRAFT');
        this.publish('READING_LATEST_MIME');
        let timer;
        const read=async()=>{
          const id=await this.adapter.getDraftId(),mime=await this.reader.read(id);
          if(await this.adapter.getDraftId()!==id)throw Error('DRAFT_CHANGED_DURING_READ');
          return {id,mime};
        };
        let id,mime;
        try {({id,mime}=await Promise.race([read(),new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('MIME_READ_TIMEOUT')),this.timeoutMs);})]));}
        finally {clearTimeout(timer);}
        const after=this.adapter.observe();
        if(ticket!==this.ticket||generation!==this.generation||sender!==this.sender)return {reason:'STALE_REVIEW_DISCARDED'};
        if(!after.saved||after.uploading!==false||!after.compatible||!after.cancelRegistered
          ||before.revision!==after.revision||before.composeKind!==after.composeKind)throw Error('DRAFT_CHANGED_DURING_READ');
        if(mime.presentationOnly===true)throw Error('PRESENTATION_ONLY_DRAFT');
        if(mime.draftId!==id||mime.account!==before.account||mime.account!==after.account)throw Error('DRAFT_ACCOUNT_MISMATCH');
        const composeKind=after.composeKind||'new';
        if(!['new','reply','forward'].includes(composeKind))throw Error('GMAIL_COMPATIBILITY_FAILED');
        if(composeKind==='forward'&&(mime.replyContext||((mime.replyHeaders?.inReplyTo||mime.replyHeaders?.references)&&!mime.forwardContext)))
          throw Error('FORWARD_REPLY_HEADERS_UNSUPPORTED');
        // Adapter must compare current recipients/subject/body/attachment metadata with saved MIME.
        if(!this.adapter.matches(mime))throw Error('FORM_MIME_MISMATCH');
        this.candidate=freeze({sender:clone(this.senders.get(sender)),generation,draft:{...clone(mime),composeKind}});
        return this.publish('REVIEW_READY_DELIVERY_DISABLED');
      } catch(error) {
        if(ticket!==this.ticket)return {reason:'STALE_REVIEW_DISCARDED'};
        this.candidate=null;
        const allowed=new Set(['PRESENTATION_ONLY_DRAFT','COMPOSE_CLOSED','USE_GMAIL_NATIVE_SEND','NATIVE_SEND_CONFLICT','GMAIL_COMPATIBILITY_FAILED',
          'WAIT_ATTACHMENT_UPLOAD','DRAFT_CAPACITY_EXCEEDED','DRAFT_VERSION_CHANGED','DRAFT_GOOGLE_AUTH_REQUIRED','DRAFT_GOOGLE_ACCESS_DENIED','DRAFT_NOT_FOUND','DRAFT_RATE_LIMITED','DRAFT_PROVIDER_UNAVAILABLE','DRAFT_READ_FAILED','ATTACHMENT_SIZE','MIME_SIZE','BODY_SIZE','MIME_COMPLEXITY','MIME_STRUCTURE_UNSUPPORTED','MIME_UNNAMED_PART_UNSUPPORTED','INLINE_MIME_UNSUPPORTED','MIME_ATTACHMENT_AMBIGUOUS','MIME_CID_UNRESOLVED','MIME_CID_AMBIGUOUS','AUTH_REQUIRED','ACCESS_DENIED','NOT_FOUND','API_UNAVAILABLE','CONNECTION_UNCONFIRMED','WAIT_SAVED_DRAFT','DRAFT_CHANGED_DURING_READ','DRAFT_ACCOUNT_MISMATCH','FORM_MIME_MISMATCH','FORM_MIME_IMAGE_MISMATCH','FORM_MIME_TEXT_MISMATCH','FORM_MIME_HTML_MISMATCH','FORM_MIME_ATTACHMENT_MISMATCH','DRAFT_BINDING_INVALID',
          'MIME_CHANGED_DURING_READ','MIME_VERSION_CHANGED','GMAIL_ACCOUNT_MISMATCH','MIME_READ_TIMEOUT','FORWARD_REPLY_HEADERS_UNSUPPORTED']);
        return this.publish(allowed.has(error.message)?error.message:'MIME_READ_FAILED');
      } finally {if(ticket===this.ticket)this.active=null;}
    };
    // Defer execution so even an immediate failure cannot leave a stale active promise.
    this.active=Promise.resolve().then(run);return this.active;
  }
  dispose(){this.closed=true;this.invalidate('COMPOSE_CLOSED');this.unsubscribe?.();}
}

export function renderGmailReview(root,state,doc=root.ownerDocument,{bridgeSending=false,compact=false,debug=false}={}) {
  root.replaceChildren();
  const line=(label,value)=>{const p=doc.createElement('p');p.textContent=label+'：'+value;root.append(p);};
  if(compact){
    if(!state.candidate){line('確認',reviewMessage(state.reason));return;}
    const {sender,draft}=state.candidate,{dto}=draft;
    line('送信元',sender.address);
    for(const key of ['to','cc','bcc'])if(dto[key].length)line({to:'宛先',cc:'Cc',bcc:'Bcc'}[key],dto[key].join(', '));
    line('件名',dto.subject);
    if(/https:\/\/(?:drive|docs)\.google\.com\//i.test(dto.html||dto.text))line('Driveリンク','本文のリンクとして送信します。宛先が開ける共有設定か確認してください（GMBでは共有権限を変更しません）。');
    const body=doc.createElement('details'),summary=doc.createElement('summary'),text=doc.createElement('p');
    summary.textContent='本文を確認';text.textContent=dto.text||'HTML形式の本文です。Gmailの編集画面で内容を確認してください。';body.append(summary,text);root.append(body);
    line('添付',dto.attachments.length?dto.attachments.map(a=>a.name+'（'+atob(a.data_b64).length+' バイト）').join('、'):'なし');
    if(debug){
      const details=doc.createElement('details'),heading=doc.createElement('summary'),content=doc.createElement('div');heading.textContent='デバッグ情報';
      renderGmailReview(content,state,doc,{bridgeSending});details.append(heading,content);root.append(details);
      const ids=doc.createElement('p');ids.textContent='draft ID：'+draft.draftId;content.append(ids);
    }
    return;
  }
  line('状態',reviewMessage(state.reason));
  if(!state.candidate)return;
  const {sender,draft}=state.candidate,{dto}=draft;
  line('GMB送信元',`${sender.name} <${sender.address}>`);
  if(draft.nativeFrom)line('Gmail下書きのFrom（参考）',draft.nativeFrom);
  if(draft.composeKind==='forward'){
    line('操作','手動転送（返信先スレッドを指定せず、新しい送信履歴を作ります）');
    if(draft.forwardContext?.inReplyTo||draft.forwardContext?.references)
      line('Gmail内の参照情報','転送下書きの返信ヘッダーは保持して照合します。配送メールには返信ヘッダーを付けません。');
  }
  if(draft.replyContext){
    line('返信対象',draft.replyContext.parentId);
    line('返信スレッド',draft.replyContext.threadId);
    line('受信ラベルからの送信元候補',(draft.replyContext.suggestedSenderIds||[]).join('、')||'対応なし・現在の選択を使用');
  }
  for(const key of ['to','cc','bcc'])line(key.toUpperCase(),dto[key].join(', '));
  line('件名',dto.subject);
  line('本文',dto.text||'テキスト本文なし。下記のHTMLソースを確認してください。');
  if(dto.html!==null){const details=doc.createElement('details'),summary=doc.createElement('summary'),pre=doc.createElement('pre');
    summary.textContent='HTML本文（安全なソース表示）';pre.textContent=dto.html;details.append(summary,pre);root.append(details);}
  line('添付',dto.attachments.length?dto.attachments.map(a=>`${a.name} (${atob(a.data_b64).length} bytes / ${a.content_type_header||a.content_type||'application/octet-stream'}${a.inline?' / inline':''})`).join('、'):'なし');
  line('配送',bridgeSending?'確認後、下の「GMBで送信」で送信します。内容表示だけでは送信しません。':'ローカル確認のみ。送信依頼は作成していません。');
  if(!bridgeSending){const button=doc.createElement('button');button.type='button';button.disabled=true;button.textContent='送信確定（この段階では無効）';root.append(button);}
}

export function reviewMessage(reason) {
  return ({EDITING:'編集中',REVIEW_REQUIRED:'内容を確認してください。',SENDER_CHANGED_REVIEW_REQUIRED:'送信元が変わりました。もう一度内容を確認してください。',
    READING_LATEST_MIME:'保存済みの最新内容を確認しています。',REVIEW_READY_DELIVERY_DISABLED:'内容を確認できます。まだ送信依頼は作成していません。',
    WAIT_ATTACHMENT_UPLOAD:'添付ファイルをアップロード中です。完了後にもう一度確認してください。',
    DRAFT_CAPACITY_EXCEEDED:'添付ファイルと本文内画像を含むメールの容量が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や本文内画像を減らしてください。下書きは残しています。',
    ATTACHMENT_SIZE:'添付ファイルと本文内画像の合計容量または件数が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や画像を減らしてください。',
    BODY_SIZE:'本文の容量が上限を超えています（テキスト・HTML各64KiBまで）。本文を減らしてください。',
    MIME_COMPLEXITY:'メールのMIME構造が複雑すぎるため確認できません。添付や引用を減らしてください。',
    MIME_STRUCTURE_UNSUPPORTED:'このメール形式は未対応です。添付メールなどを通常のファイル添付へ変更してください。',
    MIME_UNNAMED_PART_UNSUPPORTED:'名前のない添付の形式を確認できません。通常のファイル添付へ変更してください。',
    MIME_SIZE:'添付ファイルと本文内画像を含むメールの容量が、GMBの上限を超えています。大きい添付をDriveリンクに差し替えるか、添付や本文内画像を減らしてください。下書きは残しています。',
    DRAFT_VERSION_CHANGED:'Gmailが下書きを保存中に内容が変わりました。保存完了後にもう一度確認してください。',
    MIME_VERSION_CHANGED:'Gmailの保存内容が更新中です。保存完了後にもう一度確認してください。',
    DRAFT_GOOGLE_AUTH_REQUIRED:'サーバーのGmail認可を確認できません。管理画面で認可状態を確認してください。',
    DRAFT_GOOGLE_ACCESS_DENIED:'Gmailの下書きを読む権限がありません。管理画面で認可状態を確認してください。',
    DRAFT_NOT_FOUND:'保存済み下書きが見つかりません。Gmailの保存完了を待ってください。',
    DRAFT_RATE_LIMITED:'Gmailの取得回数制限です。少し待って再確認してください。',
    DRAFT_PROVIDER_UNAVAILABLE:'Gmailへの接続に失敗しました。管理画面で接続状態を確認してください。',
    INLINE_MIME_UNSUPPORTED:'この本文画像形式はまだ送れません。画像を通常の添付に変更してください。',
    MIME_ATTACHMENT_AMBIGUOUS:'添付または本文画像の対応を確認できません。送信依頼は作成していません。',
    MIME_CID_UNRESOLVED:'本文画像のファイルが保存されていません。画像のアップロード完了後に再確認してください。',
    MIME_CID_AMBIGUOUS:'本文画像の識別情報を確認できません。画像を挿入し直してください。',
    AUTH_REQUIRED:'GMBへのログインが必要です。拡張機能の接続設定を確認してください。',
    API_UNAVAILABLE:'GMBサーバーに接続できません。管理画面で状態を確認してください。',
    WAIT_SAVED_DRAFT:'下書きの保存・添付の完了を待ってから、もう一度確認してください。',USE_GMAIL_NATIVE_SEND:'通常GmailではGmailの送信操作を使います。',
    COMPOSE_CLOSED:'作成画面が閉じられました。',NATIVE_SEND_CONFLICT:'Gmail送信の動作を検出したためGMB送信は利用できません。',
    GMAIL_COMPATIBILITY_FAILED:'Gmail連携を確認できません。単独フォームを利用してください。',
    FORWARD_REPLY_HEADERS_UNSUPPORTED:'転送下書きに返信用の情報があります。送信せず内容を確認してください。',
    MIME_READ_TIMEOUT:'内容の取得が時間内に終わりませんでした。送信依頼は作成していません。',
    FORM_MIME_IMAGE_MISMATCH:'本文画像と保存済み下書きの対応をまだ確認できません。画像のアップロードとGmailの保存完了後にもう一度送信してください。送信依頼はまだ作成していません。',
    FORM_MIME_TEXT_MISMATCH:'本文の文面と保存済み下書きが一致しません。Gmailの保存完了後にもう一度送信してください。送信依頼はまだ作成していません。',
    FORM_MIME_HTML_MISMATCH:'本文のリンク先と保存済み下書きが一致しません。Gmailの保存完了後にもう一度送信してください。送信依頼はまだ作成していません。',
    FORM_MIME_ATTACHMENT_MISMATCH:'画面の添付一覧と保存済み添付が一致しません。アップロードと保存の完了後に再確認してください。',
    DRAFT_BINDING_INVALID:'Gmailの下書きIDをまだ確認できません。最初の保存完了後にもう一度確認してください。',
    FORM_MIME_MISMATCH:'画面と保存済み内容が一致しません。保存後に再確認してください。',
    DRAFT_CHANGED_DURING_READ:'確認中に下書きが変わりました。もう一度確認してください。',
    MIME_CHANGED_DURING_READ:'確認中に保存内容が変わりました。もう一度確認してください。'}[reason])||'下書きを確認できませんでした。送信依頼は作成していません。';
}
