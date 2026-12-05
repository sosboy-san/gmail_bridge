let encoder;
const encode = value => (encoder ??= new TextEncoder()).encode(value);
const address = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;
const messageId = /^<[!-~]+@[!-~]+>$/;

function base64(bytes) {
  if (typeof bytes.toBase64 === 'function') return bytes.toBase64();
  let binary = '';
  for (let offset = 0; offset < bytes.length; offset += 8192) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
  }
  return btoa(binary);
}

function encodedSubject(subject) {
  if (/^[\x20-\x7e]{0,65}$/.test(subject) && !subject.includes('=?')) return subject;
  const words = [];
  let chunk = '', size = 0;
  for (const character of subject) {
    const length = encode(character).length;
    if (size + length > 42) {
      words.push('=?UTF-8?B?' + base64(encode(chunk)) + '?=');
      chunk = '';
      size = 0;
    }
    chunk += character;
    size += length;
  }
  if (chunk) words.push('=?UTF-8?B?' + base64(encode(chunk)) + '?=');
  return words.join('\r\n ');
}

const wrap = data => (data.match(/.{1,76}/g) || []).join('\r\n');
function textPart(subtype, value) {
  const encoded = base64(encode(value.replace(/\r\n|\r|\n/g, '\r\n')));
  return `Content-Type: text/${subtype}; charset=UTF-8\r\nContent-Transfer-Encoding: base64\r\n\r\n${wrap(encoded)}\r\n`;
}

function filePart(file) {
  const name = [...encode(file.name)].map(byte => '%' + byte.toString(16).padStart(2, '0'));
  const sections = [];
  for (let index = 0; index < name.length; index += 15) {
    sections.push(`filename*${index / 15}*=${index ? '' : "UTF-8''"}${name.slice(index, index + 15).join('')}`);
  }
  const mediaType = /^([\w!#$&^.+-]+\/[\w!#$&^.+-]+)(?:;\s*charset="?([\w.-]{1,64})"?)?/i.exec(file.mime_type || '');
  const type = mediaType ? mediaType[1] + (mediaType[2] ? `; charset=${mediaType[2]}` : '') : 'application/octet-stream';
  const cid = file.content_id;
  if (cid && !/^[A-Za-z0-9_.@+-]{1,200}$/.test(cid)) throw Error('INLINE_MIME_UNSUPPORTED');
  return `Content-Type: ${type}\r\nContent-Disposition: ${cid ? 'inline' : 'attachment'};\r\n ${sections.join(';\r\n ')}\r\n` +
    (cid ? `Content-ID: <${cid}>\r\n` : '') + `Content-Transfer-Encoding: base64\r\n\r\n${wrap(file.data_b64)}\r\n`;
}

function multipart(subtype, parts) {
  const boundary = 'gsb-' + crypto.randomUUID();
  const type = subtype === 'related' ? '; type="text/html"' : '';
  return `Content-Type: multipart/${subtype}; boundary="${boundary}"${type}\r\n\r\n` +
    parts.map(part => `--${boundary}\r\n${part}`).join('') + `--${boundary}--\r\n`;
}

function replyHeaders(alias) {
  if (!alias) return '';
  const encoded = alias.split('.')[1];
  const data = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(encoded.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0))));
  const refs = [...data.references, data.parent_id];
  if (!refs.every(id => messageId.test(id) && !/[<>]/.test(id.slice(1,-1)) && id.length <= 970)) throw Error('REPLY_CONTEXT_INVALID');
  return `In-Reply-To: ${data.parent_id}\r\nReferences:\r\n ${refs.join('\r\n ')}\r\n`;
}

export function makeEml(operation, sender, snapshot, replyContext) {
  const {to, cc, bcc, subject, text, html, attachments} = snapshot;
  if (![sender, ...to, ...cc, ...bcc].every(value => address.test(value)) || /[\x00-\x1f\x7f]/.test(subject)) throw Error('ROUTE_REJECTED');
  let content = textPart('plain', text);
  if (html !== null) {
    const inline = attachments.filter(file => file.content_id).map(filePart);
    const htmlPart = textPart('html', html);
    content = multipart('alternative', [content, inline.length ? multipart('related', [htmlPart, ...inline]) : htmlPart]);
  }
  const files = attachments.filter(file => !file.content_id).map(filePart);
  if (files.length) content = multipart('mixed', [content, ...files]);
  const addresses = (name, values) => values.length ? `${name}: ${values.join(',\r\n ')}\r\n` : '';
  return `From: ${sender}\r\nReply-To: ${sender}\r\n${addresses('To',to)}${addresses('Cc',cc)}` +
    `Subject: ${encodedSubject(subject)}\r\nDate: ${new Date().toUTCString()}\r\n` +
    `Message-ID: <${operation}@phase2.example.invalid>\r\nX-Send-Bridge-Job: ${operation}\r\n` +
    replyHeaders(replyContext) + `MIME-Version: 1.0\r\n${content}`;
}

export function packEml(metadata, eml) {
  const envelope = encode(JSON.stringify(metadata));
  const prefix = envelope.byteLength.toString(16).padStart(8,'0');
  return new Blob([prefix,envelope,eml], {type:'application/octet-stream'});
}
