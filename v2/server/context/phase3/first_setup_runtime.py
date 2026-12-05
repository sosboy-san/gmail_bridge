"""Local first-setup server; does not import the operational API or Workers.

Production wiring must supply pinned environment check adapters, a fenced
Pocket proxy, and the normal application guarded by the existing host permit.
This local runner intentionally leaves those ports unconnected.
"""
import argparse
from pathlib import Path

from phase3.first_setup import Installation, SetupCoordinator
from phase3.first_setup_web import FirstSetupApplication


def application(root, *, checks=None, **kwargs):
    # Never initialize implicitly on a missing/renamed volume.
    return FirstSetupApplication(SetupCoordinator(Installation(root), checks), **kwargs)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',required=True)
    parser.add_argument('--initialize',action='store_true')
    parser.add_argument('--serve-local',action='store_true')
    parser.add_argument('--port',type=int,default=8123)
    args=parser.parse_args(argv)
    if args.initialize:
        Installation.initialize(args.state)
        print('SETUP_LOCAL_INITIALIZED_PASSWORD_IN_PRIVATE_FILE')
    if not args.serve_local:return 0
    from waitress import serve
    app=application(args.state,lan_host='127.0.0.1:'+str(args.port),
                    lan_networks=['127.0.0.0/8'])
    # Loopback only. No forwarded-header trust or public bind in the preview.
    print('SETUP_LOCAL_ONLY_NO_MAIL_NO_EXTERNAL_CONNECTION',flush=True)
    serve(app,host='127.0.0.1',port=args.port,clear_untrusted_proxy_headers=True,
          max_request_body_size=65536,threads=4)
    return 0


if __name__=='__main__':raise SystemExit(main())
