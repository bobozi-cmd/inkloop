from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class InkloopTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.cli("init", "性能分析", "--goal", "缩短延迟")
        self.cli("add", "基准测试", "--status", "active")
        self.cli("add", "比较两个方案")

    def cli(self, *args, fail=False):
        result = subprocess.run(
            [sys.executable, str(ROOT / "inkloop"), "--project", str(self.project), *args],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2 if fail else 0, result.stderr)
        return (result.stderr if fail else result.stdout).strip()
