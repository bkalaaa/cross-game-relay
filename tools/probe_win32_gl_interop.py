"""Standalone Step 2A probe for Windows OpenGL 4.6 + Win32/DX interop readiness.

Verifies on Windows (target RTX 3060 Ti):
  1. Primary DXGI hardware AdapterLuid via ctypes.
  2. moderngl standalone OpenGL 4.6 context creation.
  3. GL_EXT_memory_object_win32, GL_EXT_semaphore_win32, and WGL_NV_DX_interop2
     extension presence and wglGetProcAddress function pointer resolution.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from relay.transport.gpu_win32 import query_dxgi_primary_adapter_luid  # noqa: E402

_SW_KEYWORDS = ("llvmpipe", "softpipe", "swrast", "swiftshader", "basic render", "warp", "gdi generic")

REQUIRED_EXT_MEMORY_PROCS = (
    "glCreateMemoryObjectsEXT",
    "glImportMemoryWin32HandleEXT",
    "glTexStorageMem2DEXT",
    "glDeleteMemoryObjectsEXT",
)
REQUIRED_EXT_SEMAPHORE_PROCS = (
    "glGenSemaphoresEXT",
    "glImportSemaphoreWin32HandleEXT",
    "glSemaphoreParameterui64vEXT",
    "glWaitSemaphoreEXT",
    "glSignalSemaphoreEXT",
    "glDeleteSemaphoresEXT",
)
OPTIONAL_WGL_INTEROP2_PROCS = (
    "wglDXOpenDeviceNV",
    "wglDXCloseDeviceNV",
    "wglDXRegisterObjectNV",
    "wglDXUnregisterObjectNV",
    "wglDXLockObjectsNV",
    "wglDXUnlockObjectsNV",
)
GL_EXTENSIONS = (
    "GL_EXT_memory_object",
    "GL_EXT_memory_object_win32",
    "GL_EXT_semaphore",
    "GL_EXT_semaphore_win32",
)
WGL_EXTENSIONS = (
    "WGL_NV_DX_interop",
    "WGL_NV_DX_interop2",
)


def _provenance_tag(renderer: str, version: str) -> str:
    low = renderer.lower()
    kind = "SW" if any(k in low for k in _SW_KEYWORDS) else "HW"
    return f"[{kind}: {renderer}, GL {version}]"


def _resolve_wgl_procs(names: tuple[str, ...]) -> dict[str, bool]:
    if sys.platform != "win32":
        return {name: False for name in names}
    opengl32 = ctypes.windll.opengl32
    get_proc = opengl32.wglGetProcAddress
    get_proc.argtypes = [ctypes.c_char_p]
    get_proc.restype = ctypes.c_void_p
    results: dict[str, bool] = {}
    invalid_ptrs = {0, 1, 2, 3, (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1}
    for name in names:
        ptr = int(get_proc(name.encode("ascii")) or 0)
        results[name] = ptr not in invalid_ptrs
    return results


def _query_wgl_extensions() -> set[str]:
    if sys.platform != "win32":
        return set()
    try:
        opengl32 = ctypes.windll.opengl32
        get_proc = opengl32.wglGetProcAddress
        get_proc.argtypes = [ctypes.c_char_p]
        get_proc.restype = ctypes.c_void_p
        get_dc = opengl32.wglGetCurrentDC
        get_dc.argtypes = []
        get_dc.restype = ctypes.c_void_p

        fn_ptr = get_proc(b"wglGetExtensionsStringARB")
        hdc = get_dc()
        if not fn_ptr or not hdc:
            return set()
        proto = ctypes.WINFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p)
        raw = proto(fn_ptr)(hdc)
        if not raw:
            return set()
        return set(raw.decode("ascii", errors="ignore").split())
    except Exception:
        return set()


def run_probe() -> dict[str, Any]:
    report: dict[str, Any] = {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "adapter_luid": query_dxgi_primary_adapter_luid(),
        "gl_46_ok": False,
        "gl_renderer": "unknown",
        "gl_vendor": "unknown",
        "gl_version": "unknown",
        "gl_extensions": {},
        "wgl_extensions": {},
        "memory_object_procs": {},
        "semaphore_procs": {},
        "wgl_dx_interop2_procs": {},
        "step2a_ready": False,
    }

    if sys.platform != "win32":
        report["status"] = "skipped_non_windows"
        return report

    ctx = None
    try:
        import moderngl

        try:
            ctx = moderngl.create_standalone_context(require=460)
            report["gl_46_ok"] = True
        except Exception as exc:
            report["gl_46_error"] = str(exc)
            ctx = moderngl.create_standalone_context(require=330)

        with ctx:
            info = ctx.info
            report["gl_renderer"] = str(info.get("GL_RENDERER", "unknown"))
            report["gl_vendor"] = str(info.get("GL_VENDOR", "unknown"))
            report["gl_version"] = str(info.get("GL_VERSION", "unknown"))

            exts = set(getattr(ctx, "extensions", set()))
            wgl_exts = _query_wgl_extensions()
            all_exts = exts | wgl_exts

            report["gl_extensions"] = {name: (name in all_exts) for name in GL_EXTENSIONS}
            report["wgl_extensions"] = {name: (name in all_exts) for name in WGL_EXTENSIONS}
            report["memory_object_procs"] = _resolve_wgl_procs(REQUIRED_EXT_MEMORY_PROCS)
            report["semaphore_procs"] = _resolve_wgl_procs(REQUIRED_EXT_SEMAPHORE_PROCS)
            report["wgl_dx_interop2_procs"] = _resolve_wgl_procs(OPTIONAL_WGL_INTEROP2_PROCS)

            primary_ok = (
                report["gl_46_ok"]
                and report["adapter_luid"] is not None
                and all(report["gl_extensions"].values())
                and all(report["memory_object_procs"].values())
                and all(report["semaphore_procs"].values())
            )
            fallback_ok = (
                report["gl_46_ok"]
                and report["adapter_luid"] is not None
                and report["wgl_extensions"].get("WGL_NV_DX_interop2", False)
                and all(report["wgl_dx_interop2_procs"].values())
            )
            report["step2a_ready"] = bool(primary_ok or fallback_ok)
            report["primary_ext_path_ready"] = bool(primary_ok)
            report["fallback_wgl_interop2_ready"] = bool(fallback_ok)
            report["status"] = "ready" if report["step2a_ready"] else "incomplete"
    except Exception as exc:
        report["status"] = "error"
        report["error"] = str(exc)
    finally:
        if ctx is not None:
            try:
                ctx.release()
            except Exception:
                pass
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Relay Step 2A Win32 GL interop readiness probe")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    args = parser.parse_args()

    report = run_probe()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("=== Relay Step 2A Win32 GL Interop Probe ===")
        if report["status"] == "skipped_non_windows":
            print(f"[SW/non-win32: {report['platform']}] Win32 GL interop probe skipped (Windows-only).")
            return 0
        tag = _provenance_tag(report["gl_renderer"], report["gl_version"])
        print(f"Provenance: {tag}")
        print(f"DXGI Primary AdapterLuid: {report['adapter_luid']}")
        print(f"GL 4.6 Context: {report['gl_46_ok']}")
        if report.get("error"):
            print(f"Error: {report['error']}")
        for label, key in (
            ("GL Extensions", "gl_extensions"),
            ("WGL Extensions", "wgl_extensions"),
            ("EXT_memory_object_win32 procs", "memory_object_procs"),
            ("EXT_semaphore_win32 procs", "semaphore_procs"),
            ("WGL_NV_DX_interop2 procs", "wgl_dx_interop2_procs"),
        ):
            print(f"{label}:")
            for name, present in report[key].items():
                print(f"  [{'OK' if present else 'MISSING'}] {name}")
        print(f"Step 2A Ready: {report['step2a_ready']} (status={report['status']})")
    return 0 if report["status"] in ("ready", "skipped_non_windows") else 1


if __name__ == "__main__":
    raise SystemExit(main())
