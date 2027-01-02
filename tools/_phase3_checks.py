"""Picture and walk checks of Phase 3, for the tests and for the hardware runner.

They need a launched ``Session`` with occlusion, exit clipping and both test variants
(``PICTURE_VARIANTS``), work with any compositor and transport, and compare its pictures with geometry
that is ray-cast here. A check returns a list of problems, empty if everything is right.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from relay.portal.transforms import CameraPose, DoorView, PortalFrame
from tests.analytic_scene import edge_distance_ok, godot_world, panda_world, vespera_world
from tools.analytic_depth import (
    BACKDROP,
    EXIT_MARKER,
    PILLAR,
    PILLAR_VARIANT,
    WALL_VARIANT,
    Box,
    interior,
    render_depth,
)

PICTURE_VARIANTS = f"{PILLAR_VARIANT}+{WALL_VARIANT}"
OCCLUSION_EPS_M = 0.005
MAGENTA, YELLOW, CYAN, BLUE = (255, 0, 255), (255, 255, 0), (0, 255, 255), (0, 0, 255)
COLOR_TOLERANCE = 12  # Channel difference up to which a pixel counts as one of those colours.

# Where the player stands, seen from the doorway: metres to its right and in front of it, yaw off it, and
# pitch. The pillar at (0.7, 2.0) covers the opening, its trim and the wall in turn.
OCCLUSION_VIEWS = (
    (-0.4, 3.4, 0.0, 0.0),
    (0.5, 3.4, 0.0, 0.0),
    (1.5, 3.2, -0.3, 0.0),
    (0.5, 3.2, 0.1, 0.25),
    (0.2, 3.0, 0.15, -0.3),
)
# Straight on, strafed, oblique, looking up and down, and close to the doorway.
CLIP_VIEWS = (
    (0.0, 3.5, 0.0, 0.0),
    (1.2, 2.5, 0.0, 0.0),
    (-1.3, 1.8, 0.6, 0.0),
    (0.0, 3.0, 0.0, math.radians(35)),
    (0.4, 2.0, -0.1, -math.radians(35)),
    (0.3, 0.3, 0.3, 0.2),
)
# Share of the picture that may change at the doorway: thin lines on the floor flicker between two rows.
SEAM_MAX_SHARE = 0.006
# How many frames before and after each crossing are drawn again once the walk is over, and how many the
# worlds get to settle first. A fault that lasts longer than that after every change of world is not found.
REDRAWN_BEFORE, REDRAWN_AFTER = 3, 5
SETTLE_FRAMES = 8
# Pixels of a redrawn frame that may differ, by more than 2 levels. Panda3D's software renderer now and then
# draws single pixels differently, also within one launch: 1 pixel in about 1 of 100 frames was measured.
REDRAW_MAX_PIXELS = 5
WALK_SPEED_M_S = 4.0
WALK_DT_S = 1 / 60
SIM_TIME_S = 1.0  # All pictures show the worlds at this moment, so that only the camera moves.


@dataclass(frozen=True)
class SceneGeometry:
    """What a world shows, in world space. ``moving`` covers objects whose exact pose is not known here."""

    boxes: list[Box]
    moving: list[Box] = field(default_factory=list)


def reference_scenes(session: Any) -> dict[str, SceneGeometry]:
    """The geometry of Sol, Lune and Vespera around the doorway of ``session``, for those that are in it."""
    size = (0.95, 1.2, 0.95)
    scenes = {
        "sun": SceneGeometry(
            godot_world(),
            [*(Box((x, 1.15, 7 + abs(x)), size) for x in (-1.8, 0, 1.8)), Box((0, 3, 14.6), (6, 6, 1.6))],
        ),
        "moon": SceneGeometry(
            panda_world(),
            [*(Box((x, 1.15, 6 + abs(x)), size) for x in (-1.8, 0, 1.8)), Box((0, 3, 15), (7, 7, 6.5))],
        ),
        "vespera": SceneGeometry(
            vespera_world(),
            [
                *(Box((x, 1.15, z), (0.6, 1.1, 0.6)) for x, z in ((0, 6.5), (-1.8, 8.3), (1.8, 8.3))),
                Box((0, 3.3, 17), (4.2, 4.2, 4.2)),
            ],
        ),
    }
    scenes = {world: scene for world, scene in scenes.items() if world in session.world_ids}
    if "clear_doorway" in session.scene_variant.split("+"):
        scenes = {w: SceneGeometry(_cleared(s.boxes, doorway_in(session, w)), s.moving) for w, s in scenes.items()}
    return scenes


def _cleared(boxes: list[Box], door: PortalFrame) -> list[Box]:
    """What the scene variant ``clear_doorway`` leaves. The first box is the ground.

    Ground that ends at z = 0 goes on beyond it, as far again. Vespera's reaches behind the doorway anyway.
    """
    ground = boxes[0]
    (x, y, z), (width, height, depth) = ground.center, ground.size
    if z >= depth / 2:
        ground = Box((x, y, 0), (width, height, 2 * depth))
    return [ground] + [
        box for box in boxes[1:] if door.to_local(*box.center)[2] >= -0.01
    ]


def doorway_in(session: Any, world_id: str) -> PortalFrame:
    return session.link.endpoints(session.link.leaves_from(world_id))[0]


def picture(surface: Any) -> np.ndarray:
    """The pixels of a surface as (height, width, 3) uint8."""
    import pygame as pg

    width, height = surface.get_size()
    return np.frombuffer(pg.image.tobytes(surface, "RGB"), np.uint8).reshape(height, width, 3).copy()


def place(session: Any, world_id: str, view: tuple[float, float, float, float]) -> Any:
    x, z, yaw, pitch = view
    p = session.new_player(world_id, x=x, z=z, yaw=yaw)
    p.pitch = pitch
    return p


def _near(rgb: np.ndarray, color: tuple[int, int, int]) -> np.ndarray:
    return (np.abs(rgb.astype(np.int16) - color) <= COLOR_TOLERANCE).all(axis=-1)


def _at_door(cam: CameraPose, door: PortalFrame) -> CameraPose:
    """The same camera, measured from the doorway."""
    view = DoorView.of(cam, door)
    return CameraPose(view.x, view.y, view.z, view.yaw, view.pitch)


def _door_plane(cam: CameraPose, width: int, height: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Cast a ray per pixel at the plane z=0: (planar depth or inf, x, y)."""
    focal = height / 2 / math.tan(math.pi / 6)
    u = (np.arange(width) + 0.5 - width / 2) / focal
    v = (height / 2 - np.arange(height) - 0.5) / focal
    rays = cam.forward() + u[None, :, None] * cam.right() + v[:, None, None] * cam.up()
    with np.errstate(divide="ignore", invalid="ignore"):
        depth = -cam.z / rays[..., 2]
    hit = np.isfinite(depth) & (depth > 0)
    flat = np.where(hit, depth, 0.0)
    return np.where(hit, depth, np.inf), cam.x + flat * rays[..., 0], cam.y + flat * rays[..., 1]


