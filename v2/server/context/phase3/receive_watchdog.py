"""Management-side receiver observer; never starts or changes a mail Worker.

Persistent claim-before-send prevents repeated notifications after API restart.
An ambiguous notification is not retried automatically. All payloads are fixed.
"""
from contextlib import closing
import configparser
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from phase3.gmail_registration import CredentialGenerations, NoRedirect
from phase3.receive_monitor import health, valid_fields, REASONS
from phase3.product_config import identifier
from phase3.v1_receiver import file_lock

FAULTS = {'HELD','STOPPED','STALE','CYCLE_OVERRUN','BOOT_CHANGED','STATUS_UNAVAILABLE','PENDING','RETRY_PENDING','RETRY_WAIT'}
MESSAGES = {
    'outage': 'メール受信の動作を確認できません。GMBの管理画面で受信状況を確認してください。',
    'recovery': 'GMBのメール受信が復旧しました。',
}

def enabled(values):
    return configparser.ConfigParser.BOOLEAN_STATES.get(values.get('enabled','false').lower(),False)


class NtfySender:
    def __init__(self, secrets, *, allow_network=False):
        self.secrets, self.allowed = secrets, allow_network

    def __call__(self, notification, token_ref, event):
        if not self.allowed: raise ValueError('MONITOR_NETWORK_DISABLED')
        url = urlsplit(notification.get('server_url','https://ntfy.sh'))
        if url.scheme not in ('https','http') or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('MONITOR_DESTINATION_INVALID')
        token = self.secrets.load(token_ref)['value'] if token_ref else None
        if token and url.scheme != 'https': raise ValueError('MONITOR_TLS_REQUIRED')
        topic = notification.get('topic','')
        if not topic or '/' in topic or any(ord(c)<32 for c in topic): raise ValueError('MONITOR_TOPIC_INVALID')
        payload = dict(topic=topic, message=MESSAGES[event], title='Gmail Bridge 2.0 受信監視')
        if event == 'outage':
            from phase3.receive_diagnostics import public_diagnostic
            d=public_diagnostic(notification.get('receiver_diagnostic'))
            if d:
                names={'IMAP':'外部メール受信サーバー','GOOGLE':'Google認証','GMAIL':'Gmail API',
                       'DRIVE':'Google Drive','NTFY':'通知先','LOCAL':'サーバー内部'}
                payload['message']=names[d['service']]+'との処理に失敗しました。'+(
                    '自動で再接続します。' if d['retryable'] else '確認が必要なため停止しています。')+' 詳細は管理画面で確認できます。'
        request = Request(notification.get('server_url','https://ntfy.sh').rstrip('/')+'/',
            data=json.dumps(payload,ensure_ascii=False).encode(),method='POST',
            headers={'Content-Type':'application/json; charset=utf-8'})
        if token: request.add_header('Authorization','Bearer '+token)
        # Do not forward credentials to a redirected host.
        with build_opener(NoRedirect()).open(request,timeout=10) as response:
            if not 200 <= response.status < 300: raise ValueError('MONITOR_DELIVERY_FAILED')


