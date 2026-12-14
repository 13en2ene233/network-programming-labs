"""Single bounded MOHRSS list request shared by diagnosis and formal collection."""
import time,hashlib,traceback
from pathlib import Path
import httpx
from backend.models import now
from backend.services.mohrss_adapter import ENDPOINT,parse,restricted,job_id
from backend.services.privacy import unsafe
from backend.services.description_gate import isolate_descriptions

def fetch_page(page,transport=None):
    url=f'{ENDPOINT}?pageNo={page}';start=time.perf_counter();body=b'';rows=[];status=None;metadata={};reason=None
    diagnostic={'phase':'connect_or_headers','response_complete':False,'timeout_seconds':25}
    try:
        with httpx.Client(timeout=25,trust_env=False,follow_redirects=False,transport=transport) as client:
            with client.stream('GET',url) as response:
                status=response.status_code;diagnostic['phase']='read_body'
                for chunk in response.iter_bytes():body+=chunk
                diagnostic['response_complete']=True
        html=body.decode('utf-8',errors='replace')
        if restricted(status,html):reason='access_restriction_stop'
        elif status!=200:reason=f'http_{status}'
        else:
            rows,metadata=parse(html)
            try:
                if int(metadata['pageNo'])!=page or int(metadata['totalpages'])<page or int(metadata['totalcount'])<0:reason='pagination_metadata_mismatch'
            except (KeyError,ValueError,TypeError):reason='pagination_metadata_missing'
            rows=isolate_descriptions(rows)
            diagnostic['withheld_descriptions']=sum(bool(r.get('_privacy_withheld')) for r in rows)
    except (httpx.HTTPError,ValueError) as exc:
        reason='access_restriction_stop' if status in (401,403,429) else type(exc).__name__ if isinstance(exc,httpx.HTTPError) else 'parse_failure'
        if isinstance(exc,ValueError):rows=[]
        diagnostic.update(exception_type=type(exc).__name__,cause_type=type(exc.__cause__).__name__ if exc.__cause__ else None,
            stack=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(exc.__traceback__)])
    return rows,{'page':page,'request_url':url,'requested_at':now().isoformat(),'method':'GET','cookie_sent':False,
        'http_status':status,'elapsed_ms':(time.perf_counter()-start)*1000,'response_size':len(body),
        'response_hash':hashlib.sha256(body).hexdigest() if body else None,'metadata':metadata,'diagnostic':diagnostic,
        'parsed_count':len(rows),'unique_ids':len({job_id(r) for r in rows if job_id(r)}),'failure_reason':reason}


async def fetch_page_async(page,client):
    """Fetch one page with a shared async client; keep the sync diagnostic API intact."""
    url=f'{ENDPOINT}?pageNo={page}';start=time.perf_counter();body=b'';rows=[];status=None;metadata={};reason=None
    diagnostic={'phase':'connect_or_headers','response_complete':False,'timeout_seconds':25}
    try:
        async with client.stream('GET',url) as response:
            status=response.status_code;diagnostic['phase']='read_body'
            async for chunk in response.aiter_bytes():body+=chunk
            diagnostic['response_complete']=True
        html=body.decode('utf-8',errors='replace')
        if restricted(status,html):reason='access_restriction_stop'
        elif status!=200:reason=f'http_{status}'
        else:
            rows,metadata=parse(html)
            try:
                if int(metadata['pageNo'])!=page or int(metadata['totalpages'])<page or int(metadata['totalcount'])<0:reason='pagination_metadata_mismatch'
            except (KeyError,ValueError,TypeError):reason='pagination_metadata_missing'
            rows=isolate_descriptions(rows)
            diagnostic['withheld_descriptions']=sum(bool(r.get('_privacy_withheld')) for r in rows)
    except (httpx.HTTPError,ValueError) as exc:
        reason='access_restriction_stop' if status in (401,403,429) else type(exc).__name__ if isinstance(exc,httpx.HTTPError) else 'parse_failure'
        if isinstance(exc,ValueError):rows=[]
        diagnostic.update(exception_type=type(exc).__name__,cause_type=type(exc.__cause__).__name__ if exc.__cause__ else None,
            stack=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(exc.__traceback__)])
    return rows,{'page':page,'request_url':url,'requested_at':now().isoformat(),'method':'GET','cookie_sent':False,
        'http_status':status,'elapsed_ms':(time.perf_counter()-start)*1000,'response_size':len(body),
        'response_hash':hashlib.sha256(body).hexdigest() if body else None,'metadata':metadata,'diagnostic':diagnostic,
        'parsed_count':len(rows),'unique_ids':len({job_id(r) for r in rows if job_id(r)}),'failure_reason':reason}

