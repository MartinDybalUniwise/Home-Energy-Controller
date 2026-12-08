"""Shared dated schedule resolution, independent of device transport."""
from datetime import datetime

from ..core.timeutil import in_window


def effective_schedule(section: dict, moment: datetime) -> dict:
    """Date-limited owner override; ordinary schedule resumes automatically."""
    override = (section.get("date_overrides") or {}).get(moment.date().isoformat())
    return {**section, **override} if isinstance(override, dict) else section


def scheduled_value(section: dict, moment: datetime):
    """Teplota podle rozvrhu. Poslední vyhovující okno vyhrává."""
    section = effective_schedule(section, moment)
    value = section.get("default_temperature")
    for window in section.get("schedule", []) or []:
        if in_window(moment, window["from"], window["to"]):
            value = window["temperature"]
    return value


def scheduled_operation(section: dict, moment: datetime) -> str | None:
    """Optional exclusive TNG mode; a bounded DHW window cannot starve heating."""
    if not section:
        return None
    section = effective_schedule(section, moment)
    mode = section.get("default_mode", "heating")
    for window in section.get("schedule", []) or []:
        if in_window(moment, window["from"], window["to"]):
            mode = window["mode"]
    if mode not in ("heating", "boiler", "off"):
        raise ValueError("Invalid exclusive TNG operation mode")
    return mode


def owner_boiler_window(section: dict, moment: datetime) -> dict | None:
    """Explicit dated owner priority, expiring automatically after at most one hour."""
    from math import isfinite

    day = moment.date().isoformat()
    dated = (section.get("date_overrides") or {}).get(day)
    if not isinstance(dated, dict):
        return None
    request = dated.get("owner_boiler_priority")
    if not isinstance(request, dict):
        return None
    try:
        start = datetime.fromisoformat(request["start"])
        end = datetime.fromisoformat(request["end"])
        target = request["temperature"]
        if (start.tzinfo is None or end.tzinfo is None
                or start.date().isoformat() != day
                or not 0 < (end - start).total_seconds() <= 3600
                or isinstance(target, bool) or not isinstance(target, (int, float))
                or not isfinite(target) or not 30 <= target <= 55
                or not start <= moment < end):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return dict(start=start.isoformat(), end=end.isoformat(), temperature=target)
