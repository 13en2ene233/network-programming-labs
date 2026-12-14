"""Compact replay detection: O(records) ingestion, no historical HTML retention."""
from backend.services.mohrss_adapter import digest,job_id

class PageHistory:
    def __init__(self):
        self.content_pages={};self.id_pages={};self.seen_ids=set()
        self.raw_count=0;self.duplicate_ids=0;self.consecutive_empty=0

    def inspect(self,rows):
        ids=[job_id(r) for r in rows];present=[x for x in ids if x];unique=set(present)
        prior=self.id_pages.get(digest(sorted(unique))) if unique else None
        content_prior=self.content_pages.get(digest(rows))
        repeated=prior if prior is not None else content_prior
        metrics=dict(within_page_duplicate_ids=len(present)-len(unique),
            cross_page_duplicate_ids=sum(x in self.seen_ids for x in present),
            cross_page_duplicate_ratio=len(unique & self.seen_ids)/len(unique) if unique else 0,
            empty_ids=ids.count(''),empty_titles=sum(not str(r.get('aca112') or '').strip() for r in rows),
            empty_companies=sum(not str(r.get('aab004') or '').strip() for r in rows),
            content_hash=digest(rows),id_set_hash=digest(sorted(unique)),
            repeated_from_page=repeated,suspected_first_page_fallback=repeated==1,
            consecutive_empty_pages=self.consecutive_empty+1 if not rows else 0)
        reason=('empty_page' if not rows else 'page_size_exceeded' if len(rows)>20 else
                'repeated_page_stop' if repeated is not None else None)
        # Partial overlap is measured, not treated as an automatic ban.
        return metrics,reason

    def add(self,page,rows):
        ids=[job_id(r) for r in rows if job_id(r)];unique=set(ids)
        self.duplicate_ids+=len(ids)-len(unique-self.seen_ids)
        self.seen_ids.update(unique);self.raw_count+=len(rows)
        self.content_pages[digest(rows)]=page
        if unique: self.id_pages[digest(sorted(unique))]=page
        self.consecutive_empty=self.consecutive_empty+1 if not rows else 0
