def test_defaults():
    from backend.config import ROOT, SOURCE_BASE_URL, DATABASE_URL
    assert ROOT.name == 'project5'
    assert SOURCE_BASE_URL.startswith('http')
    assert DATABASE_URL.drivername == 'mysql+pymysql'
