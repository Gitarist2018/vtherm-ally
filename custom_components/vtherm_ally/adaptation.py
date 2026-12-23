"""Bounded calibration plans per room. Reserve before sending any start command."""

from datetime import datetime, timedelta

from .logic import resolve

NIGHT = "adaptation_run_settings"
STATUS = "adaptation_run_status"
CONTROL = "adaptation_run_control"
START = "initiate_adaptation"
RUNNING = {"in_progress", "lost_in_progress"}
FINISHED = {"none", "found", "lost"}
WAIT = 3 * 3600 + 300
JOB = "calibration_job"


def clear_schedule(options):
    result = dict(options)
    for key in ("run_at", "run_time", "plan_progress", "adaptation_targets", "pause_vt", "retry", "attempts", "notify"):
        result.pop(key, None)
    result["scheduled"] = False
    return result


def read(manager, ids, key):
    entity = resolve(ids, key)
    return manager.hass.states.get(entity) if entity else None


def update(manager, entry, **fields):
    data = {**entry.data, **fields}
    if data != entry.data:
        manager.hass.config_entries.async_update_entry(entry, data=data)


async def night_mode(manager, entry, device, ids, selected):
    """Temporarily suspend night adaptation. Remember the original device setting."""
    records = dict(entry.data.get("adaptations", {}))
    rec = dict(records.get(device, {}))
    status = read(manager, ids, STATUS)
    night = read(manager, ids, NIGHT)
    if not status or status.state not in FINISHED:
        return False
    if not night or night.state not in ("on", "off"):
        return False
    if selected:
        if status.state == "found":
            return True
        if "restore" not in rec:
            rec["restore"] = night.state
            records[device] = rec
            update(manager, entry, adaptations=records)
        target = "off"
    elif rec:
        target = rec.get("restore", night.state)
    else:
        return True
    if night.state != target and not await manager.send(
        "switch", "turn_" + target, {"entity_id": night.entity_id}
    ):
        return False
    if not selected:
        records.pop(device, None)
        update(manager, entry, adaptations=records)
    return True


async def launch(manager, entry, ids, device, now):
    status = read(manager, ids, STATUS)
    if status and status.state == "found":
        return "found"
    if status and status.state in RUNNING:
        return "waiting"
    control = read(manager, ids, CONTROL)
    if (not status or status.state not in ("none", "lost") or not control
            or control.state in ("unknown", "unavailable")
            or START not in (control.attributes.get("options") or [])
            or manager.paused(ids)):
        return "missing"
    if entry.options.get("pause_vt") and not await manager.guard.acquire(status.entity_id, now):
        return "pause"
    records = dict(entry.data.get("adaptations", {}))
    records[device] = {**records.get(device, {}), "started": now.timestamp(), "pending": True}
    update(manager, entry, adaptations=records)
    if await manager.send("select", "select_option", {"entity_id": control.entity_id, "option": START}):
        return "waiting"
    return "failed"


def outcome(manager, item, age):
    result = item["result"]
    if result not in ("waiting", "reserved"):
        return result
    state = manager.hass.states.get(item["status"]) if item["status"] else None
    status = state.state if state else None
    if status == "found":
        return "success"
    if age < 0 or age >= WAIT:
        return "timeout"
    if age >= 120 and status == "lost":
        return "unsuccessful"
    return None


async def report(manager, entry, job, now):
    de = manager.hass.config.language.startswith("de")
    labels = {
        "found": ("bereits eingelernt", "already calibrated"),
        "success": ("erfolgreich eingelernt", "calibrated successfully"),
        "missing": ("nicht gestartet, Gerät oder Einlernstatus nicht verfügbar", "device or calibration controls unavailable"),
        "failed": ("Start nicht bestätigt", "start not confirmed"),
        "pause": ("nicht gestartet, VT-Pause nicht bestätigt", "VT pause not confirmed"),
        "timeout": ("kein Erfolg bestätigt", "success not confirmed"),
        "unsuccessful": ("keine Ventilkennlinie bestätigt", "no calibration confirmed"),
        "missed": ("Startzeit verpasst", "start time missed"),
    }
    age = now.timestamp() - job["started"]
    lines = []
    opts = entry.options
    limit = attempt_limit(opts)
    progress = dict(opts.get("plan_progress", {}))
    again = []
    results = [outcome(manager, item, age) for item in job["items"]]
    if None in results:
        # Keep a confirmed result even if the device disconnects while another runs.
        items = [{**item, "result": result or item["result"]}
                 for item, result in zip(job["items"], results)]
        if items != job["items"]:
            update(manager, entry, **{JOB: {**job, "items": items}})
        return
    for item, result in zip(job["items"], results):
        count = item["count"]
        key = item["climate"]
        if result not in ("found", "success"):
            if count < limit and key != "—":
                again.append(key)
        progress[key] = {"count": count, "result": result, "name": item["name"]}
    if manager.guard.active and 0 <= age < WAIT:
        return
    for value in progress.values():
        label = labels[value["result"]][0 if de else 1]
        lines.append(f"• {value['name']} — {label}")
    if manager.guard.active:
        lines.append("VT-Pause noch aktiv. Bitte den Raum prüfen." if de else "VT pause still active. Check the room.")
    if again:
        previous = datetime.fromtimestamp(job["started"], now.tzinfo)
        start = next_start(now, opts.get("run_time", "09:00"), tomorrow=previous.date() >= now.date())
        options = {**opts, "plan_progress": progress, "run_at": start.timestamp()}
        date = start.strftime("%d.%m.%Y um %H:%M" if de else "%Y-%m-%d at %H:%M")
        names = ", ".join(progress[k]["name"] for k in again)
        lines.append(f"Nächster Versuch am {date} Uhr für {names}. Du musst die Uhrzeit nicht erneut einstellen."
                     if de else f"Next attempt on {date} for {names}. No need to set the time again.")
    else:
        options = clear_schedule(opts)
        lines.append("Die Zeitplanung wurde automatisch ausgeschaltet. Du musst die Uhrzeit nicht löschen."
                     if de else "Scheduling has switched off automatically. No need to clear the time.")
        if any(v["result"] not in ("found", "success") for v in progress.values()):
            lines.append("Prüfe Ventilstatus und Heizwasserversorgung. Falls nötig, wähle „Raum konfigurieren“ → „Ventile einlernen“ → „Zur Wunschzeit einlernen“ für einen neuen Versuch."
                         if de else "Check valve status and heating water. If needed, use Configure room → Calibrate valves → Schedule calibration to try again.")
    data = dict(entry.data)
    data.pop(JOB, None)
    # Commit the outcome before notifying. Retries reuse the same notification ID.
    data["calibration_notice"] = {"notification_id": "vtherm_ally_plan_" + manager.key,
                                  "title": "Danfoss Ally · " + entry.title,
                                  "message": "\n\n".join(lines)}
    manager.hass.config_entries.async_update_entry(entry, data=data, options=options)


