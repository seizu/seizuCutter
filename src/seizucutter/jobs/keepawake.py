"""Keep the printer awake: a small movement so that the P1S does not switch off its motors.

Hardware test motor-hold (29.11.2026): without movement the P1S switches off its motors after about
20 minutes and discards the reference. M84 S0 and M17 do not prevent this, a move of
X 1 mm there and back however restarts the timer.

With the setting keep_awake, KeepAwake makes this move 15 minutes after the last movement of
SeizuCutter (MotionController.last_move_at) and every 15 minutes after that, at most
2 hours after the last movement. The keep-awake moves do not count as movement.
Whether the move is allowed right now is decided by the MotionController (keep_awake_target).
"""
import logging
from collections.abc import Callable

from seizucutter.jobs.motion import MotionController

log = logging.getLogger(__name__)

KEEP_AWAKE_EVERY_S = 15 * 60
KEEP_AWAKE_FOR_S = 2 * 60 * 60


class KeepAwake:
    def __init__(self, motion: MotionController, enabled: Callable[[], bool], clock: Callable[[], float]):
        self._motion = motion
        self._enabled = enabled
        self._clock = clock
        self._last_nudge: float | None = None

    def remaining_s(self) -> int | None:
        """Seconds SeizuCutter will keep the printer awake, None if that is not happening right now."""
        if not self._enabled():
            return None
        last = self._motion.last_move_at
        if last is None or self._motion.keep_awake_target() is None:
            return None
        left = KEEP_AWAKE_FOR_S - (self._clock() - last)
        return int(left) if left > 0 else None

    def tick(self) -> None:
        """On the tick of the session: send a keep-awake move that is due."""
        if self.remaining_s() is None:
            return
        now = self._clock()
        since = max(self._motion.last_move_at, self._last_nudge or 0.0)
        if now - since < KEEP_AWAKE_EVERY_S:
            return
        try:
            sent = self._motion.keep_awake_nudge()
        except Exception:
            log.warning("keep-awake move failed", exc_info=True)
            sent = False
        # Even after an error, retry only in 15 minutes, not on every tick.
        self._last_nudge = now
        if sent:
            log.info("keep-awake move sent")
