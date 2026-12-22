import datetime as _dt
import time
from datetime import datetime


def created_at() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)


def legacy() -> datetime:
    return datetime.utcnow()


def stamp() -> float:
    return time.time()


class NotTheSystemClock:
    def now(self) -> _dt.datetime:
        return datetime.now(_dt.UTC)
