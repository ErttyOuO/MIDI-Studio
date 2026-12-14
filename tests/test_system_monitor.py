from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import system_monitor as monitor


class SystemMonitorTests(TestCase):
    def test_unavailable_gpu_is_unknown(self):
        with patch.object(monitor.shutil, "which", return_value=None):
            self.assertEqual(monitor.gpu_usage(), (None, None))

    def test_busiest_gpu_name_and_shared_sample(self):
        result = SimpleNamespace(stdout="Card A, 0\nCard B, 27\n")
        with (patch.object(monitor.shutil, "which", return_value="nvidia-smi"),
              patch.object(monitor.subprocess, "run", return_value=result) as query,
              patch.object(monitor.psutil, "cpu_percent", return_value=12.5),
              patch.object(monitor, "_sample_at", float("-inf")),
              patch.object(monitor, "_sample", {})):
            self.assertEqual(monitor.system_usage(), {"cpu": 12, "gpu": 27, "gpu_name": "Card B"})
            self.assertEqual(monitor.system_usage()["gpu"], 27)
            self.assertEqual(query.call_count, 1)
