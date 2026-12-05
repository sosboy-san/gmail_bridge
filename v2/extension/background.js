import {registerProductBroker} from './product-broker.js';
import {productBinding} from './product-profile.js';
import {registerSetupGoogle} from './product-setup-google.js';

export function gmailInstaller(chromeAPI){
  const pending=new Map();
  return async(sender,profile,{pageWorld=false}={})=>{
    const id=sender.tab.id,key='product-sdk-grant-'+id;
    const grant={documentId:sender.documentId||null,profileBinding:productBinding(profile)};
    if(pageWorld){
      const saved=(await chromeAPI.storage.session.get(key))[key];
      if(!saved||saved.documentId!==grant.documentId||saved.profileBinding!==grant.profileBinding)throw Error('ROUTE_REJECTED');
      await chromeAPI.scripting.executeScript({target:{tabId:id,documentIds:[sender.documentId]},world:'MAIN',injectImmediately:true,files:['pageWorld.js']});return;
    }
    const saved=(await chromeAPI.storage.session.get(key))[key];
    if(saved?.state==='ready'&&saved.documentId===grant.documentId&&saved.profileBinding===grant.profileBinding)return;
    if(pending.has(id))return pending.get(id);
    const task=(async()=>{
      await chromeAPI.storage.session.set({[key]:{...grant,state:'loading'}});
      await chromeAPI.declarativeNetRequest.updateSessionRules({removeRuleIds:[id],addRules:[{
        id,priority:1,action:{type:'block'},condition:{tabIds:[id],requestDomains:['inboxsdk.com','streak.com','pubsub.googleapis.com']},
      }]});
      // Install the Gmail observer before compiling the full isolated SDK/UI.
      // The configured account and exact document have already been granted.
      await chromeAPI.scripting.executeScript({target:{tabId:id,documentIds:[sender.documentId]},world:'MAIN',injectImmediately:true,
        func:()=>{document.head.setAttribute('data-inboxsdk-script-injected','true');}});
      await chromeAPI.scripting.executeScript({target:{tabId:id,documentIds:[sender.documentId]},world:'MAIN',injectImmediately:true,files:['pageWorld.js']});
      await chromeAPI.scripting.executeScript({target:{tabId:id,documentIds:[sender.documentId]},world:'ISOLATED',injectImmediately:true,
        func:value=>{globalThis.GsbProductProfile=Object.freeze(value);},
        args:[{gmailMailbox:profile.gmailMailbox,origin:profile.origin,profileBinding:grant.profileBinding}]});
      await chromeAPI.scripting.executeScript({target:{tabId:id,documentIds:[sender.documentId]},world:'ISOLATED',injectImmediately:true,
        files:['quiet-console.js','inboxsdk.js','review-runtime.js','send-runtime.js','display-runtime.js','compose-controls.js','real-review-ui.js','product-stable-send-controls.js','product-draft-protection.js','product-notices.js','product-send-view.js','product-closed-send.js','product-compose-session.js','product-recipient-recovery.js','product-material-send.js','gmail-ui.js']});
      await chromeAPI.storage.session.set({[key]:{...grant,state:'ready'}});
    })().catch(async()=>{await chromeAPI.storage.session.remove(key);throw Error('GMAIL_INJECTION_FAILED');}).finally(()=>pending.delete(id));
    pending.set(id,task);return task;
  };
}
export function startProductBackground(chromeAPI=chrome){
  registerProductBroker(chromeAPI,{installGmail:gmailInstaller(chromeAPI)});
  registerSetupGoogle(chromeAPI);
  chromeAPI.tabs.onRemoved.addListener(id=>chromeAPI.storage.session.remove('product-sdk-grant-'+id));
}
if(typeof chrome!=='undefined')startProductBackground(chrome);
