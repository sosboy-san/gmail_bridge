import * as oauth from './vendor/oauth4webapi.js';
import {OidcTransaction,oidcConfiguration} from './oidc-transaction.js';
import {SessionVault} from './session-vault.js';
import {nasConnection} from './nas-connection.js';
import {TransportError} from './https-transport.js';
import {RefreshVault} from './refresh-vault.js';


// Only exact issuer endpoints, bounded bodies and normal HTTPS validation.
export function oidcFetch(config,fetcher=fetch,timeoutMs=10000,{device=false,renewal=false}={}) {
  const allowed=new Map([[config.issuer+'/.well-known/openid-configuration','GET'],
    [config.issuer+'/.well-known/jwks.json','GET'],[config.issuer+'/api/oidc/token','POST']]);
  if(device)allowed.set(config.issuer+'/api/oidc/device/authorize','POST');
  return async (input,options={})=>{
    const url=String(input),method=options.method||'GET';
    if(allowed.get(url)!==method) throw new TransportError('OIDC_ENDPOINT_REJECTED');
    const abort=new AbortController();
    const cancel=()=>abort.abort();
    if(options.signal?.aborted) abort.abort();
    options.signal?.addEventListener('abort',cancel,{once:true});
    const timer=setTimeout(cancel,timeoutMs);
    let reader;
    try {
      let response;
      try{
        response=await fetcher(url,{...options,method,redirect:'error',credentials:'omit',
          cache:'no-store',referrerPolicy:'no-referrer',signal:abort.signal});
      }catch{
        throw new TransportError(renewal?'OIDC_TEMPORARY_FAILURE':'OIDC_REQUEST_FAILED');
      }
      if(renewal&&response.status>=500)throw new TransportError('OIDC_TEMPORARY_FAILURE');
      const statusOK=response.status===200||(device&&method==='POST'&&[400,401].includes(response.status));
      if(device&&!statusOK&&response.status<500&&response.status!==429)throw new TransportError('OIDC_RESPONSE_REJECTED');
      if(response.redirected||(response.url&&response.url!==url)||!statusOK||
        !/^application\/json(?:\s*;|$)/i.test(response.headers.get('content-type')||'')||!response.body) throw new Error();
      const length=response.headers.get('content-length');
      if(length&&(!/^\d+$/.test(length)||Number(length)>65536)) throw new Error();
      reader=response.body.getReader();
      const chunks=[];let size=0;
      for(;;){
        const {done,value}=await reader.read().catch(()=>{
          throw new TransportError(renewal?'OIDC_TEMPORARY_FAILURE':'OIDC_REQUEST_FAILED');
        });
        if(done)break;
        size+=value.byteLength;if(size>65536)throw new Error();chunks.push(value);
      }
      const bytes=new Uint8Array(size);let offset=0;
      for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
      return new Response(bytes,{status:response.status,headers:{'Content-Type':'application/json'}});
    } catch (error) {
      if(reader)await reader.cancel().catch(()=>{});
      if(['OIDC_RESPONSE_REJECTED','OIDC_TEMPORARY_FAILURE'].includes(error?.code))throw error;
      throw new TransportError('OIDC_REQUEST_FAILED');
    } finally {
      reader?.releaseLock();clearTimeout(timer);options.signal?.removeEventListener('abort',cancel);
    }
  };
}

function metadata(as,config) {
  if(as.issuer!==config.issuer||as.authorization_endpoint!==config.issuer+'/authorize'||
    as.token_endpoint!==config.issuer+'/api/oidc/token'||as.jwks_uri!==config.issuer+'/.well-known/jwks.json'||
    !as.response_types_supported?.includes('code')||!as.code_challenge_methods_supported?.includes('S256')||
    !as.id_token_signing_alg_values_supported?.includes('RS256')) throw new Error();
  return as;
}
function tokenHeader(token) {
  const raw=token.split('.')[0];
  const value=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(raw.replaceAll('-','+').replaceAll('_','/')),c=>c.charCodeAt(0))));
  if(value.alg!=='RS256'||typeof value.kid!=='string'||!value.kid||value.kid.length>128||
    ['jku','x5u','crit','jwk'].some(key=>key in value)) throw new Error();
  return value; // Only used to REJECT headers; claims/signatures are validated by oauth4webapi.
}
async function oidcHash(value) {
  const bytes=new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value))).slice(0,16);
  return btoa(String.fromCharCode(...bytes)).replaceAll('+','-').replaceAll('/','_').replaceAll('=','');
}

