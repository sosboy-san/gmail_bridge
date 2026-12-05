import {GmailReview} from './gmail-review.js';
import {GmailSendSession,nasSenderBindings} from './gmail-send-session.js';
import {operationId} from './protocol.js';
export function standaloneSession({scope,account,capability,readForm,client,lock,onChange=()=>{}}){
  let revision=0,listener=()=>{};
  const adapter={observe:()=>({account,revision,composeKind:'new',saved:true,uploading:false,compatible:true,cancelRegistered:true}),
    subscribe:f=>{listener=f;return ()=>{};},getDraftId:async()=>scope,matches:d=>JSON.stringify(d.dto)===JSON.stringify(readForm())};
  const reader={read:async()=>{
    const dto=structuredClone(readForm());return {account,draftId:scope,dto,rawVersion:JSON.stringify(dto)};
  }};
  const review=new GmailReview({adapter,reader,senders:nasSenderBindings(capability),onChange});
  const session=new GmailSendSession({mode:'beta-full',review,readCapabilities:()=>client.api('GET','/v1/capabilities'),
    capacityAvailable:cap=>cap.capacity?.available===true,transport:client.api,journal:client.journal,lock,id:operationId});
  return {review,session,edit(){revision++;listener('bodyChanged');}};
}
