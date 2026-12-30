import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

import av
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host import one_take, smooth_take
from host.front_top_capture import TimedClip


class TestOneTake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rng = np.random.default_rng(42)

    def test_arc_is_monotonic_with_soft_start_and_finish(self):
        phases = [one_take.cue(t, 5)[0] for t in (0, 4.999, 5, 9.999, 10, 15)]
        self.assertEqual(phases, ['FRONT']*2+['MOVE UP']*2+['TOP']*2)
        progress = np.array([one_take.cue(t, 5)[1] for t in np.arange(5, 10, .01)])
        self.assertTrue((np.diff(progress)>0).all())
        self.assertLess(max(np.diff(progress)[[0, -1]]), .0001)
        self.assertAlmostEqual(progress[250], .5)

    def test_continuous_record_during_face_change(self):
        client = Mock()
        refs = self.root/'refs'
        refs.mkdir()
        frames = []
        for name in ('front','top'):
            pattern = cv2.resize(self.rng.integers(0, 255, (24, 40, 3), np.uint8), (160, 96))
            (refs/(name+'_ref.png')).write_bytes(cv2.imencode('.png', pattern)[1])
            frames.append(cv2.copyMakeBorder(pattern, 72, 72, 80, 80, cv2.BORDER_CONSTANT))
        tick = 0
        def camera(c):
            nonlocal tick
            tick += 1
            frame = frames[0] if tick < 81 else frames[1] if tick >= 131 else np.zeros_like(frames[0])
            return frame, dict(seq=tick, mono_ms=tick*100)

        with patch.multiple(cv2, namedWindow=Mock(), resizeWindow=Mock(), imshow=Mock(),
                            setMouseCallback=Mock(), destroyAllWindows=Mock(),
                            getWindowProperty=Mock(return_value=1),
                            waitKey=Mock(side_effect=lambda _: 32 if not tick else -1)), \
             patch.object(one_take, 'get_frame', camera), \
             patch.object(one_take.time, 'monotonic', side_effect=lambda: tick/10), \
             patch.object(one_take, 'start_camera') as begin, patch.object(one_take, 'finish_camera') as finish:
            self.assertTrue(one_take.guide(client, self.root, 'test', refs, 5))
        begin.assert_called_once()
        finish.assert_called_once()
        data = [json.loads(line) for line in (self.root/'measurements.jsonl').read_text().splitlines()]
        self.assertTrue(all(x['recording'] for x in data if x['phase']=='MOVE UP'))
        self.assertGreaterEqual(data[-1]['elapsed'], 15)

    def test_rejects_mismatched_receipt(self):
        client = Mock()
        wrong = dict(task_id='other', segment_id='arc', state='DONE', accepted=True)
        client.stop.return_value = (None, None, None, wrong)
        client.status.return_value = (None, {'last_receipt': wrong})
        with patch.object(one_take.time, 'sleep'), self.assertRaises(RuntimeError):
            one_take.finish_camera(client, 'a', self.root)
        client.fetch_file.assert_not_called()

    def test_brief_motion_and_persistent_loss(self):
        dwell = one_take.Dwell()
        for t in range(11):
            dwell.update(t/10, None)
        self.assertEqual(dwell.update(1.04, 'MOVING'), 1.)
        self.assertEqual(dwell.update(1.14, None), 1.14)
        self.assertEqual(dwell.update(1.35, 'FIND TARGET'), 0.)
        self.assertEqual(dwell.update(1.4, None), 0.)
        self.assertEqual(dwell.update(1.5, 'BLURRED'), 0.)

    def test_smoothing_reduces_jitter_preserves_sweep_and_pts(self):
        background = cv2.resize(self.rng.integers(0,255,(80,140,3), np.uint8), (560,320))
        rec = TimedClip(self.root, 'arc', 320, 240)
        for i in range(100):
            x = 10+i+(-2 if i%2 else 2)
            rec.write(background[20:260, x:x+320], i*40+i%3)
        rec.finish(4000)
        report = smooth_take.stabilize(rec.final)
        result = self.root/'front_to_top.mp4'
        self.assertEqual(report['frames'], 100)
        self.assertEqual(report['duration_s'], 4)
        self.assertLessEqual(report['zoom'], 1.1)
        before = smooth_take.measure(rec.final)[1][1:,0]
        after = smooth_take.measure(result)[1][1:,0]
        self.assertLess(np.std(after), .35*np.std(before))
        self.assertLess(abs(after.sum()-before.sum()), .04)
        with av.open(str(result)) as reader:
            self.assertEqual(reader.streams.video[0].frames, 100)


if __name__ == '__main__':
    unittest.main()
