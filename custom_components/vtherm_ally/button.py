"""Attach a guarded commissioning button to each existing MQTT device."""

from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .immediate import choices, start_now
from .logic import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    factory = hass.data[DOMAIN]
    key = entry.data["room"]
    known = set()

    def discover(manager):
        buttons = []
        for climate in choices(manager):
            item = er.async_get(hass).async_get(climate)
            device = dr.async_get(hass).async_get(item.device_id) if item else None
            if device and device.identifiers and device.id not in known:
                known.add(device.id)
                buttons.append(StartButton(factory, key, device))
        if buttons:
            async_add_entities(buttons)

    factory.discover[key] = discover
    entry.async_on_unload(lambda: factory.discover.pop(key, None))
    if manager := factory.managers.get(key):
        discover(manager)


class StartButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "start_adaptation"
    _attr_icon = "mdi:radiator"
    _attr_should_poll = False

    def __init__(self, factory, key, device):
        self.factory = factory
        self.key = key
        self.device = device.id
        self._attr_unique_id = f"{key}_{device.id}_start_adaptation"
        self._attr_device_info = dr.DeviceInfo(identifiers=set(device.identifiers))

    async def async_press(self):
        manager = self.factory.managers.get(self.key)
        registry = er.async_get(self.hass)
        selected = [
            entity for entity in choices(manager)
            if (item := registry.async_get(entity)) and item.device_id == self.device
        ] if manager else []
        error = await start_now(manager, selected)
        if error:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=error)
