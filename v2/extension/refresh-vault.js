// Pocket ID grant only. Never Gmail credentials, draft contents, or an ID token.
import {TransportError} from './https-transport.js';
export const REFRESH_KEY='bridge-oidc-refresh-v1';
export class RefreshVault {
  constructor(storage,config){
    this.storage=storage;
    this.binding=JSON.stringify([config.origin,config.issuer,config.clientId,config.redirectUri,
      ...(config.audience?[config.audience]:[])]);
  }
  async load(){
    const row=(await this.storage.get(REFRESH_KEY))[REFRESH_KEY];
    if(!row||row.binding!==this.binding||!['READY','PENDING'].includes(row.phase)
      ||typeof row.subject!=='string'||!row.subject||row.subject.length>256
      ||typeof row.scope!=='string'||row.scope.length>512||!row.scope.split(/\s+/).includes('bridge')
      ||typeof row.refresh!=='string'||! /^[\x21-\x7e]{1,8192}$/.test(row.refresh))
      throw new TransportError('AUTH_REQUIRED');
    if(row.phase!=='READY')throw new TransportError('AUTH_REFRESH_UNCONFIRMED');
    return row;
  }
  async save(refresh,subject,scope){
    if(typeof refresh!=='string'||! /^[\x21-\x7e]{1,8192}$/.test(refresh)
      ||typeof subject!=='string'||!subject||subject.length>256
      ||typeof scope!=='string'||scope.length>512||!scope.split(/\s+/).includes('bridge'))throw new TransportError('AUTH_REQUIRED');
    await this.storage.set({[REFRESH_KEY]:{binding:this.binding,refresh,subject,scope,phase:'READY'}});
  }
  async pending(row){await this.storage.set({[REFRESH_KEY]:{...row,phase:'PENDING'}});}
  async clear(){await this.storage.remove(REFRESH_KEY);}
}
