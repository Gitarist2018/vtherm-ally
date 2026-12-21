"""Room-scoped VTherm runtime plug-in. No climate or valve position writes."""

import asyncio
import logging
from datetime import timedelta

from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt
from vtherm_api import VThermAPI

from .logic import (
    DOMAIN,
    EXTERNAL,
    command,
    controller,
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
        self.info = {}
        self.warned = set()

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
        self.add_listener(async_call_later(self.hass, 20, self.tick))
        self.add_listener(
            async_track_time_interval(self.hass, self.tick, timedelta(minutes=5))
        )

    def stop_listening(self):
        if self.factory.managers.get(self.key) is self:
            self.factory.managers.pop(self.key, None)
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

    async def send(self, domain, service, data):
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
            return True
        except (HomeAssistantError, ValueError, TimeoutError):
            _LOG.exception("Ally write failed for %s", data["entity_id"])
            return False

    async def tick(self, now):
        if (
            self.task
            or not self.is_configured
            or self.factory.managers.get(self.key) is not self
        ):
            return
        self.task = asyncio.current_task()
        try:
            await self.update()
        finally:
            self.task = None

    async def update(self):
        entry = self.factory.rooms[self.key]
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
        targets = valves(self.hass, self.info.get("underlying_entity_ids") or [])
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
            if (
                mode == "ally" or state.state not in ("-8000", "-8000.0")
            ) and not await self.send(
                "number", "set_value", {"entity_id": sensor, "value": value}
            ):
                continue
            for key, default in profile_values(mode, cfg).items():
                target = resolve(ids, key)
                current = self.hass.states.get(target) if target else None
                if not current:
                    self.warn_once(sensor + " / " + key)
                    continue
                request = command(target, current.state, current.attributes, default)
                if request:
                    await self.send(*request)
                    await asyncio.sleep(2)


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

    entry.async_on_unload(async_at_started(hass, attach))
    return True


async def async_unload_entry(hass, entry):
    factory = hass.data[DOMAIN]
    key = entry.data["room"]
    factory.rooms.pop(key, None)
    manager = factory.managers.get(key)
    if manager:
        manager.stop_listening()
    if not factory.rooms:
        api = VThermAPI.get_vtherm_api(hass)
        if api is not None and api.get_feature_manager(DOMAIN) is factory:
            api.unregister_feature_manager(DOMAIN)
        hass.data.pop(DOMAIN, None)
    return True
