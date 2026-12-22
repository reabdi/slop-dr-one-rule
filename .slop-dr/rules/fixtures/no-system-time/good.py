import datetime as _dt

from stockroom.clock import Clock


class SystemClock:
    def now(self) -> _dt.datetime:
        return _dt.datetime.now(_dt.UTC)


def created_at(clock: Clock) -> _dt.datetime:
    return clock.now()
