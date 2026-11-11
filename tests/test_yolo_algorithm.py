import argparse
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from aircon_control.algorithms import add_algorithm_arguments, algorithm_from_args
from aircon_control.louver import DEFAULT_CONFIG, LouverCommandBuilder
from aircon_control.sources import Frame
from aircon_control.yolo_algorithm import YoloCapAlgorithm


class Tensor:
    def __init__(self, values):
        self.values = values

    def cpu(self):
        return self

    def tolist(self):
        return self.values


def result(boxes=(), scores=(), classes=()):
    return [SimpleNamespace(boxes=SimpleNamespace(
        xyxy=Tensor(list(boxes)), conf=Tensor(list(scores)), cls=Tensor(list(classes))))]


class YoloAlgorithmTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.weights = self.root/'best.pt'
        self.weights.write_bytes(b'mocked checkpoint; never loaded by torch')
        self.model = Mock(task='detect', names={0: 'coke_cap'})
        self.factory = Mock(return_value=self.model)
        module = ModuleType('ultralytics')
        module.YOLO = self.factory
        self.patch = patch.dict(sys.modules, {'ultralytics': module})
        self.patch.start()
        self.image = np.zeros((240, 320, 3), dtype=np.uint8)

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def algorithm(self, **kwargs):
        return YoloCapAlgorithm(weights=self.weights, **kwargs)

    def test_yolo_boxes_drive_existing_sector_and_louver_policy_without_colour_detection(self):
        self.model.predict.return_value = result([[240, 110, 260, 130]], [.91], [0])
        with patch('aircon_control.core.RedCapDetector', side_effect=AssertionError('Colour detector must not run')):
            algorithm = self.algorithm()
            waiting = algorithm.process(Frame(0, 0., self.image))
            tracking = algorithm.process(Frame(1, .4, self.image))
        self.assertIsNone(waiting['selected_sector'])
        self.assertEqual(tracking['selected_sector'], 'S1')
        self.assertEqual(tracking['raw_center_px'], [250., 120.])
        self.assertEqual(tracking['bbox_xywh'], [240., 110., 20., 20.])
        self.assertEqual(tracking['detection_confidence'], .91)
        self.assertNotIn('heuristic_score', tracking)
        builder = LouverCommandBuilder(json.loads(DEFAULT_CONFIG.read_text()))
        command = builder.build(tracking, 'live_camera')
        self.assertEqual(command['louver_deg'], [60, 0, 0, 0, 0, 0])
        self.assertTrue(command['dry_run'])
        self.model.predict.return_value = result()
        missing = algorithm.process(Frame(2, .5, self.image))
        self.assertIsNone(missing['raw_center_px'])
        self.assertIsNone(missing['detection_confidence'])
        self.assertEqual(builder.build(missing)['mode'], 'idle')
        options = self.model.predict.call_args.kwargs
        self.assertEqual(options['classes'], [0])
        self.assertEqual(options['device'], 'cpu')
        self.assertEqual(options['imgsz'], 960)

    def test_wrong_class_low_confidence_and_degenerate_boxes_are_filtered(self):
        self.model.predict.return_value = result(
            [[240, 110, 260, 130], [20, 20, 30, 30], [1, 1, 1, 5], [240, 110, 260, 130]],
            [.9, .2, .99, .8], [3, 0, 0, 0])
        decision = self.algorithm().process(Frame(0, 0., self.image))
        self.assertEqual(decision['candidate_count'], 1)
        self.assertEqual(decision['detection_confidence'], .8)

    def test_stock_model_and_missing_weights_fail_without_falling_back(self):
        self.model.names = {0: 'person', 39: 'bottle'}
        with self.assertRaisesRegex(ValueError, 'fine-tuned'):
            self.algorithm()
        self.factory.reset_mock()
        with self.assertRaisesRegex(ValueError, 'not found'):
            YoloCapAlgorithm(weights=self.root/'missing.pt')
        self.factory.assert_not_called()

    def test_malformed_output_fails_instead_of_emitting_target(self):
        self.model.predict.return_value = result([[float('nan'), 0, 2, 2]], [.9], [0])
        with self.assertRaisesRegex(ValueError, 'Non-finite'):
            self.algorithm().process(Frame(0, 0., self.image))

    def test_cli_defaults_to_yolo_but_explicit_legacy_mode_still_works(self):
        parser = argparse.ArgumentParser()
        add_algorithm_arguments(parser)
        parser.set_defaults(origin=(.5, .5), offset_deg=0)
        args = parser.parse_args(['--weights', str(self.weights), '--confidence', '.4'])
        self.assertEqual(args.algorithm, 'yolo26n')
        self.assertEqual(algorithm_from_args(args).confidence, .4)
        args = parser.parse_args(['--algorithm', 'red_cap'])
        self.assertEqual(type(algorithm_from_args(args)).__name__, 'RedCapAlgorithm')

    def test_offline_entrypoint_records_yolo_decisions_and_dry_run_commands(self):
        from aircon_control import pipeline
        self.model.predict.side_effect = [result([[240, 110, 260, 130]], [.9], [0]),
            result([[240, 110, 260, 130]], [.9], [0]), result()]
        frames = [Frame(i, t, self.image) for i, t in enumerate((0., .4, .5))]
        source = Mock()
        source.__iter__ = Mock(return_value=iter(frames))
        output = self.root/'run'
        with patch('sys.argv', ['aircon-run', '--video', 'fake.mp4', '--weights', str(self.weights), '--output', str(output)]), \
                patch.object(pipeline, 'VideoSource', return_value=source):
            pipeline.main()
        decisions = [json.loads(line) for line in (output/'decisions.jsonl').read_text().splitlines()]
        commands = [json.loads(line) for line in (output/'louver_commands.jsonl').read_text().splitlines()]
        self.assertEqual(decisions[1]['detector'], 'yolo26n')
        self.assertEqual(commands[1]['target_louver'], 'L1')
        self.assertEqual(commands[2]['mode'], 'idle')
        self.assertTrue(all(c['dry_run'] for c in commands))
        source.close.assert_called_once()
