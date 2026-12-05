"""Gmail Bridge desktop authorization helper. Python 3, standard library only.

Reads a credentials file you select, opens Google's system-browser consent,
and saves a NEW private authorized-user JSON file you select. No Bridge server
connection, upload, background installation, existing-token edit or mail send.
"""
import argparse
import base64
import csv
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
from datetime import datetime,timezone
from http.server import BaseHTTPRequestHandler,HTTPServer
from urllib.parse import parse_qs,urlsplit,urlencode
from urllib.request import Request,build_opener,HTTPRedirectHandler
import webbrowser

DEFAULT_SCOPES = None
EXPECTED_CLIENT_SHA256 = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def google_json(request):
    with build_opener(NoRedirect()).open(request,timeout=20) as response:raw=response.read(65537)
    if len(raw)>65536:raise ValueError('GOOGLE_RESPONSE')
    value=json.loads(raw)
    if not isinstance(value,dict):raise ValueError('GOOGLE_RESPONSE')
    return value


def load_client(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:raise ValueError('CLIENT')
    value=json.loads(path.read_text(encoding='utf-8-sig'))
    if set(value)!={'installed'}:raise ValueError('DESKTOP_CLIENT')
    client=value['installed']
    for key in ('client_id','client_secret'):
        if not isinstance(client.get(key),str) or not client[key] or len(client[key])>4096 or not all(32<ord(c)<127 for c in client[key]):raise ValueError('CLIENT')
    if not client['client_id'].endswith('.apps.googleusercontent.com') or client.get('auth_uri')!='https://accounts.google.com/o/oauth2/auth' or client.get('token_uri')!='https://oauth2.googleapis.com/token':raise ValueError('CLIENT')
    if EXPECTED_CLIENT_SHA256 and hashlib.sha256(client['client_id'].encode()).hexdigest()!=EXPECTED_CLIENT_SHA256:raise ValueError('DIFFERENT_CLIENT')
    return client


def private_save(path,value):
    path=Path(path).absolute()
    if any(p.is_symlink() for p in (path,*path.parents)):raise ValueError('OUTPUT')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        if os.name=='nt':
            raw=subprocess.check_output(['whoami','/user','/fo','csv','/nh'],text=True)
            sid=next(csv.reader(raw.splitlines()))[1]
            if not sid.startswith('S-1-'):raise ValueError('ACL')
            flags={'creationflags':getattr(subprocess,'CREATE_NO_WINDOW',0)}
            subprocess.run(['icacls',str(path),'/inheritance:r','/grant:r','*'+sid+':F','*S-1-5-18:F'],check=True,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**flags)
        with os.fdopen(fd,'w',encoding='utf-8') as stream:
            fd=None;json.dump(value,stream);stream.flush();os.fsync(stream.fileno())
    except BaseException:
        if fd is not None:os.close(fd)
        path.unlink(missing_ok=True)
        raise


def authorize(client,scopes,*,deadline_seconds=600,progress=lambda stage:None,tick=lambda:None):
    if not scopes:raise ValueError('SCOPES')
    state=secrets.token_urlsafe(32);verifier=secrets.token_urlsafe(48)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    received={}
    class Callback(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            parsed=urlsplit(self.path)
            try:
                query=parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,max_num_fields=8)
                valid=(parsed.path=='/oauth/google/callback' and len(self.path)<=16384 and
                    self.headers.get('Host')=='127.0.0.1:'+str(self.server.server_port) and
                    all(len(v)==1 for v in query.values()) and
                    hmac.compare_digest(query.get('state',[''])[0],state) and not received)
            except ValueError:valid=False
            self.send_response(200 if valid else 400)
            self.send_header('Content-Type','text/plain; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer');self.end_headers()
            if valid:
                received.update(query)
                self.wfile.write('認可結果を受け取りました。この画面を閉じ、補助ツール側の結果を確認してください。'.encode())
            else:self.wfile.write(b'Invalid authorization response.')
    with HTTPServer(('127.0.0.1',0),Callback) as server:
        redirect='http://127.0.0.1:'+str(server.server_port)+'/oauth/google/callback'
        url='https://accounts.google.com/o/oauth2/v2/auth?'+urlencode(dict(client_id=client['client_id'],redirect_uri=redirect,
            response_type='code',scope=' '.join(scopes),state=state,code_challenge=challenge,code_challenge_method='S256',
            access_type='offline',prompt='consent select_account',include_granted_scopes='false'))
        progress('BROWSER')
        if not webbrowser.open(url):raise ValueError('BROWSER')
        server.timeout=1;end=time.monotonic()+deadline_seconds
        while not received and time.monotonic()<end:server.handle_request();tick()
    if received.get('error') or not received.get('code'):raise ValueError('CONSENT')
    if received.get('iss') not in (None,['https://accounts.google.com']):raise ValueError('ISSUER')
    progress('TOKEN')
    tokens=google_json(Request('https://oauth2.googleapis.com/token',data=urlencode(dict(client_id=client['client_id'],
        client_secret=client['client_secret'],code=received['code'][0],code_verifier=verifier,redirect_uri=redirect,grant_type='authorization_code')).encode(),
        headers={'Content-Type':'application/x-www-form-urlencoded'}))
    if str(tokens.get('token_type','')).lower()!='bearer' or set(tokens.get('scope','').split())!=set(scopes):raise ValueError('SCOPE')
    for key in ('access_token','refresh_token'):
        if not isinstance(tokens.get(key),str) or not tokens[key] or len(tokens[key])>16384 or not all(32<ord(c)<127 for c in tokens[key]):raise ValueError('TOKEN')
    if type(tokens.get('expires_in')) is not int or not 60<=tokens['expires_in']<=86400:raise ValueError('EXPIRY')
    progress('PROFILE')
    profile=google_json(Request('https://gmail.googleapis.com/gmail/v1/users/me/profile',headers={'Authorization':'Bearer '+tokens['access_token']}))
    address=profile.get('emailAddress')
    if not isinstance(address,str) or '@' not in address or any(ord(c)<33 for c in address):raise ValueError('PROFILE')
    value=dict(token=tokens['access_token'],refresh_token=tokens['refresh_token'],token_uri=client['token_uri'],
        client_id=client['client_id'],client_secret=client['client_secret'],scopes=list(scopes),
        expiry=datetime.fromtimestamp(time.time()+tokens['expires_in'],timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
    return address,value


def choose_file(root,dialog,**options):
    """Give Windows a visible owner; a withdrawn Tk owner can hide native dialogs."""
    root.deiconify();root.lift();root.attributes('-topmost',True);root.update()
    try:return dialog(parent=root,**options)
    finally:root.attributes('-topmost',False)


def failure_message(error,stage):
    messages={'DIFFERENT_CLIENT':'管理画面で登録したものと別のGoogle接続情報です。同じcredentials.jsonを選んでください。',
        'DESKTOP_CLIENT':'デスクトップ用のcredentials.jsonを選んでください。Web用は管理画面から認可できます。',
        'CLIENT':'credentials.jsonの形式・接続情報を確認してください。',
        'BROWSER':'Googleの認可画面を開けませんでした。既定のブラウザーを確認してください。',
        'CONSENT':'Googleの認可結果を受け取れませんでした。許可の取消または待ち時間の超過を確認してください。',
        'SCOPE':'Googleから返された権限が要求した権限と一致しません。',
        'DOWNLOAD_FROM_MANAGEMENT':'管理画面からダウンロードした補助ツールを使ってください。'}
    known=str(error) if isinstance(error,ValueError) else ''
    if known in messages:return messages[known]+'\n処理：'+stage
    if isinstance(error,FileExistsError):return '同じ名前のファイルが既にあります。別の新しい保存先を選んでください。\n処理：'+stage
    if isinstance(error,json.JSONDecodeError):return 'JSONファイルを読み取れません。credentials.jsonを選んでください。'
    return '処理を完了できませんでした。\n処理：'+stage+'\n理由：'+type(error).__name__+'\n既存ファイルは上書きしていません。'


def main():
    from tkinter import Tk,Label,StringVar,filedialog,messagebox
    parser=argparse.ArgumentParser();parser.add_argument('--credentials');parser.add_argument('--output');args=parser.parse_args()
    root=Tk();root.title('Gmail Bridge — Google認可');root.geometry('540x170')
    status=StringVar(master=root,value='credentials.jsonを選択してください。')
    Label(root,textvariable=status,wraplength=490,justify='left',padx=22,pady=30).pack(fill='both',expand=True)
    stage='JSONの確認'
    def show_status(text):
        status.set(text);root.deiconify();root.update()
    def progress(value):
        nonlocal stage
        stage={'BROWSER':'Googleでの許可待ち','TOKEN':'Googleの認可結果を確認中','PROFILE':'Gmailアカウントを確認中'}[value]
        show_status(stage+'。この補助ツールは閉じずにお待ちください。')
    try:
        client_path=args.credentials or choose_file(root,filedialog.askopenfilename,title='管理画面で選んだデスクトップ用credentials.jsonを選択',filetypes=[('JSON','*.json')])
        if not client_path:return
        client=load_client(client_path)
        if not DEFAULT_SCOPES:raise ValueError('DOWNLOAD_FROM_MANAGEMENT')
        address,value=authorize(client,DEFAULT_SCOPES,progress=progress,tick=root.update)
        stage='認可結果の保存';show_status('Google認可が完了しました。次の保存画面で、新しいJSONファイルの保存先を選んでください。')
        output=args.output or choose_file(root,filedialog.asksaveasfilename,title='認可結果を新しいファイルに保存（既存ファイルは上書きしません）',initialfile='gmail-bridge-token.json',defaultextension='.json',filetypes=[('JSON','*.json')])
        if not output:return
        private_save(output,value)
        root.lift();root.attributes('-topmost',True)
        messagebox.showinfo('Gmail Bridge',address+' の認可結果を保存しました。\n保存先：'+str(Path(output).absolute())+'\n管理画面へ戻り「認可結果のJSONファイル」でこのファイルを選択してください。',parent=root)
    except Exception as error:
        root.deiconify();root.lift();root.attributes('-topmost',True)
        messagebox.showerror('Gmail Bridge',failure_message(error,stage),parent=root)
    finally:root.destroy()


if __name__=='__main__':main()
