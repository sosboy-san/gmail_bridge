export const UI_PREFERENCES_KEY='product-ui-preferences-v1';
export function uiPreferences(value){
  if(!value||value.version!==1||!Number.isSafeInteger(value.revision)||value.revision<0||typeof value.confirmBeforeSend!=='boolean')
    return {version:1,revision:0,confirmBeforeSend:true,debugMode:false,undoSendSeconds:5,automaticDisplayRefresh:true,attachmentPrefetch:true};
  return {version:1,revision:value.revision,confirmBeforeSend:value.confirmBeforeSend,debugMode:value.debugMode===true,undoSendSeconds:[0,5,10,20,30].includes(value.undoSendSeconds)?value.undoSendSeconds:5,automaticDisplayRefresh:value.automaticDisplayRefresh!==false,attachmentPrefetch:value.attachmentPrefetch!==false};
}
export function updateUiPreferences(previous,input){
  if(!input||Object.keys(input).length!==1)throw Error('UI_PREFERENCES_INVALID');
  const name=Object.keys(input)[0];
  if(name==='undoSendSeconds'?![0,5,10,20,30].includes(input[name]):!['confirmBeforeSend','debugMode','automaticDisplayRefresh','attachmentPrefetch'].includes(name)||typeof input[name]!=='boolean')throw Error('UI_PREFERENCES_INVALID');
  const current=uiPreferences(previous);
  const key=Object.keys(input)[0];
  if(current[key]===input[key])return current;
  if(current.revision>=Number.MAX_SAFE_INTEGER)throw Error('UI_PREFERENCES_INVALID');
  return {...current,revision:current.revision+1,[key]:input[key]};
}
