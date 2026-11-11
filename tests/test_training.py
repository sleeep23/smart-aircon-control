import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from aircon_control import training


@unittest.skipUnless(importlib.util.find_spec('yaml') and importlib.util.find_spec('PIL'),
                     'Install the [data] extra for training data tests')
class TrainingTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)/'dataset'
        self.root.mkdir()
        (self.root/'sources').mkdir()
        self.data = self.root/'data.yaml'
        self.data.write_text('path: .\ntrain: images/train\nval: images/val\ntest: images/test\nnames:\n  0: coke_cap\n')
        for i, split in enumerate(training.SPLITS):
            prefix = f'clip{i+1:02d}'
            (self.root/'images'/split).mkdir(parents=True)
            (self.root/'labels'/split).mkdir(parents=True)
            Image.new('RGB', (64, 48), (i*60, 40, 10)).save(self.root/'images'/split/(prefix+'_frame_000000.jpg'))
            (self.root/'labels'/split/(prefix+'_frame_000000.txt')).write_text('0 0.5 0.5 0.2 0.2\n')
            (self.root/'sources'/(prefix+'.json')).write_text(json.dumps(dict(prefix=prefix,
                split=split, video_sha256=str(i+1)*64, frames=[0], images=1,
                frame_basis='zero_based_original_video_frame_number_from_task_export')))

    def tearDown(self):
        self.temp.cleanup()

    def audit(self):
        return training.audit_dataset(self.data, (1, 1, 1))

    def test_default_requires_six_two_two_and_audit_never_loads_yolo(self):
        with patch.object(training, '_runtime', side_effect=AssertionError('Must not load YOLO')):
            with self.assertRaisesRegex(ValueError, 'expected train=6, val=2, test=2'):
                training.audit_dataset(self.data)
            self.assertEqual(self.audit()['splits']['train']['objects'], 1)

    def test_missing_pair_and_bad_class_are_rejected(self):
        label = self.root/'labels/train/clip01_frame_000000.txt'
        label.unlink()
        with self.assertRaisesRegex(ValueError, 'disagree'):
            self.audit()
        label.write_text('1 0.5 0.5 0.2 0.2')
        with self.assertRaisesRegex(ValueError, 'class 0'):
            self.audit()

    def test_video_and_image_leakage_are_rejected(self):
        manifest = self.root/'sources/clip02.json'
        source = json.loads(manifest.read_text())
        source['video_sha256'] = '1'*64
        manifest.write_text(json.dumps(source))
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            self.audit()
        source['video_sha256'] = '2'*64
        manifest.write_text(json.dumps(source))
        (self.root/'images/val/clip02_frame_000000.jpg').write_bytes(
            (self.root/'images/train/clip01_frame_000000.jpg').read_bytes())
        with self.assertRaisesRegex(ValueError, 'Identical image'):
            self.audit()

    def test_identical_empty_backgrounds_in_independent_videos_are_reported(self):
        from PIL import Image
        for i, split in enumerate(training.SPLITS):
            prefix = f'clip{i+1:02d}'
            manifest = self.root/'sources'/(prefix+'.json')
            source = json.loads(manifest.read_text())
            source.update(frames=[0, 8], images=2)
            manifest.write_text(json.dumps(source))
            Image.new('RGB', (64, 48), 'black').save(self.root/'images'/split/(prefix+'_frame_000008.jpg'))
            (self.root/'labels'/split/(prefix+'_frame_000008.txt')).write_text('')
        report = self.audit()
        self.assertEqual(report['shared_background_images'], 2)
        self.assertEqual(report['splits']['val']['background_images'], 1)

    def test_corrupt_image_is_rejected(self):
        (self.root/'images/train/clip01_frame_000000.jpg').write_bytes(b'not an image')
        with self.assertRaises(OSError):
            self.audit()

    def test_training_selects_on_val_and_never_receives_test_split(self):
        import yaml
        report = self.audit()
        output = Path(self.temp.name)/'training'
        model = Mock()
        def fake_train(**options):
            config = yaml.safe_load(Path(options['data']).read_text())
            self.assertNotIn('test', config)
            best = output/'weights/best.pt'
            best.parent.mkdir()
            best.write_bytes(b'fake weights')
            model.trainer = SimpleNamespace(best=best)
        model.train.side_effect = fake_train
        args = training.build_parser().parse_args(['train', '--output', str(output)])
        with patch.object(training, '_runtime', return_value=Mock(return_value=model)), \
                patch.object(training, 'version', return_value='test-version'):
            training.train(args, report)
            with self.assertRaises(FileExistsError):
                training.train(args, report)
        self.assertEqual(model.train.call_args.kwargs['split'], 'val')
        self.assertEqual(model.train.call_args.kwargs['hsv_h'], 0.)
        model.val.assert_not_called()
        self.assertFalse(json.loads((output/'training_summary.json').read_text())['test_evaluated'])

    def test_explicit_final_evaluation_uses_test_and_does_not_train(self):
        report = self.audit()
        weights = Path(self.temp.name)/'best.pt'
        weights.write_bytes(b'fake weights')
        model = Mock(task='detect', names={0: 'coke_cap'})
        model.val.return_value = SimpleNamespace(results_dict={'metrics/mAP50(B)': .8})
        args = training.build_parser().parse_args(['test', '--weights', str(weights),
            '--output', str(Path(self.temp.name)/'test-run')])
        with patch.object(training, '_runtime', return_value=Mock(return_value=model)):
            training.evaluate_test(args, report)
        self.assertEqual(model.val.call_args.kwargs['split'], 'test')
        model.train.assert_not_called()