class ReceiveWatchdog:
    def __init__(self, factory, config, sender, *, clock=time.time):
        required={'account_id','status_file','boot_file','ledger_directory','interval_seconds',
                  'startup_grace_seconds','fault_confirm_seconds'}
        if set(config)-{'send_notifications'}!=required: raise ValueError('MONITOR_CONFIGURATION_INVALID')
        if type(config.get('send_notifications',False)) is not bool:raise ValueError('MONITOR_CONFIGURATION_INVALID')
        identifier(config['account_id'])
        if any(not Path(config[key]).is_absolute() for key in ('status_file','boot_file','ledger_directory')):
            raise ValueError('MONITOR_CONFIGURATION_INVALID')
        for key,low,high in [('interval_seconds',10,3600),('startup_grace_seconds',0,3600),('fault_confirm_seconds',0,3600)]:
            if type(config[key]) is not int or not low<=config[key]<=high: raise ValueError('MONITOR_CONFIGURATION_INVALID')
        self.factory,self.config,self.sender,self.clock=factory,config,sender,clock
        self.vault=CredentialGenerations(config['ledger_directory'])
        self.path=self.vault.root/'receiver-watchdog.json'
        self.lock=threading.Lock()

    def _ledger(self):
        if not self.path.exists(): return {}
        self.vault._check(self.path)
        if self.path.stat().st_size>16384: raise ValueError('MONITOR_LEDGER_INVALID')
        return json.loads(self.path.read_bytes())

    def _save(self,value):
        self.vault._check(self.vault.root,directory=True)
        if self.path.exists(): self.vault._check(self.path)
        fd,name=tempfile.mkstemp(prefix='.watchdog-',dir=self.vault.root)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as stream:
                json.dump(value,stream,sort_keys=True);stream.flush();os.fsync(stream.fileno())
            os.replace(name,self.path)
        finally: Path(name).unlink(missing_ok=True)

    def _configuration(self):
        with closing(self.factory()) as store:
            current=store.current();data=current['settings'] or {}
        account=data.get('mail_accounts',{}).get(self.config['account_id'],{})
        receive=account.get('receive') or {}
        active=bool(account.get('enabled') and receive and data.get('operating_mode') in ('receive_only','both'))
        profile=data.get('receive_profiles',{}).get(receive.get('profile_ref'),{})
        notification=dict(profile.get('options',{}).get('notification',{}))
        if notification.get('notify_errors','true')=='false':notification['enabled']='false'
        return active, notification, profile.get('notification_token_ref'), current['saved_revision']

    def _observe(self):
        now=self.clock()
        try:boot=Path(self.config['boot_file']).read_text().strip()
        except Exception:boot='UNAVAILABLE'
        path=Path(self.config['status_file']);code=health(path,boot,now=now) if boot!='UNAVAILABLE' else 'STATUS_UNAVAILABLE';value={}
        try:
            guard=CredentialGenerations(path.absolute().parent);guard._check(path.absolute())
            if path.stat().st_size>4096: raise ValueError()
            raw=json.loads(path.read_bytes())
            if not valid_fields(raw): raise ValueError()
            # Only narrow, typed fields can cross the management boundary.
            for key in ('last_success_at','last_started_at','last_finished_at'):
                v=raw[key]
                if v is not None and (type(v) not in (float,int) or not 0<=v<=now+5): raise ValueError()
            if type(raw['interval_seconds']) is not int or not 10<=raw['interval_seconds']<=3600: raise ValueError()
            value={k:raw[k] for k in ('last_success_at','last_started_at','last_finished_at','interval_seconds')}
            reason=raw.get('reason');value['reason']=reason if reason in REASONS else ('RECEIVE_REVIEW_REQUIRED' if reason else None)
            from phase3.receive_diagnostics import public_diagnostic
            value['diagnostic']=public_diagnostic(raw.get('diagnostic'))
            for key in ('next_retry_at','retry_count'):
                v=raw.get(key)
                if type(v) in (int,float) and 0<=v<=10**12:value[key]=v
        except Exception: value={}
        return code,value,boot

    def status(self):
        try:
            active,notification,_,revision=self._configuration()
            code,value,_=self._observe()
            with self.lock: ledger=self._ledger()
            if not active: code='DISABLED'
            outcome=ledger.get('events',{}).get('recovery' if not ledger.get('fault') else 'outage',{}).get('state','NOT_SENT')
            if outcome=='CLAIMED':outcome='UNKNOWN'
            if outcome not in {'UNKNOWN','SENT','NOT_SENT'}:outcome='UNAVAILABLE'
            since=ledger.get('incident_started_at')
            if type(since) not in (float,int) or not 0<=since<=self.clock()+5:since=None
            applied=ledger.get('settings_revision')
            if type(applied) is not int:applied=None
            return dict(available=True,code=code,**value,notification_enabled=enabled(notification),
                sending_enabled=self.config.get('send_notifications',False),
                notification_event='outage' if ledger.get('fault') else ('recovery' if ledger.get('events',{}).get('recovery') else None),
                notification_result=outcome,phase=('CONTINUING' if ledger.get('events',{}).get('outage') else 'CONFIRMING') if ledger.get('fault') else 'NORMAL',
                incident_started_at=since,
                settings_revision=revision,monitor_settings_revision=applied)
        except Exception:return dict(available=True,code='STATUS_UNAVAILABLE',notification_result='UNAVAILABLE')

    def tick(self):
        # Errors, including ledger/delivery failures, never escape into receiving.
        try:
            with self.lock,file_lock(self.vault.root/'watchdog.lock'):
                active,notification,token_ref,revision=self._configuration()
                code,observed,boot=self._observe();now=self.clock();ledger=self._ledger()
                if ledger.get('boot_id')!=boot:
                    ledger.update(boot_id=boot,first_observed_at=now)
                if not active:code='DISABLED'
                fault=code in FAULTS
                event=None
                if fault:
                    if not ledger.get('fault'):
                        ledger.update(fault=True,incident_started_at=now,events={})
                    ready=(now-ledger['first_observed_at']>=self.config['startup_grace_seconds'] and
                           now-ledger['incident_started_at']>=self.config['fault_confirm_seconds'])
                    if ready:event='outage'
                elif code in ('OK','DISABLED') and ledger.get('fault'):
                    if code!='DISABLED' and ledger.get('events',{}).get('outage'):event='recovery'
                    ledger.update(fault=False,recovered_at=now)
                ledger.update(code=code,checked_at=now,settings_revision=revision)
                events=ledger.setdefault('events',{})
                if event and event not in events and enabled(notification) and self.config.get('send_notifications',False):
                    # Persistent claim before I/O: even an ambiguous result is never retried.
                    events[event]=dict(state='CLAIMED',at=now);self._save(ledger)
                    try:self.sender(dict(notification,receiver_diagnostic=observed.get('diagnostic')),token_ref,event);events[event]['state']='SENT'
                    except Exception:events[event]['state']='UNKNOWN'
                self._save(ledger)
        except Exception: return 'MONITOR_CHECK_FAILED'
        return 'MONITOR_CHECKED'

    def start(self,stop):
        def loop():
            while not stop.is_set():
                self.tick();stop.wait(self.config['interval_seconds'])
        thread=threading.Thread(target=loop,name='receiver-watchdog',daemon=True);thread.start();return thread
