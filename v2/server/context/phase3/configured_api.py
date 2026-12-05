"""Settings-backed facade for the existing HTTP and Gmail adapters."""
from contextlib import closing, nullcontext

from phase3.configured_send import SettingsProducer,policy_for
from phase3.errors import check
from phase3.product_config import ProductConfigError
from phase3.service import ProducerService
from phase3.gmail_drafts import DraftReader,DraftClient
from phase2.gmail_transport import GmailBinding


class ReplyConfiguration(dict):
    def __init__(self,values,key):super().__init__(values);self.signing_key=key
    @property
    def values(self):return self
    def key(self,name):
        check(name=='hmac','KEY_CONFIGURATION');return self.signing_key


class ConfiguredApiService(SettingsProducer):
    summary=staticmethod(ProducerService.summary)

    def __init__(self,inbox,settings_factory,key,*,deployment,google,accept_submissions=False):
        super().__init__(inbox,settings_factory,key,key_id=deployment['key_id'],recipients=deployment['recipients'])
        self.google=google;self.accept_submissions=accept_submissions
        self.deployment=deployment;self.applied=None;self.draft_reader=None;self.reply_resolver=None
        with closing(settings_factory()) as store:
            try:self.applied=store.applied('api')
            except ProductConfigError:pass
        senders=self.applied.public_senders() if self.applied else ()
        self.config=deployment.policy()
        self.capability_overrides=dict(mode='smtp_gmail_beta',senders=[],send_enabled=False,
            commit_enabled=False,namespace='phase-e-beta-v1',capacity=inbox.capacity(),
            max_active_operations=deployment['limits']['max_active_operations'],
            max_retained_bytes=deployment['limits']['max_retained_bytes'],attachment_content_types=True)
        self.draft_readers={}
        if not senders:return
        data=self.applied.to_dict()
        self.config=policy_for(self.applied,senders[0]['id'],self.recipients)
        bindings=[]
        for sender in senders:
            gid=sender['history_account_id'];gmail=data['gmail_accounts'][gid]
            bindings.append(dict(id=sender['id'],address=sender['address'],display_name=sender['display_name'],
                history_account_id=gid,gmail_mailbox=gmail['mailbox']))
            if gid not in self.draft_readers:self.draft_readers[gid]=self._reply_configuration(self.applied,sender['id'])[0]
        self.draft_reader=next(iter(self.draft_readers.values())) if len(self.draft_readers)==1 else None
        if len(senders)==1:
            self.reply_resolver=self._reply_configuration(self.applied,senders[0]['id'])[1]
            self.capability_overrides.update(sender_address=senders[0]['address'],history_account_id=senders[0]['history_account_id'])
        self.capability_overrides.update(senders=[s['id'] for s in senders],sender_bindings=bindings,
            recipients=list(self.recipients),reply_enabled=True,send_enabled=self.can_submit(),commit_enabled=self.can_submit())

    def _reply_configuration(self,configuration,account_id):
        data=configuration.to_dict();gid=data['mail_accounts'][account_id]['history']['gmail_account_id'];gmail=data['gmail_accounts'][gid]
        allowed={s['id'] for s in configuration.public_senders() if s['history_account_id']==gid}
        cfg=ReplyConfiguration(dict(subject=self.deployment['subject'],history_account_id=gid,
            gmail={'mailbox':gmail['mailbox']},reply={'enabled':True,'label_senders':{
                label:key for label,key in data['reply_labels'].items() if key in allowed}}),self.key)
        def client():
            return DraftClient(GmailBinding(gid,'history',gmail['mailbox'],
                self.google.credentials.root/(gmail['authorization_ref']+'.json')),allow_network=True,
                allow_writes=False,reload_token=True,token_loader=lambda:self.google.load(gmail))
        reader=DraftReader(cfg,client_factory=client)
        from phase3.replies import ReplyContexts
        return reader,ReplyContexts(cfg,reader)

    def gmail_reader(self,account_id):
        check(account_id in self.draft_readers,'NOT_FOUND',404)
        return self.draft_readers[account_id]

    def can_submit(self):
        if not (self.accept_submissions is True and self.applied and self.applied.selected_accounts('send')):return False
        control=getattr(self,'send_control',None)
        return control is None or control.status(self.applied.to_dict()['revision'])['ready']

    def sending_state(self):
        """Public availability only; no Worker identity, settings or credentials."""
        control=getattr(self,'send_control',None)
        if control and self.applied:
            status=control.status(self.applied.to_dict()['revision'])
            if status['phase']=='ERROR' or (status['enabled'] and not status['ready']):return 'error'
        return 'ready' if self.can_submit() else 'disabled'

    def _service(self,*args,**kwargs):
        service=super()._service(*args,**kwargs)
        service.can_submit=self.can_submit
        with closing(self.factory()) as store:binding,configuration=store.delivery_snapshot(args[0])
        service.reply_resolver=self._reply_configuration(configuration,binding.account_id)[1]
        return service

    def prepare(self,operation,principal,data,*,_source_verified=False,record_source=None):
        check(self.can_submit(),'SEND_DISABLED_BY_MODE',409)
        send_epoch=None
        if getattr(self,'send_control',None):
            revision=self.applied.to_dict()['revision']
            with getattr(self,'timing',nullcontext)('api_intent'):
                if self.inbox.row(operation):
                    self._authorize_operation(operation,revision)
                elif record_source is not None:
                    send_epoch=self.send_control.admission_epoch(operation,revision)
                else:
                    self.send_control.pin(operation,revision)
        return super().prepare(operation,principal,data,_source_verified=_source_verified,record_source=record_source,send_epoch=send_epoch)

    def _authorize_operation(self,operation,revision):
        with closing(self.factory()) as settings:
            bound_epoch=settings.delivery_epoch(operation)
        self.send_control.authorize(operation,revision,bound_epoch=bound_epoch)

    def commit(self,operation,principal,body):
        check(self.can_submit(),'SEND_DISABLED_BY_MODE',409)
        if getattr(self,'send_control',None):
            with getattr(self,'timing',nullcontext)('api_intent'):
                self._authorize_operation(operation,self.applied.to_dict()['revision'])
        return super().commit(operation,principal,body)


