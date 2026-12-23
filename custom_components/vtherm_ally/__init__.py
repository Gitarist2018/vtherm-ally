"""Room-scoped VTherm runtime plug-in. No climate or valve position writes."""

import asyncio
import logging
from datetime import timedelta
from time import monotonic

from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt
from vtherm_api import VThermAPI

from .adaptation import FINISHED, NIGHT, RUNNING, START, STATUS, JOB, scheduled_tick
from .guard import RoomGuard
from .logic import (
    DOMAIN,
    EXTERNAL,
    command,
    controller,
    load_mode,
    room_mean,
    profile_values,
    resolve,
    scaled,
)

_LOG = logging.getLogger(__name__)


def valves(hass, underlyings):
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    result = {}
    for climate in underlyings:
        item = registry.async_get(climate)
        if (
            not item
            or not item.device_id
            or item.platform != "mqtt"
            or not climate.startswith("climate.")
        ):
            continue
        dev = devices.async_get(item.device_id)
        if not dev or not any(
            "014G2461" in str(v).upper()
            for v in (dev.model, getattr(dev, "model_id", ""))
        ):
            continue
        ids = [
            e.entity_id
            for e in er.async_entries_for_device(registry, item.device_id)
            if e.platform == "mqtt" and not e.disabled_by
        ]
        sensor = resolve(ids, EXTERNAL)
        if sensor:
            result[sensor] = ids
    return result


class Factory:
    name = DOMAIN

    def __init__(self):
        self.rooms = {}
        self.managers = {}

    def supports(self, thermostat):
        return thermostat.unique_id in self.rooms

    def create(self, thermostat):
        return Manager(self, thermostat)


