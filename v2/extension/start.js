// A shared DOM claim prevents repeat injection in this document. No auth storage.
(()=>{
 const doc=document;
 if(globalThis.GsbProductLoaderStarted||doc.documentElement?.hasAttribute('data-gsb-product-loader'))return;
 globalThis.GsbProductLoaderStarted=true;const began=performance.now();
  chrome.runtime.sendMessage({type:'PRODUCT_BOOTSTRAP'}).then(response=>{
    if(!response?.ok)return;
    const p=response.value;let done=false;
    const begin=()=>{
      if(done)return;
      const root=doc.documentElement;if(!root)return;
      if(!root.hasAttribute('data-gsb-product-loader')){root.setAttribute('data-gsb-product-loader',chrome.runtime.id);root.dataset.gsbLoaderAt=String(began);}
      const matches=Array.from(document.querySelectorAll('[aria-label]')).some(el=>{
        const label=el.getAttribute('aria-label')||'';
        return /Google (アカウント|Account)/.test(label)&&label.toLowerCase().includes('('+p.gmailMailbox+')');
      });
      if(!matches)return;
      root.dataset.gsbAccountMatchedAt=String(performance.now());
      done=true;observer.disconnect();
      if(document.querySelector('[data-gsb-sdk-probe]:not([data-gsb-product-owner])'))return;
      chrome.runtime.sendMessage({type:'PRODUCT_START',profileBinding:p.profileBinding}).catch(()=>{});
    };
    const observer=new MutationObserver(begin);
    observer.observe(doc,{childList:true,subtree:true,attributes:true,attributeFilter:['aria-label']});begin();
    setTimeout(()=>observer.disconnect(),30000);
  }).catch(()=>{});
})();
