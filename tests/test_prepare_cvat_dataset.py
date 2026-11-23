"""Dataset integrity tests; standalone and runnable on Windows."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile


spec = importlib.util.spec_from_file_location('prepare_cvat_dataset',
    Path(__file__).resolve().parents[1]/'tools'/'prepare_cvat_dataset.py')
dataset = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dataset)


@unittest.skipUnless(importlib.util.find_spec('cv2') and importlib.util.find_spec('yaml'),
                     'Install opencv-python-headless and PyYAML to test the dataset tool')
class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def archive(self, labels, image_list=''):
        path = self.root/'labels.zip'
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('data.yaml', 'names:\n  0: coke_cap\n')
            for name, text in labels.items():
                archive.writestr('labels/train/'+name, text)
            if image_list:
                archive.writestr('train.txt', image_list)
        return path

    def test_export_numbers_are_original_indices_and_missing_labels_are_backgrounds(self):
        export = self.archive({'frame_000015.txt': '0 0.5 0.5 0.2 0.2'},
            'images/train/frame_000000.jpg\nimages/train/frame_000015.jpg\n')
        self.assertEqual(dataset.read_export(export),
            {0: '', 15: '0 0.5 0.5 0.2 0.2\n'})

    def test_project_collisions_are_rejected(self):
        export = self.archive({'frame_000000.txt': ''})
        with zipfile.ZipFile(export, 'a') as archive:
            archive.writestr('labels/val/frame_000000.txt', '')
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            dataset.read_export(export)

    def test_non_detection_and_invalid_boxes_are_rejected(self):
        for row in ('0 0.5 0.5 0.2 0.2 8', '1 0.5 0.5 0.2 0.2',
                    '0 nan 0.5 0.2 0.2', '0 0.01 0.5 0.4 0.2'):
            with self.subTest(row=row), self.assertRaises(ValueError):
                dataset.validate_label(row)

    def video(self):
        import cv2
        import numpy as np
        video = self.root/'original.avi'
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 30, (64, 48))
        if not writer.isOpened():
            self.skipTest('MJPG encoder unavailable')
        try:
            for i in range(20):
                writer.write(np.full((48, 64, 3), i*10, dtype=np.uint8))
        finally:
            writer.release()
        return video

    def test_exact_video_frame_pairing_prefixes_and_split_leakage_guard(self):
        import cv2
        video = self.video()
        export = self.archive({'frame_000000.txt': '',
                               'frame_000015.txt': '0 0.5 0.5 0.2 0.2'})
        output = self.root/'dataset'
        with contextlib.redirect_stdout(io.StringIO()):
            dataset.prepare(video, export, output, 'train', 'clip01')
        first = cv2.imread(str(output/'images/train/clip01_frame_000000.jpg'))
        later = cv2.imread(str(output/'images/train/clip01_frame_000015.jpg'))
        self.assertLess(first.mean(), 3)
        self.assertAlmostEqual(later.mean(), 150, delta=3)
        self.assertTrue((output/'labels/train/clip01_frame_000015.txt').exists())
        self.assertTrue((output/'previews/clip01_frame_000015.jpg').exists())
        manifest = json.loads((output/'sources/clip01.json').read_text())
        self.assertEqual(manifest['frames'], [0, 15])
        self.assertEqual(manifest['background_images'], 1)
        for split, prefix in [('train', 'clip01'), ('test', 'clip02')]:
            with self.assertRaisesRegex(ValueError, 'already included'):
                dataset.prepare(video, export, output, split, prefix)

    def test_wrong_video_length_does_not_publish_partial_pairs(self):
        video = self.video()
        export = self.archive({'frame_000000.txt': '', 'frame_000100.txt': ''})
        output = self.root/'dataset'
        with self.assertRaisesRegex(ValueError, 'ended before'):
            dataset.prepare(video, export, output, 'train', 'clip01')
        self.assertFalse((output/'images').exists())
        self.assertFalse((output/'data.yaml').exists())


if __name__ == '__main__':
    unittest.main()
