"""Windows-only environment & Win32 supervision smoke tests.

These tests run exclusively in the Windows testing environment (.github/workflows/test-windows.yml)
and validate Windows-specific capabilities required by ROADMAP.md (64-bit runtime, Win32 Job Object
API for orphan process supervision, and core engine package availability).
"""

import ctypes
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@unittest.skipUnless(sys.platform == "win32", "Windows-only test suite")
class WindowsEnvironmentTests(unittest.TestCase):
    def test_64bit_windows_python(self):
        self.assertEqual(platform.architecture()[0], "64bit")
        self.assertGreaterEqual(sys.version_info[:2], (3, 12))

    def test_win32_job_object_api_available(self):
        kernel32 = ctypes.windll.kernel32
        job = kernel32.CreateJobObjectW(None, None)
        self.assertNotEqual(job, 0, "CreateJobObjectW failed")
        closed = kernel32.CloseHandle(job)
        self.assertNotEqual(closed, 0, "CloseHandle on Job Object failed")

    def test_core_dependencies_importable(self):
        import numpy
        import panda3d.core
        import pygame

        self.assertTrue(hasattr(numpy, "ndarray"))
        self.assertTrue(hasattr(panda3d.core, "GraphicsOutput"))
        self.assertTrue(hasattr(pygame, "image"))


@unittest.skipUnless(sys.platform == "win32", "Windows-only test suite")
class ProcessMetricsWin32Tests(unittest.TestCase):
    """The Win32 counters behind the Phase 2 soak gate (tools/_process_metrics.py)."""

    def test_private_bytes_follow_an_allocation(self):
        from tools._process_metrics import process_private_bytes

        before = process_private_bytes(os.getpid())
        self.assertGreater(before, 1 << 20)
        block = bytearray(64 << 20)
        grown = process_private_bytes(os.getpid()) - before
        self.assertGreaterEqual(grown, 60 << 20)
        self.assertLess(grown, 80 << 20)
        del block
        self.assertLess(process_private_bytes(os.getpid()) - before, 16 << 20)

    def test_venv_python_is_a_launcher_and_its_child_is_found(self):
        """Why adapters are measured as process trees: the spawned pid is not the one running Python."""
        from tools._process_metrics import process_tree

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", tmp], check=True)
            proc = subprocess.Popen(
                [
                    str(Path(tmp) / "Scripts" / "python.exe"),
                    "-c",
                    "import os, sys; print(os.getpid(), flush=True); sys.stdin.readline()",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            try:
                interpreter_pid = int(proc.stdout.readline())
                self.assertNotEqual(interpreter_pid, proc.pid)
                self.assertIn(interpreter_pid, process_tree(proc.pid)[1:])
            finally:
                proc.stdin.close()
                proc.wait(timeout=30)
                proc.stdout.close()

    def test_terminate_kills_the_interpreter_behind_the_venv_launcher(self):
        from tools._process_metrics import process_tree, terminate_process_tree

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", tmp], check=True)
            proc = subprocess.Popen(
                [
                    str(Path(tmp) / "Scripts" / "python.exe"),
                    "-c",
                    "import os, time; print(os.getpid(), flush=True); time.sleep(60)",
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            interpreter_pid = int(proc.stdout.readline())
            killed, _ = terminate_process_tree(proc.pid)
            self.assertLessEqual({interpreter_pid, proc.pid}, set(killed))
            proc.communicate(timeout=10)
            self.assertEqual(process_tree(proc.pid), [proc.pid])

    def test_pdh_array_read_on_a_counter_every_machine_has(self):
        from tools._process_metrics import CounterUnavailable, pdh_instance_values

        pids = pdh_instance_values(r"\Process(*)\ID Process")
        self.assertIn(os.getpid(), [value for _, value in pids])
        self.assertTrue(all(name for name, _ in pids))
        with self.assertRaises(CounterUnavailable) as caught:
            pdh_instance_values(r"\Relay No Such Object(*)\Nothing")
        self.assertIsNotNone(caught.exception.status)

    def test_dedicated_vram_is_a_number_or_a_reported_absence(self):
        from tools._process_metrics import CounterUnavailable, dedicated_vram_by_pid

        try:
            usage = dedicated_vram_by_pid()
        except CounterUnavailable as exc:
            # A runner without a GPU may lack the counter set or have no instance of it.
            self.assertIn(
                exc.status,
                (
                    0xC0000BB8,  # PDH_CSTATUS_NO_OBJECT
                    0xC0000BB9,  # PDH_CSTATUS_NO_COUNTER
                    0x800007D1,  # PDH_CSTATUS_NO_INSTANCE
                    0x800007D5,  # PDH_NO_DATA
                    0xC0000BC6,  # PDH_INVALID_DATA
                ),
                str(exc),
            )
            return
        self.assertTrue(all(pid >= 0 and value >= 0 for pid, value in usage.items()), usage)

    def test_handles_are_counted_by_type_and_add_up(self):
        from tools._process_metrics import process_handle_count, process_handle_types

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.CreateEventW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        process_handle_types(os.getpid())  # settle what the first query loads
        before = process_handle_types(os.getpid())
        events = [kernel32.CreateEventW(None, True, False, None) for _ in range(20)]
        try:
            after = process_handle_types(os.getpid())
            total = process_handle_count(os.getpid())
        finally:
            for event in events:
                kernel32.CloseHandle(event)
        self.assertEqual(after["Event"] - before["Event"], 20, (before, after))
        self.assertLessEqual(abs(sum(after.values()) - total), 2, (after, total))


@unittest.skipUnless(sys.platform == "win32", "Windows-only test suite")
class QuickEditWin32Tests(unittest.TestCase):
    CHILD = """
import ctypes, sys
sys.path.insert(0, sys.argv[1])
from tools._verify_common import _load_console_api, quick_edit_off
k32 = _load_console_api()
console = k32.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None)
def mode():
    value = ctypes.c_uint32(0)
    assert k32.GetConsoleMode(console, ctypes.byref(value)), ctypes.get_last_error()
    return value.value
assert k32.SetConsoleMode(console, mode() | 0xC0)
seen = [mode()]
try:
    with quick_edit_off() as changed:
        seen += [int(changed), mode()]
        raise KeyboardInterrupt
except KeyboardInterrupt:
    seen.append(mode())
print(*seen)
"""

    def test_a_real_console_loses_quick_edit_only_inside(self):
        # A console of its own, because this test run may have none. Its output is redirected.
        child = subprocess.run(
            [sys.executable, "-c", self.CHILD, str(ROOT)],
            capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        before, changed, inside, after = map(int, child.stdout.split())
        self.assertEqual(before & 0xC0, 0xC0)
        self.assertEqual((changed, inside), (1, before & ~0x40))
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
