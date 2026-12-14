import os
import pytest
from fastapi.testclient import TestClient
pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')


def test_public_page_and_local_chart_library():
    from backend.main import app
    with TestClient(app) as c:
        assert c.get('/').status_code==200
        assert c.get('/static/js/vendor/echarts.min.js').status_code==200
