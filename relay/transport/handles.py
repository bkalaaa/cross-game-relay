"""OS-specific GPU handle-transfer primitives for Linux and Windows."""

from __future__ import annotations

import array
import ctypes
import os
import socket
import sys

PROCESS_DUP_HANDLE = 0x0040
DUPLICATE_SAME_ACCESS = 0x0002


def _require_unix_socket(sock: socket.socket) -> None:
    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None or sock.family != af_unix:
        raise ValueError("SCM_RIGHTS FD passing requires an AF_UNIX socket")


def send_fds_unix(sock: socket.socket, payload: bytes, fds: list[int]) -> int:
    """Send payload and kernel file descriptors over an AF_UNIX socket using SCM_RIGHTS."""
    _require_unix_socket(sock)
    if not hasattr(socket, "SCM_RIGHTS") or not hasattr(sock, "sendmsg"):
        raise NotImplementedError("SCM_RIGHTS sendmsg is not available on this platform")
    if not payload:
        raise ValueError("payload must be non-empty when sending SCM_RIGHTS ancillary data")
    for fd in fds:
        if isinstance(fd, bool) or not isinstance(fd, int) or fd < 0:
            raise ValueError(f"Invalid file descriptor: {fd!r}")

    ancdata = []
    if fds:
        fd_array = array.array("i", fds)
        ancdata.append((socket.SOL_SOCKET, socket.SCM_RIGHTS, fd_array))
    return sock.sendmsg([payload], ancdata)


def recv_fds_unix(
    sock: socket.socket,
    max_fds: int,
    bufsize: int = 4096,
) -> tuple[bytes, list[int]]:
    """Receive payload and kernel file descriptors over an AF_UNIX socket using SCM_RIGHTS."""
    _require_unix_socket(sock)
    if not hasattr(socket, "SCM_RIGHTS") or not hasattr(sock, "recvmsg"):
        raise NotImplementedError("SCM_RIGHTS recvmsg is not available on this platform")
    if max_fds < 0:
        raise ValueError("max_fds must be non-negative")
    if bufsize <= 0:
        raise ValueError("bufsize must be positive")

    int_size = array.array("i").itemsize
    ancbufsize = socket.CMSG_SPACE(max_fds * int_size) if max_fds > 0 else 0
    msg, ancdata, flags, _ = sock.recvmsg(bufsize, ancbufsize)

    received: list[int] = []
    for cmsg_level, cmsg_type, cmsg_data in ancdata:
        if cmsg_level == socket.SOL_SOCKET and cmsg_type == socket.SCM_RIGHTS:
            fd_array = array.array("i")
            usable = len(cmsg_data) - (len(cmsg_data) % int_size)
            fd_array.frombytes(cmsg_data[:usable])
            received.extend(fd_array)

    trunc_flag = getattr(socket, "MSG_CTRUNC", 0)
    if flags & trunc_flag:
        for fd in received:
            try:
                os.close(fd)
            except OSError:
                pass
        raise RuntimeError("SCM_RIGHTS ancillary buffer truncated (MSG_CTRUNC)")

    if len(received) > max_fds:
        for fd in received:
            try:
                os.close(fd)
            except OSError:
                pass
        raise RuntimeError(f"Received {len(received)} FDs, exceeding max_fds={max_fds}")

    return msg, received


def duplicate_handle_to_child(source_handle: int, child_pid: int) -> int:
    """Duplicate a Win32 NT handle into child_pid using DUPLICATE_SAME_ACCESS.

    The source handle stays open in the caller; both host and child must close
    their own handle copies after GPU import completes.
    """
    if sys.platform != "win32":
        raise NotImplementedError("duplicate_handle_to_child is Windows-only")
    if not source_handle:
        raise ValueError("source_handle must be non-zero")
    if child_pid <= 0:
        raise ValueError("child_pid must be positive")

    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.DuplicateHandle.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint32,
    ]
    kernel32.DuplicateHandle.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    target_proc = kernel32.OpenProcess(PROCESS_DUP_HANDLE, 0, int(child_pid))
    if not target_proc:
        raise ctypes.WinError()
    try:
        dup_handle = ctypes.c_void_p()
        ok = kernel32.DuplicateHandle(
            kernel32.GetCurrentProcess(),
            ctypes.c_void_p(int(source_handle)),
            target_proc,
            ctypes.byref(dup_handle),
            0,
            0,
            DUPLICATE_SAME_ACCESS,
        )
        if not ok:
            raise ctypes.WinError()
        result = int(dup_handle.value or 0)
        if not result:
            raise OSError("DuplicateHandle succeeded but returned a null handle")
        return result
    finally:
        kernel32.CloseHandle(target_proc)


def close_win32_handle(handle: int) -> None:
    """Close a Win32 NT handle."""
    if sys.platform != "win32":
        raise NotImplementedError("close_win32_handle is Windows-only")
    if not handle:
        return
    kernel32 = ctypes.windll.kernel32
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    ok = kernel32.CloseHandle(ctypes.c_void_p(int(handle)))
    if not ok:
        raise ctypes.WinError()
