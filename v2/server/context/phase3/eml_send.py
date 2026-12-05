"""Validate the browser-built EML and admit it to the single SMTP slot."""

from contextlib import closing, nullcontext
from dataclasses import asdict
from email import policy
from email.parser import BytesParser
import json
import re
import time

from phase2.request import Rejected, digest, prepare_eml, verify, verify_admitted_eml, validate_attachment_type
from phase2.send_limits import ATTACHMENT_BYTES, EXTENDED, MIME_BYTES
from phase3.closed_drafts import ID
from phase3.eml_slot import EmlSlot
from phase3.inbox import sqlite_busy
from phase3.errors import ApiError, check
from phase3.fresh_send import selected_recipients
from phase3.oidc import strict_json
from phase3.product_config import DeliveryBinding, ProductConfigError, require


def unpack(body):
    check(re.fullmatch(rb'[0-9a-f]{8}',body[:8]) is not None, 'REQUEST_INVALID')
    size = int(body[:8],16)
    check(0 < size <= 32768 and len(body) > size + 8, 'REQUEST_INVALID')
    try:
        data = strict_json(body[8:size + 8])
    except (ValueError, TypeError, UnicodeError):
        raise ApiError(400, 'REQUEST_INVALID') from None
    return data, body[size + 8:]


def inspect_message(raw):
    from phase3.drive_confirmation import DriveLinks, enabled

    check(len(raw) <= MIME_BYTES, 'MIME_SIZE')
    check(raw.isascii() and b'\x00' not in raw and raw.endswith(b'\r\n') and
          all(len(line) <= 998 for line in raw.split(b'\r\n')), 'MIME_INVALID')
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    total = count = 0
    inline, refs = set(), set()
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = part.get_filename()
        if name is not None:
            check(0 < len(name.encode()) <= 255 and name not in ('.','..') and
                  not re.search(r'[/\\:\x00-\x1f\x7f]',name), 'ATTACHMENT_NAME')
            validate_attachment_type(str(part.get('Content-Type','application/octet-stream')),name)
            payload_size = len(part.get_payload(decode=True))
            if part.get('Content-ID') is not None:
                match = re.fullmatch(r'<([A-Za-z0-9_.@+-]{1,200})>',str(part.get('Content-ID')))
                check(EXTENDED and match and payload_size > 0 and
                      part.get_content_maintype() == 'image' and match[1] not in inline,
                      'INLINE_MIME_UNSUPPORTED')
                inline.add(match[1])
            count += 1
            total += payload_size
        else:
            check(part.get_content_type() in ('text/plain', 'text/html'), 'MIME_INVALID')
            check(len(part.get_payload(decode=True)) <= 65536, 'BODY_SIZE')
            if part.get_content_type() == 'text/html':
                html = part.get_content()
                refs.update(re.findall(r'\bcid:([^\s"\'<>);]+)',html,re.I))
                if enabled():
                    check(not DriveLinks(html).files, 'DRIVE_CONFIRMATION_REQUIRED', 409)
        check(not part.defects, 'MIME_INVALID')
    check(count <= 10 and total <= ATTACHMENT_BYTES, 'ATTACHMENT_SIZE')
    check(inline == refs, 'INLINE_MIME_UNSUPPORTED')
    return msg


def declare_legacy_related_type(raw, msg):
    """Supply the MIME root type for older extensions before signing admission."""
    for part in msg.walk():
        boundary = part.get_boundary()
        if (part.get_content_type() != 'multipart/related' or part.get_param('type') is not None
                or not re.fullmatch(r'gsb-[a-f0-9-]{36}', boundary or '')
                or not part.is_multipart() or not part.get_payload()
                or part.get_payload(0).get_content_type() != 'text/html'):
            continue
        line = f'Content-Type: multipart/related; boundary="{boundary}"'.encode()
        raw = raw.replace(line + b'\r\n', line + b'; type="text/html"\r\n', 1)
    return raw


