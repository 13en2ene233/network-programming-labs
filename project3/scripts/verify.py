import subprocess
import sys
import uuid
from pathlib import Path

root=Path(__file__).resolve().parents[1]
args=[sys.executable,'-m','pytest','tests','-q','-p','no:cacheprovider','--basetemp=logs/test-'+uuid.uuid4().hex,'--junitxml=logs/unit-tests.xml']
subprocess.run(args,cwd=root,check=True)
subprocess.run([sys.executable,'scripts/experiment.py'],cwd=root,check=True)
