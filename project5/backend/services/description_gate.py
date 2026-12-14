"""Isolate a risky optional description without discarding safe job fields."""
from copy import deepcopy
from backend.services.privacy import unsafe


def isolate_descriptions(rows):
    result=deepcopy(rows)
    for row in result:
        if not isinstance(row,dict):raise ValueError('invalid_record_shape')
        for key in ('aca112','aab004','aab302','area_','aca111_'):
            value=row.get(key)
            if isinstance(value,(dict,list)) or (isinstance(value,str) and unsafe(value)):
                raise ValueError('unsafe_basic_fields')
        if row.get('_privacy_withheld') or unsafe(row.get('acb22a')):
            row['acb22a']=None
            row['_privacy_withheld']=True
            row['_description']={**(row.get('_description') or {}),'source':'list','status':'pending_review'}
    return result
