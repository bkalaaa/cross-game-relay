"""W2.3 direct GPU present: picture, HUD, readbacks, GPU sync order, teardown and fallback (ADR-021).

The GL tests need a real window ([SW: llvmpipe] under xvfb). The rest also runs on Windows CI.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame as pg

from relay.compositor import present as present_mod
from relay.compositor.gpu_compositor import GpuShaderCompositor
from relay.compositor.present import GlWindowPresenter, PresentError
from relay.portal.geometry import Player
from relay.portal.theme import PortalTheme
from relay.portal.transforms import PortalFrame, PortalLink, RoomBounds
from relay.session.session import Session
from relay.transport.framing import ProtocolError
from tests.test_phase2_step2a import (
    _MOCK_ADAPTER_SCRIPT,
    _FakeD3D12Ring,
    _FakeHostGLRing,
    _make_pattern_pair,
)
from tests.test_phase3_occlusion import mock_pair
from tests.verifier_stubs import load_root_cli
from tools._verify_common import (
    PRESENT_WARMUP_FRAMES,
    run_bench_frames,
    run_present_barcode_gate,
    run_present_gate,
    run_present_kill_gate,
)

W, H = 160, 90
VIEW = Player(x=0.5, z=4.3, yaw=-0.17, side=0)
GL_TIMEOUT_EXPIRED = 0x911B

# A world that answers with its pattern over v0.1 or v0.2, whichever it was launched for.
_PATTERN_ADAPTER = r"""
import json, os, socket, struct, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
from tests.test_phase2_step2a import _make_pattern_pair

token = os.environ.get("RELAY_AUTH_TOKEN")
args = sys.argv[3:]
port = int(args[args.index("--port") + 1] if token else args[0])
width, height = (int(args[args.index(k) + 1]) for k in ("--width", "--height"))
rgb = _make_pattern_pair(width, height)[int(sys.argv[2][-1])].tobytes()
sock = socket.create_connection(("127.0.0.1", port), timeout=10)
stream = sock.makefile("rwb")

def send(msg, payload=b""):
    data = json.dumps(msg).encode()
    stream.write(struct.pack("<I", len(data)) + data + payload)
    stream.flush()

