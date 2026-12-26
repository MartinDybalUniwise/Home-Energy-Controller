"""Owner-approved native room setpoints; measured temperatures keep their precision."""
from math import ceil, floor, isfinite

ROOM_STEP_C = 0.5


def half_step(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and isfinite(value) and abs(value * 2 - round(value * 2)) < 1e-8)


def room_setpoint(value, *, minimum=10, maximum=30):
    """Nearest supported value inside bounds; never round above a safety cap."""
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value)
            or not isfinite(minimum) or not isfinite(maximum)):
        raise ValueError('Invalid thermostat target/bounds')
    low, high = ceil(minimum * 2 - 1e-9), floor(maximum * 2 + 1e-9)
    if low > high:
        raise ValueError('No supported thermostat target inside bounds')
    return min(high, max(low, floor(value * 2 + 0.5 + 1e-9))) / 2


PREHEAT_TARGET_C = room_setpoint(21.7, minimum=21, maximum=21.7)
COAST_TARGET_C = room_setpoint(21.2, minimum=21, maximum=21.7)


def room_setting_errors(candidate, previous):
    """Reject new unsupported settings, grandfather unchanged legacy schedules.

    Historical/manual overrides are not rewritten (including ownership hashes).
    The resolver and adapter normalize those legacy targets at execution time.
    """
    def mapping(value):
        return value if isinstance(value, dict) else {}

    def values(data):
        out = {}
        if not isinstance(data, dict):
            return out
        comfort = mapping(mapping(data.get('controller')).get('comfort'))
        if 'room_target_c' in comfort:
            out['controller.comfort.room_target_c'] = comfort['room_target_c']
        tng = mapping(data.get('tng'))
        thermostat = mapping(tng.get('thermostat'))

        def schedule(section, prefix):
            if not isinstance(section, dict):
                return
            if 'default_temperature' in section:
                out[prefix + '.default_temperature'] = section['default_temperature']
            rows = section.get('schedule', [])
            for index, item in enumerate(rows if isinstance(rows, list) else []):
                if isinstance(item, dict) and 'temperature' in item:
                    out[f'{prefix}.schedule[{index}].temperature'] = item['temperature']

        schedule(thermostat, 'tng.thermostat')
        for day, section in mapping(thermostat.get('date_overrides')).items():
            schedule(section, f'tng.thermostat.date_overrides.{day}')
        template = mapping(tng.get('thermostat_settings_template'))
        for key in ('DayTemperature', 'NightTemperature'):
            if key in template:
                out['tng.thermostat_settings_template.' + key] = template[key]
        return out

    old = values(previous)
    return [f'{path}: cíl termostatu musí být násobkem 0,5 °C'
            for path, value in values(candidate).items()
            if (path not in old or value != old[path]) and not half_step(value)]
