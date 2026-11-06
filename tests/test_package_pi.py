import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location('package_pi', Path(__file__).resolve().parents[1]/'tools'/'package_pi.py')
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


class PackagePrivacyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)/'project'
        self.root.mkdir()
        (self.root/'docs').mkdir()
        web = self.root/'src'/'aircon_control'/'web'
        (web/'assets').mkdir(parents=True)
        (web/'index.html').write_text('<html><script src="/assets/app.js"></script></html>')
        (web/'assets'/'app.js').write_text('/* bundled dashboard */')
        for name in ('pyproject.toml', 'README.md', 'CONTRIBUTING.md'):
            (self.root/name).write_text('fixture')
        (self.root/'.env.example').write_text('# Local settings only\nWEB_PORT=\n')
        (self.root/'.env').write_text('WEB_PORT=LOCAL_PRIVATE_SETTING_DO_NOT_SHIP')
        (self.root/'.env.production').write_text('SSH_HOST=LOCAL_PRIVATE_HOST_DO_NOT_SHIP')

    def tearDown(self):
        self.temp.cleanup()

    def package(self):
        output = Path(self.temp.name)/'handoff.zip'
        with patch.object(packager, 'ROOT', self.root), patch.object(packager.subprocess, 'check_output', side_effect=['test-commit\n', '']):
            packager.make_package(output)
        return output

    def test_private_env_files_and_values_are_not_in_zip_or_manifest(self):
        with zipfile.ZipFile(self.package()) as archive:
            names = archive.namelist()
            self.assertIn('smart-aircon-control/.env.example', names)
            self.assertNotIn('smart-aircon-control/.env', names)
            self.assertNotIn('smart-aircon-control/.env.production', names)
            for name in names:
                data = archive.read(name)
                self.assertNotIn(b'LOCAL_PRIVATE_SETTING_DO_NOT_SHIP', data)
                self.assertNotIn(b'LOCAL_PRIVATE_HOST_DO_NOT_SHIP', data)

    def test_populated_template_is_rejected(self):
        (self.root/'.env.example').write_text('WEB_PORT=1\n')
        with self.assertRaises(ValueError):
            self.package()

    def test_disguised_env_inside_source_is_rejected(self):
        (self.root/'src'/'aircon_control'/'.env.json').write_text('{"private":true}')
        with self.assertRaises(ValueError):
            self.package()
