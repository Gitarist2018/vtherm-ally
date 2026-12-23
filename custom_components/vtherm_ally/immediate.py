"""One-shot commissioning without changing the schedule or retry counters."""

import asyncio

from homeassistant.util import dt

from . import valves
from .adaptation import CONTROL, RUNNING, START, STATUS
from .logic import resolve


def choices(manager):

    climates = manager.info.get("underlying_entity_ids") or []
    return {c: ids for ids in valves(manager.hass, climates).values()
            for c in climates if c in ids}


async def start_now(manager, selected):
    """Return a translation key or None. Reserve the room before the first await."""
    if not manager or not manager.is_configured or manager.factory.managers.get(manager.key) is not manager:
        return "not_ready"
    if manager.adapt_task or manager.guard.active:
        return "busy"
    room = choices(manager)
    if not selected or not set(selected).issubset(room):
        return "invalid_target"
    commands = {}
    for climate, ids in room.items():
        entity = resolve(ids, STATUS)
        status = manager.hass.states.get(entity) if entity else None
        if status and status.state in RUNNING:
            return "busy"
        if climate not in selected:
            continue
        if not status or status.state not in ("none", "lost", "found"):
            return "not_ready"
        if status.state == "found":
            continue
        if manager.paused(ids):
            return "busy"
        control = resolve(ids, CONTROL)
        state = manager.hass.states.get(control) if control else None
        if (not state or state.state in ("unknown", "unavailable")
                or START not in (state.attributes.get("options") or [])):
            return "not_ready"
        commands[entity] = control
    if not commands:
        return "found"

    manager.adapt_task = asyncio.current_task()
    try:
        now = dt.now()
        if not await manager.guard.acquire(next(iter(commands)), now):
            await manager.guard.check(now, force=True)
            return "no_pause"
        manager.guard.track_manual(list(commands))
        sent = []
        for entity, control in commands.items():
            if manager.guard.confirmed() and await manager.send(
                "select", "select_option", {"entity_id": control, "option": START}
            ):
                sent.append(entity)
        if not sent:
            await manager.guard.check(now, force=True)
            return "failed"
        return None if len(sent) == len(commands) else "partial"
    finally:
        manager.adapt_task = None
