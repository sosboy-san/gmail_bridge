import {bridgeOrigin,localBearer,LARGE_UPLOAD_BYTES,LARGE_UPLOAD_TIMEOUT_MS,MAX_REQUEST,TransportError} from './https-transport.js';

const type = 'PRODUCT_LARGE_UPLOAD';
const page = 'large-upload.html';
const route = /^\/beta\/v1\/operations\/[a-f0-9]{32}\/(?:prepare-closed|send-eml)$/;
const RESPONSE_LIMIT = 64 * 1024;

export function largeUploadFetch(chromeAPI) {
  let users = 0;
  let creating;
  let closing = Promise.resolve();

  const documentExists = async () => (await chromeAPI.runtime.getContexts({
    contextTypes:['OFFSCREEN_DOCUMENT'], documentUrls:[chromeAPI.runtime.getURL(page)]
  })).length > 0;

  async function ensureDocument() {
    if (!await documentExists()) {
      await chromeAPI.offscreen.createDocument({url:page, reasons:['BLOBS'],
        justification:'Upload large mail attachment data as a Blob without a service worker fetch deadline.'});
    }
  }

  return async (url, init) => {
    users += 1;
    let heartbeat;
    let onAbort;
    try {
      await closing;
      creating ??= ensureDocument().finally(() => { creating = undefined; });
      await creating;
      if (init.signal.aborted) throw new TransportError('CONNECTION_UNCONFIRMED');
      // Only an active upload renews the broker lifetime. Network I/O stays
      // in the document so the service worker's fetch limit does not apply.
      heartbeat = setInterval(() => {
        chromeAPI.runtime.getPlatformInfo().catch(() => {});
      }, 15000);
      const aborted = new Promise((_, reject) => {
        onAbort = () => reject(new TransportError('CONNECTION_UNCONFIRMED'));
        init.signal.addEventListener('abort', onAbort, {once:true});
      });
      const body = typeof init.body === 'string' ? init.body : await Promise.race([aborted,init.body.text()]);
      if (init.signal.aborted) throw new TransportError('CONNECTION_UNCONFIRMED');
      const reply = await Promise.race([aborted, chromeAPI.runtime.sendMessage({
        type, url, authorization:init.headers.Authorization, body
      })]);
      if (reply?.error === 'RESPONSE_INVALID') throw new TransportError('RESPONSE_INVALID');
      if (!Number.isInteger(reply?.status) || reply.status < 200 || reply.status > 599 ||
          typeof reply.mime !== 'string' || typeof reply.body !== 'string') {
        throw new TransportError('CONNECTION_UNCONFIRMED');
      }
      const hasBody = ![204,205,304].includes(reply.status);
      return new Response(hasBody ? reply.body : null, {
        status:reply.status, headers:{'Content-Type':reply.mime}
      });
    } finally {
      clearInterval(heartbeat);
      if (onAbort) init.signal.removeEventListener('abort', onAbort);
      users -= 1;
      if (users === 0) {
        closing = (async () => {
          if (await documentExists()) await chromeAPI.offscreen.closeDocument();
        })().catch(() => {});
      }
    }
  };
}

export function registerUploadDocument(chromeAPI, fetcher = fetch) {
  const background = chromeAPI.runtime.getURL('background.js');
  chromeAPI.runtime.onMessage.addListener((message,sender,respond) => {
    if (message?.type !== type || sender?.id !== chromeAPI.runtime.id || sender.tab ||
        (sender.url && sender.url !== background)) return false;
    upload(message,fetcher).then(respond, error => respond({
      error:error instanceof TransportError ? error.code : 'CONNECTION_UNCONFIRMED'
    }));
    return true;
  });
}

async function upload(message,fetcher) {
  const url = new URL(message.url);
  if (bridgeOrigin(url.origin) + url.pathname !== message.url || !route.test(url.pathname) ||
      !/^Bearer [A-Za-z0-9._~-]{1,8192}$/.test(message.authorization) ||
      url.protocol === 'http:' && !localBearer(message.authorization.slice(7)) ||
      typeof message.body !== 'string' || message.body.length < LARGE_UPLOAD_BYTES ||
      message.body.length > MAX_REQUEST) throw new TransportError('CONNECTION_UNCONFIRMED');
  const body = new Blob([message.body], {type:url.pathname.endsWith('/send-eml')?'application/octet-stream':'application/json'});
  if (body.size > MAX_REQUEST) throw new TransportError('CONNECTION_UNCONFIRMED');
  const response = await fetcher(url.href, {
    method:'POST', body, headers:{Accept:'application/json',Authorization:message.authorization},
    credentials:'omit', redirect:'error', cache:'no-store', referrerPolicy:'no-referrer',
    signal:AbortSignal.timeout(LARGE_UPLOAD_TIMEOUT_MS)
  });
  if (response.redirected || (response.url && response.url !== url.href)) {
    await response.body?.cancel();
    throw new TransportError('RESPONSE_INVALID');
  }
  const reader = response.body?.getReader();
  let size = 0;
  let responseText = '';
  if (reader) {
    const decoder = new TextDecoder('utf-8',{fatal:true});
    try {
      for (;;) {
        const {done,value} = await reader.read();
        if (done) break;
        size += value.length;
        if (size > RESPONSE_LIMIT) throw new TransportError('RESPONSE_INVALID');
        responseText += decoder.decode(value,{stream:true});
      }
      responseText += decoder.decode();
    } catch (error) {
      await reader.cancel().catch(() => {});
      throw error;
    } finally { reader.releaseLock(); }
  }
  return {status:response.status,mime:response.headers.get('content-type')||'',body:responseText};
}
