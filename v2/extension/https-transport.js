// Fixed-origin, bounded JSON API transport. No login, redirects, retries or arbitrary URLs.
const OPERATION = /^\/v1\/operations\/[a-f0-9]{32}$/;
const MUTATION = /^\/v1\/operations\/[a-f0-9]{32}\/(prepare|commit|cancel)$/;
export const MAX_REQUEST = 56 * 1024 * 1024;
const MAX_RESPONSE = 64 * 1024;
export const LARGE_UPLOAD_BYTES = 8 * 1024 * 1024;
export const LARGE_UPLOAD_TIMEOUT_MS = 120000;

export class TransportError extends Error {
  constructor(code, {status = 0, resultUnconfirmed = false} = {}) {
    super(code); // Never include raw body, URL, token or the underlying exception.
    this.name = 'TransportError';
    this.code = code;
    this.status = status;
    this.resultUnconfirmed = resultUnconfirmed;
  }
}

export function httpsOrigin(value) {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash ||
        url.pathname !== '/' || url.origin !== value) throw new Error();
    return url.origin;
  } catch { throw new TransportError('HTTPS_ORIGIN_REQUIRED'); }
}

export function bridgeOrigin(value) {
  if (typeof value !== 'string' || !value.startsWith('http://')) return httpsOrigin(value);
  const url = new URL(value);
  const host = url.hostname;
  const match = /^(\d+)\.(\d+)\.(\d+)\.(\d+)$/.exec(host);
  const a = Number(match?.[1]), b = Number(match?.[2]);
  const local = match && (a === 10 || a === 127 || a === 172 && b >= 16 && b <= 31 ||
    a === 192 && b === 168 || a === 198 && (b === 18 || b === 19) ||
    a === 100 && b >= 64 && b <= 127);
  if (url.origin !== value || !(local || /^\[(?:f[cd][0-9a-f]{2}:|::1\])/.test(host))) {
    throw new TransportError('LOCAL_IP_REQUIRED');
  }
  return value;
}

export const localBearer = token => /^gsb-local-[a-f0-9]{64}$/.test(token);

export async function boundedJSON(response, limit = MAX_RESPONSE) {
  const declared = response.headers.get('content-length');
  if (declared && (!/^\d+$/.test(declared) || Number(declared) > limit)) {
    await response.body?.cancel();
    throw new TransportError('RESPONSE_INVALID');
  }
  if (!/^application\/json(?:\s*;|$)/i.test(response.headers.get('content-type') || '') || !response.body) {
    await response.body?.cancel();
    throw new TransportError('RESPONSE_INVALID');
  }
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) throw new TransportError('RESPONSE_INVALID');
      chunks.push(value);
    }
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  } finally { reader.releaseLock(); }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {bytes.set(chunk, offset); offset += chunk.length;}
  const result = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
  if (!result || typeof result !== 'object' || Array.isArray(result)) throw new TransportError('RESPONSE_INVALID');
  return result;
}

