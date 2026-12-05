"""A single encrypted temporary EML shared by the API and SMTP worker."""
from contextlib import ExitStack, contextmanager, nullcontext, suppress
import errno
import json
import os
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile

from phase3.errors import ApiError, check
from phase3.inbox import identifier
from phase3.v1_receiver import file_lock


def is_tmpfs(path):
    mounts = Path('/proc/self/mountinfo').read_text(encoding='utf-8')
    return any(line.split()[4] == str(path) and line.partition(' - ')[2].startswith('tmpfs ')
               for line in mounts.splitlines())


def sync_directory(path):
    if os.name != 'posix':
        return
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class EmlSlot:
    def __init__(self, inbox):
        self.inbox = inbox
        self.path = self.pending_path(inbox.folder)
        self.started = self.path.with_suffix('.started')
        self.in_memory = self.path.parent != inbox.folder
        self.outcome = inbox.folder / 'eml-outcome.sealed'

    @staticmethod
    def pending_path(folder):
        ram = os.environ.get('BRIDGE_EML_RAM_DIR')
        return (Path(ram) if ram else folder) / 'eml.pending'

    @contextmanager
    def admission(self):
        with ExitStack() as stack:
            try:
                stack.enter_context(file_lock(self.path.with_suffix('.lock')))
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN):
                    raise ApiError(409, 'SEND_BUSY') from None
                raise
            yield

    def history_path(self, operation):
        return self.inbox.folder / ('eml-history-' + identifier(operation) + '.sealed')

    def retained_bytes(self):
        size = 0
        for path in self.inbox.folder.glob('eml-history-*.sealed'):
            with suppress(FileNotFoundError):
                size += path.stat().st_size
        return size

    def read(self, *, include_wire=False, path=None):
        try:
            with (path or self.path).open('rb') as stream:
                length = int.from_bytes(stream.read(4), 'big')
                check(28 <= length <= 8192, 'REQUEST_UNAVAILABLE', 409)
                sealed = stream.read(length)
                metadata = json.loads(self.inbox.aes.decrypt(sealed[:12], sealed[12:], b'GMB EML slot v1'))
                if include_wire:
                    metadata['ciphertext'] = stream.read()
                return metadata
        except FileNotFoundError:
            return None

    def put(self, metadata, wire, *, timing=nullcontext):
        check(not (self.in_memory and (self.inbox.folder / 'eml.pending').exists()), 'SEND_BUSY', 409)
        if self.in_memory:
            check(is_tmpfs(self.path.parent), 'REQUEST_UNAVAILABLE', 503)
        with timing('api_eml_seal'):
            nonce = os.urandom(12)
            header = nonce + self.inbox.aes.encrypt(nonce, json.dumps(metadata).encode(), b'GMB EML slot v1')
            nonce = os.urandom(12)
            encrypted = nonce + self.inbox.aes.encrypt(nonce, wire, self.inbox.aad(metadata))
        with NamedTemporaryFile(dir=self.path.parent, prefix='eml-', suffix='.tmp', delete=False) as stream:
            temporary = stream.name
            try:
                with timing('api_eml_write'):
                    stream.write(len(header).to_bytes(4, 'big'))
                    stream.write(header)
                    stream.write(encrypted)
                    stream.flush()
                if not self.in_memory:
                    with timing('api_eml_sync'):
                        os.fsync(stream.fileno())
                with timing('api_eml_publish'):
                    stream.close()
                    os.replace(temporary, self.path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)

    def remove(self):
        self.started.unlink(missing_ok=True)
        self.path.unlink(missing_ok=True)

    def claim(self, operation):
        """Keep a claim across a worker restart while the memory volume stays mounted."""
        if self.in_memory:
            with self.started.open('x', encoding='ascii') as claim:
                claim.write(operation)

    def failed_outcome_path(self, operation):
        return self.inbox.folder / ('eml-failed-' + identifier(operation) + '.sealed')

    def handoff_path(self, operation):
        return self.inbox.folder / ('eml-handoff-' + identifier(operation) + '.sealed')

    def handoffs(self):
        for path in self.inbox.folder.glob('eml-handoff-*.sealed'):
            outcome = self.read_outcome(path)
            if outcome:
                yield path, outcome

    def read_outcome(self, path=None):
        try:
            sealed = (path or self.outcome).read_bytes()
        except FileNotFoundError:
            return None
        return json.loads(self.inbox.aes.decrypt(sealed[:12], sealed[12:], b'GMB EML outcome v1'))

    def save_outcome(self, metadata, job):
        # Do not retain the message here. The sealed EML has its own lifetime.
        nonce = os.urandom(12)
        header = {key: value for key, value in metadata.items() if key != 'ciphertext'}
        value = json.dumps({'message': header, 'job': job}).encode()
        sealed = nonce + self.inbox.aes.encrypt(nonce, value, b'GMB EML outcome v1')
        with NamedTemporaryFile(dir=self.outcome.parent, prefix='eml-outcome-', delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(sealed)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, self.outcome)
                sync_directory(self.outcome.parent)
            finally:
                temporary.unlink(missing_ok=True)

    def outcome_status(self, operation, session_tag, *, input_digest=None):
        from phase3.send_diagnostics import job_issue
        outcome = self.read_outcome()
        if not outcome or outcome['message']['operation_id'] != operation:
            outcome = (self.read_outcome(self.failed_outcome_path(operation))
                       or self.read_outcome(self.handoff_path(operation)))
        if not outcome:
            return None
        metadata, job = outcome['message'], outcome['job']
        check(metadata['operation_id'] == operation and metadata['session_tag'] == session_tag
              and (input_digest is None or metadata['input_digest'] == input_digest),
              'OPERATION_CONFLICT', 409)
        issue = job_issue(job) or ''
        result = {**self.receipt(metadata), 'state': job['state'], 'delivery_issue': issue}
        if self.released_failure(job, issue):
            result.update(source_state='RETRY_RELEASED', retry_safe=True)
            if issue == 'REQUEST_DISCARDED':
                result.update(state='CANCELLED', retry_safe=False)
        return result

    @staticmethod
    def released_failure(job, issue):
        from phase3.closed_drafts import RETRY_ISSUES
        return job['state'] == 'FAILED' and issue in (RETRY_ISSUES | {'REQUEST_DISCARDED', 'REQUEST_INTERRUPTED'})

    def retain_outcome(self, path):
        try:
            os.link(self.outcome, path)
        except FileExistsError:
            check(self.outcome.samefile(path), 'OPERATION_CONFLICT', 409)
        sync_directory(path.parent)

    def archive(self, history):
        if self.in_memory:
            if not history.exists():
                with NamedTemporaryFile(dir=history.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                    try:
                        with self.path.open('rb') as source:
                            shutil.copyfileobj(source, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                        stream.close()
                        os.replace(temporary, history)
                    finally:
                        temporary.unlink(missing_ok=True)
            sync_directory(history.parent)
        else:
            try:
                os.link(self.path, history)
            except FileExistsError:
                if not history.samefile(self.path):
                    raise

    def publish_result(self, metadata, job, *, canonical=False, timing=nullcontext):
        from phase3.closed_drafts import RETRY_ISSUES, source_table
        from phase3.send_diagnostics import job_issue
        from phase3.source_sent import mark, table

        inbox = self.inbox
        source_table(inbox)
        if metadata['sent_state']:
            table(inbox)
        operation = metadata['operation_id']
        state, issue = job['state'], job_issue(job) or ''
        archived = state == 'SMTP_ACCEPTED'
        if archived and not canonical and not inbox.row(operation):
            with timing('eml_history_archive'):
                self.archive(self.history_path(operation))
        with timing('eml_result_publish'),inbox.transaction():
            if inbox.row(operation):
                return
            inbox.db.execute("""INSERT INTO operations(operation_id,job_id,input_digest,request_digest,
                session_tag,expires,ciphertext,state,worker_state,smtp_attempts,worker_updated,updated,eml_binding,disposition,eml_result_error)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                operation, metadata['job_id'], metadata['input_digest'], metadata['request_digest'],
                metadata['session_tag'], metadata['expires'], b'',
                'CANCELLED' if issue == 'REQUEST_DISCARDED' else 'INGESTED', state, job['smtp_attempts'],
                int(inbox.clock()), int(inbox.clock()), metadata['eml_binding'], 'eml_file' if archived else None,
                job['error'] if canonical else None))
            inbox.db.execute("""INSERT INTO closed_drafts(operation_id,draft_id,gmail_account_id,message_id,
                raw_sha256,stage,issue,retry_safe) VALUES (?,?,?,'','','BOUND',?,?)""",
                (operation, metadata['draft_id'], metadata['gmail_account_id'], issue,
                 int(state == 'FAILED' and issue in RETRY_ISSUES)))
            if metadata['sent_state']:
                mark(inbox,operation,metadata['sent_state'])

    @staticmethod
    def receipt(metadata, *, sending=False):
        return {
            'operation_id': metadata['operation_id'], 'job_id': metadata['job_id'],
            'revision': 1, 'digest': metadata['request_digest'],
            'state': 'SENDING' if sending else 'ACCEPTED', 'source_state': 'BOUND',
            'retry_generation': 0,
        }
