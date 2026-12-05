// Transport is injected. This module neither reads credentials nor opens connections.
export const STATES = new Set(['PREPARED', 'ACCEPTED', 'PENDING', 'SENDING',
  'SMTP_ACCEPTED', 'HISTORY_PENDING', 'COMPLETED', 'UNKNOWN', 'FAILED', 'CANCELLED']);
const HEX32 = /^[a-f0-9]{32}$/;
const HEX64 = /^[a-f0-9]{64}$/;
export const TERMINAL = new Set(['COMPLETED', 'FAILED', 'CANCELLED']);
export const CAN_START_ANOTHER = new Set([...TERMINAL, 'ACCEPTED']);

export function operationId() {
  return crypto.randomUUID().replaceAll('-', '');
}

export function receipt(value, operation) {
  if (!value || value.operation_id !== operation || !HEX32.test(operation) ||
      !STATES.has(value.state) || value.revision !== 1 ||
      typeof value.digest !== 'string' || !HEX64.test(value.digest) ||
      typeof value.job_id !== 'string' || !HEX32.test(value.job_id)) {
    throw new Error('INVALID_RECEIPT');
  }
  return value;
}

export function recipients(text) {
  const values = text.split(/[;,\n]/).map(x => x.trim()).filter(Boolean);
  if (values.some(x => !/^[^\s<>@,;]+@[^\s<>@,;]+$/.test(x)) ||
      new Set(values).size !== values.length) throw new Error('RECIPIENT_INVALID');
  return values;
}

export function validateDraft(dto, limits=null) {
  const size = text => new TextEncoder().encode(text).length;
  const all = ['to', 'cc', 'bcc'].flatMap(k => dto[k]);
  if (!all.length || all.length > 20) throw new Error('RECIPIENT_COUNT');
  if (!dto.subject || size(dto.subject) > 998 || /[\u0000-\u001f\u007f]/.test(dto.subject)) {
    throw new Error('SUBJECT_INVALID');
  }
  if (size(dto.text) > 65536 || (dto.html !== null && size(dto.html) > 65536)) {
    throw new Error('BODY_SIZE');
  }
  if (dto.attachments.length > 10) throw new Error('ATTACHMENT_SIZE');
  let total = 0;
  for (const file of dto.attachments) {
    if (!file.name || size(file.name) > 255 || file.name === '.' || file.name === '..' ||
        /[\\/:\u0000-\u001f\u007f]/.test(file.name)) throw new Error('ATTACHMENT_NAME');
    total += atob(file.data_b64).length;
  }
  if (total > (limits?.attachment_bytes ?? 512 * 1024)) throw new Error('ATTACHMENT_SIZE');
  return dto;
}

export class Composer {
  constructor(transport, journal, id = operationId) {
    this.transport = transport;
    this.journal = journal;
    this.id = id;
    this.operation = null;
    this.state = 'DRAFT';
    this.current = null;
    this.frozen = null;
    this.busy = false;
  }

  async restore() {
    const saved = await this.journal.load();
    if (saved) {
      if (!HEX32.test(saved.operation_id)) throw new Error('JOURNAL_INVALID');
      this.operation = saved.operation_id;
      this.state = 'UNCONFIRMED';
      // No body/draft is persisted. Restore can query/cancel, never silently commit.
    }
  }

  async exclusive(work) {
    if (this.busy) throw new Error('BUSY');
    this.busy = true;
    try { return await work(); } finally { this.busy = false; }
  }

  async checkpoint() {
    // Durable intent precedes mutation. No subject, address, body, attachment or token.
    await this.journal.save({operation_id: this.operation});
  }

  async accept(value) {
    const next = receipt(value, this.operation);
    if (this.current && (next.job_id !== this.current.job_id || next.digest !== this.current.digest)) {
      throw new Error('RECEIPT_CHANGED');
    }
    this.current = next;
    this.state = this.current.state;
    return this.current;
  }

  async mutate(action, body) {
    this.state = 'UNCONFIRMED';
    await this.checkpoint(); // Failure here means no mutation request was made.
    try {
      return await this.accept(await this.transport('POST',
        `/v1/operations/${this.operation}/${action}`, body));
    } catch {
      // Even a non-2xx response may follow a durable commit. Query first.
      this.state = 'UNCONFIRMED';
      throw new Error('RESULT_UNCONFIRMED');
    }
  }

  async prepare(dto) {
    return this.exclusive(async () => {
      if (this.state !== 'DRAFT' || this.operation) throw new Error('QUERY_FIRST');
      this.frozen = structuredClone(validateDraft(dto,this.limits));
      this.operation = this.id();
      return this.mutate('prepare', this.frozen);
    });
  }

  async commit() {
    return this.exclusive(async () => {
      if (this.state !== 'PREPARED' || !this.frozen || !this.current) {
        throw new Error('REVIEW_REQUIRED');
      }
      return this.mutate('commit', {revision: this.current.revision, digest: this.current.digest});
    });
  }

  async query() {
    return this.exclusive(async () => {
      if (!this.operation) throw new Error('NO_OPERATION');
      this.state = 'UNCONFIRMED';
      // No automatic POST, including 404, timeout, auth failure or invalid responses.
      return this.accept(await this.transport('GET', `/v1/operations/${this.operation}`));
    });
  }

  async cancel() {
    return this.exclusive(async () => {
      if (!['PREPARED','ACCEPTED'].includes(this.state)) throw new Error('QUERY_FIRST');
      return this.mutate('cancel', {});
    });
  }

  async newDraft() {
    return this.exclusive(async () => {
      if (!CAN_START_ANOTHER.has(this.state)) throw new Error('QUERY_FIRST');
      await this.journal.clear();
      this.operation = null;
      this.current = null;
      this.frozen = null;
      this.state = 'DRAFT';
    });
  }
}