class Manager:
    name = DOMAIN
    is_detected = False

    def __init__(self, factory, runtime):
        self.factory = factory
        self.vt = runtime
        self.hass = runtime.hass
        self.key = runtime.unique_id
        self.listeners = []
        self.task = None
        self.adapt_task = None
        self.info = {}
        self.warned = set()
        self.sent = {}
        self.load_sent = {}
        self.load_members = frozenset()
        self.timers = {}
        self.guard = RoomGuard(self)
        self.quiet = set()
        self.pending_profile = False
        self.pending_temp = False

    @property
    def is_configured(self):
        return self.key in self.factory.rooms

    def post_init(self, entry_infos):
        self.info = entry_infos

    def restore_state(self, old_state):
        pass

    def add_listener(self, func):
        self.listeners.append(func)

    async def start_listening(self, force=False):
        old = self.factory.managers.get(self.key)
        if old is self and self.listeners:
            return
        if old:
            old.stop_listening()
        self.factory.managers[self.key] = self
        targets = valves(self.hass, self.info.get("underlying_entity_ids") or [])
        statuses = [e for ids in targets.values() if (e := resolve(ids, STATUS))]
        if statuses:
            self.add_listener(async_track_state_change_event(
                self.hass, statuses, self.adaptation_event
            ))
        self.add_listener(async_track_time_change(self.hass, self.adapt_tick, second=0))
        self.add_listener(async_call_later(self.hass, 1, self.adapt_tick))
        self.add_listener(async_call_later(self.hass, 0, self.tick))
        self.add_listener(
            async_track_state_change_event(
                self.hass, [self.vt.entity_id], self.temperature_event
            )
        )
        self.add_listener(
            async_track_time_interval(self.hass, self.tick, timedelta(minutes=5))
        )

    async def adapt_tick(self, _now):
        if (
            self.adapt_task
            or not self.is_configured
            or self.factory.managers.get(self.key) is not self
        ):
            return
        entry = self.factory.rooms[self.key]
        if (not self.guard.active and not entry.options.get("scheduled")
                and not any(entry.data.get(k) for k in ("adaptations", JOB, "calibration_notice"))):
            return
        self.adapt_task = asyncio.current_task()
        try:
            now = dt.now()
            manual = self.guard.manual
            await self.guard.check(now)
            if manual:
                return
            targets = valves(self.hass, self.info.get("underlying_entity_ids") or [])
            registry = er.async_get(self.hass)
            devices = {}
            for sensor, ids in targets.items():
                target = registry.async_get(sensor)
                if target and target.device_id:
                    devices[target.device_id] = ids
            await scheduled_tick(self, entry, devices, now)
        finally:
            self.adapt_task = None

    def stop_listening(self):
        if self.adapt_task and self.adapt_task is not asyncio.current_task():
            self.adapt_task.cancel()
        if self.factory.managers.get(self.key) is self:
            self.factory.managers.pop(self.key, None)
        for sensor in list(self.sent):
            self.forget(sensor)
        while self.listeners:
            self.listeners.pop()()
        if self.task and self.task is not asyncio.current_task():
            self.task.cancel()
        return True

    async def refresh_state(self):
        return False

    def warn_once(self, key):
        if key not in self.warned:
            self.warned.add(key)
            _LOG.warning("%s: check %s", self.vt.entity_id, key)

    def paused(self, ids):
        """Gate this device only, including the delay before Zigbee acknowledges start."""
        entity = resolve(ids, STATUS)
        if not entity:
            return False  # Older installs may have disabled status reporting.
        status = self.hass.states.get(entity)
        if not status or status.state not in FINISHED:
            return True
        if status.state == "found":
            return False
        item = er.async_get(self.hass).async_get(entity)
        entry = self.factory.rooms.get(self.key)
        if not item or not entry:
            return True
        rec = entry.data.get("adaptations", {}).get(item.device_id, {})
        return bool(rec.get("pending") and 0 <= dt.now().timestamp() - rec["started"] < 120)

    async def adaptation_event(self, event):
        state = event.data.get("new_state")
        if state and state.state in RUNNING:
            self.quiet.add(state.entity_id)
        await self.run(True)

    async def send(self, domain, service, data):
        if domain in ("select", "switch", "number"):
            async with self.guard.io:
                if self.guard.active and not (
                    domain == "select" and data.get("option") == START
                    and self.guard.confirmed()
                ):
                    return False
                return await self.dispatch(domain, service, data)
        return await self.dispatch(domain, service, data)

    async def dispatch(self, domain, service, data):
        # Recheck at dispatch: a run can start during the profile pacing delays.
        if domain in ("select", "switch", "number"):
            registry = er.async_get(self.hass)
            item = registry.async_get(data["entity_id"])
            if not item or not item.device_id:
                return False
            ids = [e.entity_id for e in er.async_entries_for_device(registry, item.device_id)
                   if e.platform == "mqtt" and not e.disabled_by]
            if domain == "select" and data.get("option") == START:
                entity = resolve(ids, STATUS)
                status = self.hass.states.get(entity) if entity else None
                if not status or status.state not in ("none", "lost"):
                    return False
                control = self.hass.states.get(item.entity_id)
                if not control or control.state not in ("idle", "cancel_adaptation", START):
                    return False
                if control.state == START:
                    # Clear a latched command only when the status confirms inactivity.
                    if "cancel_adaptation" not in (control.attributes.get("options") or []):
                        return False
                    if not await self.call_service(
                        domain, service, {**data, "option": "cancel_adaptation"}
                    ):
                        return False
                    # Wait for the MQTT state change, not just HA service completion.
                    for _ in range(10):
                        await asyncio.sleep(0.5)
                        status = self.hass.states.get(entity)
                        if not status or status.state not in ("none", "lost"):
                            return False
                        control = self.hass.states.get(item.entity_id)
                        if control and control.state in ("idle", "cancel_adaptation"):
                            break
                    else:
                        _LOG.warning("%s: cancel not confirmed, skipping start", item.entity_id)
                        return False
                    if self.guard.active and not self.guard.confirmed():
                        return False
            elif self.paused(ids):
                return False
        return await self.call_service(domain, service, data)

    async def call_service(self, domain, service, data):
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
            return True
        except (HomeAssistantError, ValueError, TimeoutError):
            _LOG.exception("Ally write failed for %s", data.get("entity_id", domain))
            return False

    def forget(self, sensor):
        self.sent.pop(sensor, None)
        for cancel in self.timers.pop(sensor, []):
            cancel()

    def remember(self, sensor, value, started):
        self.forget(sensor)
        self.sent[sensor] = (value, started)
        # Re-read VT at both deadlines. Never queue a potentially stale reading.
        self.timers[sensor] = [
            async_call_later(
                self.hass, max(0, started + delay - monotonic()), self.temperature_event
            )
            for delay in (300, 1500)
        ]

    async def temperature_event(self, event):
        await self.run(False)

    async def tick(self, now):
        await self.run(True)

    async def run(self, profile):
        if not self.is_configured or self.factory.managers.get(self.key) is not self:
            return
        if self.task:
            self.pending_profile |= profile
            self.pending_temp = True
            return
        self.task = asyncio.current_task()
        try:
            while True:
                self.pending_temp = self.pending_profile = False
                await self.update(profile)
                if not self.pending_temp:
                    break
                profile = self.pending_profile
        finally:
            self.task = None

    async def balance(self, targets, cfg, mode):
        """One room per manager. Refresh even an unchanged mean every 15 min."""
        strategy = load_mode(cfg)
        if mode == "ally" and not cfg.get("manage"):
            self.load_sent.clear()
            return
        automatic = mode == "ally" and strategy == "room"
        external = mode == "ally" and strategy == "external"
        states = self.hass.states

        def read(ids, key):
            entity = resolve(ids, key)
            return states.get(entity) if entity else None

        pairs = []
        estimates = []
        climates = set(self.info.get("underlying_entity_ids") or [])
        for sensor, ids in targets.items():
            switch = read(ids, "load_balancing_enable")
            output = read(ids, "load_room_mean")
            if not switch or switch.state not in ("on", "off"):
                if automatic and len(targets) >= 2:
                    self.warn_once(str(resolve(ids, EXTERNAL)) + " / load_balancing_enable")
                continue
            if automatic:
                # A retained MQTT number alone is not evidence of a live valve.
                online = any(
                    (current := states.get(entity)) is not None
                    and current.state not in ("unknown", "unavailable")
                    for entity in climates.intersection(ids)
                )
                receiver = states.get(sensor)
                if not online or not receiver or receiver.state == "unavailable":
                    continue
            usable = (
                output is not None and output.state != "unavailable"
                and output.attributes.get("min") == -8000
                and output.attributes.get("max") == 3600
            )
            pairs.append((switch, output if usable else None))
            if automatic and usable:
                estimates.append(read(ids, "load_estimate"))
        members = frozenset(s.entity_id for s, output in pairs if output)
        if members != self.load_members:
            self.load_members = members
            self.load_sent.clear()
        mean = room_mean(estimates, dt.utcnow()) if len(estimates) >= 2 else None
        if automatic and len(targets) >= 2 and mean is None:
            self.warn_once("load balancing paused: check Ally count, estimates and MQTT entities")
        now = monotonic()
        for switch, output in pairs:
            key = switch.entity_id
            enabled = external and len(targets) >= 2
            if mean is not None and output:
                last = self.load_sent.get(key)
                enabled = True
                if last is None or now - last >= 899 or (
                    now - last >= 299 and (switch.state == "off" or output.state == "-8000")
                ):
                    enabled = await self.send("number", "set_value", {
                        "entity_id": output.entity_id, "value": mean
                    })
                    if enabled:
                        self.load_sent[key] = now
            if not automatic or not enabled:
                self.load_sent.pop(key, None)
            request = command(key, switch.state, switch.attributes, enabled)
            if request:
                await self.send(*request)

    async def update(self, profile=True):
        entry = self.factory.rooms[self.key]
        if self.guard.active:
            return
        cfg = {**entry.data, **entry.options}
        state = self.hass.states.get(self.vt.entity_id)
        if not state or state.state in ("unknown", "unavailable"):
            return
        attrs = state.attributes
        if (
            self.info.get("sync_device_internal_temp")
            or attrs.get("temperature_unit") != "°C"
            or attrs.get("is_ready") is False
        ):
            self.warn_once("VT synchronization, readiness or Celsius")
            return
        mode = controller(attrs, cfg)
        if mode is None:
            self.warn_once("VT regulation mode, valve control or sync conflict")
            return
        targets = valves(self.hass, self.info.get("underlying_entity_ids") or [])
        for sensor, ids in list(targets.items()):
            status = resolve(ids, STATUS)
            if self.paused(ids):
                self.quiet.add(status)
                self.forget(sensor)
                self.load_sent.pop(resolve(ids, "load_balancing_enable"), None)
                del targets[sensor]
            elif status in self.quiet:
                self.quiet.discard(status)
                self.forget(sensor)
                profile = True
        if not targets and self.quiet:
            return
        if profile or (mode == "vt" and self.load_sent):
            await self.balance(targets, cfg, mode)
        value = -8000
        if mode == "ally":
            stamp = (attrs.get("specific_states") or {}).get(
                "last_temperature_datetime"
            )
            measured = dt.parse_datetime(stamp) if isinstance(stamp, str) else None
            if not measured or not measured.tzinfo:
                self.warn_once("last_temperature_datetime")
                return
            value = scaled(
                self.vt.current_temperature,
                dt.utcnow().timestamp() - measured.timestamp(),
            )
            if value is None:
                self.warn_once("missing, stale or invalid room temperature")
                return
        if not targets:
            self.warn_once("MQTT Ally model and external sensor entities")
        for sensor, ids in targets.items():
            state = self.hass.states.get(sensor)
            if not state or state.state == "unavailable":
                continue
            if (state.attributes.get("min"), state.attributes.get("max")) != (
                -8000,
                3500,
            ):
                self.warn_once(sensor)
                continue
            if mode == "ally":
                previous = self.sent.get(sensor)
                started = monotonic()
                if previous is not None:
                    last, stamp = previous
                    elapsed = started - stamp
                    due = elapsed >= 1500 or (
                        elapsed >= 300
                        and (
                            abs(value - last) >= 10
                            or state.state in ("-8000", "-8000.0")
                        )
                    )
                else:
                    due = True
                if due:
                    if not await self.send(
                        "number", "set_value", {"entity_id": sensor, "value": value}
                    ):
                        continue
                    self.remember(sensor, value, started)
            elif profile:
                self.forget(sensor)
                if state.state not in ("-8000", "-8000.0") and not await self.send(
                    "number", "set_value", {"entity_id": sensor, "value": -8000}
                ):
                    continue
            if not profile:
                continue
            for key, default in profile_values(mode, cfg).items():
                if key == "load_balancing_enable":
                    continue
                if key == NIGHT and (
                    entry.options.get("scheduled") or entry.data.get("adaptations")
                ):
                    continue
                target = resolve(ids, key)
                current = self.hass.states.get(target) if target else None
                if not current:
                    self.warn_once(sensor + " / " + key)
                    continue
                request = command(target, current.state, current.attributes, default)
                if request:
                    await self.send(*request)
                    await asyncio.sleep(2)


