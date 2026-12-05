export function productClient(scope,profileBinding,chromeAPI=chrome){
  const send=async message=>{
    const result=await chromeAPI.runtime.sendMessage({...message,draftId:scope,profileBinding});
    if(!result?.ok)throw Error(result?.error||'PRODUCT_REQUEST_UNCONFIRMED');return result.value;
  };
  return {
    api:(method,path,body)=>send({type:'PRODUCT_API',method,path,...(body===undefined?{}:{body})}),
    journal:{supportsCleanupEvidence:true,
      load:()=>send({type:'PRODUCT_JOURNAL_LOAD'}),
      save:v=>send({type:'PRODUCT_JOURNAL_SAVE',operationId:v.operation_id,...(v.cleanup_evidence?{cleanupEvidence:v.cleanup_evidence}:{})}),
      claimCleanup:(operationId,evidence)=>send({type:'PRODUCT_CLEANUP_CLAIM',operationId,evidence}),
      beginRevision:previousOperationId=>send({type:'PRODUCT_JOURNAL_BEGIN_REVISION',previousOperationId}),
    },
  };
}
