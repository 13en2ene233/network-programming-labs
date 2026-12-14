"""Fail-closed display and versioned evidence lookup; never overwrite raw evidence."""
from sqlalchemy import select
from backend.models import RawRedaction,ArtifactRedaction
from backend.services.descriptions import clean_description,contact_residuals

DESC_KEYS={'description','acb22a','list_text','detail_text'}

def unsafe(text):
    if not isinstance(text,str): return False
    cleaned=clean_description(text)
    return bool(sum(cleaned['cleaning']['contact_redactions'].values()) or contact_residuals(text))

def display_guard(value,key=''):
    if isinstance(value,dict): return {k:display_guard(v,k) for k,v in value.items()}
    if isinstance(value,list): return [display_guard(v,key) for v in value]
    if isinstance(value,str) and (key in DESC_KEYS or key in ('original_value','cleaned_value')) and unsafe(value):
        return None # unresolved or pre-migration content is not publicly displayed
    return value

def raw_revision(db,rid):
    return db.scalar(select(RawRedaction).where(RawRedaction.raw_record_id==rid).order_by(RawRedaction.id.desc()).limit(1))

def artifact_revision(db,path):
    return db.scalar(select(ArtifactRedaction).where(ArtifactRedaction.original_path==str(path)).order_by(ArtifactRedaction.id.desc()).limit(1))

def revision_info(row):
    return {'id':row.id,'cleaning_version':row.cleaning_version,'original_hash':row.original_hash,
            'revised_hash':row.revised_hash,'revised_at':row.created_at}
