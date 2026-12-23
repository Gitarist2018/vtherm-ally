"""Local-time adaptation, with one persistent attempt record per HA device."""

from .logic import resolve

NIGHT = "adaptation_run_settings"
STATUS = "adaptation_run_status"
CONTROL = "adaptation_run_control"
START = "initiate_adaptation"
RUNNING = {"in_progress", "lost_in_progress"}
FINISHED = {"none", "found", "lost"}
WAIT = 3 * 3600 + 300


def decision(record, status, now, options):
    """Return a single action. Never start on missing or ambiguous telemetry."""
    if status == "found":
        return "clear"
    if not options.get("scheduled"):
        return "skip"
    if record.get("pending"):
        if now.timestamp() - record["started"] >= WAIT:
            return "check"
        return "skip"
    if record.get("day") == now.date().isoformat():
        return "skip"
    if now.strftime("%H:%M") != options.get("run_time", "09:00")[:5]:
        return "skip"
    limit = int(options.get("attempts", 3)) if options.get("retry", True) else 1
    if record.get("count", 0) >= limit or status not in ("none", "lost"):
        return "skip"
    return "start"


async def process(manager, entry, device, ids, now):
    """Use the same device as the room sensor. Do not change setpoints."""
    hass = manager.hass
    opts = entry.options
    records = dict(entry.data.get("adaptations", {}))
    old = records.get(device, {})
    rec = dict(old)

    def save():
        if rec == records.get(device, {}):
            return
        if rec:
            records[device] = dict(rec)
        else:
            records.pop(device, None)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "adaptations": records}
        )

    def read(key):
        entity = resolve(ids, key)
        return hass.states.get(entity) if entity else None

    async def notice(reason):
        if opts.get("notify", True):
            await manager.send(
                "persistent_notification",
                "create",
                {
                    "notification_id": "vtherm_ally_" + device,
                    "title": "Danfoss Ally · " + entry.title,
                    "message": f"{resolve(ids, STATUS) or device} · {reason}",
                },
            )

    night = read(NIGHT)
    status = read(STATUS)
    current = status.state if status else None
    selected = opts.get("adaptation_targets") or []
    included = not selected or any(entity in ids for entity in selected)
    if not opts.get("scheduled") or not included:
        if current in RUNNING:
            return
        if not rec:
            return
        if "restore" in rec:
            if not night or night.state not in ("on", "off"):
                return
            if night.state != rec["restore"] and not await manager.send(
                "switch", "turn_" + rec["restore"], {"entity_id": night.entity_id}
            ):
                return
        rec.clear()
        save()
        return

    control = read(CONTROL)
    action = decision(rec, current, now, opts)
    german = hass.config.language.startswith("de")
    if action == "clear":
        for key in ("count", "pending", "started"):
            rec.pop(key, None)
        save()
    elif action == "check":
        rec["pending"] = False
        save()
        await notice(
            f"Versuch {rec['count']} nach 3 h 5 min ohne Erfolgsbestätigung. Status {current}. Bitte Ventil und Heizwasser prüfen."
            if german
            else f"Attempt {rec['count']} unconfirmed after 3 h 5 min. Status {current}. Check valve and heating water."
        )
        return

    if current in RUNNING:
        return

    due = now.strftime("%H:%M") == opts.get("run_time", "09:00")[:5]
    if (
        not night
        or night.state not in ("on", "off")
        or not control
        or control.state in ("unknown", "unavailable")
        or START not in (control.attributes.get("options") or [])
        or current not in ("found", "none", "lost", "in_progress", "lost_in_progress")
    ):
        if due:
            await notice(
                "Adaption übersprungen. Zigbee2MQTT-Entitäten prüfen."
                if german
                else "Skipped adaptation. Check Zigbee2MQTT entities."
            )
        return

    if "restore" not in rec:
        rec["restore"] = night.state
        save()
    if night.state == "on" and not await manager.send(
        "switch", "turn_off", {"entity_id": night.entity_id}
    ):
        return
    if action != "start":
        return
    if manager.paused(ids):
        return
    if opts.get("pause_vt") and not await manager.guard.acquire(status.entity_id, now):
        await notice(
            "Kein Start. Die VT-Raumsperre konnte nicht bestätigt werden."
            if german else "Skipped start. Could not confirm the VT room pause."
        )
        return
    # Reserve the date before awaiting MQTT so duplicate callbacks cannot start twice.
    rec.update(
        day=now.date().isoformat(),
        started=now.timestamp(),
        pending=True,
        count=rec.get("count", 0) + 1,
    )
    save()
    if not await manager.send(
        "select", "select_option", {"entity_id": control.entity_id, "option": START}
    ):
        rec["pending"] = False
        save()
        await notice(
            "Startbefehl fehlgeschlagen." if german else "Start command failed."
        )
