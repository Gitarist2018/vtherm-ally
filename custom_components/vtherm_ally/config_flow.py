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


def control_status(state, cfg, de, info=None):
    """Report one actionable blocker at a time, following the VT write guards."""
    def paused(german_text, english_text):
        return None, ("Übertragung pausiert. " + german_text if de
                      else "Transfer paused. " + english_text)

    if not state or getattr(state, "state", None) in ("unknown", "unavailable"):
        return paused("Das Raumthermostat ist nicht verfügbar. Prüfe in Home Assistant, ob VT für diesen Raum erreichbar ist.",
                      "The room thermostat is unavailable. Check this room's VT entity in Home Assistant.")
    attrs = state.attributes
    vt = attrs.get("vtherm_over_climate") or {}
    if attrs.get("is_ready") is False:
        return paused("VT ist noch nicht bereit. Warte, bis VT gestartet ist, und öffne das Raummenü erneut.",
                      "VT is not ready yet. Wait for startup to finish and reopen the room menu.")
    if not attrs.get("temperature_unit"):
        return paused("VT meldet noch keine Temperatureinheit. Prüfe, ob das Raumthermostat vollständig geladen ist.",
                      "VT has not reported its temperature unit. Check that the thermostat has finished loading.")
    if attrs["temperature_unit"] != "°C":
        return paused("Die Integration benötigt Grad Celsius. Prüfe die Temperatureinheit von VT in Home Assistant.",
                      "This integration requires Celsius. Check the VT temperature unit in Home Assistant.")
    if (info or {}).get("sync_device_internal_temp") or vt.get("temp_synchronisation"):
        return paused("VT synchronisiert die Gerätetemperatur bereits selbst. Schalte in VT die interne Temperatursynchronisierung für diesen Raum aus, damit nur eine Stelle den Messwert überträgt.",
                      "VT already synchronizes device temperatures. Turn off internal temperature synchronization in VT for this room to avoid competing updates.")
    if (attrs.get("configuration") or {}).get("have_valve_regulation"):
        return paused("VT steuert die Ventilöffnung direkt. Diese Integration benötigt in VT den Typ „Thermostat über Thermostat“ (over_climate) ohne direkte Ventilsteuerung.",
                      "VT directly controls valve opening. Use an over_climate thermostat without direct valve control.")
    mode = controller(attrs, cfg)
    if mode is not None:
        return mode, ""
    regulated = vt.get("is_regulated", attrs.get("is_regulated"))
    if type(regulated) is not bool:
        return paused("VT meldet noch nicht, ob die Selbstregulierung aktiv ist. Prüfe nach dem Start von VT das Attribut „is_regulated“ des Raumthermostats.",
                      "VT has not reported its self-regulation mode. Check the thermostat's is_regulated attribute after startup.")
    reason = ("VT korrigiert die Sollwerte. Hier ist nur die Regelung durch die Ally zugelassen."
              if regulated else "Die Ally regeln selbst. Hier ist nur die Regelung durch VT zugelassen.")
    reason_en = ("VT adjusts the targets, but this room only allows Ally control."
                 if regulated else "The valves regulate locally, but this room only allows VT control.")
    return paused(reason + " Wähle unter „Heizbetrieb und Raumtemperatur“ die Option „Automatisch“, wenn die Integration der VT-Einstellung folgen soll.",
                  reason_en + " Select automatic control under Heating and room temperature to follow VT.")


def learning_summary(cfg, mode, de):
    if cfg.get("scheduled"):
        time = cfg.get("run_time", "09:00")[:5]
        text = (f"Home Assistant prüft um {time} Uhr, welche ausgewählten Ventile noch eingelernt werden müssen."
                if de else f"At {time}, Home Assistant checks which selected valves still need calibration.")
        if cfg.get("pause_vt"):
            text += (" Während des Tests pausiert VT im ganzen Raum, auch der Frostschutz durch VT."
                     if de else " During calibration, VT pauses for the whole room, including VT frost protection.")
        return text
    night = cfg.get("adaptation_run_settings", True)
    if mode != "ally" or not cfg.get("manage"):
        choice = ("Nachts" if night else "Nur manuell") if de else ("Overnight" if night else "Manual only")
        return (f"„{choice}“ ist ausgewählt. Die Integration kann die Nachtautomatik nur ändern, wenn die Ally selbst regeln und die „Ally-Einstellungen automatisch prüfen und korrigieren“ aktiv ist. Bis dahin gilt die Einstellung am Gerät."
                if de else f"Selected: {choice}. The integration can change overnight calibration only with local Ally control and automatic profile maintenance. Until then, the device setting applies.")
    if night:
        return ("Die Ally lernen bei Bedarf selbstständig nachts ein. Ist das Heizwasser nachts kalt, wähle eine Startzeit am Tag."
                if de else "The valves calibrate overnight when needed. If heating water is cold overnight, choose a daytime start.")
    return ("Nur manuell. Starte den Test bei Bedarf über „Jetzt einlernen“."
            if de else "Manual only. Select Calibrate now when needed.")


def room_summary(flow, de):
    """Describe configured behavior, without claiming delivery to the hardware."""
    entry = flow.config_entry
    factory = getattr(flow.hass, "data", {}).get(DOMAIN)
    manager = factory.managers.get(entry.data["room"]) if factory else None
    if not manager:
        return ("Für diesen Raum besteht noch keine Verbindung zu VT. Prüfe, ob das Raumthermostat geladen ist."
                if de else "No connection to VT yet. Check that this room thermostat is loaded.")
    if manager.guard.active:
        return ("Einlernen läuft. VT pausiert im ganzen Raum, auch der Fenster- und Frostschutz durch VT. Beaufsichtige den Test bis zum Abschluss."
                if de else "Calibration in progress. VT is paused for this room.")
    state = flow.hass.states.get(manager.vt.entity_id)
    cfg = {**entry.data, **entry.options}
    mode, text = control_status(state, cfg, de, manager.info)
    count = len(choices(manager))
    if mode == "vt":
        text = ("VT korrigiert die Sollwerte. Externer Messwert und Lastverteilung sind ausgeschaltet."
                if de else "VT adjusts targets. External readings and load sharing are off.")
    elif mode == "ally":
        text = ("Die Ally regeln selbst. Die Integration überträgt den Raumwert aus VT, wenn er gültig und höchstens 30 Minuten alt ist."
                if de else "The valves regulate locally. The integration sends valid VT readings up to 30 minutes old.")
        if cfg.get("manage") and load_mode(cfg) == "room":
            text += (" Die Lastverteilung beginnt ab zwei erreichbaren Ally mit gültigen Daten."
                     if de else "Load sharing starts with two reachable valves and valid data.")
    label = ("Heizkörper erkannt" if de else ("radiator detected" if count == 1 else "radiators detected"))
    heading = "Einlernen der Ventile" if de else "Valve calibration"
    return (f"**{entry.title}** · {count} {label}\n\n{text}\n\n"
            f"**{heading}**\n\n{learning_summary(cfg, mode, de)}")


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
                self.mode, self.pause_reason = control_status(state, self.pending, german(self))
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
                None: getattr(self, "pause_reason", ""),
            }
        else:
            modes = {
                "ally": "VT sets the target. The valves regulate using the VT room sensor.",
                "vt": "VT adjusts the targets. External readings, room sensor mode and load sharing are disabled. The Ally offset is reset to 0 °C.",
                None: getattr(self, "pause_reason", ""),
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
                "adaptation": "Zeitgesteuertes Einlernen"
                if de
                else "Schedule valve calibration",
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
