"""Attack the real Docker sandbox.   python -m unittest tests.test_sandbox -v"""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import evaluator  # noqa: E402


@unittest.skipIf(evaluator.check_sandbox(), "Docker sandbox is not available")
class SandboxTests(unittest.TestCase):
    def run_code(self, code):
        return evaluator.run_code(code)

    def assert_blocked(self, code):
        result = self.run_code(code)
        self.assertNotEqual(result.status, "ok", result.stdout)
        return result

    def test_normal_program(self):
        self.assertEqual(self.run_code("print(6 * 7)").stdout, "42\n")

    def test_no_network(self):
        self.assert_blocked("import socket; socket.create_connection(('1.1.1.1', 53), 3)")

    def test_disk_is_read_only(self):
        self.assert_blocked("open('/usr/x', 'w').write('x')")

    def test_not_root(self):
        self.assertEqual(self.run_code("import os; print(os.getuid())").stdout.strip(), "65534")

    def test_cannot_see_project_or_answers(self):
        code = ("import os\n"
                "for base, _, files in os.walk('/'):\n"
                "    for f in files:\n"
                "        if f in ('questions.json', 'challenge.db', 'secret_key'): print(f)\n")
        self.assertEqual(self.run_code(code).stdout.strip(), "")

    def test_no_server_environment(self):
        os.environ["SECRET_KEY"] = "do-not-leak"
        try:
            result = self.run_code("import os; print(dict(os.environ))")
        finally:
            del os.environ["SECRET_KEY"]
        self.assertNotIn("do-not-leak", result.stdout)

    def test_endless_loop_is_stopped(self):
        started = time.time()
        result = self.run_code("while True: pass")
        self.assertEqual(result.status, "timeout")
        self.assertLess(time.time() - started, evaluator.time_limit() + 15)

    def test_sleep_is_stopped(self):
        self.assertEqual(self.run_code("import time; time.sleep(600)").status, "timeout")

    def test_memory_bomb(self):
        self.assert_blocked("x = bytearray(2 * 1024**3); print('allocated')")

    def test_output_flood(self):
        result = self.run_code("while True: print('A' * 1000)")
        self.assertEqual(result.status, "output_limit")
        self.assertLessEqual(len(result.stdout), evaluator.OUTPUT_LIMIT)

    def test_fork_bomb_is_contained(self):
        self.assert_blocked("import os\nwhile True: os.fork()")
        self.assertEqual(self.run_code("print('still fine')").status, "ok")

    def test_no_containers_left_behind(self):
        self.run_code("while True: pass")
        time.sleep(2)
        left = subprocess.run(["docker", "ps", "-aq", "--filter", "name=mdc-"],
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(left, "")


if __name__ == "__main__":
    unittest.main()
