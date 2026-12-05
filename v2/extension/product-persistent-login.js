import {boundedJSON} from './https-transport.js';
import {serverBinding} from './product-profile.js';

const key='product-pocket-session-v1';
const prefix='gsb-ext-';
const hex=bytes=>Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');

export function persistentLogin(server,area){
 const binding=serverBinding(server);
 const load=async()=>{
  const row=(await area.get(key))[key];
  return row?.binding===binding?row:null;
 };
 const store=row=>area.set({[key]:{...row,binding}});
 const call=async(path,token,body)=>{
  try{
   const headers={Authorization:'Bearer '+token};
   if(body)headers['Content-Type']='application/json';
   return await fetch(server.origin+'/beta/v1/extension/session'+path,{
    method:'POST',headers,body:body&&JSON.stringify(body),credentials:'omit',
    redirect:'error',cache:'no-store',signal:AbortSignal.timeout(10000),
   });
  }catch{throw Error('EXTENSION_SESSION_UNAVAILABLE');}
 };
 return {
  load,
  async invalidate(token){
   const row=await load();
   if(row?.verifier&&prefix+row.verifier===token)await store({state:'expired'});
  },
  async issue(accessToken){
   const row=await load();
   const verifier=row?.state==='pending'?row.verifier:hex(crypto.getRandomValues(new Uint8Array(32)));
   const challenge=hex(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(verifier))));
   await store({state:'pending',verifier});
   const response=await call('',accessToken,{challenge});
   if(!response.ok){await response.body?.cancel();throw Error(response.status===401?'AUTH_REQUIRED':'EXTENSION_SESSION_UNAVAILABLE');}
   if((await boundedJSON(response,256)).ok!==true)throw Error('EXTENSION_SESSION_UNAVAILABLE');
   await store({state:'ready',verifier});
  },
  async logout(){
   const row=await load();
   if(!row)return false;
   if(row.verifier){
    const response=await call('/revoke',prefix+row.verifier)
      .catch(()=>{throw Error('EXTENSION_SESSION_REVOKE_UNAVAILABLE');});
    await response.body?.cancel();
    if(!response.ok&&response.status!==401)throw Error('EXTENSION_SESSION_REVOKE_UNAVAILABLE');
   }
   await store({state:'expired'});
   return true;
  },
 };
}

export function persistentToken(row){
 return row?.state==='ready'&&/^[a-f0-9]{64}$/.test(row.verifier)?prefix+row.verifier:null;
}
