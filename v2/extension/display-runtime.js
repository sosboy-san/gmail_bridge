(()=>{
const DISPLAY_KEY='product-display-v1';
const DEFAULT_DISPLAY=Object.freeze({version:1,revision:0,bridgeColor:'#137333',appearance:'auto',language:'auto'});
function displayPreferences(value){
 if(!value||value.version!==1||!Number.isSafeInteger(value.revision)||value.revision<0||!/^#[0-9A-Fa-f]{6}$/.test(value.bridgeColor||'')||!['auto','light','dark'].includes(value.appearance)||!['auto','ja','en'].includes(value.language))return {...DEFAULT_DISPLAY};
 return {version:1,revision:value.revision,bridgeColor:value.bridgeColor.toUpperCase(),appearance:value.appearance,language:value.language};
}
function updateDisplay(previous,input,revision){
 const current=displayPreferences(previous);
 if(revision!==current.revision)throw Error('DISPLAY_CHANGED');
 if(!input||Object.keys(input).sort().join(',')!=='appearance,bridgeColor,language'||!/^#[0-9A-Fa-f]{6}$/.test(input.bridgeColor||'')||!['auto','light','dark'].includes(input.appearance)||!['auto','ja','en'].includes(input.language)||current.revision>=Number.MAX_SAFE_INTEGER)throw Error('DISPLAY_INVALID');
 return {version:1,revision:current.revision+1,bridgeColor:input.bridgeColor.toUpperCase(),appearance:input.appearance,language:input.language};
}
function contrastText(hex){
 if(!/^#[0-9a-f]{6}$/i.test(hex))return '#FFFFFF';
 const c=[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4),l=.2126*c[0]+.7152*c[1]+.0722*c[2];
 return (l+.05)/.05>1.05/(l+.05)?'#000000':'#FFFFFF';
}
globalThis.GsbDisplayPreferences=Object.freeze({displayPreferences,contrastText});
})();