def validate(service, operation, body):
    inbox = service.inbox
    data, raw = unpack(body)
    fields = {'draft_id','sender_account_id','gmail_account_id','to','cc','bcc'}
    check(isinstance(data, dict) and set(data) in (fields, fields | {'reply_context'}), 'REQUEST_INVALID')
    check(all(isinstance(data[key], str) and ID.fullmatch(data[key]) for key in
              ('draft_id','sender_account_id','gmail_account_id')), 'REQUEST_INVALID')
    sender, gmail = data['sender_account_id'], data['gmail_account_id']
    check(any(b['id'] == sender and b['history_account_id'] == gmail
              for b in service.capability_overrides.get('sender_bindings', [])), 'SENDER_NOT_ALLOWED')
    recipients = selected_recipients(data)
    check(sum(len(data[field]) for field in ('to','cc','bcc')) <= 20, 'RECIPIENT_COUNT')
    try:
        msg = inspect_message(raw)
        raw = declare_legacy_related_type(raw, msg)
        check(len(raw) <= MIME_BYTES, 'MIME_SIZE')
        subject = str(msg.get('Subject',''))
        check(len(subject.encode()) <= 998 and all(ord(c) >= 32 and ord(c) != 127 for c in subject), 'SUBJECT_INVALID')
        from phase3.drive_send_trial import SUBJECTS, enabled as drive_trial
        check(not (drive_trial() and subject in SUBJECTS), 'DRIVE_CONFIRMATION_REQUIRED', 409)
        context = {}
        if 'reply_context' in data:
            alias = data['reply_context']
            check(isinstance(alias,str) and alias.startswith('reply-compose-v1.'), 'REPLY_CONTEXT_INVALID')
            _, resolver = service._reply_configuration(service.applied,sender)
            try:
                context = resolver.resolve(alias, {'subject':subject})
            except (ValueError, TypeError, UnicodeError):
                raise ApiError(400, 'REPLY_CONTEXT_INVALID') from None
            check(str(msg.get('In-Reply-To','')) == context['parent_id'] and
                  str(msg.get('References','')).split() == [*context['references'],context['parent_id']], 'REPLY_CONTEXT_INVALID')
        now = int(inbox.clock())
        payload = dict(version=2, job_id=operation, sender_account_id=sender, history_account_id=gmail,
                       created_at=now, expires_at=now+600, to=data['to'], cc=data['cc'], bcc=data['bcc'],
                       thread_id=context.get('thread_id'))
        from phase3.configured_send import policy_for
        config = policy_for(service.applied,sender,recipients)
        verified, wire = prepare_eml(payload,raw,msg,service.key,service.key_id,config,inbox.clock())
    except (Rejected, ValueError, LookupError, UnicodeError):
        raise ApiError(400,'REQUEST_POLICY_REJECTED') from None
    return data, sender, gmail, verified, wire


