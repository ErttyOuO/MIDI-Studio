from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gpu_queue import gpu_slot


class GpuQueueTests(TestCase):
    def test_other_process_must_release_slot_first(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gpu.lock"
            script = (
                "from pathlib import Path; from unittest.mock import patch; from gpu_queue import gpu_slot; "
                "import sys\n"
                "with patch('gpu_queue.available_memory', return_value=True), "
                "gpu_slot(print, lambda: None, path=Path(sys.argv[1])):\n"
                " print('ready', flush=True); sys.stdin.readline()\n"
            )
            with subprocess.Popen([sys.executable, "-c", script, str(path)], cwd=Path(__file__).resolve().parents[1] / "src",
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
                try:
                    self.assertEqual(child.stdout.readline().strip(), "ready")
                    warnings = []

                    def release(stage):
                        warnings.append(stage)
                        child.stdin.write("\n")
                        child.stdin.flush()
                        self.assertEqual(child.wait(timeout=10), 0)

                    with patch("gpu_queue.available_memory", return_value=True), gpu_slot(release, lambda: None, path=path):
                        self.assertEqual(warnings, ["等待其他 MIDI Studio 工作釋放顯卡"])
                finally:
                    if child.poll() is None:
                        child.kill()

    def test_waiting_for_memory_can_be_cancelled(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gpu.lock"
            cancelled = []

            def waiting(_stage):
                cancelled.append(True)

            def check():
                if cancelled:
                    raise InterruptedError

            with (patch("gpu_queue.available_memory", return_value=False), patch("gpu_queue.time.sleep"),
                  self.assertRaises(InterruptedError), gpu_slot(waiting, check, path=path)):
                self.fail("Should not run while VRAM is occupied")
            with patch("gpu_queue.available_memory", return_value=True), gpu_slot(self.fail, lambda: None, path=path):
                pass
