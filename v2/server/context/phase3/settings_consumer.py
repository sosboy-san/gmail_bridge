"""Pure adapter validation for a settings consumer; no secrets returned to HTTP."""
from phase3.product_config import require


class ReferenceCatalog:
    """IDs supplied by the NAS secret/profile registry, never browser paths.

    Do not replace an existing ID with credentials for a different identity.
    Rotation of access tokens within the same authorization is independent.
    """
    def __init__(self, *, smtp=(), gmail=(), receiver=()):
        self.smtp, self.gmail, self.receiver = frozenset(smtp), frozenset(gmail), frozenset(receiver)

    def validate(self, configuration, *, role=None):
        data = configuration.to_dict()
        for key in configuration.selected_accounts('send') if role in (None, 'send') else ():
            account = data['mail_accounts'][key]
            require(account['smtp']['credential_ref'] in self.smtp, 'REFERENCE_UNAVAILABLE')
            gmail = data['gmail_accounts'][account['history']['gmail_account_id']]
            require(gmail['authorization_ref'] in self.gmail, 'REFERENCE_UNAVAILABLE')
        for key in configuration.selected_accounts('receive') if role in (None, 'receive') else ():
            account = data['mail_accounts'][key]
            require(account['receive']['profile_ref'] in self.receiver, 'REFERENCE_UNAVAILABLE')


class DeliverySettingsAdapter:
    """Local composition contract shared by prepare, commit and worker intake.

    Proven legacy runtimes are deliberately not automatically switched over.
    No queue, SMTP or GmailHistory operation is performed by this adapter.
    """
    def __init__(self, store, component, catalog):
        require(component in ('api', 'send'), 'COMPONENT_INVALID')
        self.store, self.component, self.catalog = store, component, catalog

    def apply_at_boundary(self):
        return self.store.consume(self.component, lambda config: self.catalog.validate(config, role='send'))

    def prepare_binding(self, operation, account_id):
        require(self.component == 'api', 'COMPONENT_INVALID')
        return self.store.pin_delivery(operation, account_id)

    def check_binding(self, operation):
        return self.store.validate_delivery(operation, component=self.component)
