"""One explicitly authorized Stage3B2 run; no generic network enable switch."""
import json
from datetime import datetime, timezone
from backend.config import ROOT

PERMIT_PATH = ROOT/'logs/mohrss-stage3b2/authorization.json'

def check_scope(run_id, page=None):
    if not PERMIT_PATH.is_file(): raise ValueError('未授权真实采集批次')
    permit=json.loads(PERMIT_PATH.read_text(encoding='utf-8'))
    if not permit.get('active') or permit.get('run_id')!=run_id:
        raise ValueError('本轮真实采集许可未启用或批次不匹配')
    if datetime.now(timezone.utc)>=datetime.fromisoformat(permit['expires_at']):
        raise ValueError('本轮真实采集许可已到期')
    if permit.get('max_pages')!=500 or permit.get('detail_http_cap')!=6:
        raise ValueError('采集范围与本轮授权不一致')
    ceiling=permit.get('stage_ceiling')
    if ceiling not in (20,100,500): raise ValueError('阶段上限无效')
    if page is not None and not 1<=page<=min(500,ceiling): raise ValueError('超出本轮阶段页数上限')
    return permit
