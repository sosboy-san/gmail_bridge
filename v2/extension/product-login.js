import {OidcLogin} from './oidc-login.js';
import {boundedJSON,httpsOrigin,httpsTransport,TransportError} from './https-transport.js';
import {profileServer,serverGmail} from './product-profile.js';
export const productRedirect=chromeAPI=>chromeAPI.identity?.getRedirectURL?.('oidc')||
  'https://'+chromeAPI.runtime.id+'.chromiumapp.org/oidc';
export async function pocketConnection(profile,fetcher=fetch){
  const p=profileServer(profile);
  httpsOrigin(p.origin);
  const url=p.origin+'/v1/extension/oidc';
  try{
    const response=await fetcher(url,{credentials:'omit',redirect:'error',cache:'no-store',signal:AbortSignal.timeout(10000)});
    if(response.redirected||(response.url&&response.url!==url))throw Error();
    if([401,403,404].includes(response.status))return {issuer:p.origin,audience:p.origin+'/api'};
    if(response.status!==200)throw Error();
    const result=await boundedJSON(response,4096);
    if(Object.keys(result).sort().join(',')!=='audience,issuer')throw Error();
    return {issuer:httpsOrigin(result.issuer),audience:result.audience,
      ...(response.headers.get('X-GMB-Extension-Session')==='1'?{persistentSession:true}:{})};
  }catch{throw new TransportError('LOGIN_DISCOVERY_FAILED');}
}
export function productLogin(profile,chromeAPI=chrome,scope='',identity){
  const p=profileServer(profile);
  const isolated=area=>({
    get:async key=>{const k='product-auth:'+key;return {[key]:(await area.get(k))[k]};},
    set:async value=>area.set(Object.fromEntries(Object.entries(value).map(([k,v])=>['product-auth:'+k,v]))),
    remove:keys=>area.remove((Array.isArray(keys)?keys:[keys]).map(k=>'product-auth:'+k)),
  });
  const issuer=identity?.issuer??p.origin;
  const audience=identity?.audience;
  const login=new OidcLogin({lifetimeRoundingSeconds:1,config:{origin:p.origin,issuer,clientId:p.clientId,
    ...(audience&&audience!==p.origin+'/api'?{audience}:{}),
    redirectUri:productRedirect(chromeAPI)},sessionStorage:isolated(chromeAPI.storage.session),
    refreshStorage:isolated(chromeAPI.storage.local),
    lock:work=>navigator.locks.request('product-oidc-session-v1'+scope,work),
    launch:options=>chromeAPI.identity.launchWebAuthFlow(options),device:true});
  const transport=httpsTransport({origin:p.origin,sessions:login.sessions,apiPrefix:'/beta'});
  login.persistentSession=identity?.persistentSession===true;
  login.connection={transport,probe:async()=>{serverGmail(await transport('GET','/v1/connection'));return {send_enabled:false,senders:[]};}};
  return login;
}
