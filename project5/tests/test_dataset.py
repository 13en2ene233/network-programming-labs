from datetime import date


def test_dataset_repeatable_and_dirty():
    from scripts import generate_dataset as module
    rows = module.generate(50000, seed=20260910, base_date=date(2026, 9, 10))
    assert len(rows) == 50000
    assert rows == module.generate(50000, seed=20260910, base_date=date(2026, 9, 10))
    assert len({r['job_id'] for r in rows}) < len(rows)
    assert any(not r.get('title') for r in rows)
    assert any(not r.get('salary') for r in rows)
    assert any(not r.get('education') for r in rows)
    assert any(not r.get('skills') for r in rows)
    assert any(r.get('salary') == '30K-10K' for r in rows)
    assert any(r.get('salary') == '500K-900K' for r in rows)
    assert any(r.get('publish_date') == '2026-99-99' for r in rows)
    assert any('mysql' in r.get('skills', []) for r in rows)
    assert all(r['source'] == 'student_generated_job_dataset' for r in rows)
