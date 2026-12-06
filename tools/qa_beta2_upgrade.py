import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile

repo = Path.cwd()
fixtures = repo.parent.parent/'tests'
project = 'gmb-beta2-upgrade-qa-'+str(os.getpid())
inventory = {}
for line in (repo/'DOCKER-HUB-INVENTORY.md').read_text().splitlines():
    fields = [field.strip() for field in line.split('|')]
    if len(fields)>4 and fields[1].startswith('2.0.0-beta.1'):
        inventory[fields[1]] = fields[2]

def run(*args, **kw):
    return subprocess.run(args,check=True,**kw)

def wait(action):
    for _ in range(60):
        try:
            return action()
        except Exception:
            time.sleep(2)
    return action()

with tempfile.TemporaryDirectory() as directory:
    temp=Path(directory)
    package=temp/'compose.json'
    setup_url='http://172.30.246.2:8080'
    command=('docker','compose','-p',project,'-f',str(package))
    def c(*args,**kw):
        return run(*command,*args,**kw)
    def compose(beta2):
        cfg=json.loads((repo/'v2/server/compose.hub.json').read_text())
        setup=cfg['networks']['setup']
        setup['ipam']['config'][0]['subnet']='172.30.246.0/24'
        cfg['networks']['authorization']['internal']=True
        for name, service in cfg['services'].items():
            if 'ipv4_address' in service['networks']['setup']:
                net=service['networks']['setup']
                net['ipv4_address']=net['ipv4_address'].replace('.250.','.246.')
            for k,v in service.get('environment',{}).items():
                service['environment'][k]=v.replace('.250.','.246.')
            service['image']=(f'gmb-v2-ci/{name}:amd64' if beta2 else
                              'sosboy/gmail-bridge@'+inventory[service['image'].split(':')[1].replace('beta.2','beta.1')])
            service.update(pull_policy='never',restart='no')
        gateway=cfg['services']['gateway']
        del gateway['ports']
        gateway['entrypoint']=['/bin/sh','-c',
            'sed s/172.30.250/172.30.246/g /etc/caddy/initial.json >/tmp/caddy.json; exec caddy run --config /tmp/caddy.json']
        api=cfg['services']['api']
        api['environment'].update(BRIDGE_INSTALLER_API_IP='172.30.246.3',
                                  BRIDGE_INSTALLER_GATEWAY_IP='172.30.246.2',
                                  BRIDGE_LOCAL_LOGIN_NETWORKS='172.30.246.0/24')
        for name in ('api','receiver'):
            cfg['services'][name]['volumes'].append(f'{fixtures}:/qa/tests:ro')
        cfg['services']['receiver']['volumes'].append(f'{repo.parent.parent}/vendor/gmail_bridge_v1/config.example.ini:/app/vendor/gmail_bridge_v1/config.example.ini:ro')
        package.write_text(json.dumps(cfg))
    def fixture(mode, *, role='api', oneoff=False):
        prefix=('run','--rm','--no-deps','-T','--entrypoint','python',role) if oneoff else ('exec','-T',role,'python')
        data=(repo/'tools/qa_beta2_fixture.py').read_text()
        return c(*prefix,'-c','import sys; sys.path[:0]=["/qa","/app"]; '+data,mode,
                 text=True,stdout=subprocess.PIPE).stdout.strip()
    def grab(*args):
        return c(*args,text=True,stdout=subprocess.PIPE).stdout.strip()
    def jwks():
        return grab('exec','-T','pocket-id','wget','-q','-O','-','http://127.0.0.1:1411/.well-known/jwks.json')
    extension_zip=repo.parent/'gmb-beta-live-20261203/gmail-bridge2-extension-v0.4.39.zip'
    with ZipFile(extension_zip) as archive:
        archive.extractall(temp/'extension')
    manifest=next((temp/'extension').rglob('manifest.json'))
    shutil_path=repo/'tools/qa_beta2_extension.mjs'
    (temp/shutil_path.name).write_bytes(shutil_path.read_bytes())
    def extension(mode):
        return run('docker','run','--rm','--network',project+'_setup','-v',f'{temp}:/qa',
                   'node:24-bookworm-slim','node','/qa/qa_beta2_extension.mjs',mode,
                   '/qa/'+manifest.relative_to(temp).as_posix())
    def enroll_pocket():
        code="""from phase3.installer_ports import PocketBackend
import json
body=json.dumps(dict(username='upgrade-review', firstName='Upgrade', lastName='QA',
                     email='upgrade-review@example.invalid')).encode()
status,headers,raw=PocketBackend().raw('POST','/api/signup/setup',body,origin='https://bridge.test')
assert status in (200,201), (status,raw)
record=json.loads(raw)
assert record['username']=='upgrade-review' and record['isAdmin']
print(record['id'])
"""
        return grab('exec','-T','api','python','-c',code)
    def pocket_user():
        code="""import sqlite3
from pathlib import Path
files=[p for p in Path('/qa-pocket').glob('**/*') if p.is_file() and p.suffix in ('.db','.sqlite','.sqlite3')]
assert len(files)==1,[p.name for p in files]
with sqlite3.connect(files[0].as_uri()+'?mode=ro',uri=True) as db:
    print(db.execute('SELECT id FROM users WHERE username=? AND is_admin=1',('upgrade-review',)).fetchone()[0])
"""
        return run('docker','run','--rm','--network','none','--user','10001:10001',
                   '-v',project+'_identity-data:/qa-pocket:ro','--entrypoint','python',
                   'gmb-v2-ci/api:amd64','-c',code,text=True,stdout=subprocess.PIPE).stdout.strip()
    def wait_api():
        def check():
            c('exec','-T','api','test','-f','/data/install/installation/installation.sqlite',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        wait(check)
    try:
        compose(False)
        c('up','-d','--no-build','gateway','pocket-id','api')
        wait_api()
        print(fixture('seed',role='receiver',oneoff=True),flush=True)
        c('exec','-T','api','sh','-c','echo https://bridge.test >/run/setup/pocket-origin')
        before=json.loads(fixture('snapshot'))
        before_key=json.loads(wait(jwks))
        pocket_id=enroll_pocket()
        assert pocket_id==pocket_user()
        extension('before')
        c('down')
        compose(True)
        c('up','-d','--no-build','gateway','pocket-id','api','sender')
        wait_api()
        after=json.loads(fixture('snapshot'))
        assert before==after
        assert before_key==json.loads(wait(jwks)) and before_key['keys']
        print('PASS installation ID, encrypted OAuth data, external mail settings, received messages, UIDVALIDITY and Pocket ID signing keys unchanged',flush=True)
        assert pocket_id==pocket_user()
        print('PASS Pocket ID test administrator and identical signing keys',flush=True)
        extension('after')
        print(fixture('dedup',role='receiver',oneoff=True),flush=True)
        c('up','-d','--no-build','receiver')
        print('PASS upgrade complete on original named volumes',flush=True)
    finally:
        if package.exists():
            c('down','--volumes')
