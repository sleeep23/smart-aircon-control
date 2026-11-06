from pathlib import Path
import tempfile
import unittest

from aircon_control.local_config import resolve_web_port


class LocalConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, text):
        path = self.root/'.env'
        path.write_text(text)
        return path

    def resolve(self, **kwargs):
        return resolve_web_port(environ={}, cwd=self.root, **kwargs)

    def test_missing_file_preserves_default(self):
        self.assertIsInstance(self.resolve(), int)
        self.assertEqual(self.resolve(), resolve_web_port(environ={}, cwd=self.root/'other'))

    def test_plain_quoted_export_and_comments(self):
        for text in ['WEB_PORT=1', ' WEB_PORT = 1 # local', 'export WEB_PORT="1" # local',
                     "WEB_PORT='1'", '\ufeff# local\nOTHER=ignored\nWEB_PORT=1\n']:
            self.write(text)
            self.assertEqual(self.resolve(), 1)

    def test_cli_then_process_then_local_file_precedence(self):
        path = self.write('WEB_PORT=1')
        self.assertEqual(resolve_web_port(3, path, {'WEB_PORT': '2'}), 3)
        self.assertEqual(resolve_web_port(None, path, {'WEB_PORT': '2'}), 2)
        self.assertEqual(self.resolve(), 1)
        self.write('WEB_PORT=not-a-port')
        self.assertEqual(self.resolve(cli_port=0), 0)
        self.assertEqual(resolve_web_port(None, path, {'WEB_PORT': '2'}), 2)

    def test_custom_file_and_missing_explicit_file(self):
        path = self.root/'private.conf'
        path.write_text('WEB_PORT=65535')
        self.assertEqual(self.resolve(env_file=path), 65535)
        with self.assertRaises(ValueError):
            self.resolve(env_file=self.root/'missing')

    def test_invalid_values_fail_without_echoing_the_value(self):
        secret = 'LOCAL_PRIVATE_VALUE_DO_NOT_PRINT'
        for value in ['', '0', '-1', '65536', '1.5', secret, '$(touch should-not-exist)', '`echo 1`']:
            self.write('WEB_PORT='+value)
            with self.assertRaises(ValueError) as error:
                self.resolve()
            self.assertNotIn(secret, str(error.exception))
        self.assertFalse((self.root/'should-not-exist').exists())
        for text in ['WEB_PORT="1', 'WEB_PORT="1" extra', 'WEB_PORT=1\nWEB_PORT=2']:
            self.write(text)
            with self.assertRaises(ValueError):
                self.resolve()

    def test_does_not_modify_environment_or_load_other_keys(self):
        environment = {}
        path = self.write('SSH_HOST=private\nWEB_PORT=1')
        self.assertEqual(resolve_web_port(None, path, environment), 1)
        self.assertEqual(environment, {})
        for port in (-1, 65536, True):
            with self.assertRaises(ValueError):
                self.resolve(cli_port=port)

    def test_invalid_file_stops_cli_before_camera_or_controller_start(self):
        import contextlib
        import io
        from unittest.mock import patch
        from aircon_control import web_server
        path = self.write('WEB_PORT=LOCAL_PRIVATE_VALUE_DO_NOT_PRINT')
        error_output = io.StringIO()
        with patch('sys.argv', ['aircon-web', '--picamera', '--env-file', str(path)]), \
             patch.object(web_server, 'ManualController') as controller, \
             contextlib.redirect_stderr(error_output):
            with self.assertRaises(SystemExit) as error:
                web_server.main()
            self.assertEqual(error.exception.code, 2)
            controller.assert_not_called()
        self.assertNotIn('LOCAL_PRIVATE_VALUE_DO_NOT_PRINT', error_output.getvalue())
