"""Unit tests for Phase 1 supervision, SocketBuffer, CSV validation, and analysis."""

from __future__ import annotations

import csv
import json
import os
import selectors
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from relay import BENCH_COLUMNS, Session
from supervision import ProcessSupervisor, SocketBuffer

ROOT = Path(__file__).resolve().parent.parent
VALIDATE_SCRIPT = ROOT / "validate_bench.py"
ANALYZE_SCRIPT = ROOT / "analyze_bench.py"


def _make_row(
    *,
    run_id: int = 1,
    segment: str = "partial",
    resolution: str = "640x360",
    renderer_kind: str = "software",
    frame_id: int = 1,
    is_warmup: int = 0,
    side: int = 0,
    aperture_px: int = 42000,
    bytes_rx_total: int = 1382400,
    sun_render_ms: float = 4.0,
    sun_readback_ms: float = 3.0,
    sun_convert_ms: float = 1.0,
    sun_ipc_send_ms: float = 0.5,
    moon_render_ms: float = 5.0,
    moon_readback_ms: float = 3.5,
    moon_convert_ms: float = 1.0,
    moon_ipc_send_ms: float = 0.5,
    e2e_frame_ms: float = 14.0,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "segment": segment,
        "resolution": resolution,
        "renderer_kind": renderer_kind,
        "frame_id": frame_id,
        "is_warmup": is_warmup,
        "side": side,
        "aperture_px": aperture_px,
        "aperture_frac": f"{aperture_px / (640 * 360):.6f}",
        "release_wait_ms": "0.0100",
        "dispatch_ms": "0.1000",
        "sun_render_ms": f"{sun_render_ms:.4f}",
        "sun_readback_ms": f"{sun_readback_ms:.4f}",
        "sun_convert_ms": f"{sun_convert_ms:.4f}",
        "sun_ipc_send_ms": f"{sun_ipc_send_ms:.4f}",
        "moon_render_ms": f"{moon_render_ms:.4f}",
        "moon_readback_ms": f"{moon_readback_ms:.4f}",
        "moon_convert_ms": f"{moon_convert_ms:.4f}",
        "moon_ipc_send_ms": f"{moon_ipc_send_ms:.4f}",
        "host_wait_first_ms": "8.8000",
        "host_wait_second_ms": "1.6000",
        "ipc_overhead_ms": "0.4000",
        "straggler_id": "moon",
        "bytes_rx_total": bytes_rx_total,
        "flip_ms": "0.1500",
        "mask_ms": "0.6000",
        "copy_blend_ms": "0.5000",
        "facade_trim_ms": "0.7000",
        "upload_scale_ms": "0.8000",
        "present_ms": "0.4000",
        "e2e_frame_ms": f"{e2e_frame_ms:.4f}",
        "notes": "uncapped",
    }


def _make_valid_rows(renderer_kind: str = "software") -> list[dict[str, Any]]:
    rows = [
        _make_row(frame_id=1, segment="partial", is_warmup=1, renderer_kind=renderer_kind, e2e_frame_ms=999.0),
        _make_row(frame_id=2, segment="hidden", is_warmup=0, aperture_px=0, renderer_kind=renderer_kind, e2e_frame_ms=13.5),
        _make_row(frame_id=3, segment="hidden", is_warmup=0, aperture_px=0, renderer_kind=renderer_kind, e2e_frame_ms=13.8),
        _make_row(frame_id=4, segment="partial", is_warmup=0, aperture_px=55000, renderer_kind=renderer_kind, e2e_frame_ms=14.0),
        _make_row(frame_id=5, segment="partial", is_warmup=0, aperture_px=65000, renderer_kind=renderer_kind, e2e_frame_ms=14.2),
        _make_row(frame_id=6, segment="fullscreen", is_warmup=0, aperture_px=220000, renderer_kind=renderer_kind, e2e_frame_ms=14.5),
        _make_row(frame_id=7, segment="fullscreen", is_warmup=0, aperture_px=215000, renderer_kind=renderer_kind, e2e_frame_ms=14.1),
    ]
    return rows


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str] | None = None) -> None:
    cols = fieldnames if fieldnames is not None else BENCH_COLUMNS
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row[k] for k in cols if k in row})


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Avoid treating an unreaped zombie as alive on POSIX.
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.exists():
        try:
            content = proc_stat.read_text(encoding="utf-8")
            state = content.rsplit(")", 1)[1].split()[0]
            if state == "Z":
                return False
        except Exception:
            pass
    return True


