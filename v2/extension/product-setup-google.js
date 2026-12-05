export function setupGoogleRequest(api,url){
    if(typeof url!=='string'||url.length>8192)return null;
    const callback=api.identity.getRedirectURL('oauth/google/callback');
    let request;
    try{request=new URL(url);}catch{return null;}
    const state=request.searchParams.get('state');
    if(request.origin!=='https://accounts.google.com'||request.pathname!=='/o/oauth2/v2/auth'||
       request.username||request.password||request.hash||!state||!/^[A-Za-z0-9_-]{43}$/.test(state)||
       request.searchParams.get('redirect_uri')!==callback||request.searchParams.get('response_type')!=='code'||
       request.searchParams.get('code_challenge_method')!=='S256'||request.searchParams.get('access_type')!=='offline'||
       !/^[A-Za-z0-9_-]{43}$/.test(request.searchParams.get('code_challenge')||'')||
       new Set(request.searchParams.keys()).size!==[...request.searchParams.keys()].length)return null;
    return {request,callback,state};
}

export async function openSetupGoogle(api,{request,callback,state}){
    const result=new URL(await api.identity.launchWebAuthFlow({url:request.href,interactive:true}));
    if(result.origin+result.pathname!==callback||result.hash||
       result.searchParams.getAll('state').length!==1||result.searchParams.get('state')!==state||
       result.search.length>16384)throw Error('GOOGLE_CONSENT_NOT_COMPLETED');
    return {query:result.search.slice(1)};
}

export function registerSetupGoogle(api) {
  if(!api.runtime.onMessageExternal)return;
  let active=false;
  const callback=api.identity.getRedirectURL('oauth/google/callback');
  api.runtime.onMessageExternal.addListener((message,sender,respond)=>{
    if(sender.id||sender.frameId!==0||typeof sender.url!=='string')return false;
    const page=new URL(sender.url);
    const lan=/^(?:10\.\d+|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)\.\d+\.\d+$/.test(page.hostname);
    if(page.protocol!=='http:'||(!lan&&page.hostname!=='127.0.0.1')||page.pathname!=='/setup/'||
       page.origin!==sender.origin)return false;
    if(message?.type==='GMB_SETUP_AVAILABLE'){respond({callback});return false;}
    const request=message?.type==='GMB_SETUP_GOOGLE'&&setupGoogleRequest(api,message.url);
    if(!request)return false;
    if(active){respond({error:'SETUP_GOOGLE_AUTH_BUSY'});return false;}
    active=true;
    (async()=>{
      try{
        respond(await openSetupGoogle(api,request));
      }catch{respond({error:'GOOGLE_CONSENT_NOT_COMPLETED'});}
      finally{active=false;}
    })();
    return true;
  });
}
