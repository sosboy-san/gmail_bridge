"""Open Google in the default browser and return its one-time code to GMB."""
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

SETUP = None
PORT = 18747
CALLBACK = '/oauth/google/callback'


def main():
    if SETUP is None:
        raise SystemExit('GMBの初期設定画面からこのファイルをダウンロードしてください。')
    origin, authorization_url = SETUP
    request = urlsplit(authorization_url)
    if request.scheme!='https' or request.netloc!='accounts.google.com':
        raise SystemExit('Googleの認可先を確認できません。')
    state = parse_qs(request.query)['state'][0]
    done = False

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            nonlocal done
            try:
                url = urlsplit(self.path)
                args = parse_qs(url.query, strict_parsing=True, max_num_fields=8)
                returned = args.get('state', [])
                key = 'error' if 'error' in args else 'code'
                valid = (not done and self.headers.get('Host')==f'127.0.0.1:{PORT}' and
                         len(self.path)<=16384 and url.path==CALLBACK and len(returned)==1 and
                         hmac.compare_digest(returned[0],state) and len(args.get(key,[]))==1)
            except ValueError:
                valid = False
            if not valid:
                self.send_error(400, 'Invalid Google response')
                return
            done = True
            fragment = urlencode({'state':returned[0],key:args[key][0]})
            self.send_response(303)
            self.send_header('Location', origin + '/setup/#desktop=' + fragment)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Length', '0')
            self.end_headers()

    try:
        with HTTPServer(('127.0.0.1', PORT), Callback) as server:
            server.timeout = 1
            if not webbrowser.open(authorization_url):
                raise SystemExit('既定のブラウザーを開けませんでした。')
            deadline = time.monotonic() + 540
            while not done and time.monotonic() < deadline:
                server.handle_request()
    except OSError:
        raise SystemExit('認可ツールをすでに開いている場合は閉じ、もう一度実行してください。') from None
    if not done:
        raise SystemExit('認可の待ち時間を過ぎました。GMBからもう一度ダウンロードしてください。')


if __name__ == '__main__':
    main()
