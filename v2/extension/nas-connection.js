import {httpsTransport,TransportError} from './https-transport.js';
import {capabilities} from './product-capabilities.js';
export {capabilities};
export function nasConnection(options) {
  const raw = httpsTransport(options);
  const probe = async () => capabilities(await raw('GET', '/v1/capabilities'));
  const transport = async (method, path, body) => {
    if (method === 'POST' && /^\/v1\/operations\/[a-f0-9]{32}\/(prepare|commit)$/.test(path)) {
      const cap = await probe();
      if (!cap.send_enabled) throw new TransportError('SEND_DISABLED');
      if (path.endsWith('/prepare') && !cap.senders.includes(body?.sender_account_id)) {
        throw new TransportError('SENDER_REJECTED');
      }
      let size;
      try {size = new TextEncoder().encode(JSON.stringify(body)).length;}
      catch {throw new TransportError('REQUEST_INVALID');}
      if (size > cap.max_request_bytes) throw new TransportError('REQUEST_INVALID');
    }
    // GET and cancellation remain available even when new sending is disabled.
    return raw(method,path,body);
  };
  return {probe,transport};
}
