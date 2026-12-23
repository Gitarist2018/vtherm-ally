"""One configuration entry per Versatile Thermostat."""

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from . import valves
from .immediate import choices, start_now
from .logic import DEFAULTS, DOMAIN, MODES, controller, load_mode


def new_room():
    """Only for new entries. Never overwrite an existing room's preferences."""
    return {
        **{k: v for k, v in DEFAULTS.items() if k != "load_balancing_enable"},
        "controller": "auto",
        "manage": True,
        "load_mode": "room",
        "scheduled": False,
    }


def learning_fields(options):
    default = "night" if options.get("adaptation_run_settings", True) else "manual"
    return {
        vol.Required("learning", default="schedule" if options.get("scheduled") else default):
            selector.SelectSelector(selector.SelectSelectorConfig(
                options=["night", "schedule", "manual"],
                translation_key="learning",
                mode=selector.SelectSelectorMode.LIST,
            ))
    }


def set_learning(options, method):
    options["scheduled"] = method == "schedule"
    if not options["scheduled"]:
        options["adaptation_run_settings"] = method == "night"


def german(flow):
    language = (getattr(flow, "context", None) or {}).get("language")
    return (language or flow.hass.config.language).startswith("de")


def room_summary(flow, de):
    """Describe configured behavior, without claiming delivery to the hardware."""
    entry = flow.config_entry
    factory = getattr(flow.hass, "data", {}).get(DOMAIN)
    manager = factory.managers.get(entry.data["room"]) if factory else None
    if not manager:
        return "VT ist noch nicht bereit." if de else "VT is not ready yet."
    if manager.guard.active:
        return ("Einlernen läuft. VT pausiert im ganzen Raum."
                if de else "Calibration in progress. VT is paused for this room.")
    state = flow.hass.states.get(manager.vt.entity_id)
    cfg = {**entry.data, **entry.options}
    attrs = state.attributes if state else {}
    mode = controller(attrs, cfg)
    if (not state or state.state in ("unknown", "unavailable")
            or attrs.get("is_ready") is False or attrs.get("temperature_unit") != "°C"
            or manager.info.get("sync_device_internal_temp")):
        mode = None
    count = len(choices(manager))
    if mode == "vt":
        text = ("VT korrigiert die Sollwerte. Externer Messwert und Lastverteilung sind ausgeschaltet."
                if de else "VT adjusts targets. External readings and load sharing are off.")
    elif mode == "ally":
        text = ("Die Ally regeln selbst. Die Integration sendet aktuelle Raumwerte aus VT."
                if de else "The valves regulate locally. The integration sends fresh VT readings.")
        if cfg.get("manage") and load_mode(cfg) == "room":
            text += (" Die Lastverteilung beginnt ab zwei erreichbaren Ally mit gültigen Daten."
                     if de else "Load sharing starts with two reachable valves and valid data.")
    else:
        text = ("Übertragung pausiert. Prüfe Regelmodus, VT-Selbstregulierung und Gerätesynchronisierung."
                if de else "Transfer paused. Check control mode, VT self-regulation and device sync.")
    label = "Erkannte Ally" if de else "Detected valves"
    return f"{entry.title} · {label} {count}\n\n{text}"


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
            set_learning(self.pending, user_input["learning"])
            if self.pending["scheduled"]:
                return await self.async_step_schedule()
            return self.finish({})
        return self.async_show_form(
            step_id="adaptation",
            data_schema=vol.Schema(learning_fields(self.pending)),
            last_step=False,
        )

    async def async_step_schedule(self, user_input=None):
        if user_input is not None:
            if getattr(self, "creating", False):
                self.pending.update(user_input)
                return await self.async_step_review()
            return self.finish(user_input)
        available = getattr(self, "room_climates", None)
        if available is None and hasattr(self, "config_entry"):
            factory = self.hass.data.get(DOMAIN)
            manager = factory.managers.get(self.config_entry.data["room"]) if factory else None
            if manager:
                available = list(choices(manager))
        return self.async_show_form(
            step_id="schedule", data_schema=schedule(self.pending, available),
            last_step=not getattr(self, "creating", False),
        )

