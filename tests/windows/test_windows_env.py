"""Windows-only environment & Win32 supervision smoke tests.

These tests run exclusively in the Windows testing environment (.github/workflows/test-windows.yml)
and validate Windows-specific capabilities required by ROADMAP.md (64-bit runtime, Win32 Job Object
API for orphan process supervision, and core engine package availability).
"""

import ctypes
import platform
import sys
import unittest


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


if __name__ == "__main__":
    unittest.main()
