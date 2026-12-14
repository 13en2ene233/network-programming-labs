def coverage_gate(coverage, previous_coverage=None):
    if coverage['raw_records']<=0 or coverage['cleaning_processed']!=coverage['acb22a_present'] or coverage['safe_nonempty']<=0:
        return False
    if coverage['safe_nonempty']>coverage['acb22a_input_nonempty']: return False
    if previous_coverage and coverage['safe_nonempty']/coverage['raw_records'] < previous_coverage['safe_nonempty']/previous_coverage['raw_records']-0.2:
        return False # A >20 percentage point drop requires review, not an assertion of bad data.
    return True