def remove_legacy_buttons(hass, entry):
    """Retire only our former start buttons and detach their device links."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    prefix = entry.data["room"] + "_"
    old_devices = set()
    for item in list(er.async_entries_for_config_entry(registry, entry.entry_id)):
        if (item.platform == DOMAIN and item.entity_id.startswith("button.")
                and item.unique_id.startswith(prefix)
                and item.unique_id.endswith("_start_adaptation")):
            old_devices.add(item.device_id)
            registry.async_remove(item.entity_id)
    for device in list(dr.async_entries_for_config_entry(devices, entry.entry_id)):
        if device.id not in old_devices:
            continue
        remaining = er.async_entries_for_device(registry, device.id)
        if any(e.config_entry_id == entry.entry_id for e in remaining):
            continue
        if getattr(device, "config_entry_id", None) == entry.entry_id:
            # Only dedicated, empty devices. Never delete a shared MQTT device.
            if not remaining and not getattr(device, "is_composite_device", False):
                devices.async_remove_device(device.id)
        elif entry.entry_id in getattr(device, "config_entries", ()):
            devices.async_update_device(device.id, remove_config_entry_id=entry.entry_id)


async def async_setup_entry(hass, entry):
    api = VThermAPI.get_vtherm_api(hass)
    if api is None or not hasattr(api, "register_feature_manager"):
        raise ConfigEntryNotReady("VTherm API not ready")
    factory = hass.data.setdefault(DOMAIN, Factory())
    current = api.get_feature_manager(DOMAIN)
    if current is None:
        api.register_feature_manager(factory)
    elif current is not factory:
        raise ConfigEntryNotReady("Another VTherm Ally factory is active")
    key = entry.data["room"]
    factory.rooms[key] = entry

    async def attach(_hass):
        if factory.rooms.get(key) is not entry:
            return
        if key not in factory.managers and hass.config_entries.async_get_entry(key):
            await hass.config_entries.async_reload(key)
        if key not in factory.managers:
            _LOG.warning(
                "No VT manager for %s. Check VT compatibility and reload the room",
                entry.title,
            )

    remove_legacy_buttons(hass, entry)
    entry.async_on_unload(async_at_started(hass, attach))
    return True


async def async_unload_entry(hass, entry):
    factory = hass.data[DOMAIN]
    key = entry.data["room"]
    manager = factory.managers.get(key)
    if manager:
        manager.stop_listening()
        await manager.guard.check(dt.now(), force=True)
    factory.rooms.pop(key, None)
    if not factory.rooms:
        api = VThermAPI.get_vtherm_api(hass)
        if api is not None and api.get_feature_manager(DOMAIN) is factory:
            api.unregister_feature_manager(DOMAIN)
        hass.data.pop(DOMAIN, None)
    return True
