"""Inspection verdict is separate from successful task execution."""
def summarize(report):
    items = []
    code = report.get('code')
    if code is not None:
        issues = [i for f in code.get('files', []) for i in f.get('issues', [])]
        errors = sum(i.get('kind') != 'SKIPPED' for i in issues)
        skipped = sum(i.get('kind') == 'SKIPPED' for i in issues)
        status = 'fail' if errors else ('incomplete' if skipped or not code.get('file_count') else 'pass')
        items.append({'label':'代码静态检查','status':status,
                      'detail':f'{code.get("file_count",0)} 个 Python 文件，{errors} 项错误，{skipped} 项未检查'})
    package = report.get('package')
    if package is not None:
        checks = package.get('checks', [])
        missing = sum(not c['present'] for c in checks)
        items.append({'label':'必需材料检查','status':'fail' if missing else 'pass',
                      'detail':f'已找到 {len(checks)-missing} / {len(checks)} 项，缺失 {missing} 项' if checks else '本次未要求必需材料'})
    status = 'fail' if any(i['status']=='fail' for i in items) else ('incomplete' if not items or any(i['status']=='incomplete' for i in items) else 'pass')
    return {'status':status, 'items':items, 'repair_count':len((code or {}).get('repairs', [])),
            'unnecessary':len((package or {}).get('unnecessary', [])),
            'duplicates':len((package or {}).get('duplicates', []))}
