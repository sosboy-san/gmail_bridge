// InboxSDK is injected as a ComposeView. No auth, NAS transport or delivery methods.
globalThis.GsbComposeControls = Object.freeze({
  attach(view, report) {
    let sender='gmail', generation=0, sequence=0, active=0, destroyed=false, compatible=true;
    let presendingCount=0,cancelCallCount=0,cancelEventCount=0,nativeSendingCount=0,nativeSentCount=0;
    let cancelTransitionCount=0,cancelledGeneration=-1;
    const show=reason=>report(Object.freeze({sender,generation,reason,compatible,presendingCount,cancelCallCount,
      cancelEventCount,nativeSendingCount,nativeSentCount,cancelTransitionCount,
      bridgeJobs:0,prepareCalls:0,commitCalls:0,integratedSendEnabled:false}));
    const on=(name,handler)=>{try{view.on(name,handler);}catch{compatible=false;}};
    const invalidate=()=>{generation++;active=0;show('CONTENT_CHANGED_REVIEW_REQUIRED');};
    for(const name of ['bodyChanged','recipientsChanged','subjectChanged','fromContactChanged','draftSaved']) on(name,invalidate);
    on('destroy',()=>{destroyed=true;generation++;active=0;show('COMPOSE_CLOSED');});
    on('presending',event=>{
      presendingCount++;
      if(sender==='gmail'||globalThis.GsbRecipientRecovery?.nativeAllowed(view)){show('NATIVE_GMAIL_SEND_NOT_CANCELLED');return;}
      // Cancel synchronously, before any Promise or MIME retrieval. Never native fallback.
      active=0;
      try {if(typeof event?.cancel!=='function')throw Error();event.cancel();cancelCallCount++;
        if(cancelledGeneration!==generation){cancelledGeneration=generation;cancelTransitionCount++;}
        show('NATIVE_CANCEL_REQUESTED_DELIVERY_DISABLED');}
      catch {compatible=false;show('NATIVE_CANCEL_UNCONFIRMED_DELIVERY_DISABLED');}
    });
    // Version-specific API found in pinned 2.2.33 typings/source; supplementary guard.
    on('scheduleSendMenuOpening',event=>{
      if(sender==='gmail')return;
      try{event.cancel();show('SCHEDULE_MENU_CANCEL_REQUESTED');}
      catch{compatible=false;show('SCHEDULE_MENU_CANCEL_UNCONFIRMED');}
    });
    on('sendCanceled',()=>{cancelEventCount++;if(sender!=='gmail')show('CANCEL_EVENT_OBSERVED_NOT_EXCLUSIVITY_PROOF');});
    for(const name of ['sending','sent'])on(name,()=>{
      if(name==='sending')nativeSendingCount++;else nativeSentCount++;
      if(sender!=='gmail'&&!globalThis.GsbRecipientRecovery?.nativeAllowed(view)){compatible=false;active=0;show('NATIVE_SEND_OBSERVED_DO_NOT_BRIDGE_SEND');}
      else show(name==='sending'?'NATIVE_GMAIL_SENDING':'NATIVE_GMAIL_SENT');
    });
    show(compatible?'EDITING_DELIVERY_DISABLED':'SDK_EVENT_REGISTRATION_FAILED');
    return Object.freeze({
      selectSender(value) {
        if(destroyed || !['gmail','external-a','external-b'].includes(value))return;
        if(!compatible && value!=='gmail')return show('SDK_EVENT_REGISTRATION_FAILED');
        if(value!==sender){sender=value;generation++;active=0;}
        show('SENDER_SELECTED_NO_JOB');
      },
      async review() {
        if(!compatible){show('SDK_EVENT_REGISTRATION_FAILED');return;}
        if(destroyed){show('COMPOSE_CLOSED');return;}
        if(sender==='gmail'){show('SELECT_EXTERNAL_ROUTE_FOR_BRIDGE_REVIEW');return;}
        if(active){show('REVIEW_BUSY');return;}
        const ticket=++sequence,at=generation;active=ticket;
        show('READING_DRAFT_ID_ONLY');
        let timer;
        try {
          const id=await Promise.race([view.getCurrentDraftID(),new Promise(resolve=>{timer=setTimeout(()=>resolve(null),10000);})]);
          if(destroyed||active!==ticket||at!==generation)return show('REVIEW_STALE_RETRY');
          if(typeof id!=='string'||!id)return show('NO_SAVED_DRAFT_ID');
          // This is an ID-only probe. A saved ID is not the newest MIME or send permission.
          show('DRAFT_ID_READ_MIME_VERIFICATION_REQUIRED_NO_DELIVERY');
        } catch {if(active===ticket)show('DRAFT_ID_READ_FAILED');}
        finally {clearTimeout(timer);if(active===ticket)active=0;}
      },
    });
  },
});
