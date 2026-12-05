import {httpsTransport} from './https-transport.js';
import {serverBinding,serverGmail} from './product-profile.js';

const sessionKey='product-local-session-v1';
const pendingKey='product-local-login-v1';
const hex=bytes=>Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
const loginError=code=>{throw Error(code);};

export function localLogin(server,chromeAPI){
  const area=chromeAPI.storage.local, pending=chromeAPI.storage.session;
  const binding=serverBinding(server);
  const read=async(storage,key)=>{
    const row=(await storage.get(key))[key];
    return row?.binding===binding?row:null;
  };
  const tokenOf=verifier=>'gsb-local-'+verifier;
  const probe=async verifier=>{
    const transport=httpsTransport({origin:server.origin,apiPrefix:'/beta',allowLocalHttp:true,
      sessions:{requireToken:()=>tokenOf(verifier),invalidate:async()=>{}}});
    return serverGmail(await transport('GET','/v1/connection'));
  };
  const call=async(path,options)=>{
    try{
      return await fetch(server.origin+'/v1/local/extension/begin'+path,
        {method:'POST',credentials:'omit',redirect:'error',cache:'no-store',signal:AbortSignal.timeout(10000),...options});
    }catch{loginError('LOGIN_LOCAL_NETWORK');}
  };
  return {
    token:async()=>{const row=await read(area,sessionKey);return /^[a-f0-9]{64}$/.test(row?.verifier||'')?tokenOf(row.verifier):null;},
    invalidate:async token=>{
      const row=await read(area,sessionKey);
      if(row&&tokenOf(row.verifier)===token)await area.remove(sessionKey);
    },
    async status(){
      const row=await read(area,sessionKey);
      if(!row)return false;
      try{await probe(row.verifier);return true;}
      catch(error){if(error.status!==401)throw error;await area.remove(sessionKey);return false;}
    },
    async begin(){
      const verifier=hex(crypto.getRandomValues(new Uint8Array(32)));
      const challenge=hex(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(verifier))));
      const response=await call('',{headers:{'Content-Type':'application/json'},body:JSON.stringify({challenge})});
      if(!response.ok){await response.body?.cancel();loginError([403,404,405].includes(response.status)?'LOGIN_LOCAL_UNAVAILABLE':'LOGIN_LOCAL_NETWORK');}
      const raw=await response.text();
      let id;try{if(raw.length<=256)id=JSON.parse(raw).id;}catch{}
      if(!/^[a-f0-9]{32}$/.test(id||''))loginError('LOGIN_LOCAL_NETWORK');
      await pending.set({[pendingKey]:{binding,verifier,deadline:Date.now()+300000}});
      return {url:server.origin+'/auth/bridge?request='+id};
    },
    async poll(){
      const row=await read(pending,pendingKey);
      if(!row||row.deadline<=Date.now())loginError('LOGIN_DEVICE_EXPIRED');
      try{await probe(row.verifier);}
      catch(error){if(error.status===401)return {authenticated:false,retryIn:2000};throw error;}
      await area.set({[sessionKey]:{binding,verifier:row.verifier}});
      await pending.remove(pendingKey);
      return {authenticated:true};
    },
    cancel:()=>pending.remove(pendingKey),
    async logout(){
      const row=await read(area,sessionKey);
      if(row){
        await call('/revoke',{headers:{Authorization:'Bearer '+tokenOf(row.verifier)}}).catch(()=>{});
        await area.remove(sessionKey);
      }
      await pending.remove(pendingKey);
    }
  };
}
