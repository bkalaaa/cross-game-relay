"""Mouse and keyboard of the interactive app: looking around, walking, and who owns the mouse."""

from __future__ import annotations

import sys
from typing import Any

import pygame as pg

from relay.portal.geometry import Player

MOUSE_RAD_PER_PX = 0.003
KEY_RAD_PER_S = 2.1
WALK_M_PER_S = 3.8

QUIT = "quit"
RECENTER = "recenter"


class PlayerControls:
    """Turns window events and held keys into the player's view and velocity.

    A click gives the mouse to the view: the cursor disappears and every movement looks around. Esc, or
    the window losing focus, gives it back. Esc quits only while the cursor is free. ``tilt`` is off for a
    session that cannot send a camera pitch (v0.1); then there is only turning. Where the system cannot give
    the mouse away, the arrow keys still look around.
    """

    def __init__(self, *, tilt: bool) -> None:
        self.tilt = tilt
        self.captured = False
        self.mouse_works = True
        self._turn = 0.0
        self._tilt = 0.0

    def capture(self, on: bool) -> None:
        if on == self.captured or (on and not self.mouse_works):
            return
        self.captured = on
        try:
            pg.mouse.set_relative_mode(on)
        except pg.error as exc:
            self.captured = self.mouse_works = False
            print(f"[relay] No mouse look here ({exc}). Use the arrow keys", file=sys.stderr)

    def handle(self, event: Any) -> str | None:
        """Take one window event; returns ``QUIT``, ``RECENTER`` or None."""
        if event.type == pg.QUIT:
            return QUIT
        if event.type == pg.WINDOWFOCUSLOST:
            self.capture(False)
        elif event.type == pg.MOUSEBUTTONDOWN and event.button == 1:
            self.capture(True)
        elif event.type == pg.MOUSEMOTION and self.captured:
            self._turn += event.rel[0] * MOUSE_RAD_PER_PX
            self._tilt -= event.rel[1] * MOUSE_RAD_PER_PX
        elif event.type == pg.KEYDOWN and event.key == pg.K_ESCAPE:
            if not self.captured:
                return QUIT
            self.capture(False)
        elif event.type == pg.KEYDOWN and event.key == pg.K_r:
            return RECENTER
        return None

    def steer(self, p: Player, keys: Any, dt: float) -> None:
        """Apply the mouse movement since the last call and the held keys to ``p``."""
        turn = self._turn + KEY_RAD_PER_S * dt * (keys[pg.K_RIGHT] - keys[pg.K_LEFT])
        tilt = self._tilt + KEY_RAD_PER_S * dt * (keys[pg.K_UP] - keys[pg.K_DOWN])
        self._turn = self._tilt = 0.0
        p.look(turn, tilt if self.tilt else 0.0, dt)
        p.walk(keys[pg.K_w] - keys[pg.K_s], keys[pg.K_d] - keys[pg.K_a], WALK_M_PER_S)

    def hint(self) -> str:
        """The HUD line with the controls as they are right now."""
        look = "Look" if self.tilt else "Turn"
        if self.captured:
            return f" WASD   Move      Mouse / arrows   {look}      R   Recenter      Esc   Free the mouse "
        arrows = "Arrows / click for mouse" if self.mouse_works else "Arrows"
        return f" WASD   Move      {arrows}   {look}      R   Recenter      Esc   Exit "
