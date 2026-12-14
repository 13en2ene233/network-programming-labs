from collections import Counter

# Coverage limitations are not malformed recruitment data. "unconfirmed"
# deliberately does not assert that the source definitely lacks the field.
CATEGORY_TYPES = {
    'missing': ('missing','missing_or_invalid'),
    'invalid': ('invalid_range','outlier','invalid_date','invalid_format','invalid_type','invalid_length'),
    'unknown_code': ('unknown_code',),
    'normalization': ('unresolved_region',),
    'source_limitation': ('unconfirmed','source_not_provided'),
    'snapshot_omission': ('missing_from_snapshot',),
    'duplicate': ('duplicate',),
    'privacy': ('privacy_pending_review',),
}
LIMITATION_TYPES = CATEGORY_TYPES['source_limitation'] + CATEGORY_TYPES['snapshot_omission']


def summarize(raw_count, cleaned, issues):
    kinds = Counter(i['issue_type'] for i in issues)
    return dict(raw_records=raw_count, cleaned_records=len(cleaned),
        missing_records=len({i['raw_record_id'] for i in issues if i['issue_type']=='missing'}),
        quality_event_count=sum(i['issue_type'] not in LIMITATION_TYPES and i.get('severity')!='info' for i in issues),
        affected_records=len({i['raw_record_id'] for i in issues if i['issue_type'] not in LIMITATION_TYPES and i.get('severity')!='info'}),
        source_limitation_events=sum(i['issue_type'] in CATEGORY_TYPES['source_limitation'] for i in issues),
        snapshot_omission_events=sum(i['issue_type'] in CATEGORY_TYPES['snapshot_omission'] for i in issues),
        limitation_affected_records=len({i['raw_record_id'] for i in issues if i['issue_type'] in LIMITATION_TYPES}),
        total_event_count=len(issues),
        duplicate_records=kinds['duplicate'],
        abnormal_records=len({i['raw_record_id'] for i in issues if i['issue_type'] in
                             ('unknown_code','unresolved_region','invalid_range','outlier','invalid_date','invalid_format','invalid_type','invalid_length')}),
        rejected_records=len({i['raw_record_id'] for i in issues if i['action']=='reject'}),
        issue_counts=dict(kinds))
