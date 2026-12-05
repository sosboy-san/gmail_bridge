import {httpsOrigin, TransportError} from './https-transport.js';

// For the future validated OIDC callback only. Not an OAuth/JWT validation implementation.
// Access tokens stay in chrome.storage.session. Renewal is owned by the trusted broker.
export class SessionVault {
  constructor(sessionStorage, {origin, issuer, clientId, audience}, clock = () => Date.now()) {
    this.storage = sessionStorage;
    this.binding = JSON.stringify([httpsOrigin(origin), httpsOrigin(issuer), clientId,
      ...(audience?[audience]:[])]);
    if (typeof clientId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(clientId)) {
      throw new TransportError('CLIENT_CONFIGURATION');
    }
    this.clock = clock;
    this.key = 'bridge-api-session-v1';
  }

  async storeValidatedResponse(response) {
    // The caller must first validate the OIDC exchange with a maintained library.
    if (!response || response.token_type?.toLowerCase() !== 'bearer' ||
        typeof response.access_token !== 'string' || !/^[A-Za-z0-9._~-]{1,8192}$/.test(response.access_token) ||
        !Number.isInteger(response.expires_in) || response.expires_in <= 30 || response.expires_in > 900 ||
        typeof response.scope !== 'string' || !response.scope.split(/\s+/).includes('bridge')) {
      throw new TransportError('SESSION_REJECTED');
    }
    const now = this.clock();
    await this.storage.set({[this.key]: {binding: this.binding, token: response.access_token,
      issuedAt: now, expiresAt: now + response.expires_in * 1000}});
  }

  async requireToken({renew=true}={}) {
    const row = (await this.storage.get(this.key))[this.key];
    const now = this.clock();
    if (!row || row.binding !== this.binding || !Number.isFinite(row.issuedAt) || !Number.isFinite(row.expiresAt) ||
        row.issuedAt > now || row.expiresAt - row.issuedAt > 900000 || row.expiresAt <= now + 30000 ||
        typeof row.token !== 'string' || !/^[A-Za-z0-9._~-]{1,8192}$/.test(row.token)) {
      if(renew&&this.renew)return this.renew();
      if(renew)await this.storage.remove(this.key);
      throw new TransportError('AUTH_REQUIRED');
    }
    return row.token;
  }

  async invalidate(expectedToken) {
    const row = (await this.storage.get(this.key))[this.key];
    // A late 401 from the old session must not discard a new login.
    if (expectedToken === undefined || row?.token === expectedToken) await this.storage.remove(this.key);
  }
}
