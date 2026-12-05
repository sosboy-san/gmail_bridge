"""Per-file Drive checks for a message's pre-send confirmation."""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from phase3.errors import ApiError, check
from phase3.gmail_registration import NoRedirect


FIELDS = ('id,name,isAppAuthorized,resourceKey,capabilities(canShare),'
          'linkShareMetadata(securityUpdateEligible,securityUpdateEnabled)')
LEVELS = frozenset(('reader', 'commenter', 'writer'))
FILE_ID = re.compile(r'[A-Za-z0-9_-]{1,160}\Z')
PERMISSION_FIELDS = 'nextPageToken,permissions(type,role,emailAddress,deleted,expirationTime)'


class DriveSend:
    def __init__(self, load_token, *, opener=None, whole_drive=False):
        self.load_token = load_token
        self.opener = opener or build_opener(NoRedirect())
        self.whole_drive = whole_drive

    def _request(self, method, path, query, body=None):
        headers = {'Authorization': 'Bearer ' + self.load_token()}
        data = None
        if body is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(body).encode()
        url = 'https://www.googleapis.com/drive/v3/' + path + '?' + urlencode(query)
        try:
            with self.opener.open(Request(url, data, headers, method=method), timeout=10) as response:
                data = response.read(262145)
                check(len(data) <= 262144, 'DRIVE_RESULT_UNCONFIRMED', 503)
                return json.loads(data) if data else {}
        except HTTPError as exc:
            with exc:
                if exc.code == 404:
                    raise ApiError(404, 'DRIVE_FILE_UNAVAILABLE') from None
                if exc.code == 403:
                    try:
                        error = json.loads(exc.read(8193)).get('error', {})
                    except ValueError:
                        raise ApiError(503, 'DRIVE_RESULT_UNCONFIRMED') from None
                    reasons = {item.get('reason') for item in error.get('errors', [])}
                    if 'appNotAuthorizedToFile' in reasons:
                        raise ApiError(403, 'DRIVE_FILE_AUTHORIZATION_REQUIRED') from None
                    if reasons & {'insufficientFilePermissions', 'domainPolicy', 'cannotShareAcrossDomains'}:
                        raise ApiError(403, 'DRIVE_SHARING_REJECTED') from None
            raise ApiError(503, 'DRIVE_RESULT_UNCONFIRMED') from None
        except (URLError, TimeoutError, ValueError):
            raise ApiError(503, 'DRIVE_RESULT_UNCONFIRMED') from None

    def inspect(self, file_id, recipients, *, resource_key=None):
        check(isinstance(file_id, str) and FILE_ID.fullmatch(file_id), 'DRIVE_FILE_ID_INVALID')
        path = 'files/' + file_id
        try:
            file = self._request('GET', path, {'fields': FIELDS, 'supportsAllDrives': 'true'})
        except ApiError as exc:
            if exc.code in ('DRIVE_FILE_UNAVAILABLE', 'DRIVE_FILE_AUTHORIZATION_REQUIRED'):
                return {'file_id': file_id, 'state': 'file_access_required', 'can_share': False}
            raise
        check(file.get('id') == file_id, 'DRIVE_RESULT_UNCONFIRMED', 503)
        if not self.whole_drive and file.get('isAppAuthorized') is not True:
            return {'file_id': file_id, 'state': 'file_access_required', 'can_share': False}

        can_share = file.get('capabilities', {}).get('canShare') is True
        query = {'fields': PERMISSION_FIELDS, 'supportsAllDrives': 'true', 'pageSize': 100}
        confirmed = set()
        link_role = None
        matching_key = bool(resource_key and file.get('resourceKey') == resource_key)
        security = file.get('linkShareMetadata', {})
        requires_key = security.get('securityUpdateEligible') is True and security.get('securityUpdateEnabled') is True
        link_opens = not requires_key or matching_key
        for _ in range(20):
            try:
                page = self._request('GET', path + '/permissions', query)
            except ApiError as exc:
                if not can_share and exc.code == 'DRIVE_SHARING_REJECTED':
                    break
                raise
            for permission in page.get('permissions', []):
                if permission.get('deleted') or permission.get('expirationTime'):
                    continue
                if permission.get('role') not in LEVELS | {'owner', 'organizer', 'fileOrganizer'}:
                    continue
                if permission.get('type') == 'anyone':
                    link_role = permission['role']
                    if link_opens:
                        confirmed.update(recipients)
                if permission.get('type') == 'user' and isinstance(permission.get('emailAddress'), str):
                    confirmed.add(permission['emailAddress'].casefold())
            if not page.get('nextPageToken') or (link_role and recipients <= confirmed):
                break
            if query.get('pageToken') == page['nextPageToken']:
                raise ApiError(503, 'DRIVE_RESULT_UNCONFIRMED')
            query['pageToken'] = page['nextPageToken']
        else:
            raise ApiError(503, 'DRIVE_RESULT_UNCONFIRMED')
        return {'file_id': file_id, 'name': file.get('name', ''),
                'state': 'verified' if recipients and recipients <= confirmed else 'sharing_unverified',
                'can_share': can_share, 'link_role': link_role, 'link_opens': link_opens,
                'missing_recipients': recipients - confirmed}

    def share_with_recipients(self, file_id, level, recipients, *, resource_key=None):
        check(isinstance(level, str) and level in LEVELS, 'DRIVE_SHARE_LEVEL_INVALID')
        status = self.inspect(file_id, recipients, resource_key=resource_key)
        if status['state'] == 'verified':
            return status
        check(status['can_share'], 'DRIVE_SHARING_REJECTED', 403)
        path = 'files/' + file_id + '/permissions'
        for email in sorted(status['missing_recipients']):
            changed = self._request('POST', path,
                                    {'fields': 'id,type,role,emailAddress', 'supportsAllDrives': 'true',
                                     'sendNotificationEmail': 'false'},
                                    {'type': 'user', 'role': level, 'emailAddress': email})
            check(changed.get('type') == 'user' and changed.get('role') == level
                  and str(changed.get('emailAddress', '')).casefold() == email,
                  'DRIVE_RESULT_UNCONFIRMED', 503)
        verified = self.inspect(file_id, recipients, resource_key=resource_key)
        check(verified['state'] == 'verified', 'DRIVE_RESULT_UNCONFIRMED', 503)
        return verified

    def share_by_link(self, file_id, level, recipients, *, resource_key=None):
        """Call only after the sender confirms the permission for this file."""
        check(isinstance(level, str) and level in LEVELS, 'DRIVE_SHARE_LEVEL_INVALID')
        status = self.inspect(file_id, recipients, resource_key=resource_key)
        if status['state'] == 'verified':
            return status
        check(status['can_share'], 'DRIVE_SHARING_REJECTED', 403)
        check(status['link_opens'], 'DRIVE_COMPLETE_LINK_REQUIRED', 409)
        changed = self._request('POST', 'files/' + file_id + '/permissions',
                                {'fields': 'id,type,role', 'supportsAllDrives': 'true'},
                                {'type': 'anyone', 'role': level, 'allowFileDiscovery': False})
        check(changed.get('type') == 'anyone' and changed.get('role') == level,
              'DRIVE_RESULT_UNCONFIRMED', 503)
        verified = self.inspect(file_id, recipients, resource_key=resource_key)
        check(verified['state'] == 'verified' and verified['link_role'] == level,
              'DRIVE_RESULT_UNCONFIRMED', 503)
        return verified
