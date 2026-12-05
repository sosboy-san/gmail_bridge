// Offline PKCE transaction preparation only. No authorize window or token exchange.
// The later service-worker broker must use a maintained OIDC library for the exchange
// and ID-token signature/issuer/audience/nonce validation before filling SessionVault.
import {httpsOrigin, TransportError} from './https-transport.js';
const KEY = 'pending-oidc-v1';
function random() {
  return base64url(crypto.getRandomValues(new Uint8Array(32)));
}
function base64url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replaceAll('+','-').replaceAll('/','_').replaceAll('=','');
}
export async function pkceChallenge(verifier) {
  if (!/^[A-Za-z0-9._~-]{43,128}$/.test(verifier)) throw new TransportError('PKCE_INVALID');
  return base64url(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(verifier))));
}
export function oidcConfiguration(config) {
  if (!config || !['clientId,issuer,origin,redirectUri','audience,clientId,issuer,origin,redirectUri'].includes(Object.keys(config).sort().join(',')) ||
      typeof config.clientId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(config.clientId) ||
      !/^https:\/\/[a-p]{32}\.chromiumapp\.org\/oidc$/.test(config.redirectUri)) {
    throw new TransportError('OIDC_CONFIGURATION');
  }
  httpsOrigin(config.issuer);
  httpsOrigin(config.origin);
  if(Object.hasOwn(config,'audience')){
    try{
      const url=new URL(config.audience);
      if(typeof config.audience!=='string'||config.audience.length>512||url.href!==config.audience||
         url.protocol!=='https:'||url.username||url.password||url.search||url.hash)throw Error();
    }catch{throw new TransportError('OIDC_CONFIGURATION');}
  }
  return Object.freeze({...config});
}
export class OidcTransaction {
  constructor(sessionStorage, config, clock=() => Date.now()) {
    this.storage=sessionStorage;
    this.config=oidcConfiguration(config);
    this.clock=clock;
    this.busy=false;
  }
  async exclusive(work) {
    if (this.busy) throw new TransportError('LOGIN_IN_PROGRESS');
    this.busy=true;
    try {return await work();} finally {this.busy=false;}
  }
  async begin() {
    return this.exclusive(async () => {
      const old=(await this.storage.get(KEY))[KEY];
      if (old && old.createdAt <= this.clock() && this.clock()-old.createdAt < 600000) {
        throw new TransportError('LOGIN_IN_PROGRESS');
      }
      const transaction={binding:JSON.stringify(this.config),createdAt:this.clock(),
        verifier:random(),state:random(),nonce:random()};
      const url=new URL(this.config.issuer+'/authorize');
      url.search=new URLSearchParams({client_id:this.config.clientId,response_type:'code',
        redirect_uri:this.config.redirectUri,resource:this.config.audience??this.config.origin+'/api',scope:'openid bridge',
        state:transaction.state,nonce:transaction.nonce,
        code_challenge:await pkceChallenge(transaction.verifier),code_challenge_method:'S256'}).toString();
      await this.storage.set({[KEY]:transaction}); // No client secret; trusted session storage only.
      return url.href;
    });
  }
  async consume(callback) {
    return this.exclusive(async () => {
      const tx=(await this.storage.get(KEY))[KEY];
      await this.storage.remove(KEY); // Consume even a failed/cancelled callback; never replay.
      let reason='TRANSACTION';
      try {
        if (!tx || tx.binding!==JSON.stringify(this.config) || !Number.isFinite(tx.createdAt) ||
            tx.createdAt>this.clock() || this.clock()-tx.createdAt>=600000 || typeof callback!=='string') throw new Error();
        reason='URL';
        const url=new URL(callback);
        if (url.origin+url.pathname!==this.config.redirectUri || url.hash || url.username || url.password) throw new Error();
        reason='PARAMETERS';
        const params=url.searchParams;
        // Pocket ID can include the granted scope in its code response.
        for (const key of params.keys()) {
          if (!['code','state','iss','scope','error','error_description','error_uri'].includes(key) || params.getAll(key).length!==1) throw new Error();
        }
        if (params.get('state')!==tx.state) throw new Error();
        reason='ISSUER';
        if (params.get('iss')!==this.config.issuer) throw new Error();
        reason='DENIED';
        if (params.has('error')) throw new Error();
        reason='CODE';
        if (!params.has('code') || !/^[\x21-\x7e]{1,4096}$/.test(params.get('code')) ||
            !/^[A-Za-z0-9_-]{43}$/.test(tx.verifier) || !/^[A-Za-z0-9_-]{43}$/.test(tx.nonce)) throw new Error();
        return {code:params.get('code'),verifier:tx.verifier,nonce:tx.nonce,state:tx.state,redirectUri:this.config.redirectUri};
      } catch {
        const error=new TransportError('LOGIN_CALLBACK_REJECTED');
        error.callbackReason=reason;
        throw error;
      }
    });
  }
  async cancel() {await this.storage.remove(KEY);}
}