class SocketBufferTests(unittest.TestCase):
    def _make_pair(self) -> tuple[socket.socket, socket.socket]:
        if hasattr(socket, "socketpair"):
            return socket.socketpair()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        cli = socket.create_connection(srv.getsockname())
        conn, _ = srv.accept()
        srv.close()
        return cli, conn

    def _recv_ready_byte(self, sbuf: SocketBuffer, timeout_s: float = 1.0) -> int:
        deadline = time.monotonic() + timeout_s
        sel = selectors.DefaultSelector()
        try:
            sel.register(sbuf.sock, selectors.EVENT_READ)
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("Timed out waiting for socket readability")
                events = sel.select(timeout=rem)
                if not events:
                    continue
                try:
                    return sbuf.recv_some(64)
                except (BlockingIOError, InterruptedError):
                    continue
        finally:
            sel.close()

    def test_split_and_short_reads(self) -> None:
        sender, receiver = self._make_pair()
        sbuf = SocketBuffer(receiver)
        try:
            receiver.setblocking(False)
            payload = b"HDR 1 0 5\nhello"
            for i in range(len(payload)):
                sender.sendall(payload[i : i + 1])
                n = self._recv_ready_byte(sbuf)
                self.assertEqual(n, 1)
                if i < len(b"HDR 1 0 5\n") - 1:
                    self.assertIsNone(sbuf.try_read_line(max_len=64))
                elif i == len(b"HDR 1 0 5\n") - 1:
                    self.assertEqual(sbuf.try_read_line(max_len=64), b"HDR 1 0 5\n")
                else:
                    if i < len(payload) - 1:
                        self.assertIsNone(sbuf.try_read_exact(5))
                    else:
                        self.assertEqual(sbuf.try_read_exact(5), b"hello")
        finally:
            sbuf.close()
            sender.close()

    def test_coalesced_frames(self) -> None:
        sender, receiver = self._make_pair()
        sbuf = SocketBuffer(receiver)
        try:
            blob = b"1 0 4\nABCD2 1 3\nxyz"
            sender.sendall(blob)
            total = 0
            while total < len(blob):
                total += sbuf.recv_some(4096)

            self.assertEqual(sbuf.try_read_line(max_len=16), b"1 0 4\n")
            self.assertEqual(sbuf.try_read_exact(4), b"ABCD")
            self.assertEqual(sbuf.try_read_line(max_len=16), b"2 1 3\n")
            self.assertEqual(sbuf.try_read_exact(3), b"xyz")
            self.assertIsNone(sbuf.try_read_line())
        finally:
            sbuf.close()
            sender.close()

    def test_max_len_overflow(self) -> None:
        sender, receiver = self._make_pair()
        sbuf = SocketBuffer(receiver)
        try:
            sender.sendall(b"A" * 32)
            total = 0
            while total < 32:
                total += sbuf.recv_some(64)
            with self.assertRaises(ValueError):
                sbuf.try_read_line(max_len=16)
        finally:
            sbuf.close()
            sender.close()

    def test_max_len_overflow_with_newline_buffered(self) -> None:
        sender, receiver = self._make_pair()
        sbuf = SocketBuffer(receiver)
        try:
            blob = b"A" * 32 + b"\n"
            sender.sendall(blob)
            total = 0
            while total < len(blob):
                total += sbuf.recv_some(64)
            with self.assertRaises(ValueError):
                sbuf.try_read_line(max_len=16)
        finally:
            sbuf.close()
            sender.close()

    def test_send_all_nonblocking_large_payload(self) -> None:
        sender, receiver = self._make_pair()
        sbuf = SocketBuffer(sender)
        payload = bytes(range(256)) * 8192  # 2 MiB to exercise partial sends / EAGAIN
        received = bytearray()
        errors: list[BaseException] = []

        def _reader() -> None:
            try:
                while len(received) < len(payload):
                    chunk = receiver.recv(65536)
                    if not chunk:
                        break
                    received.extend(chunk)
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=_reader, daemon=True)
        thread.start()
        try:
            sender.setblocking(False)
            sbuf.send_all(payload, timeout_s=5.0)
            thread.join(timeout=5.0)
            self.assertFalse(errors, f"Reader errors: {errors}")
            self.assertEqual(bytes(received), payload)
        finally:
            sbuf.close()
            receiver.close()


