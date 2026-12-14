import os
import pytest
pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')


def test_real_index_measurements_and_explain():
    from backend.services.benchmark import run_benchmark
    result=run_benchmark()
    assert result['row_count']>48000
    assert result['before']['result_hash']==result['after']['result_hash']
    assert result['before']['returned_rows']==result['after']['returned_rows']>0
    for phase in ['before','after']:
        assert len(result[phase]['samples_ms'])==20
        assert all(x>0 for x in result[phase]['samples_ms'])
        assert result[phase]['explain']
    assert not result['before']['target_index_exists']
    assert result['after']['target_index_exists']
