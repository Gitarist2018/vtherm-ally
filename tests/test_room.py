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
    from custom_components.vtherm_ally.immediate import start_now
    from custom_components.vtherm_ally.logic import (
        DEFAULTS,
        EXTERNAL,
        controller,
        resolve,
        scaled,
    )


class RoomTest(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_pair_wait_for_both(self):
        entry, snap, api = self.protected()
        app.dt.now.return_value = datetime(2026, 12, 22, 10, tzinfo=UTC)
        self.assertIsNone(await start_now(self.manager, ["climate.a_climate", "climate.b_climate"]))
        self.assertEqual(self.send.call_count, 2)
        api.set_inhibition.assert_awaited_once_with("climate.room", False)
        self.states["sensor.a_adaptation_run_status"].state = "found"
        self.states["sensor.b_adaptation_run_status"].state = "in_progress"
        self.assertEqual(await self.at(22, 11), [])
        api.unset_inhibition.assert_not_awaited()
        self.states["sensor.b_adaptation_run_status"].state = "lost"
        calls = await self.at(22, 12)
        reports = [c[2]["message"] for c in calls if c[0] == "persistent_notification"]
        self.assertEqual(len(reports), 1)
        self.assertIn("(found)", reports[0])
        self.assertIn("(lost)", reports[0])
        api.unset_inhibition.assert_awaited_once()

    async def test_manual_protected_menu(self):
        entry, snap, api = self.protected()
        entry.options.update(scheduled=False, pause_vt=False)
        app.dt.now.return_value = datetime(2026, 12, 22, 10, tzinfo=UTC)
        opts = dict(entry.options)
        self.states["sensor.b_adaptation_run_status"].state = "found"
        selected = ["climate.a_climate", "climate.b_climate"]
        self.assertIsNone(await start_now(self.manager, selected))
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.send.call_args.args[2]["entity_id"], "select.a_adaptation_run_control")
        self.assertEqual(await start_now(self.manager, selected), "busy")
        self.assertEqual(await self.at(22, 10, 1), [])
        self.states["sensor.a_adaptation_run_status"].state = "in_progress"
        self.assertEqual(await self.at(22, 11), [])
        self.states["sensor.a_adaptation_run_status"].state = "found"
        calls = await self.at(22, 12)
        api.unset_inhibition.assert_awaited_once()
        self.assertTrue(any(c[0] == "persistent_notification" and "Erfolgreich" in c[2]["message"] for c in calls))
        self.assertEqual(entry.options, opts)
        self.assertFalse(self.manager.guard.active)
        self.assertNotIn("adaptations", entry.data)

    async def test_immediate_guards(self):
        entry, snap, api = self.protected()
        a = ["climate.a_climate"]
        self.assertEqual(await start_now(self.manager, []), "invalid_target")
        self.assertEqual(await start_now(self.manager, ["climate.some_other_room"]), "invalid_target")
        status = self.states["sensor.a_adaptation_run_status"]
        for value, error in [("found", "found"), ("unknown", "not_ready"),
                             ("in_progress", "busy"), ("lost_in_progress", "busy")]:
            status.state = value
            self.assertEqual(await start_now(self.manager, a), error)
        status.state = "none"
        self.states["sensor.b_adaptation_run_status"].state = "in_progress"
        self.assertEqual(await start_now(self.manager, a), "busy")
        api.set_inhibition.assert_not_awaited()
        self.states["sensor.b_adaptation_run_status"].state = "none"
        api.set_inhibition.side_effect = None
        self.assertEqual(await start_now(self.manager, a), "no_pause")
        self.send.assert_not_awaited()

    async def test_manual_no_ack(self):
        entry, snap, api = self.protected()
        app.dt.now.return_value = datetime(2026, 12, 22, 10, tzinfo=UTC)
        self.assertIsNone(await start_now(self.manager, ["climate.b_climate"]))
        calls = await self.at(22, 10, 2)
        self.assertTrue(any(c[0] == "persistent_notification" and "Kein Erfolg" in c[2]["message"] for c in calls))
        api.unset_inhibition.assert_awaited_once()

    def stale_start(self):
        self.protected()
        app.dt.now.return_value = datetime(2026, 12, 22, 10, tzinfo=UTC)
        control = self.states["select.a_adaptation_run_control"]
        control.attributes["options"].append("cancel_adaptation")
        control.state = "initiate_adaptation"
        return control

    def options_sent(self):
        return [c.args[2]["option"] for c in self.send.call_args_list if c.args[0] == "select"]

    async def test_manual_cancel_then_start(self):
        control = self.stale_start()
        async def confirm(*args, **kwargs):
            if args[0] == "select":
                control.state = args[2]["option"]
        self.send.side_effect = confirm
        with patch.object(app.asyncio, "sleep", new=AsyncMock()):
            self.assertIsNone(await start_now(self.manager, ["climate.a_climate"]))
        self.assertEqual(self.options_sent(), ["cancel_adaptation", "initiate_adaptation"])

    async def test_schedule_cancel_then_start(self):
        control = self.stale_start()
        async def confirm(delay):
            control.state = "idle"
        with patch.object(app.asyncio, "sleep", new=confirm):
            await self.at(22)
        self.assertEqual(self.options_sent(), ["cancel_adaptation", "initiate_adaptation"])

    async def test_cancel_timeout(self):
        self.stale_start()
        with patch.object(app.asyncio, "sleep", new=AsyncMock()):
            self.assertEqual(await start_now(self.manager, ["climate.a_climate"]), "failed")
        self.assertEqual(self.options_sent(), ["cancel_adaptation"])

    async def test_no_restart_if_status_changes(self):
        control = self.stale_start()
        async def changed(delay):
            control.state = "cancel_adaptation"
            self.states["sensor.a_adaptation_run_status"].state = "found"
        with patch.object(app.asyncio, "sleep", new=changed):
            await self.at(22)
        self.assertEqual(self.options_sent(), ["cancel_adaptation"])

    async def test_stale_command_active_or_found(self):
        self.stale_start()
        for value in ("in_progress", "lost_in_progress", "found", "unknown"):
            self.states["sensor.a_adaptation_run_status"].state = value
            await start_now(self.manager, ["climate.a_climate"])
        self.assertEqual(self.options_sent(), [])

    def test_retire_only_own_buttons(self):
        entry = N(entry_id="ally", data={"room": "test"})
        buttons = [N(platform=app.DOMAIN, entity_id="button."+i, device_id=i,
                     unique_id=f"test_{i}_start_adaptation") for i in ("own", "shared", "composite")]
        mqtt = N(config_entry_id="mqtt", platform="mqtt", entity_id="button.other")
        devices = MagicMock()
        entities = MagicMock()
        listed = [N(id="own", config_entry_id="ally"),
                  N(id="shared", config_entries={"mqtt", "ally"}),
                  N(id="composite", config_entry_id="ally", is_composite_device=True)]
        with patch.object(app, "er") as er, patch.object(app, "dr") as dr:
            er.async_get.return_value = entities
            dr.async_get.return_value = devices
            er.async_entries_for_config_entry.return_value = buttons + [mqtt]
            dr.async_entries_for_config_entry.return_value = listed
            er.async_entries_for_device.side_effect = lambda _, i: [mqtt] if i=="shared" else []
            app.remove_legacy_buttons(self.manager.hass, entry)
        self.assertEqual([x.args[0] for x in entities.async_remove.call_args_list],
                         [b.entity_id for b in buttons])
        devices.async_remove_device.assert_called_once_with("own")
        devices.async_update_device.assert_called_once_with("shared", remove_config_entry_id="ally")

    async def test_wait_for_both_and_keep_foreign_stamp(self):
        entry, snap, api = self.protected()
        entry.options["adaptation_targets"] = []
        await self.at(22, 8, 59)
        for name in "ab":
            self.states[f"switch.{name}_adaptation_run_settings"].state = "off"
        self.assertEqual(len([c for c in await self.at(22) if c[0] == "select"]), 2)
        self.states["sensor.a_adaptation_run_status"].state = "found"
        self.states["sensor.b_adaptation_run_status"].state = "in_progress"
        await self.at(22, 10)
        api.unset_inhibition.assert_not_awaited()
        self.states["sensor.b_adaptation_run_status"].state = "none"
        snap["inhibition"]["last_transition_at"] = "elsewhere"
        await self.at(22, 11)
        api.unset_inhibition.assert_not_awaited()
        self.assertFalse(self.manager.guard.active)

    def protected(self):
        entry = self.schedule()
        entry.options.update(pause_vt=True, adaptation_targets=["climate.a_climate"])
        snap = self.states["climate.room"].attributes["specific_states"]
        def close(vt, stop):
            snap["inhibition"] = dict(inhibited=True, command_gate="CLOSED",
                                      last_transition_at="first")
        api = N(is_inhibition_started=lambda vt: True,
                set_inhibition=AsyncMock(side_effect=close),
                unset_inhibition=AsyncMock(side_effect=lambda vt: snap.pop("inhibition")))
        app.VThermAPI.get_vtherm_api.return_value = api
        return entry, snap, api

    async def test_room_pause_and_restore(self):
        entry, snap, api = self.protected()
        calls = await self.at(22)
        api.set_inhibition.assert_awaited_once_with("climate.room", False)
        self.assertEqual(calls[-1][2]["option"], "initiate_adaptation")
        status = self.states["sensor.a_adaptation_run_status"]
        status.state = "in_progress"
        self.assertEqual(await self.at(22, 10), [])
        await self.manager.tick(None)
        self.send.assert_not_awaited()
        fresh = self.factory.create(self.manager.vt)
        fresh.post_init(self.manager.info)
        self.manager = self.factory.managers["room"] = fresh
        await self.at(22, 11)
        api.unset_inhibition.assert_not_awaited()
        status.state = "found"
        await self.at(22, 11, 1)
        api.unset_inhibition.assert_awaited_once_with("climate.room")
        self.assertFalse(self.manager.guard.active)

    async def test_foreign_pause_and_missing_confirmation(self):
        entry, snap, api = self.protected()
        snap["inhibition"] = {"inhibited": True}
        self.assertFalse(any(c[0] == "select" for c in await self.at(22)))
        api.set_inhibition.assert_not_awaited()
        snap.pop("inhibition")
        api.set_inhibition.side_effect = None
        self.assertFalse(any(c[0] == "select" for c in await self.at(23)))
        api.unset_inhibition.assert_not_awaited()

    async def test_pause_deadline(self):
        entry, snap, api = self.protected()
        await self.at(22)
        self.states["sensor.a_adaptation_run_status"].state = "in_progress"
        await self.at(22, 12, 5)
        api.unset_inhibition.assert_awaited_once()

    async def test_only_selected_valve_and_guard_start(self):
        entry = self.schedule()
        entry.options["adaptation_targets"] = ["climate.a_climate"]
        calls = await self.at(22)
        self.assertEqual([x[2]["entity_id"] for x in calls], [
            "switch.a_adaptation_run_settings", "select.a_adaptation_run_control"
        ])
        self.send.reset_mock()
        await self.manager.tick(None)
        self.assertEqual([c.args[2]["entity_id"] for c in self.send.call_args_list],
                         ["number.b_" + EXTERNAL])
        await self.at(22, 9, 3)
        await self.manager.tick(None)
        self.assertIn("number.a_" + EXTERNAL,
                      [c.args[2].get("entity_id") for c in self.send.call_args_list])

    async def test_manual_run_then_resume(self):
        entry = self.schedule()
        entry.options.update(scheduled=False, load_mode="room")
        status = self.states["sensor.a_adaptation_run_status"]
        self.states["switch.a_radiator_covered"].state = "off"
        self.states["switch.a_load_balancing_enable"].state = "on"
        for value in ("in_progress", "lost_in_progress", "unavailable", "unknown"):
            status.state = value
            await self.manager.adaptation_event(N(data={"new_state": status}))
            await self.manager.tick(None)
            self.assertFalse(await self.manager.send(
                "number", "set_value", {"entity_id": "number.a_load_room_mean", "value": 500}
            ))
        self.assertEqual([c.args[2]["entity_id"] for c in self.send.call_args_list],
                         ["number.b_" + EXTERNAL])
        self.send.reset_mock()
        status.state = "found"
        with patch.object(app.asyncio, "sleep", new=AsyncMock()):
            await self.manager.adaptation_event(N(data={"new_state": status}))
        writes = [c.args[2]["entity_id"] for c in self.send.call_args_list]
        self.assertIn("number.a_" + EXTERNAL, writes)
        self.assertIn("switch.a_radiator_covered", writes)

    async def test_busy_past_timeout(self):
        entry = self.schedule()
        await self.at(22)
        for name in "ab":
            self.states[f"sensor.{name}_adaptation_run_status"].state = "in_progress"
        self.assertEqual([c[0] for c in await self.at(22, 13)],
                         ["persistent_notification"])
        entry.options["scheduled"] = False
        self.assertEqual(await self.at(22, 14), [])
        await self.manager.tick(None)
        self.send.assert_not_awaited()

    async def test_single_valve_without_load_entities(self):
        self.factory.rooms["room"].options["load_mode"] = "room"
        self.manager.info["underlying_entity_ids"] = ["climate.a_climate"]
        self.states["switch.a_load_balancing_enable"].state = "on"
        await self.manager.tick(None)
        self.assertFalse(self.manager.warned)
        self.assertEqual(self.send.call_args_list[0].args[1], "turn_off")
        self.assertEqual(self.send.call_count, 2)

    async def test_room_load(self):
        opts = self.factory.rooms["room"].options
        opts["load_mode"] = "room"
        for name, value in zip("ab", ["885", "243"]):
            for domain, key, val in [
                ("sensor", "load_estimate", value),
                ("number", "load_room_mean", "-8000"),
            ]:
                e = f"{domain}.{name}_{key}"
                self.items[e] = N(device_id=name, platform="mqtt", entity_id=e, disabled_by=None)
                self.states[e] = N(entity_id=e, state=val, last_reported=app.dt.utcnow(),
                                   attributes={"min": -8000, "max": 3600})

        async def run(t):
            self.send.reset_mock()
            with patch.object(app, "monotonic", return_value=t):
                await self.manager.tick(None)
            return [c.args[2]["value"] for c in self.send.call_args_list
                    if c.args[2]["entity_id"].endswith("load_room_mean")]

        self.assertEqual(await run(0), [564, 564])
        for name in "ab":
            self.states[f"switch.{name}_load_balancing_enable"].state = "on"
            self.states[f"number.{name}_load_room_mean"].state = "564"
        self.assertEqual(await run(300), [])
        self.states["climate.b_climate"].state = "unavailable"
        self.assertEqual(await run(600), [])
        self.assertEqual([c.args[2]["entity_id"] for c in self.send.call_args_list
                          if c.args[1] == "turn_off"], ["switch.a_load_balancing_enable"])
        self.states["climate.b_climate"].state = "heat"
        self.assertEqual(await run(700), [564, 564])
        self.assertEqual(await run(900), [])
        self.assertEqual(await run(1600), [564, 564])
        self.states["sensor.a_load_estimate"].state = "-8000"
        self.assertEqual(await run(2500), [243, 243])
        self.vt["is_regulated"] = True
        self.assertEqual(await run(2800), [])
        self.assertEqual(sum(c.args[1] == "turn_off" and
                             c.args[2]["entity_id"].endswith("load_balancing_enable")
                             for c in self.send.call_args_list), 2)
        self.vt["is_regulated"] = False
        self.states["number.b_load_room_mean"].state = "unavailable"
        self.assertEqual(await run(3100), [])
        self.manager.info["underlying_entity_ids"] = ["climate.a_climate"]
        self.assertEqual(await run(3300), [])

    def test_load_age_and_legacy(self):
        now = app.dt.utcnow()
        def sample(value, age):
            return N(state=value, last_reported=now-app.timedelta(seconds=age))
        self.assertEqual(app.room_mean([sample(-500, 5400), sample(400, 0)], now), -50)
        self.assertIsNone(app.room_mean([None, sample(300, 5401), sample(-501, 0),
                                         sample("unknown", 0), sample("nan", 0)], now))
        self.assertEqual(app.load_mode({"load_balancing_enable": True}), "external")
        self.assertEqual(app.load_mode({}), "off")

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
                    entity_id=entity,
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

    async def test_threshold_and_refresh(self):
        with patch.object(app, "monotonic") as clock:
            clock.return_value = 0
            await self.manager.temperature_event(None)
            self.assertEqual(self.send.call_count, 2)
            for second, value, count in [
                (299, 20.9, 2),
                (300, 20.59, 2),
                (301, 20.6, 4),
                (601, 20.55, 4),
                (1800, 20.55, 4),
                (1801, 20.55, 6),
            ]:
                clock.return_value = second
                self.manager.vt.current_temperature = value
                await self.manager.temperature_event(None)
                self.assertEqual(self.send.call_count, count)
            self.assertEqual(self.send.call_args.args[2]["value"], 2055)

    async def test_independent_profile(self):
        with (
            patch.object(app, "monotonic") as clock,
            patch.object(app.asyncio, "sleep", new=AsyncMock()),
        ):
            clock.return_value = 0
            await self.manager.temperature_event(None)
            self.states["switch.a_radiator_covered"].state = "off"
            self.send.reset_mock()
            clock.return_value = 300
            await self.manager.tick(None)
            self.send.assert_awaited_once_with(
                "switch",
                "turn_on",
                {"entity_id": "switch.a_radiator_covered"},
                blocking=True,
            )

    async def test_one_unavailable_and_stale(self):
        sensor = "number.a_" + EXTERNAL
        self.states[sensor].state = "unavailable"
        with patch.object(app, "monotonic") as clock:
            clock.return_value = 0
            await self.manager.temperature_event(None)
            self.assertEqual(self.send.call_count, 1)
            self.states[sensor].state = "-8000"
            clock.return_value = 100
            await self.manager.temperature_event(None)
            self.assertEqual(self.send.call_count, 2)
            self.assertEqual(self.send.call_args.args[2]["entity_id"], sensor)
            self.states["climate.room"].attributes["specific_states"][
                "last_temperature_datetime"
            ] = "2020-01-01T00:00:00+00:00"
            clock.return_value = 1700
            await self.manager.temperature_event(None)
            self.assertEqual(self.send.call_count, 2)

    async def test_timers_and_cleanup(self):
        with (
            patch.object(app, "monotonic", return_value=0),
            patch.object(app, "async_call_later") as later,
        ):
            await self.manager.temperature_event(None)
            self.assertEqual([x.args[1] for x in later.call_args_list], [300, 1500] * 2)
            self.manager.stop_listening()
            self.assertFalse(self.manager.sent)
            self.assertEqual(later.return_value.call_count, 4)

    def schedule(self):
        entry = self.factory.rooms["room"]
        entry.title = "Room"
        entry.options.update(scheduled=True, run_time="09:00:00")
        self.manager.hass.config = N(language="de")
        self.manager.hass.config_entries = N(
            async_update_entry=lambda e, **fields: vars(e).update(fields)
        )
        for name in "ab":
            for domain, key, value in [
                ("sensor", "status", "none"),
                ("select", "control", "idle"),
            ]:
                entity = f"{domain}.{name}_adaptation_run_{key}"
                self.items[entity] = N(
                    device_id=name, platform="mqtt", entity_id=entity, disabled_by=None
                )
                self.states[entity] = N(
                    entity_id=entity,
                    state=value,
                    attributes={"options": ["idle", "initiate_adaptation"]},
                )
        return entry

    async def at(self, day, hour=9, minute=0):
        app.dt.now.return_value = datetime(2026, 12, day, hour, minute, tzinfo=UTC)
        self.send.reset_mock()
        await self.manager.adapt_tick(None)
        return [c.args for c in self.send.call_args_list]

    async def test_completion_without_retry_or_reminder(self):
        entry = self.schedule()
        entry.options.update(adaptation_run_settings=False, attempts=3, retry=True)
        await self.at(22)
        self.states["sensor.a_adaptation_run_status"].state = "found"
        self.states["sensor.b_adaptation_run_status"].state = "in_progress"
        self.assertEqual(await self.at(22, 10), [])
        self.states["sensor.a_adaptation_run_status"].state = "unavailable"
        self.states["sensor.b_adaptation_run_status"].state = "found"
        calls = await self.at(22, 11)
        self.assertEqual(len(calls), 1)
        message = calls[0][2]["message"]
        self.assertEqual(message.count("erfolgreich eingelernt"), 2)
        self.assertIn("automatisch ausgeschaltet", message)
        self.assertFalse(entry.options["scheduled"])
        self.assertNotIn("run_time", entry.options)
        self.assertFalse(entry.options["adaptation_run_settings"])
        self.assertNotIn("calibration_job", entry.data)
        self.assertFalse(any(c[0] == "select" for c in await self.at(23)))

    async def test_no_retry_failed_start_and_new_plan(self):
        entry = self.schedule()
        entry.options.update(retry=False, adaptation_targets=["climate.a_climate"])
        self.states["select.a_adaptation_run_control"].state = "unavailable"
        calls = await self.at(22)
        notice = next(c[2] for c in calls if c[0] == "persistent_notification")
        self.assertIn("Zur Wunschzeit einlernen", notice["message"])
        self.assertFalse(entry.options["scheduled"])
        self.assertNotIn("run_time", entry.options)
        self.assertFalse(any(c[0] == "select" for c in await self.at(23)))

    async def test_missed_start_is_not_run_late(self):
        entry = self.schedule()
        entry.options.update(run_at=datetime(2026, 12, 22, 9, tzinfo=UTC).timestamp(), attempts=2)
        calls = await self.at(22, 11)
        self.assertFalse(any(c[0] == "select" for c in calls))
        self.assertIn("23.12.2026 um 09:00", calls[-1][2]["message"])
        self.assertTrue(entry.options["scheduled"])
        self.states["sensor.a_adaptation_run_status"].state = "found"
        calls = await self.at(23)
        self.assertEqual([c[2]["entity_id"] for c in calls if c[0] == "select"],
                         ["select.b_adaptation_run_control"])
        await self.at(23, 13)
        self.assertFalse(entry.options["scheduled"])

    async def test_notification_retry_does_not_restart_calibration(self):
        entry = self.schedule()
        for name in "ab":
            self.states[f"sensor.{name}_adaptation_run_status"].state = "found"
        with patch.object(self.manager, "send", AsyncMock(return_value=False)):
            await self.at(22, 8)
        self.assertFalse(entry.options["scheduled"])
        self.assertIn("calibration_notice", entry.data)
        self.assertEqual([c[0] for c in await self.at(22)], ["persistent_notification"])
        self.assertNotIn("calibration_notice", entry.data)

    async def test_daily_schedule(self):
        entry = self.schedule()
        self.assertEqual(len(await self.at(22, 8, 59)), 2)
        for name in "ab":
            self.states[f"switch.{name}_adaptation_run_settings"].state = "off"
        calls = await self.at(22)
        self.assertEqual([x[2]["option"] for x in calls], ["initiate_adaptation"] * 2)
        fresh = self.factory.create(self.manager.vt)
        fresh.post_init(self.manager.info)
        self.manager = self.factory.managers["room"] = fresh
        self.assertEqual(await self.at(22), [])
        self.states["sensor.a_adaptation_run_status"].state = "found"
        self.assertEqual(await self.at(22, 12, 4), [])
        self.assertEqual(
            [c[0] for c in await self.at(22, 12, 5)], ["persistent_notification"]
        )
        for d in (23, 24):
            self.assertEqual(
                [c[2]["entity_id"] for c in await self.at(d)],
                ["select.b_adaptation_run_control"],
            )
            await self.at(d, 13)
        self.assertFalse(entry.options["scheduled"])
        self.assertNotIn("run_time", entry.options)
        self.assertEqual([c[1] for c in await self.at(25)], ["turn_on", "turn_on"])
        self.assertEqual(await self.at(25, 10), [])
        self.assertFalse(entry.data["adaptations"])

    async def test_scheduled_guards(self):
        entry = self.schedule()
        entry.options["notify"] = False
        for status in (
            "in_progress",
            "lost_in_progress",
            "unknown",
            "unavailable",
            "found",
        ):
            for name in "ab":
                self.states[f"sensor.{name}_adaptation_run_status"].state = status
            self.assertFalse(any(c[0] == "select" for c in await self.at(22)))

    async def test_lost_no_retry(self):
        entry = self.schedule()
        entry.options.update(retry=False, notify=False, run_time="10:15:00")
        self.states["sensor.a_adaptation_run_status"].state = "lost"
        self.states["sensor.b_adaptation_run_status"].state = "in_progress"
        self.assertFalse(any(c[0] == "select" for c in await self.at(22)))
        self.assertEqual(sum(c[0] == "select" for c in await self.at(22, 10, 15)), 1)
        await self.at(22, 14)
        self.assertFalse(any(c[0] == "select" for c in await self.at(23, 10, 15)))


