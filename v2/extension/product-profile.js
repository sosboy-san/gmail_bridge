import {bridgeOrigin} from './https-transport.js';
export const PROFILE_KEY='product-connection-v1';
export const SERVER_KEY='product-server-v1';
const fail=()=>{throw Error('PRODUCT_PROFILE_INVALID');};
export function productServer(value){
  if(!value||Object.keys(value).sort().join(',')!=='clientId,legacyExtensionsDisabled,origin,version'||value.version!==1||value.legacyExtensionsDisabled!==true||typeof value.clientId!=='string'||!/^[A-Za-z0-9_.:-]{0,128}$/.test(value.clientId))fail();
  return Object.freeze({version:1,origin:bridgeOrigin(value.origin),clientId:value.clientId,legacyExtensionsDisabled:true});
}
export function profileServer(value){
  const p=Object.hasOwn(value||{},'gmailMailbox')?productProfile(value):productServer(value);
  return productServer({version:1,origin:p.origin,clientId:p.clientId,legacyExtensionsDisabled:p.legacyExtensionsDisabled});
}
export function serverBinding(value){const s=profileServer(value);return JSON.stringify([s.origin,s.clientId]);}
export function serverGmail(value){
  const exact=(v,keys)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).sort().join(',')===keys;
  if(!exact(value,'applied,gmail,revision,version')||value.version!==1||!Number.isSafeInteger(value.revision)||value.revision<0||typeof value.applied!=='boolean')throw Error('RESPONSE_INVALID');
  if(value.gmail!==null&&(!exact(value.gmail,'account_id,mailbox')||typeof value.gmail.account_id!=='string'||!/^[a-z][a-z0-9_-]{0,63}$/.test(value.gmail.account_id)||typeof value.gmail.mailbox!=='string'||! /^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(value.gmail.mailbox)))throw Error('RESPONSE_INVALID');
  return structuredClone(value);
}
export function productProfile(value){
  if(!value||Object.keys(value).sort().join(',')!=='clientId,gmailMailbox,legacyExtensionsDisabled,origin,version'
    ||value.version!==1||value.legacyExtensionsDisabled!==true
    ||typeof value.clientId!=='string'||!/^[A-Za-z0-9_.:-]{0,128}$/.test(value.clientId)
    ||typeof value.gmailMailbox!=='string'||! /^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$/.test(value.gmailMailbox))fail();
  const origin=bridgeOrigin(value.origin);
  return Object.freeze({version:1,origin,clientId:value.clientId,gmailMailbox:value.gmailMailbox.toLowerCase(),legacyExtensionsDisabled:true});
}
export function productBinding(profile){
  const p=productProfile(profile);
  return JSON.stringify([p.origin,p.clientId,p.gmailMailbox,'/beta','phase-e-beta-v1']);
}
export function gmailSender(sender,id){
  if(sender?.id!==id||sender.frameId!==0||!Number.isInteger(sender.tab?.id)
    ||typeof sender.documentId!=='string'||!sender.documentId)return false;
  try{const u=new URL(sender.url);return u.origin==='https://mail.google.com'&&u.pathname.startsWith('/mail/');}catch{return false;}
}
export function extensionPage(sender,chromeAPI,name){
  return sender?.id===chromeAPI.runtime.id&&sender.url?.split(/[?#]/,1)[0]===chromeAPI.runtime.getURL(name);
}
