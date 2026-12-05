"""Change an existing Pocket ID extension client after it has connected."""
import json
from pathlib import Path
import re

from phase3.errors import check
from phase3.first_setup import private
from phase3.installer_ports import atomic_json
from phase3.oidc import device_tag, extension_client_id
from phase3.v1_receiver import file_lock


class ExtensionClientSettings:
    def __init__(self, root, identity, original):
        self.path=Path(root)/'extension-client-settings.json'
        self.identity=identity
        self.original=original

    def _state(self):
        owner=self.tag(self.original)
        if self.path.exists():
            state=json.loads(private(self.path).read_bytes())
            if state.get('owner')==owner:
                return state
        return {'owner':owner,'current':self.original,'pending':None,'verified':False,'previous':[]}

    def status(self):
        state=self._state()
        return {name:state[name] for name in ('current','pending','verified')}

    def allows(self, client):
        state=self._state()
        return isinstance(client,str) and client in (state['current'],state['pending'])

    def tag(self, client):
        return device_tag(self.identity['issuer'],self.identity['subject'],client)

    def delivery_tags(self):
        state=self._state()
        return {self.tag(client) for client in (self.original,state['current'],state['pending'],*state['previous']) if client}

    def request_allowed(self, session_tag, *, connection_only):
        state=self._state()
        return (self.tag(state['current'])==session_tag or bool(connection_only and state['pending']
                and self.tag(state['pending'])==session_tag))

    def observe(self, session_tag):
        state=self._state()
        if not state['pending'] or state['verified'] or self.tag(state['pending'])!=session_tag:
            return
        try:
            with file_lock(self.path.with_suffix('.lock')):
                state=self._state()
                if state['pending'] and self.tag(state['pending'])==session_tag:
                    state['verified']=True
                    atomic_json(self.path,state)
        except BlockingIOError:
            pass

    def update(self, body):
        check(isinstance(body,dict) and 'action' in body,'EXTENSION_CLIENT_CHANGE_INVALID')
        action=body['action']
        with file_lock(self.path.with_suffix('.lock')):
            state=self._state()
            if action=='stage':
                check(set(body)=={'action','client_id'} and isinstance(body['client_id'],str)
                      and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}',body['client_id']) is not None,
                      'EXTENSION_CLIENT_CHANGE_INVALID')
                client=extension_client_id(self.identity,body['client_id'],override=True)
                check(client and client!=state['current'],'EXTENSION_CLIENT_CHANGE_INVALID')
                if client!=state['pending']:
                    state.update(pending=client,verified=False)
            else:
                check(set(body)=={'action','expected'} and state['pending'] is not None
                      and body['expected']==state['pending'] and action in ('apply','cancel'),
                      'EXTENSION_CLIENT_CHANGE_INVALID',409)
                if action=='apply':
                    check(state['verified'],'EXTENSION_CLIENT_TEST_REQUIRED',409)
                    state['previous']=list(dict.fromkeys([*state['previous'],state['current']]))
                    state['current']=state['pending']
                state.update(pending=None,verified=False)
            atomic_json(self.path,state)
        return self.status()
