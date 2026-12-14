"""Arbeitnow 官方公开 API：有界第一页快照，ETL 时才转换原始记录。"""
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser

ENDPOINT = 'https://www.arbeitnow.com/api/job-board-api'


def is_arbeitnow(endpoint):
    return endpoint == ENDPOINT


def source_job_id(row):
    slug = row.get('slug')
    return 'arbeitnow_' + hashlib.sha256(slug.encode()).hexdigest() if isinstance(slug, str) and slug else None


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def map_record(row):
    parser = PlainText()
    parser.feed(str(row.get('description') or ''))
    try:
        published = datetime.fromtimestamp(int(row['created_at']), timezone.utc).date().isoformat()
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        published = None
    # tags 是岗位分类，不冒充技术技能；原始 tags 与 URL 保留在 raw_json 中。
    return dict(job_id=source_job_id(row), title=row.get('title'),
                company=row.get('company_name'), city=row.get('location'),
                description='\n'.join(parser.parts), publish_date=published,
                salary=None, education=None, experience=None, skills=None,
                source='arbeitnow')
