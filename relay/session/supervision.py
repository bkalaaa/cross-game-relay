"""Process supervision and raw non-blocking socket buffering for Relay.

Implements Phase 1 (W1.1 & W1.3) invariants from docs/SYSTEM_DESIGN_AGENTS.md:
- Windows: Win32 Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0 orphans).
- Linux: start_new_session + PR_SET_PDEATHSIG(SIGTERM) + bounded terminate->kill->wait.
- SocketBuffer: raw socket.recv() + bytearray accumulation (NEVER selectors + makefile).
"""

from __future__ import annotations

import ctypes
import os
import selectors
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any, Collection


# ---------------------------------------------------------------------------
# Win32 Job Object supervision (Windows)
# ---------------------------------------------------------------------------

class _Win32JobObject:
    """Assigns spawned child processes to a Job Object that kills them on close."""

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JobObjectExtendedLimitInformation = 9

    def __init__(self) -> None:
        self._handle: int | None = None
        if sys.platform != "win32":
            return

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise OSError("CreateJobObjectW failed")

        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION layout (64-bit Windows)
        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            handle,
            self.JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(handle)
            raise OSError("SetInformationJobObject failed")
        self._handle = handle

    def assign(self, proc: subprocess.Popen[Any]) -> None:
        if sys.platform != "win32" or not self._handle:
            return
        proc_handle = getattr(proc, "_handle", None)
        if proc_handle:
            ctypes.windll.kernel32.AssignProcessToJobObject(
                self._handle, ctypes.c_void_p(int(proc_handle))
            )

    def close(self) -> None:
        if sys.platform == "win32" and self._handle:
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None


def _linux_set_pdeathsig() -> None:
    """Set PR_SET_PDEATHSIG(SIGTERM) on Linux child processes."""
    if not sys.platform.startswith("linux"):
        return
    try:
        libc = ctypes.CDLL("libc.so.6")
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
    except Exception:
        pass


class AdapterFailure(RuntimeError):
    """An adapter's process could not start, ended, or never connected.

    The program itself did nothing wrong, so the message is all that its user needs.
    """


class AdapterStartTimeout(AdapterFailure, TimeoutError):
    """Not all adapters connected in time."""


LOG_EXCERPT_LINES = 15


class ProcessSupervisor:
    """Manages child adapter processes with log files and guaranteed cleanup."""

    def __init__(self, log_dir: Path | None = None) -> None:
        self.log_dir = log_dir
        self.children: list[subprocess.Popen[Any]] = []
        self._log_files: list[IO[bytes]] = []
        self._job = _Win32JobObject()

    def spawn(
        self,
        cmd: list[str],
        adapter_id: str,
        env: dict[str, str] | None = None,
    ) -> subprocess.Popen[Any]:
        stdout_target: Any = subprocess.DEVNULL
        stderr_target: Any = subprocess.DEVNULL
        if self.log_dir is not None:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.log_dir / f"{adapter_id}.log"
            fh = open(log_path, "wb")
            self._log_files.append(fh)
            stdout_target = fh
            stderr_target = subprocess.STDOUT

        kwargs: dict[str, Any] = {
            "stdout": stdout_target,
            "stderr": stderr_target,
            "env": env,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
            if sys.platform.startswith("linux"):
                kwargs["preexec_fn"] = _linux_set_pdeathsig

        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as exc:
            raise AdapterFailure(
                f"Cannot start adapter {adapter_id!r}: {exc.strerror or exc} ({cmd[0]!r}). Is its program "
                "installed, and its path right?"
            ) from exc
        self._job.assign(proc)
        self.children.append(proc)
        return proc

    def check_alive(self, ignore: Collection[int] = ()) -> tuple[int, int] | None:
        """Return (index, returncode) of the first exited child whose index is not in `ignore`."""
        for idx, proc in enumerate(self.children):
            if idx in ignore:
                continue
            rc = proc.poll()
            if rc is not None:
                return idx, rc
        return None

    def log_excerpt(self, adapter_id: str) -> str:
        """The last lines that an adapter printed, to append to a message about its end."""
        if self.log_dir is None:
            return ". Set an output folder (--out-dir DIR) to see what it prints"
        path = self.log_dir / f"{adapter_id}.log"
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - 4000))
                lines = fh.read().decode("utf-8", errors="replace").splitlines()[-LOG_EXCERPT_LINES:]
        except OSError:
            return ""
        if not lines:
            return f". It printed nothing ({path})"
        return f". The end of {path}:\n" + "\n".join(f"  | {line}" for line in lines)

    def has_exited(self, index: int) -> bool:
        """True if the child at ``index`` was spawned and its process has ended."""
        return index < len(self.children) and self.children[index].poll() is not None

    def close(self, timeout_s: float = 2.0) -> None:
        for proc in self.children:
            if proc.poll() is not None:
                continue
            try:
                proc.wait(timeout=min(1.0, timeout_s))
            except subprocess.TimeoutExpired:
                self._terminate_proc(proc, timeout_s)
        self._job.close()
        for fh in self._log_files:
            try:
                fh.close()
            except OSError:
                pass
        self._log_files.clear()
        self.children.clear()

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[Any], timeout_s: float) -> None:
        try:
            if sys.platform != "win32":
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    return
                except OSError:
                    proc.terminate()
            else:
                proc.terminate()
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            try:
                if sys.platform != "win32":
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except ProcessLookupError:
                        return
                    except OSError:
                        proc.kill()
                else:
                    proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Raw non-blocking socket buffer (NEVER mixes selectors with makefile("rb"))
