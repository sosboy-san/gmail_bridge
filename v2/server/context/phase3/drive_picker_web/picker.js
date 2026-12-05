const project = '1037517372799';
const scope = 'https://www.googleapis.com/auth/drive.file';
const setup = document.querySelector('#setup');
const button = document.querySelector('#open');
const status = document.querySelector('#status');
const purpose = new URLSearchParams(location.hash.slice(1));
const gmail = purpose.get('gmail');
const fileId = purpose.get('file');
const requestId = purpose.get('request');
const storageName = 'gsb-pc-drive-picker';
let config;
let ready = false;

function valid({client, key} = {}) {
  return typeof client === 'string' && new RegExp(`^${project}-[a-z0-9-]+\\.apps\\.googleusercontent\\.com$`).test(client)
    && typeof key === 'string' && /^AIza[A-Za-z0-9_-]{30,50}$/.test(key);
}

function loadConfiguration() {
  try {
    const value = JSON.parse(localStorage.getItem(storageName));
    if (value && valid(value)) return value;
  } catch {
    // The page also works for this session if browser storage is unavailable.
  }
  return null;
}

function render() {
  setup.hidden = !!config;
  button.disabled = !config || !ready;
}

function show(message) {
  status.textContent = message;
}

setup.addEventListener('submit', event => {
  event.preventDefault();
  const fields = new FormData(setup);
  const candidate = {client: fields.get('client').trim(), key: fields.get('key').trim()};
  if (!valid(candidate)) {
    show('このPC用のクライアントIDとAPIキーを確認してください。');
    return;
  }
  try {
    localStorage.setItem(storageName, JSON.stringify(candidate));
  } catch {
    show('設定はこのページを開いている間だけ使えます。');
  }
  config = candidate;
  setup.reset();
  render();
});

async function openPicker(token) {
  if (!token.access_token || !token.scope?.split(' ').every(value => value === scope) || token.scope !== scope) {
    throw Error('DRIVE_PICKER_SCOPE');
  }
  if (gmail) {
    const response = await fetch('https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)', {
      headers: {Authorization: 'Bearer ' + token.access_token},
      signal: AbortSignal.timeout(12000)
    });
    const body = response.ok ? await response.json() : null;
    if (body?.user?.emailAddress?.toLowerCase() !== gmail.toLowerCase()) {
      show('GMBに登録したGmailアカウントで選び直してください。');
      return;
    }
  }
  const p = google.picker;
  new p.PickerBuilder()
    .addView(new p.DocsView(p.ViewId.DOCS).setIncludeFolders(false))
    .setOAuthToken(token.access_token)
    .setDeveloperKey(config.key)
    .setAppId(project)
    .setOrigin(location.origin)
    .setCallback(data => {
      if (data.action === p.Action.CANCEL) {
        show('ファイルの選択を取り消しました。');
        return;
      }
      if (data.action !== p.Action.PICKED) return;
      const picked = data.docs?.[0];
      if (!picked || (fileId && picked.id !== fileId)) {
        show('メールに挿入したファイルを選んでください。');
        return;
      }
      if (fileId && /^[a-zA-Z0-9_-]{12,160}$/.test(requestId || '')) {
        window.opener?.postMessage({type: 'gsb-drive-file-selected', requestId, fileId}, 'https://mail.google.com');
      }
      show('ファイルを選択しました。Gmailに戻って共有を確認してください。');
    })
    .build().setVisible(true);
}

button.addEventListener('click', () => {
  show('Googleアカウントを確認しています。');
  google.accounts.oauth2.initTokenClient({
    client_id: config.client,
    scope,
    include_granted_scopes: false,
    ...(gmail ? {login_hint: gmail} : {}),
    callback: response => {
      if (response.error) {
        show('Driveの利用を許可するとファイルを選べます。');
        return;
      }
      openPicker(response).catch(() => show('Driveを開けませんでした。認可と接続を確認してもう一度お試しください。'));
    },
    error_callback: () => show('Googleアカウントの確認を完了できませんでした。もう一度お試しください。')
  }).requestAccessToken();
});

config = loadConfiguration();
render();
window.addEventListener('load', () => {
  if (!globalThis.gapi || !globalThis.google?.accounts) {
    show('Google Pickerの読み込みに失敗しました。ページを再読み込みしてください。');
    return;
  }
  gapi.load('picker', {
    callback: () => { ready = true; render(); },
    onerror: () => show('Google Pickerを読み込めませんでした。'),
    timeout: 15000,
    ontimeout: () => show('Google Pickerの読み込みがタイムアウトしました。')
  });
});
