"""One configuration entry per Versatile Thermostat."""

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from . import valves
from .logic import DEFAULTS, DOMAIN, MODES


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
    fields.update(
        {
            vol.Required("scheduled", default=options.get("scheduled", False)): bool,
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
    return vol.Schema(fields)


class AllyFlow(config_entries.ConfigFlow, domain=DOMAIN):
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
            return self.async_create_entry(
                title=self.title, data={"room": self.room}, options=user_input
            )
        return self.async_show_form(step_id="profile", data_schema=profile({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return AllyOptions()


class AllyOptions(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init", data_schema=profile(self.config_entry.options)
        )
