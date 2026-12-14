import importlib.util


def test_experiment_runner_exists():
    assert importlib.util.find_spec('scripts.experiments') is not None


def test_metrics_report_missing_duplicates_and_percentiles():
    from scripts.experiments import summarize
    result = summarize([1, 2, 3, 4, 100], sent=3, expected=6, received=5, duplicates=1, errors=1)
    assert result['missing'] == 1 and result['duplicates'] == 1
    assert result['latency_ms']['p50'] == 3
    assert result['latency_ms']['max'] == 100
    assert result['error_rate'] == 1 / 3
