import assert from 'node:assert/strict';
import {readFileSync,writeFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';

const [mode,manifestPath]=process.argv.slice(2);
const manifest=JSON.parse(readFileSync(manifestPath));
assert.equal(manifest.version,'0.4.39');
const base=pathToFileURL(manifestPath);
const {localLogin}=await import(new URL('product-local-login.js',base));
const {httpsTransport}=await import(new URL('https-transport.js',base));
const {serverGmail}=await import(new URL('product-profile.js',base));
const {capabilities}=await import(new URL('product-capabilities.js',base));
const server={version:1,origin:'http://172.30.246.2:8080',clientId:'',legacyExtensionsDisabled:true};
const extension='chrome-extension://mefnfcpheoocafnpnflihdplmfclkhak';
const native=globalThis.fetch;
globalThis.fetch=(url,options={})=>{
  const headers=new Headers(options.headers);
  if(!headers.has('Origin')) headers.set('Origin',extension);
  return native(url,{...options,headers});
};
const file='/qa/extension-storage.json';
const local=mode==='before'?{}:JSON.parse(readFileSync(file));
const storage=state=>({
  get:async key=>({[key]:state[key]}),
  set:async value=>Object.assign(state,value),
  remove:async key=>delete state[key]
});
const login=localLogin(server,{storage:{local:storage(local),session:storage({})}});
if(mode==='before'){
  const {url}=await login.begin();
  const approval=await fetch(url,{method:'POST',headers:{Origin:server.origin,"Content-Type":"application/x-www-form-urlencoded"},
    body:new URLSearchParams({username:'GMB',password:'Synthetic-password-only-45'})});
  assert.equal(approval.status,200);
  assert.deepEqual(await login.poll(),{authenticated:true});
  writeFileSync(file,JSON.stringify(local),{mode:0o600});
}
assert.equal(await login.status(),true);
const wire=httpsTransport({origin:server.origin,apiPrefix:'/beta',allowLocalHttp:true,
  sessions:{requireToken:()=>login.token(),invalidate:async()=>assert.fail('Session lost')}});
const connection=serverGmail(await wire('GET','/v1/connection'));
assert.equal(connection.gmail.mailbox,'test@gmail.com');
capabilities(await wire('GET','/v1/capabilities'));
console.log('PASS extension 0.4.39 '+mode+': saved LAN sign-in, Gmail lookup and capabilities');