def attempt_limit(opts):
    return min(7, max(1, int(opts.get("attempts", 3)))) if opts.get("retry", True) else 1


def next_start(now, clock, tomorrow=False):
    hour, minute = map(int, clock.split(":")[:2])
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    if tomorrow or start.timestamp() <= now.timestamp():
        start += timedelta(days=1)
    return start


async def scheduled_tick(manager, entry, devices, now):
    opts = entry.options
    job = entry.data.get(JOB)
    progress = opts.get("plan_progress", {})
    selected = opts.get("adaptation_targets") or []
    if progress:
        selected = [key for key, value in progress.items()
                    if value["result"] not in ("success", "found")
                    and value["count"] < attempt_limit(opts)]
    targets = {}
    ready = {}
    for device, ids in devices.items():
        climate = next((e for e in ids if e.startswith("climate.") and (not selected or e in selected)), None)
        if climate:
            targets[climate] = (device, ids)
        if not job and (not progress or climate):
            ready[device] = await night_mode(
                manager, entry, device, ids, bool(opts.get("scheduled") and climate)
            )
    if opts.get("scheduled") and not job and entry.options == opts:
        when = opts.get("run_at")
        due = (now.timestamp() >= when if when else now.strftime("%H:%M") == opts.get("run_time", "09:00")[:5])
        # Do not repeat an attempt already recorded by an earlier release.
        legacy = [rec["started"] for rec in entry.data.get("adaptations", {}).values()
                  if rec.get("started") and not when]
        expected = selected or list(targets)
        complete = bool(expected) and all(
            climate in targets and getattr(read(manager, targets[climate][1], STATUS), "state", None) == "found"
            for climate in expected
        )
        if due or legacy or complete:
            missed = when and now.timestamp() >= when + 60
            items = []
            for climate in dict.fromkeys(selected or list(targets) or ["—"]):
                device, ids = targets.get(climate, (None, []))
                state = manager.hass.states.get(climate)
                status = read(manager, ids, STATUS) if ids else None
                result = "reserved"
                if status and status.state == "found":
                    result = "found"
                elif missed:
                    result = "missed"
                elif not status or (not ready.get(device) and status.state not in RUNNING and not legacy):
                    result = "missing"
                previous = progress.get(climate, {}).get("count", 0)
                count = previous + 1
                if legacy:
                    count = max(1, entry.data["adaptations"].get(device, {}).get("count", 1))
                items.append({"name": getattr(state, "name", None) or climate, "count": count,
                              "climate": climate, "status": status.entity_id if status else None,
                              "result": result})
            job = {"started": max(legacy) if legacy else now.timestamp(), "items": items}
            update(manager, entry, **{JOB: job})
            if not legacy:
                for i, item in enumerate(items):
                    if item["result"] != "reserved" or entry.options != opts:
                        continue
                    device, ids = targets[item["climate"]]
                    result = await launch(manager, entry, ids, device, now)
                    items = list(items)
                    items[i] = {**item, "result": result}
                    job = {**job, "items": items}
                    update(manager, entry, **{JOB: job})
    if job:
        await report(manager, entry, job, now)
    notice = entry.data.get("calibration_notice")
    if notice and await manager.send("persistent_notification", "create", dict(notice)):
        data = dict(entry.data)
        data.pop("calibration_notice", None)
        manager.hass.config_entries.async_update_entry(entry, data=data)
