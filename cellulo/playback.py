"""Playback orders shared by the preview and the export."""

from __future__ import annotations

MODES = ("once", "loop", "pingpong")


def order(n: int, mode: str) -> list[int]:
    """Frame indices in playback order.

    ping-pong goes forward then backward without repeating the two end frames:
    0 1 2 3 2 1 (then it starts over at 0).
    """
    fwd = list(range(n))
    if mode == "pingpong" and n > 2:
        return fwd + list(range(n - 2, 0, -1))
    return fwd


def repeats(mode: str) -> bool:
    """True if the animation restarts by itself (GIF loop flag, auto-replay in the preview)."""
    return mode in ("loop", "pingpong")
