import os
import pytest
pytestmark = pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS') != '1', reason='需显式启用真实 MySQL 验证')


def test_real_import_and_repeat_preserve_statistics():
    from backend.services.importer import import_collection
    from backend.database import Session
    from backend.models import CollectionRun
    from sqlalchemy import select
    with Session() as db:
        run_id = db.scalar(select(CollectionRun.id).where(CollectionRun.status=='completed').order_by(CollectionRun.started_at.desc()))
    assert run_id
    first = import_collection(run_id)
    second = import_collection(run_id)
    assert first['status'] == second['status'] == 'completed'
    assert second['inserted_count'] == second['updated_count'] == 0
    assert first['after_stats'] == second['after_stats'] == second['before_stats']
    assert second['after_job_count'] > 48000


def test_mysql_transaction_rolls_back_all_writes():
    from backend.database import Session
    from backend.models import Skill
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        with Session.begin() as db:
            db.add(Skill(name='__rollback_probe__'))
            db.flush()
            db.add(Skill(name='__rollback_probe__'))
            db.flush()
    with Session() as db:
        assert db.scalar(select(Skill).where(Skill.name=='__rollback_probe__')) is None
