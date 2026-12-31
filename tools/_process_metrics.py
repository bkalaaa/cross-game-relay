"""Process resource counters and termination (Windows, Linux) for the verifiers and conformance.

Engine-agnostic: callers pass the pid that Relay spawned. That pid is often only a launcher. On
Windows, a virtual environment's ``python.exe`` starts the real interpreter as a child process, and
packaged games commonly use a bootstrapper. ``process_tree`` therefore finds the processes that
actually do the work, and callers MUST measure (or kill) all of them.
"""

from __future__ import annotations

import ctypes
import os
import re
import signal
import sys
import time
from pathlib import Path
from typing import Any

_PROCESS_TERMINATE = 0x1
_PROCESS_QUERY_INFORMATION = 0x400
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x100000
_ERROR_INVALID_PARAMETER = 87  # OpenProcess: no such pid
_TH32CS_SNAPPROCESS = 0x2
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_PROCESS_HANDLE_INFORMATION = 51  # NtQueryInformationProcess, since Windows 8
_OBJECT_TYPES_INFORMATION = 3  # NtQueryObject
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
_MAX_NT_BUFFER = 64 << 20

_GPU_DEDICATED_COUNTER = r"\GPU Process Memory(*)\Dedicated Usage"
_GPU_INSTANCE_RE = re.compile(r"pid_(\d+)_", re.IGNORECASE)
_PDH_FMT_LARGE_NOSCALE = 0x400 | 0x1000  # plain bytes, never the counter's display scale
_PDH_MORE_DATA = 0x800007D2
_PDH_VALID_STATUSES = (0x0, 0x1)  # PDH_CSTATUS_VALID_DATA, PDH_CSTATUS_NEW_DATA


