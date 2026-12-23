"""Optional whole-room VT command gate for commissioning."""

import asyncio
import logging

from vtherm_api import VThermAPI

from .adaptation import FINISHED, WAIT

_LOG = logging.getLogger(__name__)
KEY = "ally_room_pause"


class RoomGuard:
    def __init__(self, manager):
        self.manager = manager
        self.entering = False
        self.io = asyncio.Lock()

    @property
    def entry(self):
        return self.manager.factory.rooms.get(self.manager.key)

    @property
    def active(self):
        return self.entering or bool(self.entry and self.entry.data.get(KEY))

    @property
    def manual(self):
        return bool(self.entry and self.entry.data.get(KEY, {}).get("manual"))

    def track_manual(self, statuses):
        self.store({**self.entry.data[KEY], "manual": True, "statuses": statuses})

    async def report(self, record, released):
        de = self.manager.hass.config.language.startswith("de")
        lines = []
        for entity in record["statuses"]:
            state = self.manager.hass.states.get(entity)
            result = state.state if state else "unknown"
            if result == "found":
                label = "Erfolgreich eingelernt" if de else "Calibration successful"
            else:
                label = "Kein Erfolg bestätigt" if de else "Success unconfirmed"
            lines.append(f"{entity} — {label} ({result})")
        if any((getattr(self.manager.hass.states.get(entity), "state", None) != "found")
               for entity in record["statuses"]):
            lines.append("Prüfe den Ventilstatus und das Heizwasser. Bei Bedarf kannst du unter „Raum konfigurieren“ → „Ventile einlernen“ → „Zur Wunschzeit einlernen“ einen weiteren Versuch planen."
                         if de else "Check valve status and heating water. If necessary, choose Configure room → Calibrate valves → Schedule calibration.")
        if not released:
            lines.append("VT-Sperre prüfen." if de else "Check VT inhibition.")
        await self.manager.send("persistent_notification", "create", {
            "notification_id": "vtherm_ally_now_" + self.manager.key,
            "title": "Danfoss Ally · " + self.entry.title,
            "message": "\n\n".join(lines),
        })

    def store(self, record):
        data = dict(self.entry.data)
        if record:
            data[KEY] = record
        else:
            data.pop(KEY, None)
        self.manager.hass.config_entries.async_update_entry(self.entry, data=data)

    def snapshot(self):
        state = self.manager.hass.states.get(self.manager.vt.entity_id)
        if not state or state.state in ("unknown", "unavailable"):
            return None
        return (state.attributes.get("specific_states") or {}).get("inhibition") or {}

    def confirmed(self):
        info = self.snapshot() or {}
        record = self.entry.data.get(KEY) or {}
        return bool(
            record.get("stamp")
            and info.get("inhibited") is True
            and info.get("command_gate") == "CLOSED"
            and info.get("last_transition_at") == record["stamp"]
        )

    async def acquire(self, entity, now):
        """Close VT without sending an OFF command. Refuse existing inhibitions."""
        vt = self.manager.vt.entity_id
        api = VThermAPI.get_vtherm_api(self.manager.hass)
        self.entering = True
        try:
            async with self.io:
                record = self.entry.data.get(KEY)
                if not record:
                    info = self.snapshot()
                    if (info is None or info.get("inhibited")
                            or info.get("command_gate", "OPEN") != "OPEN"
                            or not api.is_inhibition_started(vt)):
                        return False
                    try:
                        await api.set_inhibition(vt, False)
                    finally:
                        info = self.snapshot() or {}
                        if info.get("inhibited") and info.get("last_transition_at"):
                            record = {"stamp": info["last_transition_at"],
                                      "start": now.timestamp(), "statuses": []}
                            self.store(record)
                if not self.confirmed():
                    return False
                self.store({**record, "statuses": [*record["statuses"], entity]})
                return True
        except Exception:
            _LOG.exception("Cannot confirm VT pause for %s", vt)
            return False
        finally:
            self.entering = False

    async def check(self, now, force=False):
        record = self.entry.data.get(KEY) if self.entry else None
        if not record or self.entering:
            return
        age = now.timestamp() - record["start"]
        if not force and 0 <= age < WAIT:
            for entity in record["statuses"]:
                state = self.manager.hass.states.get(entity)
                if not state or state.state not in FINISHED:
                    return
                if state.state != "found" and age < 120:
                    return
        vt = self.manager.vt.entity_id
        try:
            api = VThermAPI.get_vtherm_api(self.manager.hass)
            if not api.is_inhibition_started(vt) or self.snapshot() is None:
                return
            if self.confirmed():
                await api.unset_inhibition(vt)
            elif self.snapshot().get("inhibited"):
                _LOG.warning("%s: VT pause changed, leaving it untouched", vt)
            self.store(None)
            if record.get("manual"):
                await self.report(record, not (self.snapshot() or {}).get("inhibited"))
            self.manager.load_sent.clear()
            for sensor in list(self.manager.sent):
                self.manager.forget(sensor)
            if not force:
                await self.manager.run(True)
        except Exception:
            _LOG.exception("Check VT pause for %s, retrying on next tick", vt)
