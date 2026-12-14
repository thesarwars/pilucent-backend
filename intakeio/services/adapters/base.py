from dataclasses import dataclass
from datetime import datetime


@dataclass
class LivePunch:
    device_user_id: str
    punched_at: datetime  # aware
    direction: str | None  # IN | OUT, or None when the device does not say
    event_no: int = 0  # the device's own serial for the event
    terminal: str = ""
    raw: str = ""


class Unreadable(Exception):
    """The request is not something this brand sends."""