class SupervisionTests(unittest.TestCase):
    def test_launch_fails_fast_on_early_crash_and_leaves_no_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            pid_file = out_dir / "sibling.pid"
            adapters = [
                {
                    "id": "crasher",
                    "title": "CRASHER",
                    "bottom_up": False,
                    "command": [
                        "{python}",
                        "-c",
                        "import sys; sys.stderr.write('boom-early-crash\\n'); sys.stderr.flush(); sys.exit(7)",
                    ],
                },
                {
                    "id": "sleeper",
                    "title": "SLEEPER",
                    "bottom_up": False,
                    "command": [
                        "{python}",
                        "-c",
                        (
                            "import os, pathlib, time; "
                            f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8'); "
                            "time.sleep(60)"
                        ),
                    ],
                },
            ]
            session = Session(out_dir=out_dir, adapters=adapters)
            t0 = time.monotonic()
            with self.assertRaises(RuntimeError) as ctx:
                session.launch(godot="unused")
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 2.5, f"Session.launch() took too long: {elapsed:.2f}s")
            self.assertIn("crasher", str(ctx.exception))
            self.assertEqual(len(session.supervisor.children), 0)
            self.assertEqual(len(session.links), 0)

            crash_log = out_dir / "logs" / "crasher.log"
            self.assertTrue(crash_log.exists())
            self.assertIn("boom-early-crash", crash_log.read_text(encoding="utf-8"))

            if pid_file.exists() and sys.platform != "win32":
                sibling_pid = int(pid_file.read_text(encoding="utf-8").strip())
                self.assertFalse(_pid_alive(sibling_pid), f"Orphan sibling PID {sibling_pid} still alive")

    def test_supervisor_terminates_sleeper_and_captures_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "logs"
            sup = ProcessSupervisor(log_dir=log_dir)
            proc = sup.spawn(
                [
                    sys.executable,
                    "-c",
                    (
                        "import sys, time; "
                        "sys.stdout.write('stdout-marker\\n'); sys.stdout.flush(); "
                        "sys.stderr.write('stderr-marker\\n'); sys.stderr.flush(); "
                        "time.sleep(60)"
                    ),
                ],
                adapter_id="stubborn",
            )
            self.assertIsNone(proc.stdout)
            self.assertIsNone(proc.stderr)
            time.sleep(0.2)
            self.assertIsNone(proc.poll())

            t0 = time.monotonic()
            sup.close(timeout_s=2.0)
            elapsed = time.monotonic() - t0

            self.assertIsNotNone(proc.poll(), "Stubborn child was not terminated")
            self.assertLess(elapsed, 3.0, f"Supervisor close took too long: {elapsed:.2f}s")
            self.assertEqual(len(sup.children), 0)

            log_path = log_dir / "stubborn.log"
            self.assertTrue(log_path.exists())
            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("stdout-marker", log_text)
            self.assertIn("stderr-marker", log_text)


