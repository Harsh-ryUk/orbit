"""Connection time spent inside one instrumented application path."""

from contextlib import contextmanager
from time import monotonic


class CheckoutOccupancy:
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.updated_at = clock()
        self.active = 0
        self.connection_seconds = 0.0

    def snapshot(self):
        now = self.clock()
        return now, self.connection_seconds + self.active * (now - self.updated_at)

    def _adjust(self, delta):
        self.updated_at, self.connection_seconds = self.snapshot()
        self.active += delta

    @contextmanager
    def holding(self):
        self._adjust(1)
        try:
            yield
        finally:
            self._adjust(-1)

    def during(self, start, capacity):
        now, total = self.snapshot()
        elapsed = now - start[0]
        if elapsed <= 0:
            return 0, 0
        # Bound float rounding at 100 percent; this path can only hold checked-out connections.
        percent = round(100 * (total - start[1]) / (elapsed * capacity))
        return round(1000 * elapsed), min(percent, 100)