_HOST, _SKY, _OTHER, _PILLAR, _MARKER, _BACKDROP = range(6)
_VARIANT_BOXES = ((PILLAR, _PILLAR), (EXIT_MARKER, _MARKER), (BACKDROP, _BACKDROP))


def _seen(
    scene: SceneGeometry, cam: CameraPose, door: PortalFrame, width: int, height: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """What a world's camera sees: (depth, label, covered by something whose pose is unknown).

    The wall behind the doorway is left out: the host hides it in both worlds.
    """
    depth, index = render_depth(scene.boxes, cam, width, height)
    label = np.where(index < 0, _SKY, _OTHER)
    near_door, which = render_depth([box for box, _ in _VARIANT_BOXES], _at_door(cam, door), width, height)
    front = near_door < depth
    label[front] = np.array([kind for _, kind in _VARIANT_BOXES])[which[front]]
    depth = np.where(front, near_door, depth)
    return depth, label, render_depth(scene.moving, cam, width, height)[0] < depth


def expected_labels(
    session: Any, scenes: dict[str, SceneGeometry], p: Any
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """What the finished picture must show: (label per pixel, pixels to ignore, hidden doorway plane)."""
    size = session.width, session.height
    door = p.portal
    depth, label, unknown = _seen(scenes[p.world_id], p.camera, door, *size)
    plane, x, y = _door_plane(_at_door(p.camera, door), *size)
    behind = np.isfinite(plane) & (y >= 0)
    hidden = behind & (depth < plane - OCCLUSION_EPS_M)
    opening = behind & ~hidden & (np.abs(x) <= door.half_width_m) & (y < door.height_m)
    other = p.remote_world_id
    _, beyond, beyond_unknown = _seen(
        scenes[other], p.camera_in(other), doorway_in(session, other), *size
    )
    label = np.where(behind & ~hidden, _HOST, label)
    unknown &= ~behind | hidden
    return np.where(opening, beyond, label), np.where(opening, beyond_unknown, unknown), hidden


def _where(p: Any, view: tuple[float, float, float, float]) -> str:
    x, z, yaw, pitch = view
    return f"in {p.world_id!r} at x={x:g} z={z:g} yaw={yaw:.2f} pitch={math.degrees(pitch):.0f} deg"


def _without_doorway(session: Any, p: Any) -> np.ndarray:
    """The active world's own picture: the same frame with the doorway standing behind the player."""
    from dataclasses import replace

    cam = p.camera
    fx, fz = math.sin(cam.yaw), -math.cos(cam.yaw)
    link = session.link
    away = {
        side: replace(frame, x=cam.x - 5 * fx, y=0.0, z=cam.z - 5 * fz, yaw=cam.yaw + math.pi)
        for side, frame in (("portal_a", link.portal_a), ("portal_b", link.portal_b))
    }
    session.link = replace(link, **away)
    try:
        return picture(session.frame(replace(p, link=session.link, world_id=p.world_id), SIM_TIME_S))
    finally:
        session.link = link


def check_occlusion(
    session: Any,
    scenes: dict[str, SceneGeometry],
    views: tuple[Any, ...] = OCCLUSION_VIEWS,
    wrong: dict[str, np.ndarray] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """The outline of what stands in front of the doorway is right to a pixel, in both worlds.

    A pixel is hidden if the picture shows the world's own image where the same frame without depth shows
    the doorway, its trim or the wall. Pixels where both look alike are skipped. The frame before each judged
    one looks elsewhere, so that depth which arrives a frame late is found. ``wrong`` collects the pictures
    with a problem.
    """
    problems: list[str] = []
    worst, compared = 0, 0
    for world_id in session.world_ids:
        covered = 0
        for view in views:
            p = place(session, world_id, view)
            asked = set(session.depth_worlds)
            session.depth_worlds = set()
            try:
                plain = picture(session.frame(p, SIM_TIME_S))
            finally:
                session.depth_worlds = asked
            own = _without_doorway(session, p)
            session.frame(place(session, world_id, (view[0], view[1], view[2] + 0.4, view[3])), SIM_TIME_S)
            shown = picture(session.frame(p, SIM_TIME_S))
            where = _where(p, view)
            if not session.last_metrics["has_depth"]:
                problems.append(f"{where}: the frame was drawn without depth")
                continue
            labels, unknown, want = expected_labels(session, scenes, p)

            def differ(a: np.ndarray, b: np.ndarray) -> np.ndarray:
                return (np.abs(a.astype(np.int16) - b) > 2).any(axis=-1)

            alike = ~differ(own, plain) | unknown
            got = ~differ(shown, own) & ~alike
            neither = int((differ(shown, own) & differ(shown, plain)).sum())
            if neither:
                problems.append(f"{where}: {neither} pixels show neither the world nor the doorway")
            ok, off = edge_distance_ok(got, want, ignore=alike)
            worst, compared = max(worst, off), compared + int((want & ~alike).sum())
            if not ok:
                problems.append(f"{where}: the outline is off by more than 1 px ({off} pixels differ)")
            if wrong is not None and (neither or not ok):
                wrong[f"occlusion_{world_id}_{view}"] = shown
            covered += int((want & ~alike & (labels == _PILLAR)).sum())
        if covered < 0.02 * session.width * session.height:
            problems.append(f"in {world_id!r} the pillar covered only {covered} pixels: nothing was checked")
    return problems, {"views": 2 * len(views), "hidden_pixels": compared, "most_edge_pixels_off": worst}


def _depth_differs(a: np.ndarray, b: np.ndarray, near_m: float) -> np.ndarray:
    """Where two depth planes differ by more than the occlusion epsilon and two steps of a 24-bit buffer."""
    far = np.maximum(a, b).astype(np.float64)
    return np.abs(a.astype(np.float64) - b) > OCCLUSION_EPS_M + 2 * far**2 / (near_m * 2**24)


def check_shared_depth(
    session: Any, frames: int = 120, step: Callable[[Any, int], Any] | None = None
) -> tuple[list[str], dict[str, Any]]:
    """Depth in the shared plane equals the inline depth and belongs to the frame whose picture is shown.

    The camera moves with every frame, and the frames follow each other without a pause. ``step`` draws the
    ones in between, so that they may go to a window. Every seventh frame is judged: its depth is copied
    for this test and compared with the analytic pillar. Once the walk is over, the same view and the one
    before it are drawn again with inline depth. The depth and the picture must equal those of the same
    view. How many pixels differ from the view before shows that depth of an earlier frame would be found.
    """
    from tools.relay_conformance import DEPTH_MAX_ERROR_M, DEPTH_MIN_SHARE, _depth_error

    problems: list[str] = []
    worst_m, worst_off, worst_picture, lowest_share, late = 0.0, 0, 0, 1.0, []
    near_m = session.projection.near_m

    def view(world_id: str, i: int) -> Any:
        return place(session, world_id, (
            0.5 * math.sin(i / 9), 3.6 + 0.4 * math.cos(i / 7), 0.15 * math.sin(i / 5), 0.1 * math.sin(i / 6)
        ))

    def draw(p: Any) -> tuple[np.ndarray, np.ndarray, str]:
        session.capture_depth = True
        try:
            shown = session.frame(p, SIM_TIME_S)
            rgb = picture(session.read_surface() if shown is None else shown)
        finally:
            session.capture_depth = False
        how = session.last_metrics["depth_transport"]
        if session.captured_depth is None:
            raise RuntimeError(f"no depth from {p.world_id!r}")
        return session.captured_depth, rgb, how

    for world_id in session.world_ids:
        judged = {}
        for i in range(frames):
            p = view(world_id, i)
            if i % 7 == 6:
                judged[i] = draw(p)
            elif step is not None:
                step(p, i)
            else:
                session.frame(p, SIM_TIME_S)
        shared = set(session.shared_depth_worlds)
        session.shared_depth_worlds.clear()
        try:
            again = {i: [draw(view(world_id, j)) for j in (i - 1, i)] for i in judged}
        finally:
            session.shared_depth_worlds |= shared
        for i, (depth, rgb, how) in judged.items():
            where = f"frame {i} in {world_id!r}"
            before, same = again[i]
            if (how, before[2], same[2]) != ("shared", "inline", "inline"):
                problems.append(f"{where}: depth came {how!r}, then {before[2]!r} and {same[2]!r}")
                continue
            off = int(_depth_differs(depth, same[0], near_m).sum())
            picture_off = int((np.abs(rgb.astype(np.int16) - same[1]) > 2).any(axis=-1).sum())
            late.append(int(_depth_differs(depth, before[0], near_m).sum()))
            worst_off, worst_picture = max(worst_off, off), max(worst_picture, picture_off)
            near = same[0] < 20  # Farther away the step of a depth buffer alone is larger than this number.
            worst_m = max(worst_m, float(np.abs(depth - same[0])[near].max(initial=0.0)))
            if off > REDRAW_MAX_PIXELS:
                problems.append(f"{where}: the shared depth differs from the inline depth in {off} pixels")
            if picture_off > REDRAW_MAX_PIXELS:
                problems.append(f"{where}: the picture differs from the one with inline depth in {picture_off} pixels")
            cam = view(world_id, i).camera
            want, index = render_depth([PILLAR], cam, session.width, session.height)
            error = _depth_error(depth, want, interior(index))
            share = float((error <= DEPTH_MAX_ERROR_M).mean()) if error.size else 0.0
            lowest_share = min(lowest_share, share)
            if share < DEPTH_MIN_SHARE:
                problems.append(f"{where}: {share:.1%} of the pillar's pixels have the right depth")
    if late and min(late) <= 10 * REDRAW_MAX_PIXELS:
        problems.append(f"the camera moved too little: late depth would change only {min(late)} pixels")
    return problems, {
        "judged_frames": len(late),
        "most_depth_pixels_off": worst_off,
        "worst_near_depth_diff_mm": worst_m * 1000,
        "most_picture_pixels_off": worst_picture,
        "pillar_pixels_right": lowest_share,
        "pixels_off_if_a_frame_late": min(late, default=0),
    }


def check_exit_clip(
    session: Any,
    scenes: dict[str, SceneGeometry],
    views: tuple[Any, ...] = CLIP_VIEWS,
    wrong: dict[str, np.ndarray] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Nothing behind the exit doorway is visible, and all that lies beyond it is where it should be.

    The outlines of the sky, the marker and the far backdrop must be right to a pixel, in the world
    behind the doorway as in the player's own. That also finds a tilted or shifted horizon. ``wrong``
    collects the pictures with a problem.

    Limit: a clip plane that lies too far back passes until it shows the far side of the wall, 0.85 m behind
    the doorway. In ``matrix`` mode it is found from about 0.3 m, where the nearest camera gets in front of
    it. The conformance check finds it from about 12 cm in any mode.
    """
    problems: list[str] = []
    wall_before, leaks, seen = 0, 0, {_SKY: 0, _MARKER: 0, _BACKDROP: 0}
    for world_id in session.world_ids:
        for view in views:
            p = place(session, world_id, view)
            where = _where(p, view)
            clipping = set(session.clip_worlds)
            session.clip_worlds = set()
            try:
                wall_before += int(_near(picture(session.frame(p, SIM_TIME_S)), MAGENTA).sum())
            finally:
                session.clip_worlds = clipping
            image = picture(session.frame(p, SIM_TIME_S))
            known = len(problems)
            left = int(_near(image, MAGENTA).sum())
            leaks += left
            if left:
                problems.append(f"{where}: {left} pixels show the wall behind the doorway")
            labels, unknown, _ = expected_labels(session, scenes, p)
            for kind, color, name in (
                (_SKY, BLUE, "sky"), (_MARKER, YELLOW, "marker"), (_BACKDROP, CYAN, "backdrop"),
            ):
                want = labels == kind
                seen[kind] += int((want & ~unknown).sum())
                ok, off = edge_distance_ok(_near(image, color), want, ignore=unknown)
                if not ok:
                    problems.append(f"{where}: the {name}'s outline is off by more than 1 px ({off} pixels differ)")
            if wrong is not None and len(problems) > known:
                wrong[f"exit_clip_{world_id}_{view}"] = image
    size = session.width * session.height
    if wall_before < 0.5 * size:
        problems.append(f"without clipping only {wall_before} pixels show the wall: nothing was checked")
    for kind, name in ((_SKY, "sky"), (_MARKER, "marker"), (_BACKDROP, "backdrop")):
        if seen[kind] < 0.005 * size:
            problems.append(f"the views show too little of the {name} to check it ({seen[kind]} pixels)")
    return problems, {
        "views": 2 * len(views),
        "wall_pixels_unclipped": wall_before,
        "wall_pixels_clipped": leaks,
        "sky_pixels": seen[_SKY],
    }


def check_seam(session: Any) -> tuple[list[str], dict[str, Any]]:
    """Just before and just after the doorway the picture is the same, wherever the player looks.

    Two millimetres in front of it the whole picture is the other world, seen through the doorway. Two
    millimetres beyond it that world shows its own picture of the same view.
    """
    problems: list[str] = []
    worst = 0.0
    for world_id in session.world_ids:
        for x, yaw, pitch in ((0.0, 0.0, 0.0), (0.8, 0.5, math.radians(35)), (-0.8, -0.4, -math.radians(35))):
            before = place(session, world_id, (x, 0.002, yaw, pitch))
            after = place(session, before.remote_world_id, (-x, 0.002, yaw + math.pi, pitch))
            a = picture(session.frame(before, SIM_TIME_S)).astype(np.int16)
            b = picture(session.frame(after, SIM_TIME_S)).astype(np.int16)
            share = float((_mismatch(a, b) | _mismatch(b, a)).mean())
            worst = max(worst, share)
            if share > SEAM_MAX_SHARE:
                problems.append(
                    f"from {world_id!r} with yaw={yaw:g} pitch={math.degrees(pitch):.0f} deg, {share:.2%} of "
                    "the picture changes at the doorway"
                )
    return problems, {"worst_changed_share": worst}


def _mismatch(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pixels of ``a`` without a similar pixel within one pixel of the same place in ``b``."""
    pad = np.pad(b, ((1, 1), (1, 1), (0, 0)), mode="edge")
    h, w = a.shape[:2]
    shifted = [pad[y : y + h, x : x + w] for y in range(3) for x in range(3)]
    return np.min([np.abs(a - s).max(axis=-1) for s in shifted], axis=0) > 24


# name, yaw off the doorway, pitch, steps ahead and to the right. The diagonal leg looks up and to the
# left while walking ahead and to the right, and goes through the doorway about 1 m right of its middle.
_LEGS = (
    ("forwards", 0.0, 0.0, 1.0, 0.0),
    ("backwards", 0.0, 0.0, -1.0, 0.0),
    ("diagonally, looking up", -0.447, math.radians(35), 1.0, 0.8),
    ("diagonally backwards, looking up", -0.447, math.radians(35), -1.0, -0.8),
)


def _count_off(a: np.ndarray, b: np.ndarray) -> tuple[int, str]:
    """Pixels that differ by more than 2 levels, and how much and where."""
    levels = np.abs(a.astype(np.int16) - b).max(axis=-1)
    off = levels > 2
    if not off.any():
        return 0, ""
    rows, cols = np.nonzero(off)
    return int(off.sum()), (
        f"{int(off.sum())} pixels differ by up to {int(levels.max())} levels, within x={cols.min()}-{cols.max()} "
        f"y={rows.min()}-{rows.max()}"
    )


_Frame = tuple[Any, np.ndarray]  # the player at that moment and the picture shown


def _check_redrawn(
    session: Any, name: str, frames: list[_Frame], crossed: int, wrong: dict[str, np.ndarray] | None
) -> tuple[list[str], int]:
    """Draw the frames around a crossing again and compare. ``frames[crossed]`` is the first one beyond it.

    Same pose and same moment give the same picture, so a frame that showed anything else was wrong, for
    however many frames in a row. A fault that follows every change of world must not repeat itself here:
    the frames of one world are drawn together, backwards, after the world had time to settle.
    """
    problems: list[str] = []
    most = 0

    def draw(p: Any) -> np.ndarray:
        return picture(session.frame(p, SIM_TIME_S))

    for group in (range(len(frames) - 1, crossed - 1, -1), range(crossed - 1, -1, -1)):
        for _ in range(SETTLE_FRAMES if group else 0):
            session.frame(frames[group[0]][0], SIM_TIME_S)
        for i in group:
            p, shown = frames[i]
            draw(p)
            again = draw(p)
            count, how = _count_off(shown, again)
            most = max(most, count)
            if count <= REDRAW_MAX_PIXELS:
                continue
            unstable, _ = _count_off(draw(p), again)
            where = f"{i - crossed + 1} after" if i >= crossed else f"{crossed - i} before"
            problems.append(
                f"{name}: frame {where} the crossing, in {p.world_id!r}, was not the picture that its pose "
                f"gives: {how}"
                + (f". Two redrawn pictures differ in {unstable} pixels too, so the renderer itself varies"
                   if unstable > REDRAW_MAX_PIXELS else "")
            )
            if wrong is not None:
                wrong[f"walk_{name}_{i - crossed:+d}_shown"] = shown
                wrong[f"walk_{name}_{i - crossed:+d}_expected"] = again
    return problems, most


def check_walk(
    session: Any,
    show: Callable[[Any], np.ndarray | None] | None = None,
    wrong: dict[str, np.ndarray] | None = None,
    *,
    every: int = 1,
) -> tuple[list[str], dict[str, Any]]:
    """Walk through the doorway forwards and backwards, straight and diagonally, and back to the start.

    Every crossing must keep the speed, the direction of view and travel relative to the doorway, and the
    pitch. Each picture around it must equal the one that the same pose gives later, and none may differ
    from the one before far more than is usual there. The last picture of the walk must equal the first.

    ``show`` draws a frame for a player and returns its picture, or None to skip the comparisons. ``wrong``
    collects the pictures with a problem. With ``every`` above 1 only every so many frames are drawn while
    the doorway is more than a metre away, which saves time and leaves all comparisons as they are.
    """
    if show is None:
        def show(p: Any) -> np.ndarray | None:
            return picture(session.frame(p, SIM_TIME_S))

    problems: list[str] = []
    first, second = session.world_ids
    p = session.new_player(first)
    home = (p.x, p.y, p.z, p.yaw)
    frames, crossings, worst_jump = 1, 0, 0.0
    around_crossings: list[tuple[str, list[_Frame], int]] = []
    start = previous = show(p)
    for name, yaw, pitch, ahead, right in _LEGS:
        target = second if p.world_id == first else first
        if p.world_id == first:
            p.yaw, p.pitch = p.portal.yaw + yaw, pitch
            previous = show(p)
            frames += 1
        jumps: list[float] = []  # mean difference from the previous picture, per step length walked
        crossed: list[int] = []
        recent: list[_Frame] = []
        unit = math.hypot(ahead, right)
        along, across = WALK_SPEED_M_S * ahead / unit, WALK_SPEED_M_S * right / unit
        for step in range(round(5.9 / WALK_SPEED_M_S / WALK_DT_S)):
            p.walk(ahead, right, WALK_SPEED_M_S)
            world, door = p.world_id, p.portal
            _, _, z = door.to_local(p.x, p.y, p.z)
            view = (p.yaw - door.yaw, p.pitch)
            toward = door.to_local(door.x + p.vx, 0.0, door.z + p.vz)[2]
            p.move(WALK_DT_S)
            stride = 1.0
            got = (p.vx * math.sin(p.yaw) - p.vz * math.cos(p.yaw), p.vx * math.cos(p.yaw) + p.vz * math.sin(p.yaw))
            if max(abs(got[0] - along), abs(got[1] - across)) > 1e-9:
                problems.append(
                    f"{name}, step {step}: walks {got[0]:.3f} m/s ahead and {got[1]:.3f} m/s to the right "
                    f"instead of {along:.3f} and {across:.3f}"
                )
            if p.world_id != world:
                crossed.append(step)
                turned = math.remainder(p.yaw - p.portal.yaw - view[0] - math.pi, math.tau)
                if abs(turned) > 1e-9 or p.pitch != view[1]:
                    problems.append(f"{name}: the view turned by {turned:.4f} rad or tilted at the doorway")
                moved = z + p.portal.to_local(p.x, p.y, p.z)[2]
                normal = -toward * WALK_DT_S
                stride = max(1.0, moved / normal)  # The player lands up to 5 cm further on.
                if not normal - 1e-9 <= moved <= normal + 0.05 + 1e-9:
                    problems.append(f"{name}: moved {moved:.3f} m through the doorway instead of {normal:.3f} m")
            if step % every and abs(p.portal.to_local(p.x, p.y, p.z)[2]) > 1.0:
                jumps.append(math.nan)
                previous = None
                continue
            image = show(p)
            frames += 1
            compared = image is not None and previous is not None
            jumps.append(float(np.abs(image.astype(np.int16) - previous).mean()) / stride if compared else math.nan)
            previous = image
            if image is not None and (not crossed or step < crossed[0] + REDRAWN_AFTER):
                if not crossed:
                    del recent[: max(0, len(recent) + 1 - REDRAWN_BEFORE)]
                elif step == crossed[0]:
                    around_crossings.append((name, recent, len(recent)))
                recent.append((copy.copy(p), image))
        if len(crossed) != 1 or p.world_id != target:
            problems.append(f"{name}: {len(crossed)} crossings, ended in {p.world_id!r} instead of {target!r}")
        crossings += len(crossed)
        for i, jump in enumerate(jumps):
            # Elsewhere a picture may rightly jump, for example where the path leads through an object.
            if not crossed or abs(i - crossed[0]) > 3 or math.isnan(jump):
                continue
            # A wrong picture, or several in a row, cause two jumps at most, which the median ignores.
            usual = float(np.nanmedian([*jumps[max(0, i - 6) : i], *jumps[i + 1 : i + 7]]))
            ratio = jump / (usual + 1.0)
            worst_jump = max(worst_jump, ratio)
            if ratio > 3.0:
                problems.append(
                    f"{name}, step {i} (crossing at step {crossed}): the picture jumps by {jump:.1f} levels "
                    f"on average, usual there are {usual:.1f}"
                )
    while p.world_id == first and math.hypot(home[0] - p.x, home[2] - p.z) > 1e-9 and frames < 900:
        away = math.hypot(home[0] - p.x, home[2] - p.z)
        speed = min(WALK_SPEED_M_S, away / WALK_DT_S)
        p.vx, p.vz = (home[0] - p.x) / away * speed, (home[2] - p.z) / away * speed
        p.move(WALK_DT_S)
        if frames % every == 0:
            show(p)
        frames += 1
    p.yaw, p.pitch, p.vx, p.vz = home[3], 0.0, 0.0, 0.0
    end = show(p)
    off = math.dist((p.x, p.y, p.z), home[:3])
    if p.world_id != first or off > 1e-6:
        problems.append(f"ended in {p.world_id!r}, {off:.3f} m from the start")
    changed = 0
    if start is not None and end is not None:
        changed = int((np.abs(start.astype(np.int16) - end) > 2).any(axis=-1).sum())
        if changed > 10:
            problems.append(f"back at the start, {changed} pixels differ from the first picture")
    most = 0
    for name, drawn, at in around_crossings:
        found, count = _check_redrawn(session, name, drawn, at, wrong)
        problems += found
        most = max(most, count)
    return problems, {
        "frames": frames + 1,
        "crossings": crossings,
        "worst_picture_jump": worst_jump,
        "frames_redrawn": sum(len(drawn) for _, drawn, _ in around_crossings),
        "most_pixels_off_when_redrawn": most,
        "pixels_changed_at_start": changed,
    }
