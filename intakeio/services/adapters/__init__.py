"""One adapter per device brand. An adapter turns what the device sends into
`LivePunch`es and knows nothing of companies, employees or the register;
everything after it is shared (`intakeio.services.devices`).

To add a brand: a module here with `punches(body, content_type)` and
`clock(body)`, an entry in ADAPTERS, and a `DeviceBrandChoices` value."""

from . import hikvision
from .base import LivePunch, Unreadable

ADAPTERS = {"HIKVISION": hikvision}

__all__ = ["ADAPTERS", "LivePunch", "Unreadable"]
