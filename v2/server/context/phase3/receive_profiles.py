"""Versioned v1 receiver options in product SQLite; never persist INI secrets."""
from phase3.product_config import require,identifier

OPTIONS={
 'general':{'language'},'imap':{'delete_after_import','delete_delay_days'},
 'gmail':{'fallback_label','force_not_spam'},'drive':{'folder'},
 'notification':{'enabled','provider','server_url','topic','include_sender','include_subject',
                 'include_preview','sender_filter_mode','ttl_minutes','notify_mail','notify_errors'},
}


def default_profile(oauth_ref):
    """Safe new-account defaults; enrollment and receiving remain explicit."""
    identifier(oauth_ref)
    return dict(engine='gmail_bridge_v1_1_1',oauth_ref=oauth_ref,notification_token_ref=None,sender_filters={},
                options={'imap':{'delete_after_import':'false','delete_delay_days':'7'},
                         'notification':{'enabled':'false'}})


def deletion_activations(previous,candidate):
    """Accounts newly enabling deletion; old snapshots are never modified."""
    def enabled(data,account):
        ref=(account.get('receive') or {}).get('profile_ref')
        value=data.get('receive_profiles',{}).get(ref,{}).get('options',{}).get('imap',{}).get('delete_after_import','false')
        return value.lower() in ('true','yes','on','1')
    return tuple(key for key,account in candidate.get('mail_accounts',{}).items()
                 if enabled(candidate,account) and not enabled(previous,previous.get('mail_accounts',{}).get(key,{})))

def validate_profiles(profiles):
    require(isinstance(profiles,dict) and len(profiles)<=64,'RECEIVE_PROFILE_INVALID')
    for key,p in profiles.items():
        identifier(key)
        require(isinstance(p,dict) and set(p)=={'engine','options','oauth_ref','notification_token_ref','sender_filters'},'RECEIVE_PROFILE_INVALID')
        require(p['engine']=='gmail_bridge_v1_1_1','RECEIVE_ENGINE_UNSUPPORTED')
        identifier(p['oauth_ref'])
        if p['notification_token_ref'] is not None:identifier(p['notification_token_ref'])
        require(isinstance(p['options'],dict) and set(p['options'])<=set(OPTIONS),'RECEIVE_PROFILE_INVALID')
        for section,values in p['options'].items():
            require(isinstance(values,dict) and set(values)<=OPTIONS[section],'RECEIVE_PROFILE_INVALID')
            require(all(isinstance(v,str) and len(v)<=4096 and '\0' not in v for v in values.values()),'RECEIVE_PROFILE_INVALID')
            if section=='notification':
                require(all(values.get(k,'true') in ('true','false') for k in ('notify_mail','notify_errors')),'RECEIVE_PROFILE_INVALID')
        filters=p['sender_filters']
        require(isinstance(filters,dict) and set(filters)<={'allowlist','blocklist'},'RECEIVE_FILTER_INVALID')
        for values in filters.values():
            require(isinstance(values,dict) and set(values)<={'addresses','domains'} and
                    all(isinstance(v,str) and len(v)<=16384 for v in values.values()),'RECEIVE_FILTER_INVALID')
