from fastapi.testclient import TestClient


def client():
    from source_api.app import create_app
    return TestClient(create_app([{'job_id': str(i)} for i in range(450)]))


def test_pages_and_invalid_parameters():
    with client() as c:
        assert c.get('/').json()['total'] == 450
        body = c.get('/jobs?page=3&page_size=200').json()
        assert body['total'] == 450
        assert len(body['data']) == 50
        assert body['data'][0]['job_id'] == '400'
        assert c.get('/jobs?page=4').json()['data'] == []
        assert c.get('/jobs?page=0').status_code == 422
        assert c.get('/jobs?page_size=1001').status_code == 422


def test_faults_can_be_reset_and_disabled():
    with client() as c:
        c.post('/faults', json={'enabled': True})
        assert c.get('/jobs?page=2').status_code == 503
        assert c.get('/jobs?page=2').status_code == 200
        assert c.get('/jobs?page=3').status_code == 429
        c.post('/faults', json={'enabled': False})
        assert c.get('/jobs?page=2').status_code == 200
        assert c.get('/faults').json()['enabled'] is False