def submit(service, operation, principal, body):
    inbox = service.inbox
    timing = getattr(service,'timing',nullcontext)
    input_digest = digest(body)
    slot = EmlSlot(inbox)
    outcome = slot.outcome_status(operation, principal.session_tag, input_digest=input_digest)
    if outcome:
        return outcome
    existing = inbox.row(operation)
    if existing:
        check(existing['job_id'] == operation and existing['session_tag'] == principal.session_tag and
              existing['input_digest'] == input_digest, 'OPERATION_CONFLICT', 409)
        return service.status(operation)
    pending = slot.read()
    if pending:
        check(pending['operation_id']==operation, 'SEND_BUSY', 409)
        check(pending['session_tag']==principal.session_tag and pending['input_digest']==input_digest,
              'OPERATION_CONFLICT', 409)
        return slot.receipt(pending)
    with timing('api_eml_validate'):
        check(service.can_submit(), 'SEND_DISABLED_BY_MODE', 409)
        data, sender, gmail, verified, wire = validate(service,operation,body)

    control = getattr(service,'send_control',None)
    with timing('api_intent'):
        epoch = control.admission_epoch(operation,service.applied.to_dict()['revision']) if control else None
    with timing('api_eml_binding'), closing(service.factory()) as settings:
        binding = settings.eml_delivery_binding(operation,sender,send_epoch=epoch)
        check(binding.account_id == sender and binding.gmail_account_id == gmail, 'HISTORY_ACCOUNT')
    binding_data = asdict(binding)
    if epoch is not None:
        binding_data['send_epoch'] = epoch

    from phase3.source_sent import ENABLED
    sent_state = ''
    if ENABLED():
        sent_state = 'PENDING' if service.applied.to_dict()['mail_accounts'][sender].get('sent_copy') == 'source_and_gmail' else 'NOT_REQUIRED'

    metadata = dict(operation_id=operation, job_id=verified.job_id, input_digest=input_digest,
                    request_digest=verified.request_digest, session_tag=principal.session_tag,
                    expires=verified.payload['expires_at'], eml_binding=json.dumps(binding_data),
                    draft_id=data['draft_id'], gmail_account_id=gmail, sent_state=sent_state,
                    mime_checked=True)
    with timing('api_eml_file'), slot.admission():
        outcome = slot.outcome_status(operation, principal.session_tag, input_digest=input_digest)
        if outcome:
            return outcome
        check(not slot.outcome.exists(), 'SEND_BUSY', 409)
        existing = inbox.row(operation)
        if existing:
            check(existing['job_id']==operation and existing['session_tag']==principal.session_tag and
                  existing['input_digest']==input_digest, 'OPERATION_CONFLICT', 409)
            return service.status(operation)
        pending = slot.read()
        if pending and pending['operation_id']==operation:
            check(pending['session_tag']==principal.session_tag and pending['input_digest']==input_digest,
                  'OPERATION_CONFLICT', 409)
            return slot.receipt(pending)
        check(pending is None, 'SEND_BUSY', 409)
        check(not inbox.db.execute("""SELECT 1 FROM operations WHERE state IN ('READY','LEASED')
            OR (state='INGESTED' AND (worker_state IS NULL OR worker_state IN ('PENDING','SENDING')))
            LIMIT 1""").fetchone(), 'SEND_BUSY', 409)
        check(not any(handoff['message']['gmail_account_id'] == gmail and
                      handoff['message']['draft_id'] == data['draft_id']
                      for _, handoff in slot.handoffs()), 'QUERY_EXISTING_OPERATION', 409)
        tables = {row[0] for row in inbox.db.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('closed_retired','closed_drafts')")}
        if 'closed_retired' in tables:
            check(not inbox.db.execute('SELECT 1 FROM closed_retired WHERE operation_id=?',(operation,)).fetchone(),
                  'QUERY_EXISTING_OPERATION',409)
        if 'closed_drafts' in tables:
            check(not inbox.db.execute("""SELECT 1 FROM closed_drafts WHERE gmail_account_id=? AND draft_id=?
                AND stage NOT IN ('NOT_PREPARED','RETRY_RELEASED','ENDED_KEEP','ENDED_DISCARDED')""",
                (gmail,data['draft_id'])).fetchone(), 'QUERY_EXISTING_OPERATION',409)
        check(slot.retained_bytes() + inbox.capacity()['retained_bytes'] + len(wire) <= inbox.max_bytes,
              'INBOX_CAPACITY',503)
        slot.put(metadata,wire,timing=timing)
    return slot.receipt(metadata)


def finish_outcome(slot, outcome, timing, *, defer_history=False):
    from phase3.send_diagnostics import job_issue
    metadata, job = outcome['message'], outcome['job']
    operation = metadata['operation_id']
    if job['state'] == 'SENDING':
        job = dict(state='UNKNOWN', error='RECOVERED_SENDING', smtp_attempts=1)
        slot.save_outcome(metadata, job)
    pending = slot.read()
    if pending:
        check(pending['operation_id'] == operation, 'OPERATION_CONFLICT', 409)
    if slot.released_failure(job, job_issue(job)):
        slot.retain_outcome(slot.failed_outcome_path(operation))
    elif defer_history:
        if pending and job['state'] == 'SMTP_ACCEPTED':
            with timing('eml_history_archive'):
                slot.archive(slot.history_path(operation))
        slot.retain_outcome(slot.handoff_path(operation))
    else:
        try:
            slot.publish_result(metadata, job, canonical=True, timing=timing)
        except Exception as error:
            if not sqlite_busy(error):
                raise
            # The SMTP result is already queryable from the file. Only the
            # handoff is pending, and this attempt will never enter SMTP again.
            return 0
        if pending and job['state'] == 'SMTP_ACCEPTED':
            with timing('eml_history_archive'):
                slot.archive(slot.history_path(operation))
    if pending:
        slot.remove()
    slot.outcome.unlink(missing_ok=True)
    return 1


def project_handoffs(inbox):
    slot = EmlSlot(inbox)
    for path, outcome in slot.handoffs():
        # A producer may have linked the handoff but not yet released its slot.
        active = slot.read_outcome()
        if active and active['message']['operation_id'] == outcome['message']['operation_id']:
            continue
        try:
            slot.publish_result(outcome['message'], outcome['job'], canonical=True)
        except Exception as error:
            if not sqlite_busy(error):
                raise
            return
        path.unlink(missing_ok=True)


def deliver_pending(worker, selected_operation=None):
    """Attempt SMTP once; recover an existing outcome without trying SMTP again."""
    from phase2.smtp import SMTPResult
    from phase3.send_runtime import log_sender_fault
    from phase3.send_timing import span

    slot = EmlSlot(worker.inbox)
    defer_history = getattr(worker, 'smtp_lane', False)
    outcome = slot.read_outcome()
    if outcome:
        operation = outcome['message']['operation_id']
        if selected_operation is None or operation == selected_operation:
            return finish_outcome(slot, outcome, lambda stage: worker.timing(operation, stage),
                                  defer_history=defer_history)
        return 0
    read_started = time.perf_counter()
    metadata = slot.read(include_wire=True)
    if metadata is None or (selected_operation is not None and metadata['operation_id'] != selected_operation):
        return 0
    operation = metadata['operation_id']
    timing = lambda stage: worker.timing(operation,stage)
    with span(getattr(worker.boundary.google,'root','/data'),operation,'eml_file_read',started=read_started):
        pass
    previous = worker.store.row(operation)
    canonical = (slot.in_memory and hasattr(worker.store,'eml_row')
                 and (previous is None or worker.store.eml_row(operation) is not None))
    if previous is None and slot.started.exists():
        if canonical:
            previous = dict(state='UNKNOWN',error='RECOVERED_SENDING',smtp_attempts=1)
        else:
            worker.store.finish_reference(operation, metadata['request_digest'], 'UNKNOWN', 'RECOVERED_SENDING')
            previous = worker.store.row(operation)
    if previous is None:
        control = worker.send_control
        with (control.smtp_activity() if control else nullcontext(True)) as available:
            if not available:
                return 0
            result = SMTPResult('FAILED','LOCAL_POLICY')
            entered_smtp = False
            try:
                binding_data = json.loads(metadata['eml_binding'])
                epoch = binding_data.pop('send_epoch', None)
                binding = DeliveryBinding(**binding_data)
                with worker.timing(operation,'eml_worker_settings'), closing(worker.boundary.factory()) as settings:
                    require(not settings.eml_sender_stopped(binding),'EML_SEND_DISCARDED')
                    config = settings.applied('send')
                    config.assert_binding(binding, prepared_settings=settings.snapshot(binding.settings_revision))
                with worker.timing(operation,'eml_worker_permission'):
                    if control:
                        control.authorize(operation,config.to_dict()['revision'],bound_epoch=epoch,
                                          discard_waiting=True,fail_after_restart=True)
                    tags = worker.tags() if callable(worker.tags) else worker.tags
                    require(metadata['session_tag'] in tags and not worker.inbox.revoked(metadata['session_tag']),
                            'SESSION_REVOKED')
                require(not worker.should_stop(),'EML_SEND_INTERRUPTED')
                with worker.timing(operation,'eml_worker_verify'):
                    wire = worker.inbox.wire(metadata)
                    policy = worker.job_policy(config,binding,{**metadata,'authenticated_wire':wire})
                    verify_wire = verify_admitted_eml if metadata.get('mime_checked') is True else verify
                    verified = verify_wire(wire,worker.keys,policy,worker.clock())
                    require(verified.job_id == operation and verified.request_digest == metadata['request_digest'],
                            'EML_SEND_INTERRUPTED')
                account = config.to_dict()['mail_accounts'][binding.account_id]
                with worker.timing(operation,'eml_worker_smtp_setup'):
                    smtp = worker.smtp_port(account,binding.account_id,policy)
                smtp.timing = lambda stage:worker.timing(operation,stage)
                run = getattr(worker,'send_run',None)
                slot.claim(operation)
                if canonical:
                    slot.save_outcome(metadata, dict(state='SENDING', error='', smtp_attempts=1))
                else:
                    worker.store.active_eml[operation] = verified.request_digest
                entered_smtp = True
                with (control.keep_processing_alive(run,worker.should_stop,allow_waiting=True,refresh_now=False)
                      if control and run else nullcontext()), worker.timing(operation,'smtp'):
                    result = smtp.deliver(account['address'],verified.recipients,verified.mime,lambda:None)
            except ProductConfigError as error:
                if str(error) in ('EML_SEND_DISCARDED','EML_SEND_INTERRUPTED'):
                    result = SMTPResult('FAILED',str(error))
            except Exception as error:
                log_sender_fault('eml_smtp',error)
                if entered_smtp:
                    result = SMTPResult('UNKNOWN','SMTP_DATA_UNCERTAIN')
            if canonical:
                previous = dict(state=result.status,error=result.code or '',smtp_attempts=int(entered_smtp))
            elif entered_smtp:
                with worker.timing(operation,'eml_result_record'):
                    worker.store.finish_reference(operation,metadata['request_digest'],result.status,result.code)
            else:
                worker.store.db.execute("""INSERT INTO jobs(job_id,request_digest,state,error)
                    VALUES (?,?,'FAILED',?) ON CONFLICT(job_id) DO NOTHING""",
                    (operation,metadata['request_digest'],result.code))
            if not canonical:
                previous = worker.store.row(operation)
    # Existing worker receipts retain their previous recovery path after upgrade.
    if canonical:
        slot.save_outcome(metadata, previous)
        return finish_outcome(slot, {'message': metadata, 'job': previous}, timing,
                              defer_history=defer_history)
    else:
        slot.publish_result(metadata,previous,timing=timing)
    slot.remove()
    return 1
