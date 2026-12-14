"""Merge observed values without clearing known descriptions or changing evidence on replay."""
import hashlib
import json
from backend.services.descriptions import clean_description

DESCRIPTION_KEYS = ('description', 'description_source', 'description_status', 'description_raw_record_id')

def merge_candidate(candidate, prior=None):
    data = {k:v for k,v in candidate.items() if k != 'skills'}
    ranks={'missing':0,'unverified':0,'partial':1,'complete':2}
    improves=prior and ranks.get(data.get('description_status'),0)>ranks.get(prior.description_status,0)
    lower_rank=prior and prior.description and ranks.get(data.get('description_status'),0)<ranks.get(prior.description_status,0)
    shorter_prefix=prior and prior.description and data.get('description') and len(data['description'])<len(prior.description) and prior.description.startswith(data['description'].rstrip('.…'))
    privacy_only=bool(prior and prior.description and data.get('description')!=prior.description and clean_description(prior.description)['text']==data.get('description'))
    keep_missing=not data.get('description') and (bool(prior and prior.description) or data.get('description_status')!='pending_review')
    same_description=data.get('description') == (prior.description if prior else None) and not improves and data.get('description_status')!='pending_review'
    if prior and not privacy_only and (keep_missing or lower_rank or shorter_prefix or same_description):
        for key in DESCRIPTION_KEYS:
            data[key] = getattr(prior, key)
    if privacy_only:
        data['description_status']=prior.description_status
    # Evidence IDs are observations, not business field changes.
    observed = {k:v for k,v in data.items() if k not in ('raw_record_id', 'description_raw_record_id')}
    changed = [k for k,v in observed.items() if prior is None or getattr(prior,k) != v]
    digest = hashlib.sha256(json.dumps(observed, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    return data, changed, digest