const DEVICE_KEY='pending-device-oidc-v1';
export class OidcLogin {
  constructor({config,sessionStorage,launch,fetcher=fetch,clock=()=>Date.now(),timeoutMs=10000,
    sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms)),refreshStorage=null,lock=null,lifetimeRoundingSeconds=0,device=false}) {
    if(![0,1].includes(lifetimeRoundingSeconds))throw new TransportError('OIDC_CONFIGURATION');
    this.maxIssuedLifetime=900+lifetimeRoundingSeconds;
    this.config=oidcConfiguration(config);
    this.resource=this.config.audience??this.config.origin+'/api';
    this.storage=sessionStorage;
    this.tx=new OidcTransaction(sessionStorage,this.config,clock);
    this.sessions=new SessionVault(sessionStorage,this.config,clock);
    this.grants=refreshStorage?new RefreshVault(refreshStorage,this.config):null;
    this.tail=Promise.resolve();
    this.lock=lock||((work)=>{const run=this.tail.then(work,work);this.tail=run.catch(()=>{});return run;});
    if(this.grants)this.sessions.renew=()=>this.renewAccess();
    this.launch=launch;
    this.clock=clock;
    this.sleep=sleep;
    this.request=oidcFetch(this.config,fetcher,timeoutMs);
    this.renewalRequest=oidcFetch(this.config,fetcher,timeoutMs,{renewal:true});
    this.deviceRequest=device?oidcFetch(this.config,fetcher,timeoutMs,{device:true}):null;
    this.connection=nasConnection({origin:config.origin,sessions:this.sessions,fetcher,timeoutMs});
    this.busy=false;
    this.renewals=0;
  }
  async login(options={}){return this.lock(()=>this.authorize(options));}
  async authorize({interactive=false}={}) {
    if(interactive!==true) throw new TransportError('USER_GESTURE_REQUIRED');
    if(this.busy) throw new TransportError('LOGIN_IN_PROGRESS');
    this.busy=true;
    let failure='LOGIN_DISCOVERY_FAILED';
    try {
      await this.sessions.invalidate();
      await this.grants?.clear();
      if(this.deviceRequest)await this.storage.remove(DEVICE_KEY);
      const options={[oauth.customFetch]:this.request,[oauth.clockTolerance]:0};
      const discovery=await oauth.discoveryRequest(new URL(this.config.issuer),options);
      const as=metadata(await oauth.processDiscoveryResponse(new URL(this.config.issuer),discovery),this.config);
      const client={client_id:this.config.clientId,id_token_signed_response_alg:'RS256',[oauth.clockTolerance]:0};
      failure='LOGIN_AUTHORIZE_FAILED';
      const authorize=await this.tx.begin();
      const callback=await this.launch({url:authorize,interactive:true});
      failure='LOGIN_CALLBACK_FAILED';
      const tx=await this.tx.consume(callback);
      const params=oauth.validateAuthResponse(as,client,new URL(callback),tx.state);
      failure='LOGIN_TOKEN_FAILED';
      const response=await oauth.authorizationCodeGrantRequest(as,client,oauth.None(),params,
        tx.redirectUri,tx.verifier,options);
      const tokens=await oauth.processAuthorizationCodeResponse(as,client,response,{expectedNonce:tx.nonce,requireIdToken:true});
      return await this.acceptTokens(as,response,tokens,options,tx.code);
    } catch (error) {
      if(failure==='LOGIN_CALLBACK_FAILED' && error?.code==='LOGIN_CALLBACK_REJECTED') {
        failure='LOGIN_CALLBACK_'+error.callbackReason+'_FAILED';
      }
      await this.tx.cancel().catch(()=>{});
      await this.sessions.invalidate().catch(()=>{});
      await this.grants?.clear().catch(()=>{});
      // Library exceptions can include tokens/claims/authorization codes. Never expose them.
      throw new TransportError(error instanceof TransportError &&
        (error.code?.startsWith('LOGIN_VALIDATION_')||error.code==='LOGIN_API_FAILED') ? error.code : failure);
    } finally {this.busy=false;}
  }

  async acceptTokens(as,response,tokens,options,code) {
    let failure;
    try {
      failure='LOGIN_VALIDATION_ID_HEADER_FAILED';
      tokenHeader(tokens.id_token);
      failure='LOGIN_VALIDATION_ID_SIGNATURE_FAILED';
      await oauth.validateApplicationLevelSignature(as,response,options);
      const identity=oauth.getValidatedIdTokenClaims(tokens);
      failure='LOGIN_VALIDATION_ACCESS_HEADER_FAILED';
      tokenHeader(tokens.access_token);
      const resource = this.resource;
      failure='LOGIN_VALIDATION_ACCESS_SIGNATURE_FAILED';
      const claims=await oauth.validateJwtAccessToken(as,new Request(this.config.origin+'/v1/capabilities',
        {headers:{Authorization:'Bearer '+tokens.access_token}}),resource,
        {...options,signingAlgorithms:['RS256']});
      failure='LOGIN_VALIDATION_AUDIENCE_FAILED';
      const aud=claims.aud;
      if(!(typeof aud==='string'?aud===resource:
        Array.isArray(aud)&&aud.length>=1&&aud.length<=16&&
        aud.every(value=>typeof value==='string'&&value.length>0&&value.length<=512)&&aud.includes(resource))) throw new Error();
      failure='LOGIN_VALIDATION_ACCESS_TIME_FAILED';
      if(!Number.isInteger(claims.iat)||!Number.isInteger(claims.exp)||claims.exp<=claims.iat) throw new Error();
      failure='LOGIN_VALIDATION_ACCESS_FUTURE_FAILED';
      // No clock tolerance: wait once, then require issuance to be in the past.
      // Only already signature-verified claims can request this bounded wait.
      const issuedAt=Math.max(claims.iat,Number.isInteger(identity.iat)?identity.iat:claims.iat);
      const waitMs=issuedAt*1000-this.clock();
      if(waitMs>10000)throw new Error();
      if(waitMs>0)await this.sleep(waitMs);
      const now=Math.floor(this.clock()/1000);
      if(claims.iat>now) throw new Error();
      failure='LOGIN_VALIDATION_ACCESS_EXPIRED_FAILED';
      if(claims.exp<=now) throw new Error();
      failure='LOGIN_VALIDATION_ACCESS_DURATION_FAILED';
      if(claims.exp-claims.iat>this.maxIssuedLifetime) throw new Error();
      failure='LOGIN_VALIDATION_CLIENT_FAILED';
      if(claims.client_id!==this.config.clientId||claims.sub!==identity.sub||
        typeof claims.sub!=='string'||!claims.sub||claims.sub.length>256) throw new Error();
      failure='LOGIN_VALIDATION_TOKEN_ID_FAILED';
      if(typeof claims.jti!=='string'||!claims.jti||claims.jti.length>256) throw new Error();
      failure='LOGIN_VALIDATION_SCOPE_FAILED';
      if(typeof claims.scope!=='string'||!claims.scope.split(/\s+/).includes('bridge')) throw new Error();
      failure='LOGIN_VALIDATION_ID_TIME_FAILED';
      if(!Number.isInteger(identity.iat)||!Number.isInteger(identity.exp)||identity.iat>now||identity.exp<=now) throw new Error();
      failure='LOGIN_VALIDATION_HASH_FAILED';
      if((identity.at_hash!==undefined&&identity.at_hash!==await oidcHash(tokens.access_token))||
        (identity.c_hash!==undefined&&(!code||identity.c_hash!==await oidcHash(code)))) throw new Error();
      failure='LOGIN_VALIDATION_LIFETIME_FAILED';
      if(!Number.isInteger(tokens.expires_in)||tokens.expires_in>this.maxIssuedLifetime) throw new Error();
      // ID token is never retained. Persistent renewal is enabled only by the production broker.
      failure='LOGIN_VALIDATION_SESSION_FAILED';
      await this.sessions.storeValidatedResponse({access_token:tokens.access_token,token_type:tokens.token_type,
        scope:claims.scope,expires_in:Math.min(900,tokens.expires_in,claims.exp-now)});
      failure='LOGIN_API_FAILED';
      const cap=await this.connection.probe(); // API verifies the pinned owner sub and client allowlist.
      if(this.grants)await this.grants.save(tokens.refresh_token,claims.sub,claims.scope);
      return {authenticated:true,sendEnabled:cap.send_enabled,senders:cap.senders};
    } catch {throw new TransportError(failure);}
  }

  deviceContext() {
    if(!this.deviceRequest)throw new TransportError('LOGIN_DEVICE_UNAVAILABLE');
    return {
      options:{[oauth.customFetch]:this.deviceRequest,[oauth.clockTolerance]:0},
      issuer:new URL(this.config.issuer),
      client:{client_id:this.config.clientId,id_token_signed_response_alg:'RS256',[oauth.clockTolerance]:0},
      resource:this.resource,
      binding:JSON.stringify(this.config),
    };
  }

  async beginDevice() {
    return this.lock(async()=>{
      const {options,issuer,client,resource,binding}=this.deviceContext();
      const previous=(await this.storage.get(DEVICE_KEY))[DEVICE_KEY];
      if(previous?.binding===binding&&previous.deadline>this.clock())return previous.view;
      await this.storage.remove(DEVICE_KEY);
      let discovery;
      try{discovery=await oauth.discoveryRequest(issuer,options);}
      catch{throw new TransportError('LOGIN_DISCOVERY_FAILED');}
      try {
        const as=metadata(await oauth.processDiscoveryResponse(issuer,discovery),this.config);
        if(as.device_authorization_endpoint!==this.config.issuer+'/api/oidc/device/authorize'||
           !as.grant_types_supported?.includes('urn:ietf:params:oauth:grant-type:device_code'))throw new Error();
        const response=await oauth.deviceAuthorizationRequest(as,client,oauth.None(),
          new URLSearchParams({resource,scope:'openid bridge offline_access'}),options);
        const data=await oauth.processDeviceAuthorizationResponse(as,client,response);
        const verify=new URL(data.verification_uri);
        const complete=new URL(data.verification_uri_complete||data.verification_uri);
        const interval=data.interval??5;
        if(verify.origin!==issuer.origin||verify.pathname!=='/device'||verify.search||verify.hash||
          complete.origin!==issuer.origin||complete.pathname!==verify.pathname||complete.hash||
          [verify,complete].some(url=>url.username||url.password)||
          !/^[A-Za-z0-9-]{4,32}$/.test(data.user_code)||data.device_code.length>4096||
          !Number.isInteger(interval)||interval<1||interval>60||
          !Number.isInteger(data.expires_in)||data.expires_in<1||data.expires_in>3600)throw new Error();
        const view={url:complete.href,userCode:data.user_code};
        const now=this.clock();
        await this.storage.set({[DEVICE_KEY]:{binding,as,deviceCode:data.device_code,view,
          deadline:now+data.expires_in*1000,interval:interval*1000,next:now+interval*1000}});
        return view;
      }catch{throw new TransportError('LOGIN_DEVICE_UNAVAILABLE');}
    });
  }

  async pollDevice() {
    return this.lock(async()=>{
      const {options,client,resource,binding}=this.deviceContext();
      const pending=(await this.storage.get(DEVICE_KEY))[DEVICE_KEY];
      if(pending?.binding!==binding||pending.deadline<=this.clock()){
        await this.storage.remove(DEVICE_KEY);
        throw new TransportError('LOGIN_DEVICE_EXPIRED');
      }
      const wait=pending.next-this.clock();
      if(wait>0)return {retryIn:wait};
      const saveInterval=async extra=>{
        pending.interval+=extra;
        pending.next=this.clock()+pending.interval;
        await this.storage.set({[DEVICE_KEY]:pending});
        return {retryIn:pending.interval};
      };
      await saveInterval(0);
      let response;
      try {
        response=await oauth.deviceCodeGrantRequest(pending.as,client,oauth.None(),pending.deviceCode,
          {...options,additionalParameters:new URLSearchParams({resource})});
      } catch(error) {
        if(error?.code==='OIDC_REQUEST_FAILED')return saveInterval(5000);
        await this.storage.remove(DEVICE_KEY);
        throw new TransportError('LOGIN_TOKEN_FAILED');
      }
      let tokens;
      try{tokens=await oauth.processDeviceCodeResponse(pending.as,client,response);}
      catch(error){
        if(error instanceof oauth.ResponseBodyError&&error.error==='authorization_pending')return {retryIn:pending.interval};
        if(error instanceof oauth.ResponseBodyError&&error.error==='slow_down')return saveInterval(5000);
        await this.storage.remove(DEVICE_KEY);
        if(error instanceof oauth.ResponseBodyError&&error.error==='access_denied')throw new TransportError('LOGIN_DEVICE_DENIED');
        if(error instanceof oauth.ResponseBodyError&&error.error==='expired_token')throw new TransportError('LOGIN_DEVICE_EXPIRED');
        throw new TransportError('LOGIN_TOKEN_FAILED');
      }
      await this.storage.remove(DEVICE_KEY);
      try{return await this.acceptTokens(pending.as,response,tokens,options);}
      catch(error){
        await this.sessions.invalidate().catch(()=>{});
        await this.grants?.clear().catch(()=>{});
        throw error;
      }
    });
  }

  async cancelDevice() {await this.lock(()=>this.storage.remove(DEVICE_KEY));}
  async renewAccess(){
    return this.lock(async()=>{
      try{return await this.sessions.requireToken({renew:false});}catch{}
      const saved=await this.grants.load();
      let attempted=false;
      try{
        const options={[oauth.customFetch]:this.request,[oauth.clockTolerance]:0};
        const discovery=await oauth.discoveryRequest(new URL(this.config.issuer),options);
        const as=metadata(await oauth.processDiscoveryResponse(new URL(this.config.issuer),discovery),this.config);
        const client={client_id:this.config.clientId,id_token_signed_response_alg:'RS256',[oauth.clockTolerance]:0};
        // Pocket ID 2.17+ accepts retry of a rotated token for one minute.
        // Limit retries to this live exchange and leave time for the second request to reach Pocket ID.
        await this.grants.pending(saved);attempted=true;
        const requestWithRetry=async(input,requestOptions)=>{
          const startedAt=this.clock();
          try{return await this.renewalRequest(input,requestOptions);}
          catch(error){
            if(error?.code!=='OIDC_TEMPORARY_FAILURE')throw error;
            await this.sleep(1000);
            const elapsed=this.clock()-startedAt;
            if(elapsed<0||elapsed>=30000||requestOptions?.signal?.aborted)throw error;
            return this.renewalRequest(input,requestOptions);
          }
        };
        const renewalOptions={...options,[oauth.customFetch]:requestWithRetry};
        const response=await oauth.refreshTokenGrantRequest(as,client,oauth.None(),saved.refresh,
          {...renewalOptions,additionalParameters:new URLSearchParams({resource:this.resource})});
        const tokens=await oauth.processRefreshTokenResponse(as,client,response);
        tokenHeader(tokens.access_token);
        const claims=await oauth.validateJwtAccessToken(as,new Request(this.config.origin+'/v1/capabilities',
          {headers:{Authorization:'Bearer '+tokens.access_token}}),this.resource,
          {...renewalOptions,signingAlgorithms:['RS256']});
        const resource=this.resource,aud=claims.aud;
        if(!(typeof aud==='string'?aud===resource:Array.isArray(aud)&&aud.length>=1&&aud.length<=16
          &&aud.every(v=>typeof v==='string'&&v.length>0&&v.length<=512)&&aud.includes(resource)))throw Error();
        if(claims.client_id!==this.config.clientId||claims.sub!==saved.subject||typeof claims.jti!=='string'||!claims.jti||claims.jti.length>256
          ||typeof claims.scope!=='string'||!claims.scope.split(/\s+/).includes('bridge')||claims.scope.split(/\s+/).sort().join(' ')!==saved.scope.split(/\s+/).sort().join(' ')
          ||!Number.isInteger(claims.iat)||!Number.isInteger(claims.exp)||claims.exp<=claims.iat||claims.exp-claims.iat>this.maxIssuedLifetime)throw Error();
        const delay=claims.iat*1000-this.clock();
        if(delay>10000)throw Error();if(delay>0)await this.sleep(delay);
        const now=Math.floor(this.clock()/1000);
        if(claims.iat>now||claims.exp<=now||!Number.isInteger(tokens.expires_in)||tokens.expires_in>this.maxIssuedLifetime)throw Error();
        if(tokens.id_token){
          tokenHeader(tokens.id_token);await oauth.validateApplicationLevelSignature(as,response,renewalOptions);
          const identity=oauth.getValidatedIdTokenClaims(tokens);
          if(identity.sub!==saved.subject||!Number.isInteger(identity.iat)||identity.iat>now||!Number.isInteger(identity.exp)||identity.exp<=now
            ||(identity.at_hash!==undefined&&identity.at_hash!==await oidcHash(tokens.access_token)))throw Error();
        }
        // Save rotated grant first. A crash before access-cache save can safely renew again.
        await this.grants.save(tokens.refresh_token??saved.refresh,saved.subject,claims.scope);
        await this.sessions.storeValidatedResponse({access_token:tokens.access_token,token_type:tokens.token_type,
          scope:claims.scope,expires_in:Math.min(900,tokens.expires_in,claims.exp-now)});
        this.renewals++;
        return this.sessions.requireToken({renew:false});
      }catch{
        throw new TransportError(attempted?'AUTH_REFRESH_UNCONFIRMED':'AUTH_REFRESH_UNAVAILABLE');
      }
    });
  }
  async continuity(){
    let ready=false;try{if(this.grants){await this.grants.load();ready=true;}}catch{}
    return {ready,renewals:this.renewals};
  }
  async logout(){return this.lock(async()=>{await this.tx.cancel();if(this.deviceRequest)await this.storage.remove(DEVICE_KEY);await this.sessions.invalidate();await this.grants?.clear();});}
}