# ---------------------------------------------------------------------------

class SocketBuffer:
    """Explicit bytearray accumulator over raw socket.recv()."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = bytearray()

    def recv_some(self, max_bytes: int = 262144) -> int:
        """Read available bytes from socket into internal buffer. Returns count or 0 on EOF."""
        chunk = self.sock.recv(max_bytes)
        if not chunk:
            return 0
        self.buf.extend(chunk)
        return len(chunk)

    def try_read_line(self, max_len: int = 512) -> bytes | None:
        """Pop a newline-terminated line if completely buffered, else None."""
        nl = self.buf.find(b"\n")
        if nl == -1:
            if len(self.buf) > max_len:
                raise ValueError(f"Line exceeded {max_len} bytes without newline")
            return None
        if nl + 1 > max_len:
            raise ValueError(f"Line exceeded {max_len} bytes")
        line = bytes(self.buf[: nl + 1])
        del self.buf[: nl + 1]
        return line

    def try_read_exact(self, n: int) -> bytes | None:
        """Pop exactly n bytes if buffered, else None."""
        if len(self.buf) < n:
            return None
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def send_all(self, data: bytes, timeout_s: float = 5.0) -> None:
        """Write all bytes reliably on blocking or non-blocking sockets."""
        view = memoryview(data)
        total = len(view)
        sent = 0
        deadline = time.monotonic() + timeout_s
        sel: selectors.BaseSelector | None = None
        try:
            while sent < total:
                try:
                    n = self.sock.send(view[sent:])
                except InterruptedError:
                    continue
                except BlockingIOError:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError(f"Timed out sending {total - sent}/{total} bytes")
                    if sel is None:
                        sel = selectors.DefaultSelector()
                        sel.register(self.sock, selectors.EVENT_WRITE)
                    events = sel.select(timeout=min(0.25, rem))
                    if not events and time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out sending {total - sent}/{total} bytes")
                    continue
                if n == 0:
                    raise RuntimeError("Socket connection closed during send")
                sent += n
        finally:
            if sel is not None:
                sel.close()

    def read_line_blocking(self, timeout_s: float = 10.0, max_len: int = 512) -> bytes:
        """Blocking helper using raw recv() (safe before switching to selectors)."""
        prev_timeout = self.sock.gettimeout()
        self.sock.settimeout(timeout_s)
        try:
            while True:
                line = self.try_read_line(max_len=max_len)
                if line is not None:
                    return line
                n = self.recv_some(4096)
                if n == 0:
                    return b""
        finally:
            self.sock.settimeout(prev_timeout)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