if token:
    send({"type": "hello", "protocol_version": "0.2.0", "adapter_id": sys.argv[2], "token": token,
          "pid": os.getpid(), "engine": {"name": "mock", "version": "1"}, "theme": {"title": sys.argv[2]},
          "capabilities": {"transports": ["cpu_rgb8_tcp"], "sync_kinds": [], "origin": "top_left",
                           "colorspace": "srgb_encoded_unorm", "control_mode": "host_locomotion",
                           "platforms": ["windows", "linux"]}})
    while head := stream.read(4):
        msg = json.loads(stream.read(struct.unpack("<I", head)[0]))
        if msg["type"] == "shutdown":
            break
        if msg["type"] == "frame_req":
            send({"type": "frame_resp", "frame_id": msg["frame_id"], "status": "ok",
                  "transport": "cpu_rgb8_tcp", "hud_kv": {"score": msg["frame_id"] // 4}, "events": [],
                  "inline_planes": [{"plane": "color", "format": "RGB8", "stride_bytes": width * 3,
                                     "byte_len": len(rgb)}]}, rgb)
else:
    stream.write(f"{sys.argv[2]} {args[1]}\n".encode())
    stream.flush()
    while line := stream.readline():
        frame = json.loads(line)["id"]
        stream.write(f"{frame} {frame // 4} {len(rgb)}\n".encode() + rgb)
        stream.flush()
"""

needs_gl_window = unittest.skipUnless(
    sys.platform.startswith("linux") and os.environ.get("DISPLAY"), "needs Linux with an X display"
)


def setUpModule() -> None:
    """Hold one X connection: Xvfb resets when its last client leaves, and refuses the next window."""
    if sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
        import ctypes

        x11 = ctypes.CDLL("libX11.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        connection = x11.XOpenDisplay(None)
        if connection:
            unittest.addModuleCleanup(x11.XCloseDisplay, connection)


def _adapters(tmp: Path) -> list[dict[str, Any]]:
    script = tmp / "pattern_adapter.py"
    script.write_text(_PATTERN_ADAPTER, encoding="utf-8")
    root = str(Path(__file__).resolve().parent.parent)
    return [
        {
            "id": aid,
            "title": f"WORLD {aid[-1]}",
            "platforms": ["windows", "linux"],
            "command": {p: ["{python}", str(script), root, aid] for p in ("windows", "linux")},
        }
        for aid in ("world_0", "world_1")
    ]


def _reference(surface: pg.Surface, size: tuple[int, int], labels: Any, render: Any) -> np.ndarray:
    """What the pygame display path puts into the window."""
    window = pg.transform.scale(surface, size)
    for pos, text in labels:
        window.blit(render(text), pos)
    return _pixels(window)


def _pixels(surface: pg.Surface) -> np.ndarray:
    width, height = surface.get_size()
    return np.frombuffer(pg.image.tobytes(surface, "RGB"), np.uint8).reshape(height, width, 3)


@contextlib.contextmanager
def _count_gl_reads() -> Iterator[list[str]]:
    """Every GPU to CPU copy through moderngl or glReadPixels, counted independently of the session."""
    import moderngl

    from relay.compositor import gpu_compositor

    calls: list[str] = []
    patches = []
    for cls in (moderngl.Framebuffer, moderngl.Texture, moderngl.Buffer):
        for name in ("read", "read_into"):
            real = getattr(cls, name)

            def _spy(self: Any, *a: Any, _real: Any = real, _what: str = f"{cls.__name__}.{name}", **k: Any) -> Any:
                calls.append(_what)
                return _real(self, *a, **k)

            patches.append(mock.patch.object(cls, name, _spy))
    real_fbo = gpu_compositor.GpuShaderCompositor.read_fbo_rgb
    patches.append(
        mock.patch.object(
            gpu_compositor.GpuShaderCompositor,
            "read_fbo_rgb",
            lambda self, fbo: calls.append("glReadPixels") or real_fbo(self, fbo),
        )
    )
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        yield calls


@needs_gl_window
class PresentedPictureTests(unittest.TestCase):
    LABELS = [((22, 22), " WORLD "), ((940, 22), "   SHARDS   0 / 6   "), ((22, 605), " Esc   Exit ")]

    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = load_root_cli()
        pg.font.init()

    def setUp(self) -> None:
        self.render = self.cli.label_font(26)
        self.presenter = GlWindowPresenter((1152, 648), vsync=False, render_label=self.render)
        self.addCleanup(self.presenter.close)

    def _composite(self, width: int = W, height: int = H, p: Player = VIEW) -> tuple[Any, pg.Surface]:
        """The same frame composited in the window's context, and as a surface like today."""
        images = dict(enumerate(_make_pattern_pair(width, height)))
        gpu = GpuShaderCompositor(width, height, context=self.presenter.context)
        self.addCleanup(gpu.close)
        self.assertIsNone(gpu.composite(images, p))
        reference = GpuShaderCompositor(width, height)
        surface = reference.to_surface(reference.composite(images, p))
        reference.close()
        return gpu, surface

    def _assert_window(self, gpu: Any, surface: pg.Surface, labels: Any) -> None:
        _, shown = self.presenter.present(gpu.output_texture, labels, capture=True)
        want = _reference(surface, self.presenter.size, labels, self.render)
        np.testing.assert_array_equal(shown, want)
        self.assertGreater(int(np.ptp(shown)), 100)

    def test_window_equals_the_scaled_surface_with_and_without_hud(self) -> None:
        # Down- and upscaling, at the resolutions of the hardware runs.
        for size in ((640, 360), (1280, 720), (1920, 1080), (W, H)):
            with self.subTest(size=size):
                gpu, surface = self._composite(*size)
                self._assert_window(gpu, surface, [])
                self._assert_window(gpu, surface, self.LABELS)

    def test_shared_textures_with_depth_reach_the_window_unchanged(self) -> None:
        """A turned doorway, its colours and the foreground, with one or both worlds as GL textures."""
        link = PortalLink(
            "l", PortalFrame("a", "d", 1, 0.3, 2, math.pi / 2), PortalFrame("b", "d", 0, 0, 0, 0)
        )
        p = Player.in_front_of(link, "a", {"a": RoomBounds(-9, 9, -9, 9)}, x=0.5, z=2.0, yaw=0.3)
        p.pitch = 0.1
        images = dict(zip("ab", _make_pattern_pair(W, H)))
        depth = np.full((H, W), 50.0, np.float32)
        depth[H // 3 :, : W // 2] = 0.5
        themes = {"a": PortalTheme(trim=(200, 0, 0))}
        reference = GpuShaderCompositor(W, H)
        gpu = GpuShaderCompositor(W, H, context=self.presenter.context)
        self.addCleanup(reference.close)
        self.addCleanup(gpu.close)
        reference.themes = gpu.themes = themes
        want = reference.to_surface(reference.composite(images, p, z_local_m=depth))
        plain = reference.to_surface(reference.composite(images, p))
        self.assertGreater(int((_pixels(want) != _pixels(plain)).any(-1).sum()), 500)
        with self.presenter.context as ctx:
            textures = {
                w: ctx.texture((W, H), 4, np.dstack([im, np.full((H, W), 255, np.uint8)]).tobytes(), alignment=1)
                for w, im in images.items()
            }
        for shared in ("a", "b", "ab"):
            with self.subTest(shared=shared):
                out = gpu.composite_external_gl_textures(
                    {w: textures[w].glo for w in shared}, p, z_local_m=depth,
                    cpu_images={w: images[w] for w in "ab" if w not in shared},
                )
                self.assertIsNone(out)
                self._assert_window(gpu, want, self.LABELS)

    def test_labels_are_uploaded_only_when_their_text_changes(self) -> None:
        gpu, surface = self._composite()
        for _ in range(3):
            self._assert_window(gpu, surface, self.LABELS)
        self.assertEqual(self.presenter.label_uploads, 3)
        changed = [*self.LABELS[:1], ((940, 22), "  LINK COMPLETE  "), *self.LABELS[2:]]
        self._assert_window(gpu, surface, changed)
        self.assertEqual(self.presenter.label_uploads, 4)

    def test_window_stays_correct_after_other_contexts_and_a_resize(self) -> None:
        import moderngl

        gpu, surface = self._composite()
        other = moderngl.create_standalone_context(require=330)
        self._assert_window(gpu, surface, self.LABELS)
        with other:
            self._assert_window(gpu, surface, self.LABELS)
        other.release()  # leaves no context current
        self._assert_window(gpu, surface, self.LABELS)

        self.presenter.show()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.presenter._window().size = (800, 450)
        for _ in range(20):
            pg.event.pump()
            time.sleep(0.01)
        self.assertEqual(self.presenter.size, (800, 450))
        self._assert_window(gpu, surface, self.LABELS[:1])
        pg.display.iconify()
        pg.event.pump()
        self.presenter.present(gpu.output_texture, self.LABELS)

    def test_frames_in_flight_and_every_gpu_wait_are_bounded(self) -> None:
        gpu, _ = self._composite()
        for _ in range(6):
            self.presenter.present(gpu.output_texture)
            self.assertLessEqual(self.presenter.queued_frames, 1)
        self.presenter.present(gpu.output_texture, wait_complete=True)
        self.assertEqual(self.presenter.queued_frames, 0)
        self.presenter.present(gpu.output_texture)
        self.assertTrue(self.presenter.drain())
        self.assertEqual(self.presenter.queued_frames, 0)

        # A GPU that never finishes: the wait has a limit, and the frame is not reported as shown.
        shown = self.presenter.frames
        timeouts: list[int] = []
        real_wait = self.presenter._gl_wait
        self.presenter._gl_wait = lambda _f, _flags, ns: timeouts.append(ns) or GL_TIMEOUT_EXPIRED
        try:
            with self.assertRaisesRegex(PresentError, "did not finish"):
                self.presenter.present(gpu.output_texture, wait_complete=True)
            self.assertFalse(self.presenter.drain(50.0))
        finally:
            self.presenter._gl_wait = real_wait
        self.assertEqual(self.presenter.frames, shown)
        self.assertLessEqual(max(timeouts), 2_000_000_000)
        self.assertLessEqual(timeouts[-1], 50_000_000)


@needs_gl_window
class PresentedSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = load_root_cli()

    def setUp(self) -> None:
        pg.font.init()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    @contextlib.contextmanager
    def _presenter(self) -> Iterator[GlWindowPresenter]:
        with GlWindowPresenter((1152, 648), vsync=False, render_label=self.cli.label_font(26)) as presenter:
            yield presenter

    @contextlib.contextmanager
    def _session(self, presenter: Any = None, **kwargs: Any) -> Iterator[Session]:
        kwargs = {"protocol": "v0.2", "compositor": "gpu", "adapters": _adapters(self.tmp), **kwargs}
        session = Session(width=W, height=H, presenter=presenter, telemetry=False, **kwargs)
        try:
            session.launch()
            yield session
        finally:
            session.close()

    def _play(self, session: Session, dump: Path) -> np.ndarray:
        """The window as ``play`` leaves it after 6 frames, read just before the last swap."""
        windows: list[np.ndarray] = []
        if session.presenter is not None:
            real = session.presenter.present

            def _present(*args: Any, **kwargs: Any) -> Any:
                times, picture = real(*args, **{**kwargs, "capture": session.serial == 6})
                if picture is not None:
                    windows.append(picture)
                return times, None

            patch = mock.patch.object(session.presenter, "present", _present)
        else:
            real_flip = pg.display.flip

            def _flip() -> None:
                windows.append(_pixels(pg.display.get_surface()).copy())
                real_flip()

            patch = mock.patch.object(pg.display, "flip", _flip)
        pg.display.init()
        with patch:
            self.cli.play(session, 6, dump_frame=(6, dump))
        return windows[-1]

    def test_play_shows_the_same_window_on_every_path_and_protocol(self) -> None:
        for protocol in ("v0.1", "v0.2"):
            shown: dict[str, np.ndarray] = {}
            dumps: dict[str, bytes] = {}
            for path, compositor in (("presented", "gpu"), ("surface", "gpu"), ("surface_cpu", "cpu")):
                dump = self.tmp / f"{protocol}_{path}.png"
                with contextlib.ExitStack() as stack:
                    presenter = stack.enter_context(self._presenter()) if path == "presented" else None
                    session = stack.enter_context(
                        self._session(presenter, protocol=protocol, compositor=compositor)
                    )
                    shown[path] = self._play(session, dump)
                pg.display.quit()
                dumps[path] = _pixels(pg.image.load(str(dump))).tobytes()
                self.assertEqual(pg.image.load(str(dump)).get_size(), (W, H))
            with self.subTest(protocol=protocol):
                np.testing.assert_array_equal(shown["presented"], shown["surface"])
                self.assertEqual(dumps["presented"], dumps["surface"])
                # The CPU compositor differs from the shader by rounding only (its own parity tests).
                delta = np.abs(shown["presented"].astype(int) - shown["surface_cpu"].astype(int))
                self.assertLess(delta.mean(), 1.5)

    def test_occlusion_and_exit_clipping_look_the_same_presented(self) -> None:
        """The window equals the surface output with both on, also for a turned and raised doorway."""
        turned = {
            "link": PortalLink(
                "l", PortalFrame("world_rh", "d", 0.5, 0.2, 0.5, math.pi / 2), PortalFrame("world_lh", "d", 0, 0, 0, 0)
            ),
            "bounds": {"world_rh": RoomBounds(-9, 2, -9, 9)},
        }
        on = {"request_depth": True, "exit_clip": True, "scene_variant": "foreground_pillar+exit_wall"}
        poses = (("world_rh", 0.4, 3.9, -0.1, 0.0), ("world_rh", -0.3, 1.5, 0.3, 0.2), ("world_lh", 0.4, 3.9, -0.1, 0.0))

        def _pictures(presented: bool, doorway: dict[str, Any], **kwargs: Any) -> list[np.ndarray]:
            out = []
            with contextlib.ExitStack() as stack:
                presenter = stack.enter_context(self._presenter()) if presented else None
                session = stack.enter_context(
                    self._session(presenter, adapters=mock_pair(self.tmp), **{**on, **doorway, **kwargs})
                )
                for i, (world, x, z, yaw, pitch) in enumerate(poses):
                    p = session.new_player(world, x=x, z=z, yaw=yaw)
                    p.pitch = pitch
                    surface = session.frame(p, 1.0 + i)
                    if presenter is None:
                        out.append(_reference(surface, (1152, 648), (), None))
                        continue
                    self.assertIsNone(surface)
                    out.append(session.present(capture=True))
                if kwargs:
                    return out
                self.assertEqual(sum(session.depth_frames_rx.values()), len(poses))
                self.assertEqual(sum(session.clip_frames_tx.values()), len(poses))
            return out

        for name, doorway in (("default", {}), ("turned", turned)):
            shown, want = _pictures(True, doorway), _pictures(False, doorway)
            for i, (a, b) in enumerate(zip(shown, want, strict=True)):
                with self.subTest(doorway=name, i=i):
                    np.testing.assert_array_equal(a, b)
        # Both features change these pictures, so the comparison covers them.
        for off in ({"request_depth": False}, {"exit_clip": False}):
            with self.subTest(**off):
                differs = [(a != b).any(-1).mean() for a, b in zip(_pictures(True, {}, **off), _pictures(True, {}))]
                self.assertGreater(max(differs), 0.005, differs)

    def test_main_presents_a_pair_from_a_config(self) -> None:
        root = Path(__file__).resolve().parent
        raw = json.loads((root / "pair_template_mock.json").read_text(encoding="utf-8"))
        for world in raw["worlds"]:
            world["manifest_path"] = str((root / world["manifest_path"]).resolve())
        config = self.tmp / "pair.json"
        real_play = self.cli.play
        seen: list[Any] = []

        def _play(session: Any, dump_frame: Any) -> None:
            real_play(session, 4, dump_frame)
            seen.append((session.presenter.frames, session.readbacks, pg.display.get_caption()[0], session.link.portal_a.x))

        def _main(x: float, *extra: str) -> tuple[int, str]:
            raw["links"][0]["portal_a"]["x"] = x
            config.write_text(json.dumps(raw), encoding="utf-8")
            argv = ["relay.py", "--protocol", "v0.2", "--compositor", "gpu", "--present", "gpu", "--occlusion",
                    "--exit-clip", "--width", str(W), "--height", str(H), "--config", str(config), *extra]
            with mock.patch.object(sys, "argv", argv):
                return _run()

        def _run() -> tuple[int, str]:
            with (
                mock.patch.object(self.cli, "play", _play),
                contextlib.redirect_stderr(io.StringIO()) as err,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                try:
                    self.cli.main()
                    return 0, err.getvalue()
                except SystemExit as exc:
                    return int(exc.code), err.getvalue()

        code, err = _main(0.5)
        self.assertEqual(code, 0, err)
        self.assertEqual(seen, [(4, 0, "RELAY    /    Studio + Annex", 0.5)])
        # The same window opens without any option (ADR-030).
        with mock.patch.object(sys, "argv", ["relay.py", "--config", str(config)]):
            code, err = _run()
        self.assertEqual(code, 0, err)
        self.assertEqual(seen.pop(), seen[0])
        # A doorway outside the room is a usage error, and no window stays open.
        for extra in ((), ("--bench", "--smoke", "--out-dir", str(self.tmp / "bench"))):
            with self.subTest(extra=extra):
                code, err = _main(6.0, *extra)
                self.assertEqual(code, 2, err)
                self.assertIn("set `bounds` for world 'studio'", err)
                self.assertFalse(pg.display.get_init())

    def test_presented_frames_make_no_readback_and_other_reads_are_counted(self) -> None:
        with self._presenter() as presenter, self._session(presenter) as session, _count_gl_reads() as reads:
            for i in range(10):
                self.assertIsNone(session.frame(VIEW, i / 60.0))
                self.assertIsNone(session.present([((5, 5), f"{i}")]))
            self.assertEqual((reads, session.readbacks, presenter.frames), ([], 0, 10))
            self.assertEqual(session.last_metrics["readback_ms"], 0.0)
            for key in ("composite_ms", "scale_ms", "present_ms"):
                self.assertGreater(session.last_metrics[key], 0.0, key)
            session.read_surface()
            session.present(capture=True)
            self.assertEqual((len(reads), session.readbacks), (2, 2), reads)
        # The surface path reads back every frame, so a counter stuck at 0 would show here.
        with self._session() as session, _count_gl_reads() as reads:
            for i in range(3):
                self.assertIsInstance(session.frame(VIEW, i / 60.0), pg.Surface)
            self.assertEqual((len(reads), session.readbacks), (3, 3))
            self.assertGreater(session.last_metrics["readback_ms"], 0.0)
            with self.assertRaises(RuntimeError):
                session.present()

    def test_verifier_present_gate_and_benchmark_on_a_real_window(self) -> None:
        with self._presenter() as presenter, self._session(presenter) as session:
            captures: list[int] = []
            real_present = presenter.present

            def _present(*args: Any, **kwargs: Any) -> Any:
                if kwargs.get("capture"):
                    captures.append(presenter.frames)
                return real_present(*args, **kwargs)

            presenter.present = _present
            gate = run_present_gate(
                session, Player, spec_id="present", name="p", frames=5, render_label=self.cli.label_font(26)
            )
            self.assertTrue(gate["passed"], gate)
            self.assertEqual(gate["metrics"]["presented_frames"], 5)
            # The first picture read back is not the first one in a new window.
            self.assertEqual(captures[0], PRESENT_WARMUP_FRAMES)
            self.assertIn("llvmpipe" if os.environ.get("LIBGL_ALWAYS_SOFTWARE") else "", gate["summary"])
            rows: list[dict[str, Any]] = []
            stats = run_bench_frames(
                session, Player, frames=6, label="", gate_name="b", renderer_kind="software", notes="", rows=rows
            )
            self.assertEqual(stats["ends_at"], "presented")
            # The end of the frame includes the present stages.
            for row in rows:
                self.assertGreater(float(row["present_ms"]), 0.0)
                self.assertGreater(
                    float(row["e2e_frame_ms"]), float(row["upload_scale_ms"]) + float(row["present_ms"])
                )

    def _gpu_session(
        self, presenter: Any, log: list[Any], modes: tuple[str, str], *, debug_barcode: bool = False, **ring: Any
    ) -> Any:
        """A session whose worlds share fake D3D12 slots backed by real GL textures, logging sync calls."""
        script = self.tmp / "mock_step2a.py"
        script.write_text(_MOCK_ADAPTER_SCRIPT, encoding="utf-8")
        root = str(Path(__file__).resolve().parent.parent)
        rgba = np.dstack([_make_pattern_pair(W, H)[1], np.full((H, W), 255, np.uint8)]).tobytes()
        stalled = ring.get("stalled", lambda _value: False)

        class _D3D12Ring(_FakeD3D12Ring):
            def wait_fence_bounded(self, target_value: int, timeout_ms: float) -> bool:
                log.append(("cpu_fence_check", int(target_value)))
                return not stalled(int(target_value))

        class _GLRing(_FakeHostGLRing):
            def wait_slot(self, slot: int, fence_value: int) -> None:
                log.append(("gpu_wait", slot, fence_value))
                super().wait_slot(slot, fence_value)

            def signal_slot_and_flush(self, slot: int, fence_value: int) -> None:
                log.append(("gpu_signal", slot, fence_value))

            def close(self) -> None:
                if not self._closed:
                    log.append(("ring_close", presenter.queued_frames))
                super().close()

        adapters = [
            {
                "id": f"world_{i}",
                "platforms": ["windows", "linux"],
                "command": {
                    p: ["{python}", str(script), root, mode, str(self.tmp / f"rec{i}.json")]
                    for p in ("windows", "linux")
                },
            }
            for i, mode in enumerate(modes)
        ]
        return self._session(
            presenter,
            transport="auto",
            adapters=adapters,
            debug_barcode=debug_barcode,
            platform_name="windows",
            gpu_ring_factory=_D3D12Ring,
            host_gl_ring_factory=lambda: _GLRing(presenter.context, rgba),
        )

    def test_release_is_signalled_after_sampling_and_checked_before_the_next_request(self) -> None:
        from relay.transport.framing import FrameChannel

        log: list[Any] = []
        real_render = GpuShaderCompositor.composite_external_gl_textures
        real_send = FrameChannel.send_frame

        def _composite(self_: Any, *args: Any, **kwargs: Any) -> Any:
            out = real_render(self_, *args, **kwargs)
            log.append(("sampled",))
            return out

        def _send(self_: Any, msg: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            if msg["type"] in ("frame_req", "slot_release"):
                log.append((msg["type"],))
            return real_send(self_, msg, *args, **kwargs)

        with (
            self._presenter() as presenter,
            self._gpu_session(presenter, log, ("cpu", "gpu")) as session,
            mock.patch.object(GpuShaderCompositor, "composite_external_gl_textures", _composite),
            mock.patch.object(FrameChannel, "send_frame", _send),
        ):
            for i in range(5):
                session.frame(VIEW, i / 60.0)
                session.present()
                log.append(("presented",))
            frames: list[list[Any]] = [[]]
            for event in log:
                frames[-1].append(event)
                if event == ("presented",):
                    frames.append([])
            slots = []
            released = 0
            for events in frames[:-1]:
                names = [e[0] for e in events]
                expected = ["frame_req", "frame_req", "cpu_fence_check", "gpu_wait", "sampled", "gpu_signal",
                            "slot_release", "presented"]
                self.assertEqual(names, ["cpu_fence_check", *expected] if released else expected)
                if released:
                    self.assertEqual(events[0], ("cpu_fence_check", released))
                wait = next(e for e in events if e[0] == "gpu_wait")
                signal = next(e for e in events if e[0] == "gpu_signal")
                self.assertEqual(wait[1], signal[1])
                self.assertGreater(signal[2], wait[2])
                self.assertGreater(wait[2], released)
                released = signal[2]
                slots.append(wait[1])
            self.assertEqual(slots, [0, 1, 2, 0, 1])
            self.assertEqual(session.readbacks, 0)

    def test_a_release_the_gpu_never_executes_seals_the_peer_instead_of_hanging(self) -> None:
        log: list[Any] = []
        # The mock's write fences are odd, the host's release fences even.
        with (
            self._presenter() as presenter,
            self._gpu_session(presenter, log, ("cpu", "gpu"), stalled=lambda v: v % 2 == 0) as session,
        ):
            session.frame(VIEW, 0.0)
            session.present()
            self.assertEqual(session.peer_states[1], "ACTIVE")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                session.frame(VIEW, 0.1)
            session.present()
            self.assertEqual(session.peer_states[1], "SEALED_FALLBACK")
            self.assertIn("host GPU did not release the last frame", err.getvalue())

    def test_teardown_waits_for_queued_frames_before_deleting_shared_textures(self) -> None:
        log: list[Any] = []
        with (
            self._presenter() as presenter,
            self._gpu_session(presenter, log, ("gpu", "kill_on_frame2")) as session,
        ):
            session.frame(VIEW, 0.0)
            session.present()
            presenter._add_fence()  # work that is still queued when the peer dies
            t0 = time.perf_counter()
            session.frame(VIEW, 0.1)
            session.present()
            self.assertLess(time.perf_counter() - t0, 0.5)
            self.assertEqual([session.peer_states.get(s) for s in (0, 1)], ["ACTIVE", "SEALED_FALLBACK"])
            self.assertEqual([e for e in log if e[0] == "ring_close"], [("ring_close", 0)])
            session.present()
        self.assertEqual([e for e in log if e[0] == "ring_close"], [("ring_close", 0)] * 2)

    def test_verifier_kill_gate_on_a_real_window(self) -> None:
        with (
            self._presenter() as presenter,
            self._gpu_session(presenter, [], ("gpu", "gpu")) as session,
        ):
            gate = run_present_kill_gate(
                session, Player, 1, spec_id="present_kill", name="k", render_label=self.cli.label_font(26)
            )
            self.assertTrue(gate["passed"], gate)
            self.assertEqual(gate["metrics"]["presented_frames"], 60)

    @contextlib.contextmanager
    def _barcode_session(self, presenter: Any, source: Any) -> Iterator[Session]:
        """Both worlds share textures that a fake producer stamps, controlled by ``source``.

        ``source(event, frame_id, side)`` returns the ids (top, bottom) to write into the slot at
        ``event`` "wait" (just before the host samples it) or "sampled" (after the compositor has),
        or None to leave it alone.
        """
        from relay.transport.barcode import stamp_barcode

        current: dict[int, Any] = {}
        real_composite = GpuShaderCompositor.composite_external_gl_textures

        def _write(texture: Any, ids: tuple[int, int] | None) -> None:
            if ids is None:
                return
            top, bottom = (np.zeros((H, W, 3), np.uint8) for _ in range(2))
            stamp_barcode(top, ids[0])
            stamp_barcode(bottom, ids[1])
            top[H // 2 :] = bottom[H // 2 :]
            rgba = np.dstack([top, np.full((H, W), 255, np.uint8)])
            texture.write(rgba.tobytes(), alignment=1)

        def _wait(ring: Any, slot: int, _fence: int) -> None:
            world_id = next(w for w, info in session._gpu_surfaces.items() if info["gl_ring"] is ring)
            side = session.world_ids.index(world_id)
            current[side] = ring._gl_tex_objs[slot]
            _write(current[side], source("wait", session.serial, side))

        def _composite(self_: Any, *args: Any, **kwargs: Any) -> Any:
            out = real_composite(self_, *args, **kwargs)
            for side, texture in current.items():
                _write(texture, source("sampled", session.serial, side))
            return out

        with (
            self._gpu_session(presenter, [], ("gpu", "gpu"), debug_barcode=True) as session,
            mock.patch.object(_FakeHostGLRing, "wait_slot", _wait),
            mock.patch.object(GpuShaderCompositor, "composite_external_gl_textures", _composite),
        ):
            yield session

    def _barcode_gate(self, session: Session, frames: int = 20) -> dict[str, Any]:
        return run_present_barcode_gate(session, Player, spec_id="present_barcode", name="b", frames=frames)

    def test_presented_barcode_gate_catches_stale_torn_and_overwritten_sources(self) -> None:
        bad = PRESENT_WARMUP_FRAMES + 7

        def _source(fault: str) -> Any:
            def _ids(event: str, frame_id: int, side: int) -> tuple[int, int] | None:
                faulty = (frame_id, side) == (bad, 1)
                if event == "sampled":
                    # The producer already writes its next frame before the host has released the slot.
                    return (frame_id + 1, frame_id + 1) if faulty and fault == "overwritten" else None
                if faulty and fault == "stale":
                    return frame_id - 3, frame_id - 3
                if faulty and fault == "torn":
                    return frame_id, frame_id - 1
                return frame_id, frame_id

            return _ids

        for fault, tearing, stale in (("none", 0, 0), ("stale", 0, 1), ("torn", 1, 1), ("overwritten", 1, 1)):
            with (
                self.subTest(fault=fault),
                self._presenter() as presenter,
                self._barcode_session(presenter, _source(fault)) as session,
            ):
                gate = self._barcode_gate(session)
                m = gate["metrics"]
                self.assertEqual(gate["passed"], fault == "none", gate)
                self.assertEqual(
                    (m["checked"], m["tearing"], m["stale"], m["missed"], m["absent"], m["readbacks"]),
                    (40, tearing, stale, 0, 0, 0),
                )
                if fault != "none":
                    self.assertIn(f"world_1 frame {bad}:", gate["summary"])

    def test_barcode_checks_never_make_the_cpu_wait_and_late_ones_keep_their_frame(self) -> None:
        from relay.compositor import barcode_probe

        with (
            self._presenter() as presenter,
            self._barcode_session(
                presenter, lambda event, frame_id, _side: (frame_id, frame_id) if event == "wait" else None
            ) as session,
        ):
            session.frame(VIEW, 0.0)
            session.present()
            probe = session._barcode_probe
            self.assertTrue(all(r["frame_id"] == 1 for r in session.take_barcode_results(finish=True)))

            # A GPU that is always two frames behind, seen only through the probe's fences.
            issued: list[int] = []
            timeouts: list[int] = []
            real_fence, real_wait = probe._gl_fence, probe._gl_wait

            def _fence() -> int:
                issued.append(real_fence())
                return issued[-1]

            def _late(fence: int, flags: int, timeout_ns: int) -> int:
                timeouts.append(timeout_ns)
                # Drivers reuse the names of deleted fences, so look for the newest one.
                late = issued[::-1].index(fence) < 2 and timeout_ns == 0
                return GL_TIMEOUT_EXPIRED if late else real_wait(fence, flags, max(timeout_ns, 10**9))

            probe._gl_fence, probe._gl_wait = _fence, _late
            seen: list[tuple[int, int, int]] = []
            unfinished = session.barcode_stats["gpu_unfinished"]
            with _count_gl_reads() as reads:
                for i in range(9):
                    session.frame(VIEW, 0.1 + i / 60.0)
                    session.present()
                    for res in session.take_barcode_results():
                        self.assertEqual(res["ids"], [res["frame_id"]] * 4)
                        seen.append((session.serial, res["frame_id"], res["side"]))
            self.assertEqual(set(timeouts), {0})
            self.assertEqual(seen, [(f + 3, f, s) for f in range(2, 8) for s in (0, 1)])
            self.assertEqual(reads, ["Buffer.read"] * 6)  # finished buffers only, never pixels
            self.assertEqual(session.readbacks, 0)
            self.assertEqual(session.barcode_stats["gpu_unfinished"] - unfinished, 9)
            self.assertEqual(
                [(r["frame_id"], r["side"]) for r in session.take_barcode_results(finish=True)],
                [(f, s) for f in (8, 9, 10) for s in (0, 1)],
            )

            # A GPU that never finishes: frames go on, and every check is reported as missed.
            probe._gl_wait = lambda _f, _flags, ns: timeouts.append(ns) or GL_TIMEOUT_EXPIRED
            timeouts.clear()
            for i in range(barcode_probe.PROBE_RING + 2):
                session.frame(VIEW, 1.0 + i / 60.0)
                session.present()
            self.assertEqual(set(timeouts), {0})
            missed = session.take_barcode_results(finish=True)
            self.assertEqual(len(missed), 2 * (barcode_probe.PROBE_RING + 2))
            self.assertTrue(all(r["missed"] for r in missed))
            self.assertEqual(session.barcode_stats["missed_frames"], len(missed))
            session.frame(VIEW, 2.0)
            session.present()
            gate = self._barcode_gate(session, frames=5)
            self.assertFalse(gate["passed"], gate)
            self.assertEqual((gate["metrics"]["checked"], gate["metrics"]["missed"]), (0, 10))

    @unittest.skipIf(
        sys.platform.startswith("linux") and len(os.sched_getaffinity(0)) < 2,
        "llvmpipe renders on the CPU: with one core it cannot work while the host goes on",
    )
    def test_the_probe_queues_its_checks_behind_a_busy_gpu(self) -> None:
        import moderngl

        from relay.compositor.barcode_probe import BarcodeProbe
        from relay.transport.barcode import stamp_barcode

        vertex = """#version 330
        void main() { gl_Position = vec4(ivec2(gl_VertexID % 2, gl_VertexID / 2) * 4 - 1, 0.0, 1.0); }"""
        fragment = """#version 330
        out vec4 o; uniform float s;
        void main() { float x = s; for (int i = 0; i < 1500; i++) x = sin(x + gl_FragCoord.x); o = vec4(x); }"""
        image = np.zeros((H, W, 4), np.uint8)
        stamp_barcode(image, 77)
        with self._presenter() as presenter:
            ctx = presenter._ctx
            slow = ctx.program(vertex_shader=vertex, fragment_shader=fragment)
            slow["s"].value = 1.0
            draw = ctx.vertex_array(slow, [])
            target = ctx.framebuffer([ctx.texture((1280, 720), 4)])
            source = ctx.texture((W, H), 4, data=image.tobytes(), alignment=1)
            probe = BarcodeProbe(presenter.context, W, H, 1)
            for frame_id in (76, 77):  # the first round also compiles the shaders
                target.use()
                draw.render(moderngl.TRIANGLES, vertices=3)
                t0 = time.perf_counter()
                probe.before_sampling(frame_id, {0: source.glo})
                probe.after_sampling()
                busy, early = probe.newest_unfinished(), probe.collect()
                t1 = time.perf_counter()
                (result,) = probe.finish(10_000.0)
                t2 = time.perf_counter()
                self.assertEqual((busy, early, result["ids"]), (True, [], [77] * 4))
                self.assertEqual(result["stale"], frame_id == 76)
            self.assertLess(t1 - t0, (t2 - t1) / 5)
            probe.close()

    def test_the_probe_exists_only_in_presented_barcode_sessions(self) -> None:
        with self._presenter() as presenter, self._gpu_session(presenter, [], ("gpu", "gpu")) as session:
            session.frame(VIEW, 0.0)
            session.present()
            self.assertIsNone(session._barcode_probe)
            self.assertEqual(session.take_barcode_results(finish=True), [])
        # Without a window every check stays a readback of its own frame.
        with self._session(debug_barcode=True) as session:
            session.frame(VIEW, 0.0)
            self.assertIsNone(session._barcode_probe)
            self.assertEqual(session.barcode_stats["checked_frames"], 2)
            self.assertEqual(session.take_barcode_results(), [])

    def test_no_gl_error_is_left_behind_by_the_window_or_a_capture(self) -> None:
        pending = [0x0500, 0x0502]
        real_load = present_mod._load_gl_proc

        def _load(name: str, *args: Any) -> Any:
            if name == "glGetError":
                return lambda: pending.pop() if pending else 0
            return real_load(name, *args)

        with mock.patch.object(present_mod, "_load_gl_proc", _load), self._presenter():
            self.assertEqual(pending, [])
        with self._presenter() as presenter:
            get_error = presenter._gl_get_error
            self.assertEqual(get_error(), 0)
            gpu = GpuShaderCompositor(W, H, context=presenter.context)
            gpu.composite(dict(enumerate(_make_pattern_pair(W, H))), VIEW)
            presenter.present(gpu.output_texture, capture=True)
            self.assertEqual(get_error(), 0)
            gpu.close()

    def test_release_wait_is_reported_apart_from_the_dispatch(self) -> None:
        with self._presenter() as presenter, self._session(presenter) as session:
            with mock.patch.object(session, "_await_release_fences", lambda: time.sleep(0.05)):
                session.frame(VIEW, 0.0)
            self.assertGreaterEqual(session.last_metrics["release_wait_ms"], 45.0)
            self.assertLess(session.last_metrics["dispatch_ms"], 45.0)

    def test_main_uses_the_cpu_path_when_the_compositor_fails_in_the_window(self) -> None:
        real_session, real_play = self.cli.Session, self.cli.play
        sessions: list[Any] = []

        def _session(**kwargs: Any) -> Any:
            sessions.append(real_session(**{**kwargs, "adapters": _adapters(self.tmp)}))
            return sessions[-1]

        def _broken(*_a: Any, context: Any = None, **_k: Any) -> Any:
            raise RuntimeError("shader rejected")

        base = ["relay.py", "--protocol", "v0.2", "--width", str(W), "--height", str(H)]
        bench = ["--bench", "--smoke", "--out-dir", str(self.tmp / "bench")]
        for extra, fails in (
            ([], None),  # Playing uses ``auto`` by itself (ADR-030).
            (["--compositor", "auto"], None),
            (["--compositor", "auto", *bench], None),
            (["--compositor", "gpu"], ProtocolError),
            (["--compositor", "auto", "--present", "gpu"], SystemExit),
        ):
            sessions.clear()
            with (
                self.subTest(extra=extra),
                mock.patch.object(sys, "argv", [*base, *extra]),
                mock.patch.object(self.cli, "Session", _session),
                mock.patch.object(self.cli, "play", lambda s, dump_frame: real_play(s, 3)),
                mock.patch("relay.compositor.registry.GpuShaderCompositor", _broken),
                mock.patch.dict(os.environ),
                contextlib.redirect_stderr(io.StringIO()) as err,
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaises(fails) if fails else contextlib.nullcontext(),
            ):
                self.cli.main()
            with self.subTest(extra=extra):
                self.assertEqual(len(sessions) > 0, fails is None)
                self.assertEqual(err.getvalue().count("using the CPU compositor and display path"), int(fails is None))
                for session in sessions:
                    self.assertIsNone(session.presenter)
                    self.assertEqual(type(session.compositor).__name__, "CpuRgbCompositor")
                    self.assertGreater(session.serial, 2)
                self.assertIsNone(pg.display.get_surface())

    def test_repeated_open_and_close_does_not_leak(self) -> None:
        from tools._process_metrics import process_private_bytes

        images = dict(enumerate(_make_pattern_pair(W, H)))

        def _cycle() -> None:
            with self._presenter() as presenter:
                for _ in range(2):  # two sessions can share a window, as in --bench
                    gpu = GpuShaderCompositor(W, H, context=presenter.context)
                    gpu.composite(images, VIEW)
                    presenter.present(gpu.output_texture, [((5, 5), "x")])
                    gpu.close()
                presenter.present(presenter._labels[0][1])  # the window outlives the compositors
            self.assertFalse(pg.display.get_init())

        def _bare_window() -> None:
            pg.display.init()
            pg.display.set_mode((1152, 648), pg.OPENGL | pg.DOUBLEBUF)
            pg.display.flip()
            pg.display.quit()

        def _growth(cycle: Any) -> tuple[int, float]:
            for _ in range(5):
                cycle()
            fds, private = len(os.listdir("/proc/self/fd")), process_private_bytes(os.getpid())
            for _ in range(20):
                cycle()
            grown = (process_private_bytes(os.getpid()) - private) / 2**20
            return len(os.listdir("/proc/self/fd")) - fds, grown

        # SDL and Mesa keep about one window-sized buffer per closed window (measured with
        # _bare_window), so compare with that instead of with 0.
        fds, grown = _growth(_cycle)
        self.assertLessEqual(fds, 1)
        self.assertLess(grown, _growth(_bare_window)[1] + 10.0)

        # Closing a window frees everything in it, so a leak between sessions only shows in one window.
        with self._presenter() as presenter:

            def _session_in_window() -> None:
                gpu = GpuShaderCompositor(1280, 720, context=presenter.context)
                gpu.composite(dict(enumerate(_make_pattern_pair(1280, 720))), VIEW)
                presenter.present(gpu.output_texture, wait_complete=True)
                gpu.close()

            self.assertLess(_growth(_session_in_window)[1], 40.0)  # 20 leaked compositors: over 200 MB

    def test_main_falls_back_to_the_cpu_display_path(self) -> None:
        real_session = self.cli.Session
        sessions: list[Any] = []

        def _session(**kwargs: Any) -> Any:
            sessions.append(real_session(**{**kwargs, "adapters": _adapters(self.tmp)}))
            return sessions[-1]

        real_play = self.cli.play
        dump = self.tmp / "dump.png"
        argv = ["relay.py", "--protocol", "v0.2", "--compositor", "gpu", "--width", str(W), "--height", str(H),
                "--dump-frame", "3", str(dump)]
        failure = mock.patch.object(
            self.cli, "GlWindowPresenter", side_effect=PresentError("no OpenGL 3.3 window: test")
        )
        for broken in (False, True):
            dump.unlink(missing_ok=True)
            with (
                failure if broken else contextlib.nullcontext(),
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(self.cli, "Session", _session),
                mock.patch.object(self.cli, "play", lambda s, dump_frame: real_play(s, 4, dump_frame)),
                contextlib.redirect_stderr(io.StringIO()) as err,
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                self.cli.main()
            self.assertEqual(sessions[-1].presenter is None, broken)
            self.assertEqual(err.getvalue().count("using the CPU display path instead"), int(broken))
            self.assertEqual("Presenting from the GPU" in out.getvalue(), not broken)
            self.assertTrue(dump.is_file())


    def test_benchmark_composites_the_same_picture_on_both_display_paths(self) -> None:
        """The benchmark opens its window first; SDL must not draw it in the compositor's context."""
        real_session = self.cli.Session
        rows = {}
        for path in ("gpu", "cpu"):
            out = self.tmp / path
            # Wider than the window: the broken state then gives a wrong picture, not a crash.
            argv = ["relay.py", "--bench", "--smoke", "--uncapped", "--protocol", "v0.2", "--compositor",
                    "gpu", "--present", path, "--width", "1280", "--height", "720", "--renderer-kind",
                    "software", "--out-dir", str(out), "--dump-frame", "20", str(out / "dump.png")]
            with (
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(
                    self.cli, "Session", lambda **k: real_session(**{**k, "adapters": _adapters(self.tmp)})
                ),
                mock.patch.dict(os.environ),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()) as err,
                # A driver that does not say whether vsync is on.
                mock.patch.object(present_mod._NativeContext, "swap_interval", lambda _self: None),
            ):
                os.environ.pop("SDL_FRAMEBUFFER_ACCELERATION", None)
                self.cli.main()
            self.assertEqual(err.getvalue().count("times may be capped"), int(path == "gpu"))
            with open(out / "bench_frames.csv", newline="", encoding="utf-8") as f:
                rows[path] = list(csv.DictReader(f))
            self.assertTrue(all(r["notes"] == f"uncapped;present={path};occlusion=off" for r in rows[path]))
            self.assertTrue(all(float(r["present_ms"]) > 0 for r in rows[path]))
        self.assertEqual(len(rows["gpu"]), len(rows["cpu"]))
        dumps = [_pixels(pg.image.load(str(self.tmp / p / "dump.png"))) for p in ("gpu", "cpu")]
        np.testing.assert_array_equal(*dumps)


class PresentSelectionTests(unittest.TestCase):
    """No GL needed: these also run on Windows CI."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = load_root_cli()

    def _open(self, mode: str, compositor: str) -> tuple[Any, str]:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            return self.cli.open_presenter(mode, compositor, caption="t", vsync=True), err.getvalue()

    def test_modes(self) -> None:
        with mock.patch.object(self.cli, "GlWindowPresenter", return_value="window") as opened:
            for mode, compositor in (("cpu", "gpu"), ("cpu", "cpu"), ("auto", "cpu")):
                self.assertEqual(self._open(mode, compositor), (None, ""))
            opened.assert_not_called()
            for mode, compositor in (("auto", "gpu"), ("auto", "auto"), ("gpu", "gpu"), ("gpu", "auto")):
                self.assertEqual(self._open(mode, compositor), ("window", ""))
        with self.assertRaisesRegex(PresentError, "CPU compositor"):
            self._open("gpu", "cpu")

    def test_a_display_without_opengl_falls_back_once_or_fails_when_required(self) -> None:
        pg.display.quit()
        with mock.patch.dict(os.environ, {"SDL_VIDEODRIVER": "dummy"}):
            presenter, message = self._open("auto", "gpu")
            self.assertIsNone(presenter)
            self.assertEqual(message.count("\n"), 1)
            self.assertIn("using the CPU display path instead", message)
            self.assertFalse(pg.display.get_init())
            with self.assertRaises(PresentError):
                self._open("gpu", "gpu")

    def test_cli_rejects_present_gpu_where_it_cannot_apply(self) -> None:
        for extra in (["--compositor", "cpu"], ["--compositor", "gpu", "--check"]):
            with (
                self.subTest(extra=extra),
                mock.patch.object(sys, "argv", ["relay.py", "--present", "gpu", *extra]),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as stop,
            ):
                self.cli.main()
            self.assertEqual(stop.exception.code, 2)

    def test_presented_session_never_falls_back_to_the_cpu_compositor(self) -> None:
        window = mock.Mock()
        window.context.__enter__ = mock.Mock(side_effect=RuntimeError("no context"))
        for compositor in ("auto", "gpu", "cpu"):
            with self.assertRaises(ProtocolError):
                Session(adapters=[], compositor=compositor, presenter=window)


class NativeContextTests(unittest.TestCase):
    """The WGL calls, which no CI machine can make for real."""

    def _native(self, current: list[int], make_ok: int = 1) -> tuple[Any, mock.Mock]:
        gl = mock.Mock()
        gl.wglGetCurrentContext.side_effect = lambda: current[0]
        gl.wglGetCurrentDC.return_value = 0x11
        gl.wglMakeCurrent.return_value = make_ok
        with (
            mock.patch.object(present_mod.sys, "platform", "win32"),
            mock.patch.object(present_mod.ctypes, "windll", mock.Mock(opengl32=gl), create=True),
        ):
            return present_mod._NativeContext(), gl

    def test_wgl_context_is_made_current_only_when_it_is_not(self) -> None:
        current = [0x22]
        native, gl = self._native(current)
        native.make_current()
        gl.wglMakeCurrent.assert_not_called()
        current[0] = 0  # another context was released
        native.make_current()
        gl.wglMakeCurrent.assert_called_once_with(0x11, 0x22)
        native, _ = self._native(current := [0x22], make_ok=0)
        current[0] = 0x33
        with self.assertRaises(PresentError):
            native.make_current()

    def test_a_window_without_a_wgl_context_is_refused(self) -> None:
        with self.assertRaisesRegex(PresentError, "no WGL or GLX context"):
            self._native([0])

    def test_unreadable_swap_interval_is_unknown_not_a_guess(self) -> None:
        native, _ = self._native([0x22])
        with mock.patch.object(present_mod, "_load_gl_proc", side_effect=RuntimeError):
            self.assertIsNone(native.swap_interval())
        with mock.patch.object(present_mod, "_load_gl_proc", return_value=lambda: 1):
            self.assertEqual(native.swap_interval(), 1)


if __name__ == "__main__":
    unittest.main()
