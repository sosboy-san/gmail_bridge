import {displayPreferences} from './product-display-preferences.js';
import {request,openExtensionPage} from './product-menu-model.js';
import {applyTheme,translatePage,mountDisplayEditor} from './product-display-editor.js';
const tabs=Array.from(document.querySelectorAll('[role=tab]'));
function selectTab(){const section=['nas','send','appearance','help'].includes(location.hash.slice(1))?location.hash.slice(1):'nas';for(const tab of tabs){const selected=tab.dataset.section===section;tab.setAttribute('aria-selected',String(selected));tab.tabIndex=selected?0:-1;document.getElementById(tab.getAttribute('aria-controls')).hidden=!selected;}}
for(const tab of tabs){tab.addEventListener('click',()=>{location.hash=tab.dataset.section;selectTab();});tab.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(e.key))return;e.preventDefault();const i=tabs.indexOf(tab),next=e.key==='Home'?0:e.key==='End'?tabs.length-1:(i+(['ArrowLeft','ArrowUp'].includes(e.key)?tabs.length-1:1))%tabs.length;tabs[next].click();tabs[next].focus();});}
addEventListener('hashchange',selectTab);selectTab();
for(const b of document.querySelectorAll('[data-open-settings]'))b.addEventListener('click',()=>openExtensionPage('connection.html','nas').catch(()=>{}));
let prefs=displayPreferences(),editors=[];
try{prefs=displayPreferences(await request({type:'PRODUCT_DISPLAY_GET'}));applyTheme(prefs);translatePage(prefs);for(const root of document.querySelectorAll('[data-display-editor]'))editors.push(mountDisplayEditor(root,{initial:prefs,section:root.dataset.displayEditor,onSaved:value=>{prefs=value;for(const editor of editors)editor.update(value);applyTheme(value);translatePage(value);}}));
}catch{const root=document.getElementById('appearance-editor');if(root){root.replaceChildren();root.textContent='外観設定を読み込めません。ページを開き直してください。';}}
chrome.storage.onChanged.addListener((changes,area)=>{if(area!=='local'||!changes['product-display-v1'])return;const next=displayPreferences(changes['product-display-v1'].newValue);if(editors.map(editor=>editor.update(next)).every(Boolean)){prefs=next;applyTheme(prefs);translatePage(prefs);}});
