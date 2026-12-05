"""Initial discovery policy; no DB or network operations."""
from datetime import datetime
import json
import re

from phase3.product_config import require

FIXED_POLICIES=('all','from_now','v1_continue')

def validate_policy(value):
    if isinstance(value,str):
        require(value in FIXED_POLICIES,'RECEIVE_INIT_POLICY_REQUIRED')
        return {'mode':value}
    require(isinstance(value,dict),'RECEIVE_INIT_POLICY_REQUIRED')
    if value.get('mode') in FIXED_POLICIES:
        require(set(value)=={'mode'},'RECEIVE_INIT_POLICY_REQUIRED')
        return dict(value)
    if value.get('mode')=='since':
        require(set(value)=={'mode','date'} and isinstance(value['date'],str)
                and re.fullmatch(r'\d{4}-\d{2}-\d{2}',value['date']),'RECEIVE_INIT_POLICY_REQUIRED')
        try:datetime.strptime(value['date'],'%Y-%m-%d')
        except ValueError:require(False,'RECEIVE_INIT_POLICY_REQUIRED')
    else:
        require(set(value)=={'mode','count'} and value['mode']=='latest'
                and type(value['count']) is int and 1<=value['count']<=1000000,'RECEIVE_INIT_POLICY_REQUIRED')
    return dict(value)


def encode_policy(value):
    policy=validate_policy(value)
    return policy['mode'] if policy['mode'] in FIXED_POLICIES else json.dumps(policy,sort_keys=True,separators=(',',':'))


def decode_policy(value):
    if value in FIXED_POLICIES:return value
    policy=json.loads(value)
    validate_policy(policy)
    return policy


def ignored_initial_uids(imap, policy):
    policy=validate_policy(policy)
    require(policy['mode']!='v1_continue','V1_STATE_COPY_REQUIRED')
    all_uids=imap.search_all_uids()
    require(all(type(u) is int and u>0 for u in all_uids),'RECEIVE_UID_INVALID')
    snapshot=set(all_uids)
    if policy['mode']=='all':return ()
    if policy['mode']=='from_now':return tuple(sorted(snapshot))
    if policy['mode']=='latest':
        selected=set(sorted(snapshot)[-policy['count']:])
    else:
        found=imap.search_since(datetime.strptime(policy['date'],'%Y-%m-%d'))
        require(all(type(u) is int and u>0 for u in found),'RECEIVE_UID_INVALID')
        selected=snapshot.intersection(found)
    # Persist excluded historical UIDs so later normal polling cannot import them.
    # UIDs arriving after this snapshot remain eligible as new mail.
    return tuple(sorted(snapshot-selected))