class FlowTest(unittest.IsolatedAsyncioTestCase):
    async def test_language_and_advanced_fields(self):
        import json
        from pathlib import Path
        import re

        base = Path(self.flows.__file__).parent
        default = json.loads((base / "strings.json").read_text())
        self.assertEqual(default, json.loads((base / "translations/en.json").read_text()))
        de = json.loads((base / "translations/de.json").read_text())

        def layout(data):
            if isinstance(data, dict):
                return {k: layout(v) for k, v in data.items()}
            return sorted(re.findall(r"\{\w+\}", data))

        self.assertEqual(layout(default), layout(de))
        for lang in (de, default):
            review = lang["config"]["step"]["review"]
            section = review["sections"]["advanced"]
            self.assertEqual(section["data"], lang["options"]["step"]["profile"]["data"])
            self.assertEqual(set(section["data"]), set(section["data_description"]))
            self.assertEqual(set(lang["selector"]["learning"]["options"]),
                             {"manual", "night", "schedule"})

    async def test_manual_options_keep_heating_and_schedule_details(self):
        await self.flow.async_step_init()
        saved = await self.flow.async_step_calibration({"learning": "manual"})
        self.assertFalse(saved["data"]["scheduled"])
        self.assertFalse(saved["data"]["adaptation_run_settings"])
        self.assertTrue(saved["data"]["manage"])
        self.assertNotIn("run_time", saved["data"])

    async def test_one_shot_keeps_options(self):
        await self.flow.async_step_init()
        self.flow.config_entry.data = {"room": "abc"}
        manager = object()
        self.flow.hass.data = {"vtherm_ally": N(managers={"abc": manager})}
        with patch.object(self.flows, "choices", return_value={"climate.a": []}), patch.object(
            self.flows, "start_now", new=AsyncMock(return_value=None)
        ) as start:
            form = await self.flow.async_step_calibration({"learning":"now"})
            self.assertEqual(form["step_id"], "start_now")
            done = await self.flow.async_step_start_now({"targets": ["climate.a"]})
            self.assertEqual(done["data"], self.flow.config_entry.options)
            start.assert_awaited_once_with(manager, ["climate.a"])

    def setUp(self):
        import importlib

        class Flow:
            def __init_subclass__(cls, **kwargs):
                pass

            def async_create_entry(self, **kwargs):
                return kwargs

            def async_show_form(self, **kwargs):
                return kwargs

            def async_show_menu(self, **kwargs):
                return kwargs

        mocks = dict(modules)
        mocks["homeassistant.core"] = N(callback=lambda f: f)
        mocks["homeassistant"].config_entries = N(ConfigFlow=Flow, OptionsFlow=Flow)
        mocks["voluptuous"] = MagicMock()
        mocks["homeassistant.data_entry_flow"] = N(section=MagicMock())
        with patch.dict(sys.modules, mocks):
            self.flows = importlib.import_module(
                "custom_components.vtherm_ally.config_flow"
            )
        self.flow = self.flows.AllyOptions()
        self.flow.hass = N(config=N(language="de"))
        self.flow.config_entry = N(
            data={"room":"abc"},
            options={
                "scheduled": True,
                "run_time": "06:30:00",
                "attempts": 3,
                "manage": True,
            }
        )

    async def test_load_default_only_on_new_rooms(self):
        flow = self.flows.AllyFlow()
        with patch.object(self.flows, "profile") as schema:
            flow.pending = self.flows.new_room()
            flow.mode = "ally"
            flow.title = "Test"
            flow.room_climates = []
            flow.hass = self.flow.hass
            await flow.async_step_review()
            self.assertEqual(app.load_mode(schema.call_args.args[0]), "room")
            for previous, expected in [
                ({}, "off"), ({"load_mode": "off"}, "off"),
                ({"load_mode": "external"}, "external"),
                ({"load_mode": "room"}, "room"),
                ({"load_balancing_enable": True}, "external"),
            ]:
                self.flow.config_entry.options = previous
                await self.flow.async_step_init()
                await self.flow.async_step_profile()
                self.assertEqual(app.load_mode(schema.call_args.args[0]), expected)

    async def test_preserve_time(self):
        menu = await self.flow.async_step_init()
        self.assertEqual(menu["step_id"], "navigation")
        self.assertEqual(
            menu["menu_options"],
            {
                "profile": "Heizbetrieb und Raumtemperatur",
                "calibration": "Ventile einlernen",
            },
        )
        result = await self.flow.async_step_profile({"manage": False})
        self.assertEqual(result["data"]["run_time"], "06:30:00")
        self.assertTrue(result["data"]["scheduled"])

    async def test_calibration_prompt_submission(self):
        for de in (True, False):
            with patch.object(self.flows, "german", return_value=de), patch.object(self.flows, "vol") as vol:
                self.flows.learning_fields({}, de, existing=True)
                field = vol.Required.call_args.args[0]
                self.assertEqual(field, "Wie möchtest du die Ventile einlernen?" if de else "How would you like to calibrate the valves?")
                result = await self.flow.async_step_calibration({field: "manual"})
                self.assertFalse(result["data"]["adaptation_run_settings"])
                self.assertNotIn(field, result["data"])

    async def test_localized_calibration_choices(self):
        for de in (True, False):
            with patch.object(self.flows, "selector") as selectors:
                self.flows.learning_fields({"scheduled": True}, de, existing=True)
                values = selectors.SelectSelectorConfig.call_args.kwargs["options"]
                labels = {item["value"]: item["label"] for item in values}
                self.assertEqual(set(labels), {"night", "schedule", "manual", "now", "cancel"})
                self.assertEqual(labels["schedule"], "Zur Wunschzeit einlernen" if de else "Schedule calibration")
                self.assertTrue(all(k != v for k, v in labels.items()))

    async def test_disable_calibration_always_last(self):
        for existing, scheduled in ((False, False), (True, False), (True, True)):
            for de in (True, False):
                with patch.object(self.flows, "selector") as selectors:
                    self.flows.learning_fields({"scheduled": scheduled}, de, existing)
                    options = selectors.SelectSelectorConfig.call_args.kwargs["options"]
                    self.assertEqual(options[-1], {
                        "value": "manual",
                        "label": "Automatisches Einlernen deaktivieren" if de else "Disable automatic calibration",
                    })

    async def test_plan_and_cancel(self):
        app.dt.now.return_value = datetime(2026, 12, 22, 10, tzinfo=UTC)
        await self.flow.async_step_init()
        planned = await self.flow.async_step_schedule({"run_time":"06:30:55","attempts":3, "retry":True})
        cfg = planned["data"]
        self.assertEqual(cfg["run_at"], datetime(2026,12,23,6,30,tzinfo=UTC).timestamp())
        self.assertEqual(cfg["run_time"], "06:30:00")
        self.flow.config_entry.options = cfg
        cancelled = await self.flow.async_step_calibration({"learning": "cancel"})
        self.assertNotIn("run_time", cancelled["data"])
        self.assertFalse(cancelled["data"]["scheduled"])
        self.assertTrue(cancelled["data"]["manage"])

    async def test_hide_schedule(self):
        await self.flow.async_step_init()
        saved = await self.flow.async_step_calibration({"learning": "night"})
        self.assertTrue(saved["data"]["adaptation_run_settings"])
        self.assertFalse(saved["data"]["scheduled"])
        self.assertNotIn("run_time", saved["data"])
        self.assertTrue(saved["data"]["manage"])

    async def setup_room(self, method="night", count=2, regulated=False, language="de"):
        flow = self.flows.AllyFlow()
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        climates = [f"climate.ally_{i}" for i in range(count)]
        states = {c: N(name=f"Ally {i}") for i, c in enumerate(climates)}
        states["climate.room"] = N(name="Wohnzimmer", attributes={
            "temperature_unit": "°C",
            "vtherm_over_climate": {"underlying_entities": climates, "is_regulated": regulated},
        })
        flow.hass = N(states=states, config=N(language=language))
        with patch.object(self.flows, "er") as registry, patch.object(
            self.flows, "valves", return_value={str(i): [c] for i,c in enumerate(climates)}
        ):
            registry.async_get.return_value.async_get.return_value = N(
                config_entry_id="room", platform="versatile_thermostat"
            )
            form = await flow.async_step_user({"thermostat": "climate.room", "learning": method})
        return flow, form

    async def test_first_setup(self):
        flow, form = await self.setup_room()
        self.assertEqual(form["step_id"], "review")
        self.assertTrue(form["last_step"])
        summary = form["description_placeholders"]
        self.assertEqual(summary["valves"], "- Ally 0\n- Ally 1")
        self.assertIn("Heizlast", summary["mode"])
        self.assertEqual(self.flows.section.call_args.args[1], {"collapsed": True})
        result = await flow.async_step_review({"advanced": {}})
        self.assertEqual(result["options"], {
            "scheduled": False, "controller": "auto", "manage": True,
            "load_mode": "room", "radiator_covered": True,
            "adaptation_run_settings": True, "heating_system_mode": "auto_system",
            "algorithm_scale_factor": 1, "regulation_setpoint_offset": 0.0,
        })

    async def test_schedule_before_review(self):
        app.dt.now.return_value = datetime(2026, 12, 22, 8, tzinfo=UTC)
        flow, form = await self.setup_room("schedule")
        self.assertEqual(form["step_id"], "schedule")
        self.assertFalse(form["last_step"])
        review = await flow.async_step_schedule({"run_time":"09:30:00", "pause_vt":True})
        summary = review["description_placeholders"]["learning"]
        self.assertIn("09:30", summary)
        self.assertIn("Frostschutz", summary)
        saved = await flow.async_step_review({"advanced":{"manage":False}})
        self.assertTrue(saved["options"]["scheduled"])
        self.assertFalse(saved["options"]["manage"])
        self.assertNotIn("advanced", saved["options"])

    async def test_manual_single_and_regulated(self):
        flow, form = await self.setup_room("manual", count=1)
        self.assertIn("bleibt die Lastverteilung aus", form["description_placeholders"]["mode"])
        saved = await flow.async_step_review({})
        self.assertFalse(saved["options"]["scheduled"])
        self.assertFalse(saved["options"]["adaptation_run_settings"])
        _, form = await self.setup_room(regulated=True, language="en")
        self.assertIn("VT adjusts", form["description_placeholders"]["mode"])

    async def test_control_hints(self):
        check = self.flows.control_status
        ready = {"temperature_unit": "°C", "is_regulated": False}
        for attrs, cfg, info, expected in [
            ({"is_ready": False}, {}, {}, "gestartet"),
            ({"temperature_unit": "°F"}, {}, {}, "Celsius"),
            ({"temperature_unit": None}, {}, {}, "Temperatureinheit"),
            ({}, {}, {"sync_device_internal_temp": True}, "Temperatursynchronisierung"),
            ({"vtherm_over_climate": {"temp_synchronisation": True}}, {}, {}, "Temperatursynchronisierung"),
            ({"configuration": {"have_valve_regulation": True}}, {}, {}, "Ventilöffnung"),
            ({"is_regulated": None}, {}, {}, "is_regulated"),
            ({"is_regulated": True}, {"controller": "ally"}, {}, "VT korrigiert"),
            ({}, {"controller": "vt"}, {}, "Ally regeln"),
        ]:
            with self.subTest(expected=expected):
                state = N(state="heat", attributes={**ready, **attrs})
                mode, text = check(state, cfg, True, info)
                self.assertIsNone(mode)
                self.assertIn(expected, text)
                self.assertIn("Transfer paused", check(state, cfg, False, info)[1])
        self.assertIn("nicht verfügbar", check(None, {}, True)[1])
        self.assertEqual(check(N(state="heat", attributes=ready), {}, True), ("ally", ""))

    async def test_calibration_explanation(self):
        explain = self.flows.learning_summary
        cfg = self.flows.new_room()
        self.assertIn("nachts", explain(cfg, "ally", True))
        self.assertIn("Gerät", explain(cfg, "vt", True))
        cfg.update(adaptation_run_settings=False)
        self.assertIn("Automatisches Einlernen deaktivieren", explain(cfg, "ally", True))
        cfg.update(scheduled=True, run_time="06:30:00", pause_vt=True)
        for word in ("06:30", "Frostschutz"):
            self.assertIn(word, explain(cfg, "ally", True))

    async def test_night_requirements(self):
        check = self.flows.night_check
        for managed in (True, False):
            for mode in ("ally", "vt", None):
                with self.subTest(managed=managed, mode=mode):
                    text = check({"manage": managed}, mode, True)
                    self.assertEqual("nichts weiter" in text, managed and mode == "ally")
                    self.assertEqual("Gerätezuordnung" in text, mode == "vt")
                    self.assertEqual("automatisch prüfen und korrigieren" in text, not managed)
                    self.assertEqual("pausiert" in text, mode is None)
        self.assertIn("Wann soll", check({"manage": True, "controller": "vt"}, "vt", True))
        self.assertIn("not be verified", check({}, None, False))

    async def test_calibration_menu_check(self):
        entry = self.flow.config_entry
        entry.data = {"room": "abc"}
        entry.title = "Wohnzimmer"
        manager = N(vt=N(entity_id="climate.room"), guard=N(active=False), info={})
        self.flow.hass.data = {"vtherm_ally": N(managers={"abc":manager})}
        self.flow.hass.states = {"climate.room": N(state="heat", attributes={
            "temperature_unit":"°C", "is_regulated":False})}
        with patch.object(self.flows, "choices", return_value={"a": []}):
            menu = await self.flow.async_step_init()
            self.assertIn("06:30", menu["description_placeholders"]["summary"])
            self.assertNotIn("Nachtautomatik", menu["description_placeholders"]["summary"])
            async def dialog():
                form = await self.flow.async_step_calibration()
                return form["description_placeholders"]["night_check"]
            self.assertIn("nichts weiter", await dialog())
            manager.info["sync_device_internal_temp"] = True
            blocked = await dialog()
            self.assertIn("Synchronisierung der internen Gerätetemperatur", blocked)
            self.assertNotIn("nichts weiter", blocked)
            self.flow.hass.states.clear()
            self.assertIn("nicht verfügbar", await dialog())
            manager.guard.active = True
            self.assertIn("Einlernen läuft", await dialog())

    async def test_open_room_status(self):
        manager = N(vt=N(entity_id="climate.room"), guard=N(active=False),info={})
        self.flow.config_entry.data = {"room":"key"}
        self.flow.config_entry.title = "Test"
        self.flow.hass.data = {"vtherm_ally": N(managers={"key": manager})}
        self.flow.hass.states = {"climate.room": N(state="heat", attributes={
            "temperature_unit":"°C", "is_regulated":True})}
        with patch.object(self.flows, "choices", return_value={"a": [], "b": []}):
            menu = await self.flow.async_step_init()
            self.assertIn("VT korrigiert", menu["description_placeholders"]["summary"])
            manager.guard.active = True
            menu = await self.flow.async_step_init()
            self.assertIn("pausiert", menu["description_placeholders"]["summary"])

    async def test_menu_english(self):
        self.flow.hass.config.language = "en"
        menu = await self.flow.async_step_init()
        self.assertEqual(
            menu["menu_options"],
            {
                "profile": "Heating and room temperature",
                "calibration": "Calibrate valves",
            },
        )