export function httpsTransport({origin, sessions, fetcher = fetch, uploadFetcher, timeoutMs = 10000, apiPrefix = '', maxRequestBytes=2*1024*1024, allowLocalHttp=false}) {
  origin = allowLocalHttp && apiPrefix === '/beta' ? bridgeOrigin(origin) : httpsOrigin(origin);
  if(!Number.isSafeInteger(maxRequestBytes)||maxRequestBytes<1||maxRequestBytes>MAX_REQUEST)throw new TransportError('REQUEST_INVALID');
  if (!['', '/d3', '/e-prepare', '/beta'].includes(apiPrefix)) throw new TransportError('ROUTE_REJECTED');
  if (!Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 30000) {
    throw new TransportError('TIMEOUT_CONFIGURATION');
  }
  return async (method, path, body, timing) => {
    const eml=apiPrefix==='/beta'&&method==='POST'&&/^\/v1\/operations\/[a-f0-9]{32}\/send-eml$/.test(path);
    const closed=apiPrefix==='/beta'&&method==='POST'&&/^\/v1\/operations\/[a-f0-9]{32}\/(?:prepare-closed|retry-closed|delivery-action|retry-cleanup)$/.test(path);
    const material=apiPrefix==='/beta'&&/^\/v1\/material\/[a-f0-9]{32}(?:\/(?:begin|advance|cancel|reedit|finish))?$/.test(path);
    const materialPost=material&&method==='POST'&&/\/(?:begin|advance|cancel|reedit|finish)$/.test(path);
    const drive=apiPrefix==='/beta'&&method==='POST'&&/^\/v1\/operations\/[a-f0-9]{32}\/drive-confirm$/.test(path);
    const driveCheck=apiPrefix==='/beta'&&method==='GET'&&/^\/v1\/operations\/[a-f0-9]{32}\/drive-check$/.test(path);
    const post = method === 'POST' && MUTATION.test(path)||closed||materialPost||drive||eml;
    const draft = apiPrefix==='/beta'&&method==='GET'&&/^\/v1\/gmail\/(?:accounts\/[a-z][a-z0-9_-]{0,63}\/)?(?:drafts|forward-drafts|draft-versions)\/[\w-]{1,160}$/.test(path);
    const display=apiPrefix==='/beta'&&method==='GET'&&/^\/v1\/operations\/[a-f0-9]{32}\/view-receipt$/.test(path);
    const replyMeta=apiPrefix==='/beta'&&method==='GET'&&/^\/v1\/gmail\/accounts\/[a-z][a-z0-9_-]{0,63}\/(?:reply-source|compose-reply)\/[a-f0-9]{1,40}$/.test(path);
    const get = method === 'GET' && (path === '/v1/capabilities' || path === '/v1/connection' && apiPrefix==='/beta' || OPERATION.test(path) || draft || display || driveCheck || replyMeta || material&&!materialPost&&/^\/v1\/material\/[a-f0-9]{32}$/.test(path));
    if ((!post && !get) || (get && body !== undefined) || (post && (!body || typeof body !== 'object'))) {
      throw new TransportError('ROUTE_REJECTED');
    }
    if (apiPrefix === '/e-prepare' && method === 'POST' && !/\/(prepare|cancel)$/.test(path)) {
      throw new TransportError('ROUTE_REJECTED');
    }
    let encoded;
    try {
      if (eml && (!(body instanceof Blob)||body.type!=='application/octet-stream')) throw new Error();
      encoded = eml ? body : post ? JSON.stringify(body) : undefined;
      if (encoded && (eml ? encoded.size : new TextEncoder().encode(encoded).length) > maxRequestBytes) {
        throw new Error();
      }
    } catch { throw new TransportError('REQUEST_INVALID'); }
    let token;
    if(timing)timing.tokenAt=Date.now();
    try { token = await sessions.requireToken(); }
    catch(error) { throw new TransportError(['AUTH_REFRESH_UNCONFIRMED','AUTH_REFRESH_UNAVAILABLE'].includes(error?.code)?error.code:'AUTH_REQUIRED'); }
    // Renewal happens before the request. Never replay a POST after a 401 or lost response.
    if (typeof token !== 'string' || !/^[A-Za-z0-9._~-]{1,8192}$/.test(token) ||
        origin.startsWith('http:') && !localBearer(token)) {
      throw new TransportError('AUTH_REQUIRED');
    }
    const abort = new AbortController();
    const readsMessageBody = draft && !path.includes('/draft-versions/');
    const preparesMessage = closed && path.endsWith('/prepare-closed');
    const largeUpload = uploadFetcher && (eml && encoded.size >= LARGE_UPLOAD_BYTES || preparesMessage && encoded.length >= LARGE_UPLOAD_BYTES);
    const timer = setTimeout(() => abort.abort(),
      largeUpload ? LARGE_UPLOAD_TIMEOUT_MS : maxRequestBytes > 24 * 1024 * 1024 &&
      (readsMessageBody || preparesMessage || eml) ? Math.max(timeoutMs, 30000) : timeoutMs);
    let sent = false;
    try {
      const headers = {Accept: 'application/json', Authorization: `Bearer ${token}`};
      if (post) headers['Content-Type'] = eml ? 'application/octet-stream' : 'application/json';
      sent = true;
      if(timing)timing.fetchAt=Date.now();
      const response = await (largeUpload ? uploadFetcher : fetcher)(origin + apiPrefix + path, {method, headers, body: encoded,
        credentials: 'omit', redirect: 'error', cache: 'no-store', referrerPolicy: 'no-referrer',
        signal: abort.signal});
      if(timing)timing.headersAt=Date.now();
      if (response.redirected || (response.url && response.url !== origin + apiPrefix + path)) {
        throw new TransportError('RESPONSE_INVALID');
      }
      if (!response.ok) {
        if((draft||closed||post)&&[400,404,409,413,503].includes(response.status)){
          const result=await boundedJSON(response,4096);
          if(response.status===413&&result.error==='REQUEST_TOO_LARGE'){
            throw new TransportError('DRAFT_CAPACITY_EXCEEDED',{status:response.status});
          }
          const codes=['SEND_BUSY','MATERIAL_INTERNAL_RECIPIENT','MATERIAL_AMBIGUOUS','MATERIAL_RECIPIENT_MISMATCH','MATERIAL_INVALID','MATERIAL_CHANGED','MATERIAL_REEDIT_UNSAFE','MATERIAL_EDIT_REVIEW','MATERIAL_NOT_FOUND','REPLY_CONTEXT_INVALID','REPLY_DRAFT_CHANGED','REPLY_CONTEXT_UNSUPPORTED','REPLY_TARGET_INVALID','REPLY_PARENT_NOT_UNIQUE','REPLY_SUBJECT_MISMATCH','SOURCE_MISSING','SOURCE_CHANGED','SOURCE_CHECK_UNAVAILABLE','ATTACHMENT_SIZE','MIME_SIZE','BODY_SIZE','SUBJECT_INVALID','RECIPIENT_COUNT','RECIPIENT_NOT_ALLOWED','MIME_STRUCTURE_UNSUPPORTED','MIME_MULTIPLE_TEXT_PARTS','MIME_UNNAMED_PART_UNSUPPORTED','INLINE_MIME_UNSUPPORTED','DRAFT_CAPACITY_EXCEEDED','DRAFT_VERSION_CHANGED','DRAFT_GOOGLE_AUTH_REQUIRED','DRAFT_GOOGLE_ACCESS_DENIED','DRAFT_NOT_FOUND','DRAFT_RATE_LIMITED','DRAFT_PROVIDER_UNAVAILABLE','DRAFT_READ_FAILED'];
          if(codes.includes(result.error)||closed&&path.endsWith('/delivery-action')&&
             ['DELIVERY_ACTION_CHANGED','DELIVERY_ACTION_BUSY','DELIVERY_ACTION_UNAVAILABLE'].includes(result.error)){
            throw new TransportError(result.error,{status:response.status});
          }
        }else await response.body?.cancel(); // Never render login HTML or provider error text.
        if (response.status === 401) await sessions.invalidate(token);
        const code = {401: 'AUTH_REQUIRED', 403: 'ACCESS_DENIED', 404: 'NOT_FOUND',
          409: 'CONFLICT', 429: 'RATE_LIMITED'}[response.status] || 'API_UNAVAILABLE';
        throw new TransportError(code, {status: response.status});
      }
      if ((get && response.status !== 200) || (post && response.status !== (eml || path.endsWith('/commit') ? 202 : 200))) {
        throw new TransportError('RESPONSE_INVALID');
      }
      return await boundedJSON(response, draft ? 40*1024*1024 : MAX_RESPONSE);
    } catch (error) {
      const code = error instanceof TransportError ? error.code : 'CONNECTION_UNCONFIRMED';
      throw new TransportError(code, {status: error instanceof TransportError ? error.status : 0,
        resultUnconfirmed: post && sent});
    } finally { clearTimeout(timer); }
  };
}
