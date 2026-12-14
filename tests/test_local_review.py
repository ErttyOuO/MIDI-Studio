from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from local_review import analyse, selected_tracks


class ReviewTest(unittest.TestCase):
    def test_repeated_chord_and_real_octave(self):
        tracks = [dict(program=0, notes=[[0,.3,69,72],[0,.3,81,66],[1,1.3,69,72]],
                       pedals=[[0,.5]])]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            t = np.arange(32000)/16000
            source = np.sin(2*np.pi*440*t) + .1*np.sin(2*np.pi*880*t)
            source.astype('<f4').tofile(root/'prepared.f32')
            candidates = analyse(root, tracks, [[0,.2]], 2)
            self.assertEqual([c['index'] for c in candidates], [1])
            self.assertEqual(analyse(root, tracks, [[.5,1.5]], 2), [])
            for bad in [[0],[True],[1,1],[],[-1]]:
                with self.assertRaises(ValueError):
                    selected_tracks(tracks, candidates, bad)
            after = selected_tracks(tracks,candidates,[1])
            self.assertEqual(after[0]['pedals'], tracks[0]['pedals'])
            self.assertEqual(after[0]['notes'], tracks[0]['notes'][::2])
            self.assertEqual(len(tracks[0]['notes']), 3)
            source[:4000] += np.sin(2*np.pi*880*t[:4000])
            source.astype('<f4').tofile(root/'prepared.f32')
            self.assertEqual(analyse(root, tracks, [[0,.2]], 2), [])

    def test_requires_audio_and_limits_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            for ranges in [[], [[0,91]], [[-1,1]], [[0,1]]]:
                with self.assertRaises(ValueError):
                    analyse(Path(tmp),[dict(program=0,notes=[])],ranges,100)

