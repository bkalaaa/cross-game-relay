"""Worlds as a two-world session sees them: what they are called, and state kept per world_id."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, Iterable, Mapping, Sequence, TypeVar

from relay.portal.theme import PortalTheme

T = TypeVar("T")


@dataclass(frozen=True)
class WorldGoal:
    """What the app counts in a world: ``hud_kv.score`` (or the v0.1 score) out of ``target``.

    ``points`` are places on the floor plan, (x, z), where standing raises the score. ``--check`` visits them.
    """

    label: str
    target: int
    points: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class WorldInfo:
    """The optional presentation fields of one adapter manifest, with neutral defaults."""

    world_id: str
    title: str
    name: str
    theme: PortalTheme = PortalTheme()
    goal: WorldGoal | None = None

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> WorldInfo:
        world_id = str(config["id"])
        for key in ("title", "name"):
            value = config.get(key, world_id)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} of world {world_id!r} must be a non-empty string, got {value!r}")
        return cls(
            world_id=world_id,
            title=config.get("title", world_id),
            name=config.get("name", world_id),
            theme=PortalTheme.from_config(config.get("theme"), f"theme of world {world_id!r}"),
            goal=_goal(config.get("goal"), f"goal of world {world_id!r}"),
        )


def _goal(raw: Any, label: str) -> WorldGoal | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"label", "target", "points"}:
        raise ValueError(f"{label} must be an object with label, target and optional points, got {raw!r}")
    text, target, points = raw.get("label"), raw.get("target"), raw.get("points", [])
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{label}: label must be a non-empty string, got {text!r}")
    if isinstance(target, bool) or not isinstance(target, int) or target < 1:
        raise ValueError(f"{label}: target must be a positive integer, got {target!r}")
    try:
        parsed = tuple((float(x), float(z)) for x, z in points)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}: points must be a list of [x, z] pairs, got {points!r}") from exc
    return WorldGoal(text, target, parsed)


class WorldMap(dict[str, T], Generic[T]):
    """State of a session's worlds, keyed by world_id.

    The keys are always world_ids. Lookups and assignments also accept a world's position in the
    session (0, 1, ...) for tools and tests that number the worlds.
    """

    def __init__(self, world_ids: Sequence[str], items: Iterable[tuple[str, T]] = ()) -> None:
        self.world_ids = tuple(world_ids)
        super().__init__(items)

    def _id(self, key: Any) -> Any:
        if isinstance(key, int) and not isinstance(key, bool) and 0 <= key < len(self.world_ids):
            return self.world_ids[key]
        return key

    def __getitem__(self, key: str | int) -> T:
        return super().__getitem__(self._id(key))

    def __setitem__(self, key: str | int, value: T) -> None:
        world_id = self._id(key)
        if world_id not in self.world_ids:
            raise KeyError(f"{key!r} is not a world of this session ({', '.join(self.world_ids)})")
        super().__setitem__(world_id, value)

    def __delitem__(self, key: str | int) -> None:
        super().__delitem__(self._id(key))

    def __contains__(self, key: object) -> bool:
        return super().__contains__(self._id(key))

    def get(self, key: str | int, default: Any = None) -> Any:
        return super().get(self._id(key), default)

    def pop(self, key: str | int, *default: Any) -> Any:
        return super().pop(self._id(key), *default)

    def update(self, *args: Any, **kwargs: T) -> None:
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def __ior__(self, other: Any) -> WorldMap[T]:  # type: ignore[override,misc]
        self.update(other)
        return self

    def setdefault(self, key: str | int, default: Any = None) -> Any:
        if key not in self:
            self[key] = default
        return self[key]
