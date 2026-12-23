"""Pure decisions. Temperatures from VT are Celsius, Ally expects centidegrees."""

import math
import re

DOMAIN = "vtherm_ally"
EXTERNAL = "external_measured_room_sensor"
DEFAULTS = {
    "radiator_covered": True,
    "load_balancing_enable": False,
    "adaptation_run_settings": True,
    "algorithm_scale_factor": 1,
    "regulation_setpoint_offset": 0.0,
    "heating_system_mode": "auto_system",
}
MODES = ["auto_system", "boiler_heating", "default_heating"]


def scaled(value, age):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not (0 <= age <= 1800 and 0 <= value <= 35):
        return None
    return round(100 * value)


def resolve(ids, key):
    value = DEFAULTS.get(key)
    domain = (
        "switch"
        if isinstance(value, bool)
        else "select"
        if isinstance(value, str)
        else "number"
    )
    if key == "adaptation_run_control":
        domain = "select"
    if key in ("adaptation_run_status", "load_estimate"):
        domain = "sensor"
    found = [
        i for i in ids if re.fullmatch(domain + r"\.(?:.*_)?" + key + r"(?:_\d+)?", i)
    ]
    return found[0] if len(found) == 1 else None


def command(entity, actual, attrs, wanted):
    if actual in ("unknown", "unavailable"):
        return None
    data = {"entity_id": entity}
    if isinstance(wanted, bool):
        if actual not in ("on", "off") or (actual == "on") == wanted:
            return None
        return "switch", ("turn_on" if wanted else "turn_off"), data
    if isinstance(wanted, str):
        if actual == wanted or wanted not in (attrs.get("options") or []):
            return None
        return "select", "select_option", dict(data, option=wanted)
    try:
        if not float(attrs["min"]) <= wanted <= float(attrs["max"]) or math.isclose(
            float(actual), wanted
        ):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    return "number", "set_value", dict(data, value=wanted)


def controller(attrs, options):
    """No guessing when VT has not finished restoring its state."""
    vt = attrs.get("vtherm_over_climate") or {}
    mode = vt.get("is_regulated", attrs.get("is_regulated"))
    if type(mode) is not bool or vt.get("temp_synchronisation"):
        return None
    if (attrs.get("configuration") or {}).get("have_valve_regulation"):
        return None
    selected = options.get("controller", "auto")
    actual = "vt" if mode else "ally"
    return actual if selected in ("auto", actual) else None


def profile_values(mode, options):
    if mode == "vt":
        return {
            "radiator_covered": False,
            "load_balancing_enable": False,
            "regulation_setpoint_offset": 0.0,
        }
    if not options.get("manage"):
        return {}
    return {k: options.get(k, v) for k, v in DEFAULTS.items()}


def load_mode(options):
    # Existing installations may already have an external MQTT writer.
    legacy = "external" if options.get("load_balancing_enable") else "off"
    return options.get("load_mode", legacy)


def room_mean(states, now):
    """Danfoss Ally application guide, section 2.2. Use HA report times."""
    values = []
    for state in states:
        if state is None:
            continue
        reported = getattr(state, "last_reported", None) or state.last_updated
        if not 0 <= (now - reported).total_seconds() <= 5400:
            continue
        try:
            value = float(state.state)
        except (ValueError, TypeError):
            continue
        if value.is_integer() and -500 <= value <= 32767:
            values.append(int(value))
    if not values:
        return None
    mean = round(sum(values) / len(values))
    return mean if mean <= 3600 else None
