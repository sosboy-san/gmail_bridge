// Shared Gmail Bridge notification presentation. Dismissal never changes a job.
(()=>{
 if(globalThis.GsbNotices)return;
 const brandIconUrl='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAYAAABXAvmHAAACYUlEQVR42u2ay23qQBSGU4JLCG/IysnNXSf7PDT7pICkgTx2lkAUQO5+bgM0ABRgGiANsEdUcHL+KBNN8Ixt7BiPESP9GzODv+8cv4Q5OtrXcVw79jiCE5QcMHipwWv1GsAlhxyLBFsSvM9ZccjRgM23Vt5xeF3CMwnICsCrSFP1qWLxdAFRQQHxLVBv1AMOqfinPvX7fZpMJhSGYakBA1jApDOC2ShwdX1Fi8WCXBtgAluigIvwukSsANqEtrk6wKYdSlGBRrNBzVaTBoMBrddrZ8DBAiawgTEiwBsDBa9ycXnhRDfAABadDaxgjhVQKasbetU3YxWQUtLN7U1kAbbt8uTGvmwcYLQKqENmNBoZzbG96JG0bzAmCiRVoYhupN1faoG0FdlF1TdP6ogATw6wwHbVKaobWb4XjF/z0gvEXRXO/pyR/C+3hscarN32qpdZIO66jNzd39FyuUxcjzmYu7k+7X0nt0CebmSt+q8LbNuNvFVPFGi1WwGHwnmY6Y759Pxk7MZ4PP6MqepYk+UOD0awgvlXBNSYTqdGUJMY5mZ+NipKQHXj4fHBCo/P8j5XFSpg60bequ9cQD83sh7rWwm0O+2AQ/P5nFwfYAQrmA8CB4GDwL4IdLqdgENv/96cFwAjWMEcEXh5fXFeAIxWAWTx7vBPi8ymOK0CQggnJcAEtkQB5PzvOQ2HQ5rNZp8nTZkBA1jApDP+EOj2uoJDFYvQBbwKCvx80ccbZIXgZeQt5VcXVhWAX0Wqr0n4jkuAzY99Ww+73klPcsixSGvlTYMXQERwgpIDBm9v/1XzAT3VVVtsNWK6AAAAAElFTkSuQmCC'; // The extension build embeds the official icon.
 function tray(){
  let el=document.querySelector('[data-gsb-closed-tray]');
  // Use the same native theme selectors as InboxSDK's ButterBar, in our own
  // region. Do not call ButterBar.showMessage: it hides the Gmail notice.
  if(!el){el=document.createElement('div');el.className='bAp b8 UC';el.dataset.gsbClosedTray='true';el.setAttribute('role','region');el.setAttribute('aria-label','Gmail Bridgeの通知');document.body.append(el);}
  if(!document.querySelector('[data-gsb-notice-style]')){
   const style=document.createElement('style');style.dataset.gsbNoticeStyle='true';style.textContent=`
   .bAp.b8.UC[data-gsb-closed-tray]{position:fixed;top:auto;right:auto;bottom:var(--gsb-notice-bottom,24px);left:24px;z-index:1400;display:flex;flex-direction:column;align-items:flex-start;gap:8px;max-height:calc(100dvh - var(--gsb-notice-bottom,24px) - 24px);overflow:auto;width:max-content;max-width:calc(100vw - 48px)}
   .gsb-notification{background:#202124;color:#f1f3f4}
   .bAp.b8.UC[data-gsb-closed-tray] .gsb-notification.vh{box-sizing:border-box;position:relative;inset:auto;margin:0;width:max-content;max-width:min(640px,calc(100vw - 48px));height:auto;min-height:52px;flex-shrink:0;padding:8px 52px 8px 44px;border:0;text-align:left;white-space:normal;display:flex;flex-direction:column;flex-wrap:nowrap;align-items:stretch;justify-content:center;gap:4px}
   .gsb-notification[hidden]{display:none!important}.gsb-notification-title{position:absolute;inset:0;pointer-events:none}.gsb-notification-brand{position:absolute;left:12px;top:16px;width:20px;height:20px}
   .gsb-notification-close{position:absolute;right:16px;top:14px;font-family:inherit;font-size:24px;line-height:24px;border:0;background:transparent;color:inherit;cursor:pointer;padding:0 2px;pointer-events:auto}
   .gsb-notification-message{display:flex;gap:8px;min-height:0;align-items:flex-start}.gsb-notification-message p{margin:0!important;max-height:none;overflow:visible;overflow-wrap:anywhere;min-width:0}
   .gsb-notification-content{min-width:0}.gsb-notification-subject{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-bottom:3px}.gsb-notification-subject[hidden]{display:none}
   .gsb-notification-icon{box-sizing:border-box;width:16px;height:16px;flex-shrink:0;margin-top:2px;text-align:center;line-height:16px;color:inherit}.gsb-notification-icon:not(.gsb-send-spinner){display:none}
   .gsb-notification-meter{height:5px;display:flex;gap:3px;flex-shrink:0}.gsb-notification-meter:empty{display:none}.gsb-notification-footer{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-shrink:0}.gsb-notification-footer:not(:has(.gsb-notification-actions>:not([hidden]))){display:none}
   .gsb-notification-caption{display:none}.bAp.b8.UC[data-gsb-closed-tray] .gsb-notification-actions{display:flex;gap:8px;flex-shrink:0;width:max-content;min-width:max-content;height:auto;font-size:inherit;margin:0;padding:0}
   .gsb-notification-actions button{color:#8ab4f8}.bAp.b8.UC[data-gsb-closed-tray] .gsb-notification-actions button{font-family:inherit;font-size:inherit;border:0;background:transparent;padding:2px 0;margin:0;min-width:0;width:auto;height:auto;flex:none;cursor:pointer}.gsb-notification-actions button:disabled{opacity:.6;cursor:wait}
   [data-gsb-closed-tray] .gsb-notification-actions button[hidden]{display:none!important}
   .bAp.b8.UC[data-gsb-closed-tray] .gsb-notification.vh[data-gsb-send-notice]{width:min(560px,calc(100vw - 48px));height:64px;min-height:64px;display:grid;grid-template-columns:minmax(0,1fr) auto;grid-template-rows:48px;column-gap:8px;row-gap:0}
   .gsb-notification[data-gsb-send-notice] .gsb-notification-message{grid-column:1;grid-row:1;height:48px;min-height:48px;align-items:center}
   .gsb-notification[data-gsb-send-notice] .gsb-notification-meter{position:absolute;left:0;right:0;bottom:0;display:flex;height:6px;min-height:6px;gap:2px;overflow:hidden;border-radius:0 0 4px 4px}
   .gsb-notification[data-gsb-send-notice] .gsb-notification-footer{grid-column:2;grid-row:1;display:flex;height:auto;min-height:0;align-self:center}
   .gsb-notification[data-gsb-send-notice] .gsb-notification-brand{top:22px}.gsb-notification[data-gsb-send-notice] .gsb-notification-close{top:20px}
   @media(max-width:520px){.bAp.b8.UC[data-gsb-closed-tray] .gsb-notification.vh[data-gsb-send-notice]{height:148px;min-height:148px;grid-template-columns:minmax(0,1fr);grid-template-rows:104px 20px;row-gap:4px}.gsb-notification[data-gsb-send-notice] .gsb-notification-message{height:104px;min-height:104px}.gsb-notification[data-gsb-send-notice] .gsb-notification-footer{grid-column:1;grid-row:2}}
   .bAp.b8.UC[data-gsb-closed-tray] .gsb-notification.vh[data-gsb-send-notice][data-gsb-closed-task]{height:auto;grid-template-rows:minmax(48px,auto);padding-bottom:12px}
   .gsb-notification[data-gsb-send-notice][data-gsb-closed-task] .gsb-notification-message{height:auto}
   @media(max-width:520px){.bAp.b8.UC[data-gsb-closed-tray] .gsb-notification.vh[data-gsb-send-notice][data-gsb-closed-task]{grid-template-rows:auto auto}.gsb-notification[data-gsb-send-notice][data-gsb-closed-task] .gsb-notification-message{min-height:0}}
   .bAp.b8.UC[data-gsb-closed-tray] .gsb-notification.vh[data-gsb-closed-task][data-kind=warning]{grid-template-columns:minmax(0,1fr);grid-template-rows:auto auto;row-gap:4px}
   .gsb-notification[data-gsb-closed-task][data-kind=warning] .gsb-notification-footer{grid-column:1;grid-row:2;justify-content:flex-start}
   .bAp.b8.UC[data-gsb-closed-tray] .gsb-notification[data-gsb-closed-task][data-kind=warning] .gsb-notification-actions{width:auto;min-width:0;flex-wrap:wrap}
   .gsb-notification[data-gsb-send-notice][data-kind=busy] .gsb-notification-meter:empty{display:block;background:color-mix(in srgb,currentColor 20%,transparent)}
   .gsb-notification[data-gsb-send-notice][data-kind=busy] .gsb-notification-meter::after{content:'';position:absolute;inset:0;pointer-events:none;background:linear-gradient(100deg,transparent 20%,#ffffff80 45%,transparent 70%);background-size:200% 100%;animation:gsb-meter-flow 1.2s linear infinite}
   @keyframes gsb-meter-flow{from{background-position:200% 0}to{background-position:0 0}}
   @media(prefers-reduced-motion:reduce){.gsb-notification[data-gsb-send-notice][data-kind=busy] .gsb-notification-meter::after{animation-duration:3s}}
   @keyframes gsb-send-spin{to{transform:rotate(360deg)}}.gsb-send-spinner{border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:gsb-send-spin .8s linear infinite}
   @media(prefers-reduced-motion:reduce){.gsb-send-spinner{animation-duration:2s}}
   `;document.head.append(style);
  }
  place(el);return el;
 }
 // Move only our tray. Never hide, rewrite or dismiss a Gmail notification.
 function place(el){let bottom=24;for(const native of document.querySelectorAll('[role="alert"],[role="status"],.bAp,.vh')){
  if(el.contains(native)||native.contains(el)||native.hidden)continue;
  const r=native.getBoundingClientRect(),s=getComputedStyle(native);
  if(r.width>0&&r.width<=800&&r.height>0&&r.height<=160&&r.left<innerWidth/2&&r.top>=innerHeight-180&&r.bottom<=innerHeight+1&&s.visibility!=='hidden'&&s.display!=='none')bottom=Math.max(bottom,innerHeight-r.top+12);
 }el.style.setProperty('--gsb-notice-bottom',bottom+'px');}
 let scheduled=false;
 const reposition=()=>{if(scheduled)return;scheduled=true;(globalThis.requestAnimationFrame||((fn)=>setTimeout(fn,16)))(()=>{scheduled=false;const el=document.querySelector('[data-gsb-closed-tray]');if(el)place(el);});};
 new MutationObserver(records=>{if(records.some(r=>!r.target.closest?.('[data-gsb-closed-tray]')))reposition();}).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['class','hidden']});
 addEventListener('resize',reposition);
 function create({className='',layout='normal'}={}){
  const box=document.createElement('section'),title=document.createElement('div'),owner=document.createElement('img'),close=document.createElement('button'),header=document.createElement('div'),icon=document.createElement('span'),text=document.createElement('p'),meter=document.createElement('div'),footer=document.createElement('div'),caption=document.createElement('small'),actions=document.createElement('div');
  const contents=document.createElement('div'),subject=document.createElement('strong');
  contents.className='gsb-notification-content';subject.className='gsb-notification-subject';subject.hidden=true;
  owner.className='gsb-notification-brand';owner.alt='Gmail Bridge';
  if(brandIconUrl)owner.src=brandIconUrl;
  box.className='vh gsb-notification'+(className?' '+className:'');box.hidden=true;box.dataset.gsbNotification='true';title.className='gsb-notification-title';close.className='gsb-notification-close';close.type='button';close.textContent='×';close.setAttribute('aria-label','Gmail Bridgeの通知を閉じる');header.className='gsb-notification-message';icon.className='gsb-notification-icon';icon.setAttribute('aria-hidden','true');meter.className='gsb-notification-meter';footer.className='gsb-notification-footer';caption.className='gsb-notification-caption';actions.className='gsb-notification-actions bAo';
  if(layout==='send')box.dataset.gsbSendNotice='true';
  const actionObserver=new MutationObserver(()=>{for(const button of actions.querySelectorAll('button'))button.classList.add('ad','ag','a8k');});actionObserver.observe(actions,{childList:true});
  title.append(owner,close);contents.append(subject,text);header.append(icon,contents);footer.append(caption,actions);box.append(title,header,meter,footer);let timer,revision=0,signature=null;
  const remove=()=>{clearTimeout(timer);revision++;box.remove();if(layout!=='send')delete box.dataset.gsbSendNotice;const el=globalThis.document?.querySelector('[data-gsb-closed-tray]');if(el&&!el.children.length)el.remove();};
  close.onclick=remove;
  const kind=value=>{box.dataset.kind=value;box.setAttribute('role',value==='warning'||value==='error'?'alert':'status');icon.classList.toggle('gsb-send-spinner',value==='busy');icon.textContent=value==='busy'?'':value==='success'?'✓':value==='info'?'i':'!';close.title=value==='busy'?'通知を閉じても送信処理は続きます':'通知を閉じる';};
  const show=(message,{kind:value='warning',autoClose=0,layout:displayLayout}={})=>{if(!globalThis.document?.body)return;const next=JSON.stringify([message,value,autoClose,displayLayout]);if(next===signature)return;signature=next;clearTimeout(timer);const current=++revision;if(displayLayout==='send')box.dataset.gsbSendNotice='true';text.textContent=message;actions.replaceChildren();kind(value);box.hidden=false;tray().append(box);if(autoClose)timer=setTimeout(()=>{if(current===revision)remove();},autoClose);};
  return {box,icon,text,meter,caption,actions,close,show,kind,remove,hide(){signature=null;remove();},set(message){text.textContent=message;},setSubject(value){
   if(typeof value!=='string')return;
   const title=value.trim().slice(0,200)||'（件名なし）';subject.textContent=title;subject.title=title;subject.hidden=false;
  }};
 }
 globalThis.GsbNotices=Object.freeze({create});
})();
