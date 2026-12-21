"""Simulate VT and MQTT without installing Home Assistant."""

import sys
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, MagicMock, patch

modules = {
    k: MagicMock()
    for k in (
        "homeassistant",
        "homeassistant.exceptions",
        "homeassistant.helpers",
        "homeassistant.helpers.event",
        "homeassistant.helpers.start",
        "homeassistant.util",
        "vtherm_api",
    )
}
with patch.dict(sys.modules, modules):
    from custom_components import vtherm_ally as app
    from custom_components.vtherm_ally.logic import (
        DEFAULTS,
        EXTERNAL,
        controller,
        resolve,
        scaled,
    )


class RoomTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.items = {}
        self.states = {}
        for name in ["a", "b"]:
            for key, value in {**DEFAULTS, EXTERNAL: 2100, "climate": None}.items():
                domain = (
                    "switch"
                    if type(value) is bool
                    else "select"
                    if isinstance(value, str)
                    else "climate"
                    if value is None
                    else "number"
                )
                entity = f"{domain}.{name}_{key}"
                self.items[entity] = N(
                    device_id=name, platform="mqtt", entity_id=entity, disabled_by=None
                )
                self.states[entity] = N(
                    state=("on" if value else "off")
                    if domain == "switch"
                    else str(value),
                    attributes={"min": -8000, "max": 3500, "options": ["auto_system"]},
                )
        app.er.async_get.return_value = N(async_get=self.items.get)
        app.er.async_entries_for_device.side_effect = lambda r, d: [
            x for x in self.items.values() if x.device_id == d
        ]
        app.dr.async_get.return_value.async_get.return_value = N(model="014G2461")
        now = datetime.now(UTC)
        app.dt.utcnow.return_value = now
        app.dt.parse_datetime.side_effect = datetime.fromisoformat
        self.vt = {"is_regulated": False}
        self.states["climate.room"] = N(
            state="heat",
            attributes={
                "temperature_unit": "°C",
                "vtherm_over_climate": self.vt,
                "specific_states": {"last_temperature_datetime": now.isoformat()},
            },
        )
        self.send = AsyncMock()
        hass = N(states=self.states, services=N(async_call=self.send))
        self.factory = app.Factory()
        self.factory.rooms["room"] = N(options={"manage": True}, data={})
        self.manager = self.factory.create(
            N(
                hass=hass,
                entity_id="climate.room",
                unique_id="room",
                current_temperature=20.5,
            )
        )
        self.manager.post_init(
            {"underlying_entity_ids": ["climate.a_climate", "climate.b_climate"]}
        )
        self.factory.managers["room"] = self.manager

    async def test_switch(self):
        with patch.object(app.asyncio, "sleep", new=AsyncMock()):
            for mode in [False, True, False]:
                self.vt["is_regulated"] = mode
                for name in "ab":
                    self.states[f"switch.{name}_radiator_covered"].state = (
                        "on" if mode else "off"
                    )
                self.send.reset_mock()
                await self.manager.tick(None)
                calls = [c.args for c in self.send.call_args_list]
                self.assertEqual(
                    [c[2]["value"] for c in calls if c[0] == "number"],
                    [-8000 if mode else 2050] * 2,
                )
                self.assertEqual(
                    [c[1] for c in calls if c[0] == "switch"],
                    ["turn_off" if mode else "turn_on"] * 2,
                )
                self.assertEqual(len(calls), 4)

    async def test_no_writes(self):
        self.vt.clear()
        await self.manager.tick(None)
        self.vt["is_regulated"] = True
        self.manager.info["sync_device_internal_temp"] = True
        await self.manager.tick(None)
        self.send.assert_not_called()

    def test_bounds(self):
        for v, age in [(None, 0), (20, 1801), (20, -1), (float("nan"), 1), (36, 0)]:
            self.assertIsNone(scaled(v, age))
        self.assertIsNone(controller({"is_regulated": True}, {"controller": "ally"}))
        self.assertIsNone(
            resolve(["number.a_" + EXTERNAL, "number.b_" + EXTERNAL], EXTERNAL)
        )
