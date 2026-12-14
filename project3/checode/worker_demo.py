"""Expose isolated failure experiments to the administrator page."""
import json
import logging
import subprocess
import sys
import threading


class FailureDemo:
    def __init__(self, root, option, scenario):
        self.root = root
        self.option = option
        self.scenario = scenario
        self.lock = threading.Lock()
        self.process = None
        self.status = {'status': 'idle', 'events': []}

    def snapshot(self):
        with self.lock:
            return self.status.copy()

    def start(self):
        with self.lock:
            if self.process is not None:
                return self.status.copy()
            self.process = subprocess.Popen(
                [sys.executable, 'scripts/experiment.py', self.option],
                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                encoding='utf-8', errors='replace',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            self.status = {'status': 'running', 'events': []}
            threading.Thread(target=self._observe, args=(self.process,), daemon=True).start()
            return self.status.copy()

    def _observe(self, process):
        outcome = None
        with process.stdout as output:
            for line in output:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if message.get('demo') == 'progress':
                    with self.lock:
                        self.status.update(task_id=message['task_id'], task_state=message['state'],
                                           events=message['events'])
                elif message.get('scenario') == self.scenario:
                    outcome = message
        exit_code = process.wait()
        with self.lock:
            if exit_code == 0 and outcome and outcome.get('passed'):
                self.status.update(status='passed', events=outcome['events'], result_hash=outcome['result_hash'],
                                   seconds=outcome['recovery_to_completion_seconds'])
            else:
                self.status.update(status='failed', error='未能完成恢复验证，请重新运行演示。')
                logging.getLogger(__name__).warning('%s experiment returned %s', self.scenario, exit_code)
            self.process = None
