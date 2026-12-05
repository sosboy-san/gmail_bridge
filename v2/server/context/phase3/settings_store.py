"""Independent product settings ledger with read-only lookup of EML bindings.

Directory protection belongs to the installer. Use a local protected directory,
one connection per request/process, and retain all revisions and job bindings.
"""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3

from phase3.product_config import (ProductConfiguration, ProductConfigError,
                                  DeliveryBinding, feature_enabled, validate_successor, require)

from phase3.settings_schema import COMPONENTS, open_settings, write_transaction


class SettingsStore:
    def __init__(self, path, *, eml_inbox=None):
        self.eml_inbox = eml_inbox
        self.db = open_settings(path)

    def close(self):
        self.db.close()

    def transaction(self):
        return write_transaction(self.db)

    def snapshot(self, revision):
        row = self.db.execute('SELECT snapshot FROM product_revisions WHERE revision=?', (revision,)).fetchone()
        require(row is not None, 'SETTINGS_NOT_FOUND')
        return ProductConfiguration.from_dict(json.loads(row[0]))

    def status(self):
        head = self.db.execute('SELECT saved,requested FROM product_head WHERE singleton=1').fetchone()
        return {'saved_revision': head['saved'] if head else 0,
                'requested_revision': head['requested'] if head else 0,
                'consumers': {r['component']: {'applied_revision': r['applied'],
                    'attempted_revision': r['attempted'], 'error': r['error']}
                    for r in self.db.execute('SELECT * FROM product_consumers ORDER BY component')}}

    def current(self):
        status = self.status()
        return {**status, 'settings': self.snapshot(status['saved_revision']).to_dict()
                if status['saved_revision'] else None}

    def save(self, value, expected_revision, *, gmail_switch=False, initial_policies=None):
        require(type(expected_revision) is int and expected_revision >= 0, 'SETTINGS_REVISION_CONFLICT')
        candidate = ProductConfiguration.from_dict(value)
        with self.transaction():
            saved = self.status()['saved_revision']
            require(saved == expected_revision, 'SETTINGS_REVISION_CONFLICT')
            if saved:
                validate_successor(self.snapshot(saved), candidate)
                if gmail_switch:
                    self._archive_gmail_receivers(self.snapshot(saved).to_dict(), candidate.to_dict())
            else:
                require(candidate.to_dict()['revision'] == 1, 'SETTINGS_REVISION_CONFLICT')
            version = candidate.to_dict()['revision']
            self.db.execute('INSERT INTO product_revisions VALUES(?,?)', (version, candidate._snapshot))
            if saved:
                self.db.execute('UPDATE product_head SET saved=? WHERE singleton=1', (version,))
            else:
                self.db.execute('INSERT INTO product_head VALUES(1,?,0)', (version,))
            if initial_policies is not None:
                from phase3.receive_initialization import save_plans
                save_plans(self, candidate, initial_policies)
        return self.current()

    def _archive_gmail_receivers(self, old, new):
        """Explicit verified Gmail switch: retain old UID state, enroll new target separately.

        Runs in the same CAS transaction as registration. Unknown initialization
        must be resolved first; never reinterpret it as a fresh initialization.
        """
        changed={key for key,g in old['gmail_accounts'].items()
                 if key in new['gmail_accounts'] and
                 g['mailbox'].casefold()!=new['gmail_accounts'][key]['mailbox'].casefold()}
        accounts=[key for key,a in old['mail_accounts'].items()
                  if (a.get('receive') or {}).get('gmail_account_id') in changed]
        tables={r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for key in accounts:
            # Archive names are metadata keys, never live external-account IDs.
            archived='archived-'+str(new['revision'])+'-'+key
            if 'product_receive_migrations' in tables:
                row=self.db.execute('SELECT state FROM product_receive_migrations WHERE account=?',(key,)).fetchone()
                require(not row or row['state']=='IMPORTED','GMAIL_SWITCH_RECEIVE_REVIEW_REQUIRED')
                self.db.execute("UPDATE product_receive_migrations SET account=?,state='ARCHIVED' WHERE account=?",(archived,key))
            if 'product_receive_init_requests' in tables:
                row=self.db.execute('SELECT state FROM product_receive_init_requests WHERE account=?',(key,)).fetchone()
                require(not row or row['state'] in ('COMPLETED','REJECTED','PLANNED'), 'GMAIL_SWITCH_RECEIVE_REVIEW_REQUIRED')
                self.db.execute('UPDATE product_receive_init_requests SET account=? WHERE account=?',(archived,key))

    def request_apply(self, revision):
        # A request is NOT an acknowledgement by any running engine.
        require(type(revision) is int and revision > 0, 'SETTINGS_REVISION_CONFLICT')
        with self.transaction():
            require(self.status()['saved_revision'] == revision, 'SETTINGS_REVISION_CONFLICT')
            self.db.execute('UPDATE product_head SET requested=? WHERE singleton=1', (revision,))
        return self.status()

    def maintenance_publish(self,value,expected_revision):
        """Explicit stopped-owner recovery. Preserve every historical revision.

        Never roll back the settings sequence or any SMTP ledger. The caller
        proves stopped services and persists a backup before entering here.
        """
        candidate=dict(value);candidate['revision']=expected_revision+1
        from phase3.product_config import feature_enabled,delivery_settings
        for key,a in candidate['mail_accounts'].items():
            a.update(enabled=False,send_enabled=False,receive_enabled=False)
            previous=[]
            for row in self.db.execute('SELECT snapshot FROM product_revisions'):
                data=json.loads(row[0]);old=data.get('mail_accounts',{}).get(key)
                if old:previous.append(old['delivery_revision'])
            a['delivery_revision']=max(previous+[a['delivery_revision']])+1
        candidate['operation_controls']='accounts';configuration=ProductConfiguration.from_dict(candidate)
        with self.transaction():
            require(self.status()['saved_revision']==expected_revision,'SETTINGS_REVISION_CONFLICT')
            self.db.execute('INSERT INTO product_revisions VALUES(?,?)',(candidate['revision'],configuration._snapshot))
            self.db.execute('UPDATE product_head SET saved=?,requested=?',(candidate['revision'],candidate['revision']))
        return self.current()

    def consume(self, component, validate):
        """At a consumer's processing boundary, validate then atomically promote.

        validate(snapshot) must be side-effect-free: check supported mode/profile,
        secret-reference existence and policy compatibility, never deliver mail.
        The returned immutable snapshot is the consumer's configuration for its
        next unit of work. Validation failure keeps the old applied revision.
        No HTTP endpoint can acknowledge on a consumer's behalf.
        """
        require(component in COMPONENTS, 'COMPONENT_INVALID')
        version = self.status()['requested_revision']
        require(version > 0, 'SETTINGS_NOT_REQUESTED')
        candidate = self.snapshot(version)
        try:
            validate(candidate)
        except Exception:
            with self.transaction():
                self.db.execute('UPDATE product_consumers SET attempted=?,error=? WHERE component=?',
                                (version, 'APPLY_FAILED', component))
            raise ProductConfigError('APPLY_FAILED') from None
        with self.transaction():
            require(self.status()['requested_revision'] == version, 'SETTINGS_REVISION_CONFLICT')
            self.db.execute('UPDATE product_consumers SET applied=?,attempted=?,error=NULL WHERE component=?',
                            (version, version, component))
        return candidate

    def applied(self, component):
        require(component in COMPONENTS, 'COMPONENT_INVALID')
        version = self.status()['consumers'][component]['applied_revision']
        require(version > 0, 'SETTINGS_NOT_APPLIED')
        return self.snapshot(version)

    def apply_configuration(self, version, validate, *, components=COMPONENTS):
        """Trusted configuration consumer only; promote the whole validated snapshot.

        Validation opens no mail connection. All consumers keep their prior
        applied snapshots if validation or the final revision check fails.
        """
        require(components and set(components)<=set(COMPONENTS),'COMPONENT_INVALID')
        # A newer saved draft is not an activation request. Keep consuming the
        # immutable requested snapshot until a new request replaces it.
        require(self.status()['requested_revision']==version,
                'SETTINGS_REVISION_CONFLICT')
        candidate=self.snapshot(version)
        try:validate(candidate)
        except Exception as error:
            code=str(error) if isinstance(error,ProductConfigError) and str(error) in {
                'NETWORK_CONFIGURATION_REQUIRED','CONSUMER_NOT_CONNECTED','GMAIL_REAUTHORIZATION_REQUIRED',
                'SETUP_GOOGLE_CLIENT_BINDING_REQUIRED',
                'RECEIVER_STATE_REBIND_REQUIRED','REFERENCE_UNAVAILABLE'} else 'APPLY_FAILED'
            with self.transaction():
                require(self.status()['requested_revision']==version,'SETTINGS_REVISION_CONFLICT')
                self.db.executemany('UPDATE product_consumers SET attempted=?,error=? WHERE component=?',
                                    [(version,code,c) for c in components])
            raise ProductConfigError(code) from None
        with self.transaction():
            require(self.status()['requested_revision']==version,
                    'SETTINGS_REVISION_CONFLICT')
            self.db.executemany('UPDATE product_consumers SET applied=?,attempted=?,error=NULL WHERE component=?',
                                [(version,version,c) for c in components])
        return candidate

    def pin_delivery(self, operation, account_id, *, send_epoch=None):
        """Server-side prepare adapter. Persist this BEFORE queue publication.

        Existing operation IDs can only return their original binding; never
        create or replace an operation as part of a settings change.
        """
        require(isinstance(operation, str) and re.fullmatch('[0-9a-f]{32}', operation), 'OPERATION_INVALID')
        with self.transaction():
            saved = self.current()['settings']
            if saved and saved.get('operation_controls') == 'accounts':
                ProductConfiguration.from_dict(saved).bind_delivery(account_id)
            row = self._delivery_row(operation)
            if row:
                binding, pinned_epoch = self._read_delivery_binding(row)
                require(binding.account_id == account_id, 'DELIVERY_BINDING_INVALID')
                if send_epoch is not None:
                    require(pinned_epoch == send_epoch, 'SEND_INTENT_HELD')
                return binding
            config = self.applied('api')
            binding = config.bind_delivery(account_id)
            value = asdict(binding)
            if send_epoch is not None:
                value['send_epoch'] = send_epoch
            self.db.execute('INSERT INTO product_job_bindings VALUES(?,?,?)',
                            (operation, binding.settings_revision, json.dumps(value)))
        return binding

    def eml_delivery_binding(self, operation, account_id, *, send_epoch):
        """Read the binding; the caller persists it with the EML inbox row."""
        saved = self.current()['settings']
        if saved and saved.get('operation_controls') == 'accounts':
            ProductConfiguration.from_dict(saved).bind_delivery(account_id)
        row = self._delivery_row(operation)
        if row:
            binding, pinned_epoch = self._read_delivery_binding(row)
            require(binding.account_id == account_id, 'DELIVERY_BINDING_INVALID')
            if send_epoch is not None:
                require(pinned_epoch == send_epoch, 'SEND_INTENT_HELD')
        else:
            binding = self.applied('api').bind_delivery(account_id)
        return binding

    def _delivery_row(self, operation):
        if self.eml_inbox is not None and self.eml_inbox.is_file():
            with closing(sqlite3.connect(self.eml_inbox.absolute().as_uri()+'?mode=ro', uri=True, timeout=2)) as inbox:
                inbox.row_factory = sqlite3.Row
                if any(column[1] == 'eml_binding' for column in inbox.execute('PRAGMA table_info(operations)')):
                    row = inbox.execute("""SELECT json_extract(eml_binding,'$.settings_revision') AS revision,
                        eml_binding AS binding FROM operations WHERE operation_id=? AND eml_binding IS NOT NULL""",
                        (operation,)).fetchone()
                    if row:
                        return row
        return self.db.execute('SELECT revision,binding FROM product_job_bindings WHERE operation=?',
                               (operation,)).fetchone()

    @staticmethod
    def _read_delivery_binding(row):
        value = json.loads(row['binding'])
        epoch = value.pop('send_epoch', None)
        require(epoch is None or (type(epoch) is int and epoch >= 0), 'DELIVERY_BINDING_INVALID')
        return DeliveryBinding(**value), epoch

    def delivery_epoch(self, operation):
        row = self._delivery_row(operation)
        return self._read_delivery_binding(row)[1] if row else None

    def eml_sender_stopped(self, binding):
        """An account OFF transition cancels older EMLs even if it is now ON."""
        rows = self.db.execute("""SELECT snapshot FROM product_revisions
            WHERE revision>? AND revision<=(SELECT saved FROM product_head WHERE singleton=1)""",
            (binding.settings_revision,))
        for row in rows:
            data = json.loads(row['snapshot'])
            if data.get('operation_controls') == 'accounts':
                account = data['mail_accounts'].get(binding.account_id)
                if account is None or not feature_enabled(account, 'send'):
                    return True
        return False

    def validate_delivery(self, operation, *, component='send'):
        # Must be called by commit (api) and worker intake (send). A changed
        # delivery config is HELD, never silently redirected to the new server.
        row = self._delivery_row(operation)
        require(row is not None, 'DELIVERY_BINDING_INVALID')
        binding, _ = self._read_delivery_binding(row)
        saved = self.current()['settings']
        if saved and saved.get('operation_controls') == 'accounts':
            ProductConfiguration.from_dict(saved).bind_delivery(binding.account_id)
        config = self.applied(component)
        config.assert_binding(binding, prepared_settings=self.snapshot(row['revision']))
        return binding

    def delivery_snapshot(self, operation):
        """Immutable prepare-time binding; used even for history-only recovery."""
        row = self._delivery_row(operation)
        require(row is not None,'DELIVERY_BINDING_INVALID')
        binding,_=self._read_delivery_binding(row)
        config=self.snapshot(row['revision'])
        require(config.bind_delivery(binding.account_id)==binding,'DELIVERY_BINDING_INVALID')
        return binding,config
