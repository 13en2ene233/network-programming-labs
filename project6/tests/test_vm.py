import errno
import subprocess
from unittest.mock import Mock, patch

import pytest

from scripts.run import already_running
from scripts.runtime import Lab
from scripts.vm import VirtualAgent


def test_ssh_exit_reconnects_in_same_directory_without_double_start(tmp_path):
    lab = Lab("10.0.0.1", tmp_path, tmp_path / "logs")
    vm = VirtualAgent("root@10.0.0.14", lab)
    child = Mock()
    child.poll.return_value = None
    with patch("scripts.vm.subprocess.run") as deploy, \
            patch("scripts.runtime.subprocess.Popen", return_value=child) as launch:
        vm.supervise()
        first = launch.call_args.args[0]
        assert "ServerAliveInterval=5" in first
        assert vm.mount in first[-1] and "flock -n 9" in first[-1]
        assert not (tmp_path / "vm-B.key").exists()
        vm.next_attempt = 0
        lab.supervise(False)
        vm.supervise()
        assert launch.call_count == 1
        child.poll.return_value = 255
        lab.supervise(False)
        vm.supervise()
        assert launch.call_count == 2 and launch.call_args.args[0] == first
        assert deploy.call_count == 3  # mkdir plus two scp calls, only on first launch
        lab.close()


def test_vm_booting_does_not_stop_center_or_spin():
    lab = Mock(host="10.0.0.1", children={"center": Mock(), "agent-A": Mock()})
    vm = VirtualAgent("root@10.0.0.14", lab)
    with patch.object(vm, "start", side_effect=[subprocess.CalledProcessError(255, "ssh"), None]) as start:
        vm.supervise()
        vm.supervise()
        assert start.call_count == 1
        vm.next_attempt = 0
        vm.supervise()
        assert start.call_count == 2
        lab.stop.assert_not_called()


def test_duplicate_launch_only_recognizes_existing_dashboard():
    lab = Mock(host="10.0.0.1")
    with patch("scripts.run.socket.socket") as sock:
        assert not already_running(lab)
        sock.return_value.__enter__.return_value.bind.side_effect = OSError(errno.EADDRINUSE, "busy")
        lab.request.return_value = {"bind": lab.host, "pairs": []}
        assert already_running(lab)
        lab.request.return_value = {"other": True}
        with pytest.raises(RuntimeError, match="busy"):
            already_running(lab)