class AllyFlow(AdaptationSteps, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    creating = True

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
            targets = valves(self.hass, ids)
            if (
                not reg
                or not reg.config_entry_id
                or reg.platform != "versatile_thermostat"
                or not targets
            ):
                errors["base"] = "no_ally"
            else:
                self.room_climates = [
                    c for c in ids if any(c in group for group in targets.values())
                ]
                self.pending = new_room()
                set_learning(self.pending, user_input.get("learning", "night"))
                self.mode = controller(attrs, self.pending)
                if attrs.get("is_ready") is False or attrs.get("temperature_unit") != "°C":
                    self.mode = None
                self.room = reg.config_entry_id
                self.title = state.name
                await self.async_set_unique_id(self.room)
                self._abort_if_unique_id_configured()
                if self.pending["scheduled"]:
                    return await self.async_step_schedule()
                return await self.async_step_review()
        pick = selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain="climate", integration="versatile_thermostat"
            )
        )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required("thermostat"): pick, **learning_fields({})}),
            errors=errors,
        )

    async def async_step_review(self, user_input=None):
        if user_input is not None:
            return self.finish(user_input.get("advanced", {}))

        names = []
        for entity in self.room_climates:
            state = self.hass.states.get(entity)
            names.append(state.name if state else entity)
        de = german(self)
        if self.pending["scheduled"]:
            time = self.pending["run_time"][:5]
            learning = f"Zur Wunschzeit um {time} Uhr" if de else f"Scheduled for {time}"
            if self.pending.get("pause_vt"):
                learning += (" · VT pausiert im ganzen Raum, einschließlich Frostschutz."
                             if de else " · VT pauses for the whole room, including frost protection.")
        elif self.pending["adaptation_run_settings"]:
            learning = "Nachts durch den Ally" if de else "Overnight by the Ally"
        else:
            learning = "Nur manuell" if de else "Manual only"
        if de:
            modes = {
                "ally": "VT gibt die Wunschtemperatur vor. Die Ally regeln mit dem Raumfühler von VT.",
                "vt": "VT korrigiert die Sollwerte selbst. Externer Messwert, Raumsensormodus und Lastverteilung werden deaktiviert. Die Sollwertkorrektur am Ally wird auf 0 °C gesetzt.",
                None: "Die Übertragung ist pausiert. Prüfe, ob VT bereit ist, Celsius nutzt und direkte Ventilregelung und Gerätesynchronisierung ausgeschaltet sind.",
            }
        else:
            modes = {
                "ally": "VT sets the target. The valves regulate using the VT room sensor.",
                "vt": "VT adjusts the targets. External readings, room sensor mode and load sharing are disabled. The Ally offset is reset to 0 °C.",
                None: "Transfer paused. Check that VT is ready, uses Celsius and has direct valve control and device sync disabled.",
            }
        if self.mode == "ally":
            if len(self.room_climates) == 1:
                modes["ally"] += (" Bei einem Heizkörper bleibt die Lastverteilung aus."
                                  if de else "Load sharing stays off with one radiator.")
            else:
                modes["ally"] += (" Ab zwei erreichbaren Ally mit gültigen Daten wird die Heizlast verteilt."
                                  if de else "Load sharing starts with two reachable valves and valid data.")
        return self.async_show_form(
            step_id="review",
            description_placeholders={
                "room": self.title,
                "valves": "\n".join(f"- {name}" for name in names),
                "mode": modes[self.mode],
                "learning": learning,
            },
            data_schema=vol.Schema({
                vol.Required("advanced", default=dict): section(profile(self.pending), {"collapsed": True}),
            }),
            last_step=True,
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
        de = german(self)
        return self.async_show_menu(
            step_id="navigation",
            description_placeholders={"summary": room_summary(self, de)},
            menu_options={
                "profile": "Heizbetrieb und Raumtemperatur"
                if de
                else "Heating and room temperature",
                "start_now": "Jetzt einlernen (mit VT-Pause)"
                if de else "Calibrate now (pause VT)",
                "adaptation": "Einlernen planen oder ausschalten"
                if de
                else "Calibration schedule and overnight mode",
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
