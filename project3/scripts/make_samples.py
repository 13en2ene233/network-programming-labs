from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from experiment import make_zip

root = Path(__file__).resolve().parents[1] / 'samples'
root.mkdir(exist_ok=True)
(root / 'normal-project.zip').write_bytes(make_zip('正常示例', 5))
(root / 'issues-project.zip').write_bytes(make_zip('问题示例', 3, broken=True))
with ZipFile(root / 'syntax-repair-demo.zip', 'w', ZIP_DEFLATED) as sample:
    sample.writestr('syntax-demo/main.py', 'def greet(name)  # missing colon\n    return f"Hello, {name}!"\n')
print('Sample ZIP files created in samples/')
