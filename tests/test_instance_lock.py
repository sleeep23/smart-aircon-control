"""Process ownership must be acquired before camera/controller initialization."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aircon_control.instance_lock import single_instance
from aircon_control import web_server


class InstanceLockTests(unittest.TestCase):
    def test_second_process_rejected_and_lock_reusable_after_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'owner.lock'
            script = ('from aircon_control.instance_lock import single_instance; '
                      'import sys; '\
                      '\nwith single_instance(sys.argv[1]): print("owned")')
            with single_instance(path):
                result = subprocess.run([sys.executable, '-c', script, str(path)], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('이미 실행 중', result.stderr)
            result = subprocess.run([sys.executable, '-c', script, str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(path.exists())

    def test_busy_lock_stops_before_camera_controller_or_port_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'owner.lock'
            with single_instance(path), patch('aircon_control.instance_lock.default_lock_path', return_value=path), \
                 patch.object(web_server, '_main') as startup:
                with self.assertRaisesRegex(SystemExit, '이미 실행 중'):
                    web_server.main()
                startup.assert_not_called()

    def test_exception_releases_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'owner.lock'
            with self.assertRaises(ValueError):
                with single_instance(path):
                    raise ValueError('startup failed')
            with single_instance(path):
                pass

    def test_killed_process_releases_lock_without_deleting_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'owner.lock'
            script = ('from aircon_control.instance_lock import single_instance; import sys; '
                      '\nwith single_instance(sys.argv[1]):'
                      '\n print("owned", flush=True)'
                      '\n sys.stdin.read()')
            process = subprocess.Popen([sys.executable, '-c', script, str(path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(process.stdout.readline().strip(), 'owned')
                with self.assertRaisesRegex(RuntimeError, '이미 실행 중'):
                    with single_instance(path):
                        pass
                process.kill()
                process.wait(timeout=5)
                with single_instance(path):
                    pass
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)
