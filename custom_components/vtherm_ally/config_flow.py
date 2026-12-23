"""One configuration entry per Versatile Thermostat."""

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from . import valves
from .immediate import choices, start_now
from .logic import DEFAULTS, DOMAIN, MODES, load_mode


def profile(options):
    fields = {
        vol.Required(
            "controller", default=options.get("controller", "auto")
        ): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=["auto", "ally", "vt"],
                translation_key="controller",
                mode=selector.SelectSelectorMode.LIST,
            )
        ),
        vol.Required("manage", default=options.get("manage", True)): bool,
    }
    for key, default in DEFAULTS.items():
        if key == "adaptation_run_settings":
            continue
        if key == "load_balancing_enable":
            fields[vol.Required("load_mode", default=load_mode(options))] = (
                selector.SelectSelector(selector.SelectSelectorConfig(
                    options=["room", "off", "external"], translation_key="load_mode"
                ))
            )
            continue
        field = vol.Required(key, default=options.get(key, default))
        if isinstance(default, bool):
            fields[field] = bool
        elif isinstance(default, str):
            fields[field] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=MODES, translation_key="heating_system_mode"
                )
            )
        else:
            low, high, step = (
                (1, 10, 1) if isinstance(default, int) else (-2.5, 2.5, 0.1)
            )
            fields[field] = selector.NumberSelector(
                selector.NumberSelectorConfig(min=low, max=high, step=step)
            )
    return vol.Schema(fields)


def schedule(options, choices=None):
    return vol.Schema(
        {
            vol.Required("pause_vt", default=options.get("pause_vt", False)): bool,
            vol.Optional(
                "adaptation_targets", default=options.get("adaptation_targets", [])
            ): selector.EntitySelector(selector.EntitySelectorConfig(
                domain="climate", integration="mqtt", multiple=True,
                **({"include_entities": list(choices)} if choices else {}),
            )),
            vol.Required(
                "run_time", default=options.get("run_time", "09:00:00")
            ): selector.TimeSelector(),
            vol.Required("retry", default=options.get("retry", True)): bool,
            vol.Required("attempts", default=int(options.get("attempts", 3))): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=7)
            ),
            vol.Required("notify", default=options.get("notify", True)): bool,
        }
    )


class AdaptationSteps:
    """Stage options until the last screen to avoid partial changes."""

    async def async_step_adaptation(self, user_input=None):
        if user_input is not None:
            self.pending.update(user_input)
            if self.pending["scheduled"]:
                return await self.async_step_schedule()
            return await self.async_step_night()
        return self.async_show_form(
            step_id="adaptation",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "scheduled", default=self.pending.get("scheduled", False)
                    ): bool
                }
            ),
            last_step=False,
        )

    async def async_step_schedule(self, user_input=None):
        if user_input is not None:
            return self.finish(user_input)
        choices = getattr(self, "room_climates", None)
        if choices is None and hasattr(self, "config_entry"):
            factory = self.hass.data.get(DOMAIN)
            manager = factory.managers.get(self.config_entry.data["room"]) if factory else None
            if manager:
                choices = manager.info.get("underlying_entity_ids")
        return self.async_show_form(
            step_id="schedule", data_schema=schedule(self.pending, choices), last_step=True
        )

    async def async_step_night(self, user_input=None):
        if user_input is not None:
            return self.finish(user_input)
        key = "adaptation_run_settings"
        return self.async_show_form(
            step_id="night",
            data_schema=vol.Schema(
                {vol.Required(key, default=self.pending.get(key, True)): bool}
            ),
            last_step=True,
        )


class AllyFlow(AdaptationSteps, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input:
            entity = user_input["thermostat"]
            reg = er.async_get(self.hass).async_get(entity)
            state = self.hass.states.get(entity)
            attrs = state.attributes if state else {}
            nested = attrs.get("vtherm_over_climate") or {}
            ids = (
                nested.get("underlying_entities")
                or attrs.get("underlying_entities")
                or []
            )
            if (
                not reg
                or not reg.config_entry_id
                or reg.platform != "versatile_thermostat"
                or not valves(self.hass, ids)
            ):
                errors["base"] = "no_ally"
            else:
                self.room_climates = list(ids)
                self.room = reg.config_entry_id
                self.title = state.name
                await self.async_set_unique_id(self.room)
                self._abort_if_unique_id_configured()
                return await self.async_step_profile()
        pick = selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain="climate", integration="versatile_thermostat"
            )
        )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required("thermostat"): pick}),
            errors=errors,
        )

    async def async_step_profile(self, user_input=None):
        if user_input is not None:
            self.pending = dict(user_input)
            return await self.async_step_adaptation()
        return self.async_show_form(
            step_id="profile", data_schema=profile({"load_mode": "room"}), last_step=False
        )

    def finish(self, values):
        return self.async_create_entry(
            title=self.title,
            data={"room": self.room},
            options={**self.pending, **values},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return AllyOptions()


class AllyOptions(AdaptationSteps, config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        self.pending = dict(self.config_entry.options)
        return await self.async_step_navigation()

    async def async_step_navigation(self, user_input=None):
        # Inline labels also work with translations cached from pre-menu releases.
        german = self.hass.config.language.startswith("de")
        return self.async_show_menu(
            step_id="navigation",
            menu_options={
                "profile": "Heizbetrieb und Raumtemperatur"
                if german
                else "Heating and room temperature",
                "start_now": "Jetzt einlernen (mit VT-Pause)"
                if german else "Calibrate now (pause VT)",
                "adaptation": "Ventile einlernen (Ersteinrichtung)"
                if german
                else "Valve adaptation (initial setup)",
            },
        )

    async def async_step_start_now(self, user_input=None):
        factory = self.hass.data.get(DOMAIN)
        manager = factory.managers.get(self.config_entry.data["room"]) if factory else None
        available = list(choices(manager)) if manager else []
        if not available:
            return self.async_abort(reason="not_ready")
        if user_input is not None:
            result = await start_now(manager, user_input.get("targets", []))
            if result:
                return self.async_abort(reason=result)
            return self.finish({})
        return self.async_show_form(
            step_id="start_now",
            data_schema=vol.Schema({
                vol.Required("targets"): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        domain="climate", integration="mqtt", multiple=True,
                        include_entities=available,
                    )
                )
            }),
            last_step=True,
        )

    async def async_step_profile(self, user_input=None):
        if user_input is not None:
            return self.finish(user_input)
        return self.async_show_form(
            step_id="profile", data_schema=profile(self.pending), last_step=True
        )

    def finish(self, values):
        return self.async_create_entry(title="", data={**self.pending, **values})