class CounterUnavailable(RuntimeError):
    """This machine cannot report the requested counter; the value is unknown, not zero."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class _ProcessMemoryCountersEx(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_uint16 * 260),
    ]


class _PdhValueUnion(ctypes.Union):
    _fields_ = [
        ("longValue", ctypes.c_int32),
        ("doubleValue", ctypes.c_double),
        ("largeValue", ctypes.c_int64),
        ("stringValue", ctypes.c_void_p),
    ]


class _PdhCounterValue(ctypes.Structure):
    _fields_ = [("CStatus", ctypes.c_uint32), ("value", _PdhValueUnion)]


class _PdhCounterValueItemW(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _PdhCounterValue)]


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_uint16),
        ("MaximumLength", ctypes.c_uint16),
        ("Buffer", ctypes.c_void_p),
    ]


class _ObjectTypeInformation(ctypes.Structure):
    _fields_ = [
        ("TypeName", _UnicodeString),
        ("Counters", ctypes.c_uint32 * 12),
        ("InvalidAttributes", ctypes.c_uint32),
        ("GenericMapping", ctypes.c_uint32 * 4),
        ("ValidAccessMask", ctypes.c_uint32),
        ("SecurityRequired", ctypes.c_uint8),
        ("MaintainHandleCount", ctypes.c_uint8),
        ("TypeIndex", ctypes.c_uint8),
        ("ReservedByte", ctypes.c_uint8),
        ("PoolType", ctypes.c_uint32),
        ("DefaultPagedPoolCharge", ctypes.c_uint32),
        ("DefaultNonPagedPoolCharge", ctypes.c_uint32),
    ]


class _ProcessHandleEntry(ctypes.Structure):
    _fields_ = [
        ("HandleValue", ctypes.c_void_p),
        ("HandleCount", ctypes.c_size_t),
        ("PointerCount", ctypes.c_size_t),
        ("GrantedAccess", ctypes.c_uint32),
        ("ObjectTypeIndex", ctypes.c_uint32),
        ("HandleAttributes", ctypes.c_uint32),
        ("Reserved", ctypes.c_uint32),
    ]


def _load_ntdll() -> Any:
    ntdll = ctypes.WinDLL("ntdll")
    handle, ulong = ctypes.c_void_p, ctypes.c_uint32
    for fn in (ntdll.NtQueryInformationProcess, ntdll.NtQueryObject):
        fn.argtypes = [handle, ulong, ctypes.c_void_p, ulong, ctypes.POINTER(ulong)]
        fn.restype = ulong  # NTSTATUS, read as unsigned
    return ntdll


def _load_kernel32() -> Any:
    # A private WinDLL instance: ctypes.windll shares argtypes with every other user of it.
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
    k32.OpenProcess.argtypes = [dword, boolean, dword]
    k32.OpenProcess.restype = handle
    k32.CloseHandle.argtypes = [handle]
    k32.CloseHandle.restype = boolean
    k32.GetProcessHandleCount.argtypes = [handle, ctypes.POINTER(dword)]
    k32.GetProcessHandleCount.restype = boolean
    k32.K32GetProcessMemoryInfo.argtypes = [handle, ctypes.c_void_p, dword]
    k32.K32GetProcessMemoryInfo.restype = boolean
    k32.GetProcessTimes.argtypes = [handle] + [ctypes.POINTER(ctypes.c_uint64)] * 4
    k32.GetProcessTimes.restype = boolean
    k32.TerminateProcess.argtypes = [handle, dword]
    k32.TerminateProcess.restype = boolean
    k32.WaitForSingleObject.argtypes = [handle, dword]
    k32.WaitForSingleObject.restype = dword
    k32.CreateToolhelp32Snapshot.argtypes = [dword, dword]
    k32.CreateToolhelp32Snapshot.restype = handle
    for fn in (k32.Process32FirstW, k32.Process32NextW):
        fn.argtypes = [handle, ctypes.POINTER(_ProcessEntry32W)]
        fn.restype = boolean
    return k32


def _load_pdh() -> Any:
    pdh = ctypes.WinDLL("pdh")
    handle, dword = ctypes.c_void_p, ctypes.c_uint32
    pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(handle)]
    pdh.PdhAddEnglishCounterW.argtypes = [
        handle, ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(handle),
    ]
    pdh.PdhCollectQueryData.argtypes = [handle]
    pdh.PdhGetFormattedCounterArrayW.argtypes = [
        handle, dword, ctypes.POINTER(dword), ctypes.POINTER(dword), ctypes.c_void_p,
    ]
    pdh.PdhCloseQuery.argtypes = [handle]
    for name in (
        "PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData",
        "PdhGetFormattedCounterArrayW", "PdhCloseQuery",
    ):
        getattr(pdh, name).restype = dword  # PDH_STATUS, read as unsigned
    return pdh


class _OpenedProcess:
    """Handle to a process; raises OSError if the process no longer exists."""

    def __init__(self, k32: Any, pid: int, access: int = _PROCESS_QUERY_LIMITED_INFORMATION) -> None:
        self._k32 = k32
        self.handle = k32.OpenProcess(access, 0, int(pid))
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def __enter__(self) -> Any:
        return self.handle

    def __exit__(self, *_exc: Any) -> None:
        self._k32.CloseHandle(self.handle)


def _proc_status_kib(pid: int, *fields: str) -> int:
    text = Path(f"/proc/{int(pid)}/status").read_text(encoding="utf-8")
    values = dict(line.split(":", 1) for line in text.splitlines() if ":" in line)
    return sum(int(values[f].split()[0]) for f in fields if f in values)


def process_handle_count(pid: int) -> int:
    """Open kernel handles of one process (file descriptors on Linux)."""
    if sys.platform != "win32":
        return len(os.listdir(f"/proc/{int(pid)}/fd"))
    k32 = _load_kernel32()
    with _OpenedProcess(k32, pid) as handle:
        count = ctypes.c_uint32(0)
        if not k32.GetProcessHandleCount(handle, ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(count.value)


def _nt_query(query: Any, handle: Any, info_class: int, what: str) -> Any:
    """Buffer filled by an NtQuery* function, which says how much room it needs only by failing."""
    size = 1 << 16
    while True:
        buffer, needed = ctypes.create_string_buffer(size), ctypes.c_uint32(0)
        status = int(query(handle, info_class, buffer, size, ctypes.byref(needed))) & 0xFFFFFFFF
        if status == 0:
            return buffer
        if status != _STATUS_INFO_LENGTH_MISMATCH or size >= _MAX_NT_BUFFER:
            raise CounterUnavailable(f"{what} failed: 0x{status:08X}", status)
        size = min(max(2 * size, needed.value + 4096), _MAX_NT_BUFFER)


def _win32_object_type_names(ntdll: Any) -> dict[int, str]:
    buffer = _nt_query(ntdll.NtQueryObject, None, _OBJECT_TYPES_INFORMATION, "NtQueryObject(types)")
    align = ctypes.sizeof(ctypes.c_void_p)
    names: dict[int, str] = {}
    offset = align  # after the number of types
    for _ in range(ctypes.c_uint32.from_buffer(buffer).value):
        info = _ObjectTypeInformation.from_buffer(buffer, offset)
        name = ctypes.string_at(info.TypeName.Buffer, info.TypeName.Length)
        names[info.TypeIndex] = name.decode("utf-16-le")
        # The name follows the structure, and the next structure starts aligned after the name.
        end = offset + ctypes.sizeof(info) + info.TypeName.MaximumLength
        offset = -(-end // align) * align
    return names


def process_handle_types(pid: int) -> dict[str, int]:
    """Open handles of one process by object type (Windows: Event, File, Thread, ...).

    Diagnostic only: it relies on NT calls that Microsoft does not document fully. Raises OSError if
    the process has exited and CounterUnavailable if this system cannot tell.
    """
    counts: dict[str, int] = {}
    if sys.platform != "win32":
        root = f"/proc/{int(pid)}/fd"
        for fd in os.listdir(root):
            try:
                target = os.readlink(f"{root}/{fd}")
            except OSError:
                continue  # closed since, like the one that lists this directory
            kind = target if target.startswith("anon_inode:") else target.split(":", 1)[0]
            if target.startswith("/"):
                kind = "device" if target.startswith("/dev/") else "file"
            counts[kind] = counts.get(kind, 0) + 1
        return counts
    ntdll = _load_ntdll()
    with _OpenedProcess(_load_kernel32(), pid, _PROCESS_QUERY_INFORMATION) as handle:
        buffer = _nt_query(
            ntdll.NtQueryInformationProcess, handle, _PROCESS_HANDLE_INFORMATION,
            "NtQueryInformationProcess(handles)",
        )
    names = _win32_object_type_names(ntdll)
    number = ctypes.c_size_t.from_buffer(buffer).value
    entries = (_ProcessHandleEntry * number).from_buffer(buffer, 2 * ctypes.sizeof(ctypes.c_size_t))
    for entry in entries:
        kind = names.get(entry.ObjectTypeIndex, f"type {entry.ObjectTypeIndex}")
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def process_private_bytes(pid: int) -> int:
    """Memory only this process uses: PrivateUsage on Windows, anonymous RSS plus swap on Linux."""
    if sys.platform != "win32":
        return 1024 * _proc_status_kib(pid, "RssAnon", "VmSwap")
    k32 = _load_kernel32()
    with _OpenedProcess(k32, pid) as handle:
        info = _ProcessMemoryCountersEx()
        info.cb = ctypes.sizeof(info)
        if not k32.K32GetProcessMemoryInfo(handle, ctypes.byref(info), info.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(info.PrivateUsage)


def _win32_start_time(k32: Any, pid: int) -> int | None:
    try:
        with _OpenedProcess(k32, pid) as handle:
            times = [ctypes.c_uint64(0) for _ in range(4)]
            if not k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return None
            return int(times[0].value)
    except OSError:
        return None


def _parent_pids(k32: Any) -> dict[int, int]:
    """Map every running pid to its parent pid."""
    parents: dict[int, int] = {}
    if k32 is None:
        for entry in os.listdir("/proc"):
            if entry.isdigit():
                try:
                    parents[int(entry)] = _proc_ppid(int(entry))
                except (OSError, ValueError):
                    continue  # exited while listing
        return parents
    snapshot = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, _INVALID_HANDLE_VALUE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry32 = _ProcessEntry32W()
        entry32.dwSize = ctypes.sizeof(entry32)
        more = k32.Process32FirstW(snapshot, ctypes.byref(entry32))
        while more:
            parents[int(entry32.th32ProcessID)] = int(entry32.th32ParentProcessID)
            more = k32.Process32NextW(snapshot, ctypes.byref(entry32))
    finally:
        k32.CloseHandle(snapshot)
    return parents


def _proc_ppid(pid: int) -> int:
    # The command name may contain spaces or parentheses, so split after its closing one.
    stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    return int(stat.rsplit(")", 1)[1].split()[1])


def process_tree(root_pid: int) -> list[int]:
    """``root_pid`` followed by all of its running descendants."""
    k32 = _load_kernel32() if sys.platform == "win32" else None
    parents = _parent_pids(k32)
    tree = [int(root_pid)]
    for parent in tree:
        for pid, ppid in sorted(parents.items()):
            if ppid != parent or pid in tree:
                continue
            if k32 is not None:
                # Windows keeps a dead parent's pid, which a newer process may have reused.
                born, parent_born = _win32_start_time(k32, pid), _win32_start_time(k32, parent)
                if born is None or parent_born is None or born < parent_born:
                    continue
            tree.append(pid)
    return tree


def terminate_process_tree(root_pid: int) -> tuple[list[int], int]:
    """Kill ``root_pid`` and all of its descendants without warning.

    Returns the killed pids and the ``time.perf_counter_ns()`` just before the first kill. Killing only
    the root would leave the engine behind a launcher running, or dying at some later time.
    """
    tree = process_tree(root_pid)
    tree.reverse()  # descendants first, so that the engine does not die through its launcher
    if sys.platform != "win32":
        t_kill_ns = time.perf_counter_ns()
        killed = []
        for pid in tree:
            try:
                os.kill(pid, signal.SIGKILL)
                killed.append(pid)
            except ProcessLookupError:
                continue
        if not killed:
            raise ProcessLookupError(f"No process left to terminate below pid {root_pid}")
        return killed, t_kill_ns

    k32 = _load_kernel32()
    opened: list[tuple[int, _OpenedProcess]] = []
    try:
        for pid in tree:
            try:
                process = _OpenedProcess(k32, pid, _PROCESS_TERMINATE | _SYNCHRONIZE)
            except OSError as exc:
                if exc.winerror != _ERROR_INVALID_PARAMETER:
                    raise
                continue
            # An exited process can still be opened while someone, like its Popen, holds a handle.
            if k32.WaitForSingleObject(process.handle, 0) == 0:
                k32.CloseHandle(process.handle)
                continue
            opened.append((pid, process))
        if not opened:
            raise ProcessLookupError(f"No process left to terminate below pid {root_pid}")
        t_kill_ns = time.perf_counter_ns()
        for pid, process in opened:
            if not k32.TerminateProcess(process.handle, 1):
                error = ctypes.WinError(ctypes.get_last_error())
                # Access is denied to a process that is already exiting, like a launcher whose child died.
                if k32.WaitForSingleObject(process.handle, 1000) != 0:
                    raise error
        return [pid for pid, _ in opened], t_kill_ns
    finally:
        for _, process in opened:
            k32.CloseHandle(process.handle)


def pdh_instance_values(counter_path: str, pdh: Any = None) -> list[tuple[str, int]]:
    """Read every instance of a wildcard counter (English name) as ``(instance, value)``.

    One collection is enough because this is only used for gauges, not for rates.
    """
    if pdh is None:
        if sys.platform != "win32":
            raise CounterUnavailable("Performance counters are Windows-only")
        pdh = _load_pdh()

    def _check(status: int, call: str) -> None:
        if status != 0:
            code = int(status) & 0xFFFFFFFF
            raise CounterUnavailable(f"{call}({counter_path}) failed: 0x{code:08X}", code)

    query, counter = ctypes.c_void_p(), ctypes.c_void_p()
    _check(pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)), "PdhOpenQueryW")
    try:
        _check(
            pdh.PdhAddEnglishCounterW(query, counter_path, 0, ctypes.byref(counter)),
            "PdhAddEnglishCounterW",
        )
        _check(pdh.PdhCollectQueryData(query), "PdhCollectQueryData")
        size, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
        buffer: Any = None
        for _ in range(3):  # the instance list can grow between the two calls
            status = pdh.PdhGetFormattedCounterArrayW(
                counter, _PDH_FMT_LARGE_NOSCALE, ctypes.byref(size), ctypes.byref(count), buffer
            )
            if int(status) & 0xFFFFFFFF != _PDH_MORE_DATA:
                break
            buffer = ctypes.create_string_buffer(size.value)
        _check(status, "PdhGetFormattedCounterArrayW")
        if buffer is None or count.value == 0:
            return []
        items = ctypes.cast(buffer, ctypes.POINTER(_PdhCounterValueItemW))
        return [
            (str(items[i].szName), int(items[i].FmtValue.value.largeValue))
            for i in range(count.value)
            if items[i].FmtValue.CStatus in _PDH_VALID_STATUSES
        ]
    finally:
        pdh.PdhCloseQuery(query)


def dedicated_vram_by_pid() -> dict[int, int]:
    """Dedicated GPU memory in bytes per pid, summed over adapters (WDDM ``GPU Process Memory``).

    A pid without an entry uses no GPU or cannot be measured; callers must not read that as zero.
    Raises CounterUnavailable if the machine has no such counter.
    """
    usage: dict[int, int] = {}
    for instance, value in pdh_instance_values(_GPU_DEDICATED_COUNTER):
        match = _GPU_INSTANCE_RE.match(instance)
        if match:
            pid = int(match.group(1))
            usage[pid] = usage.get(pid, 0) + value
    return usage