class BenchToolTests(unittest.TestCase):
    def _run_tool(self, script: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args],
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_validate_bench_accepts_valid_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "bench_frames.csv"
            _write_csv(csv_path, _make_valid_rows("software"))
            res = self._run_tool(VALIDATE_SCRIPT, str(csv_path))
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("PASS", res.stdout)
            self.assertIn("renderer_kind=software", res.stdout)

    def test_validate_bench_rejects_invalid_csvs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Missing column
            p_missing = tmp_dir / "missing.csv"
            cols = [c for c in BENCH_COLUMNS if c != "e2e_frame_ms"]
            _write_csv(p_missing, _make_valid_rows(), fieldnames=cols)
            r = self._run_tool(VALIDATE_SCRIPT, str(p_missing))
            self.assertEqual(r.returncode, 1)
            self.assertIn("Missing required column", r.stdout)

            # Bad renderer_kind
            p_kind = tmp_dir / "bad_kind.csv"
            rows = _make_valid_rows()
            rows[2]["renderer_kind"] = "unknown"
            _write_csv(p_kind, rows)
            r = self._run_tool(VALIDATE_SCRIPT, str(p_kind))
            self.assertEqual(r.returncode, 1)
            self.assertIn("renderer_kind", r.stdout)

            # Non-zero aperture_px on hidden
            p_hidden = tmp_dir / "bad_hidden.csv"
            rows = _make_valid_rows()
            rows[1]["aperture_px"] = 123
            _write_csv(p_hidden, rows)
            r = self._run_tool(VALIDATE_SCRIPT, str(p_hidden))
            self.assertEqual(r.returncode, 1)
            self.assertIn("hidden", r.stdout)
            self.assertIn("aperture_px", r.stdout)

            # Non-monotonic frame_id
            p_mono = tmp_dir / "bad_mono.csv"
            rows = _make_valid_rows()
            rows[4]["frame_id"] = rows[3]["frame_id"]
            _write_csv(p_mono, rows)
            r = self._run_tool(VALIDATE_SCRIPT, str(p_mono))
            self.assertEqual(r.returncode, 1)
            self.assertIn("non-monotonic", r.stdout)

            # Negative timing value & zero bytes_rx_total
            p_num = tmp_dir / "bad_num.csv"
            rows = _make_valid_rows()
            rows[2]["flip_ms"] = "-0.5000"
            rows[2]["bytes_rx_total"] = 0
            _write_csv(p_num, rows)
            r = self._run_tool(VALIDATE_SCRIPT, str(p_num))
            self.assertEqual(r.returncode, 1)
            self.assertIn("flip_ms", r.stdout)
            self.assertIn("bytes_rx_total", r.stdout)

            # Fullscreen with one nonzero row but median aperture_frac == 0.0
            p_full = tmp_dir / "bad_fullscreen_median.csv"
            rows = _make_valid_rows()
            rows[6]["aperture_px"] = 0
            rows[6]["aperture_frac"] = "0.000000"
            rows.append(_make_row(frame_id=8, segment="fullscreen", is_warmup=0, aperture_px=0))
            _write_csv(p_full, rows)
            r = self._run_tool(VALIDATE_SCRIPT, str(p_full))
            self.assertEqual(r.returncode, 1)
            self.assertIn("fullscreen", r.stdout)
            self.assertIn("median aperture_frac", r.stdout)

    def test_files_from_before_the_release_wait_column_stay_readable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "bench_frames.csv"
            _write_csv(csv_path, _make_valid_rows("software"))
            with csv_path.open(newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            for column, code in (("release_wait_ms", 0), ("dispatch_ms", 1)):
                for row in rows:
                    del row[column]
                with csv_path.open("w", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)
                for script in (VALIDATE_SCRIPT, ANALYZE_SCRIPT):
                    res = self._run_tool(script, str(csv_path))
                    self.assertEqual(res.returncode, code, res.stdout + res.stderr)

    def test_analyze_bench_software_provenance_and_warmup_discard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            csv_path = d / "bench_frames.csv"
            out_md = d / "custom_summary.md"
            _write_csv(csv_path, _make_valid_rows("software"))
            (d / "env_host.json").write_text(
                json.dumps({"os": "Linux-test", "python": "3.12", "numpy": "2.0", "pygame": "2.5", "panda3d": "1.10"}),
                encoding="utf-8",
            )
            (d / "env_sun.json").write_text(
                json.dumps({
                    "engine_version": "4.8.0",
                    "rendering_method": "gl_compatibility",
                    "video_adapter_name": "llvmpipe (LLVM 17.0.6, 256 bits)",
                    "video_adapter_vendor": "Mesa",
                    "video_adapter_api_version": "3.3",
                    "rendering_device_available": False,
                    "vsync_mode": 0,
                }),
                encoding="utf-8",
            )
            (d / "env_moon.json").write_text(
                json.dumps({
                    "pipe_interface": "OpenGL",
                    "driver_renderer": "llvmpipe (LLVM 17.0.6, 256 bits)",
                    "driver_vendor": "Mesa",
                    "driver_version": "4.5",
                    "interop_extensions": {"GL_EXT_memory_object_fd": True, "GL_EXT_semaphore_win32": False},
                }),
                encoding="utf-8",
            )

            res = self._run_tool(ANALYZE_SCRIPT, str(csv_path), "--out", str(out_md))
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertTrue(out_md.exists())
            text = out_md.read_text(encoding="utf-8")
            self.assertEqual(res.stdout.strip(), text.strip())
            self.assertIn("[SW: llvmpipe (LLVM 17.0.6, 256 bits), 640x360]", text)
            self.assertIn("correctness only", text)
            self.assertIn("1 warmup discarded", text)
            self.assertNotIn("999.000", text)
            self.assertIn("Overlapping Critical Path Check", text)
            self.assertIn("Phase 2 Decision Gates", text)

    def test_analyze_bench_hardware_provenance_default_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            csv_path = d / "bench_frames.csv"
            _write_csv(csv_path, _make_valid_rows("hardware"))
            (d / "env_host.json").write_text(
                json.dumps({
                    "os": "Windows-11",
                    "nvidia_smi": "NVIDIA GeForce RTX 3060 Ti, 560.94, 8192 MiB",
                    "display_adapters": ["NVIDIA GeForce RTX 3060 Ti"],
                }),
                encoding="utf-8",
            )
            (d / "env_sun.json").write_text(
                json.dumps({"video_adapter_name": "NVIDIA GeForce RTX 3060 Ti"}),
                encoding="utf-8",
            )
            (d / "env_moon.json").write_text(
                json.dumps({"driver_renderer": "NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2"}),
                encoding="utf-8",
            )

            res = self._run_tool(ANALYZE_SCRIPT, str(csv_path))
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            default_md = d / "summary.md"
            self.assertTrue(default_md.exists())
            text = default_md.read_text(encoding="utf-8")
            self.assertIn("[HW: NVIDIA GeForce RTX 3060 Ti, Driver 560.94, 640x360]", text)
            self.assertNotIn("correctness only", text)
            self.assertIn("TRIGGERED", text)


if __name__ == "__main__":
    unittest.main()