class BoundaryPending:
    mode='processing-boundary'
    request_only=True


def connect_settings_sender(app,management_config,store_factory,*,allow_network=False):
    from pathlib import Path
    from phase3.config import private_file
    from phase3.oidc import strict_json
    from phase3.registered_google_refresh import RefreshingRegisteredGoogle
    from phase3.gmail_registration import CredentialGenerations
    from deploy.beta_gmail_refresh import GoogleRenewal
    option=management_config['settings_sender']
    check(isinstance(option,dict) and set(option)-{'control_db'}=={'runtime_file','accept_submissions'} and
          type(option['accept_submissions']) is bool,'MANAGEMENT_RUNTIME_CONFIGURATION')
    runtime=strict_json(private_file(option['runtime_file']))
    check(runtime.get('control_db')==option.get('control_db'),'SEND_CONTROL_CONFIGURATION_MISMATCH')
    g=management_config['google']
    check(runtime['google_credential_directory']==g['credential_directory'] and
          runtime['google_web_client_file']==g['web_client_file'],'MANAGEMENT_RUNTIME_CONFIGURATION')
    google=RefreshingRegisteredGoogle(CredentialGenerations(g['credential_directory']),
        runtime['google_refresh_directory'],g['web_client_file'],GoogleRenewal(Path(runtime['ca_file'])),
        allow_network=allow_network)
    from phase3.send_control import SendControl
    control=SendControl(option['control_db']) if option.get('control_db') else None
    app.management.send_control=control
    app.management.send_accept=option['accept_submissions']
    def service(inbox):
        result=ConfiguredApiService(inbox,store_factory,app.hmac,
            deployment=app.config,google=google,accept_submissions=option['accept_submissions'])
        result.send_control=control
        if control and not result.can_submit():result.capability_overrides.update(send_enabled=False,commit_enabled=False)
        result.capability_overrides['sending_state']=result.sending_state()
        return result
    app.settings_service_factory=service
    check(app.management.mail_settings is not None,'MAIL_SETTINGS_NOT_CONFIGURED')
    app.management.mail_settings.consumer=BoundaryPending()
    registration=app.management.get_registration()
    check(registration is not None,'GOOGLE_OAUTH_NOT_CONFIGURED')
    class EffectiveCredentials(CredentialGenerations):
        def public(self,ref):
            baseline=super().public(ref)
            return google.public({'authorization_ref':ref,'mailbox':baseline['mailbox']}) if baseline else None
    registration.credentials=EffectiveCredentials(g['credential_directory'])
    return google
