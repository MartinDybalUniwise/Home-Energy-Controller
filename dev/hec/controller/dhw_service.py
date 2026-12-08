"""Deadline-based DHW policy; cloud observations only, no device IO or timer."""
from datetime import timedelta
from math import ceil, isfinite
from statistics import median

from ..core.electricity_price import load_priced_day
from ..core.timeutil import parse_iso
from ..storage.base import atomic_write_json, read_json
from .schedules import effective_schedule, owner_boiler_window


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def observe(saved, state, gates, moment):
    hp = state.get('heatpump') or {}
    stamp = parse_iso(hp.get('sample_time'))
    valid = (stamp is not None and stamp.tzinfo is not None
             and 0 <= (moment-stamp).total_seconds() <= 900
             and finite(hp.get('room_temperature')) and 10 <= hp['room_temperature'] <= 35
             and finite(hp.get('boiler_temperature')) and 0 <= hp['boiler_temperature'] <= 80)
    if not valid:
        return False
    previous = saved.get('last') or {}
    before = parse_iso(previous.get('at'))
    if before is not None and stamp < before:
        saved['heating_minutes'] = 0
        return False
    if before is not None and stamp == before:
        return True
    settings = state.get('settings') or {}
    clear = (state.get('LastSettingsNotConfirmed') is False
             and settings.get('last_settings_not_confirmed') is False
             and all(gates.get(k, {}).get('awaiting_confirmation') is False for k in ('basic', 'thermostat')))
    boiler = clear and settings.get('boiler_on') is True and settings.get('heating_on') is False
    heating = clear and settings.get('heating_on') is True and settings.get('boiler_on') is False
    sample = dict(at=stamp.isoformat(), room=hp['room_temperature'], water=hp['boiler_temperature'],
                  boiler=boiler, heating=heating)
    history = saved.get('samples', [])
    history = [s for s in history if 0 <= (stamp-parse_iso(s['at'])).total_seconds() <= 1200]
    history.append(sample)
    saved['samples'] = history[-40:]
    if before is not None:
        minutes = (stamp-before).total_seconds()/60
        if 0 < minutes <= 15 and previous.get('heating') and heating:
            saved['heating_minutes'] = saved.get('heating_minutes', 0)+minutes
        elif not heating or (stamp-before).total_seconds() > 900:
            saved['heating_minutes'] = 0
        if 1 <= minutes <= 10:
            delta = sample['water']-previous['water']
            kind = ('heat_rates' if boiler and previous.get('boiler') and .05 <= delta/minutes <= 1
                    else 'cool_rates' if heating and previous.get('heating') and -.05 <= delta/minutes < 0
                    else None)
            if kind:
                rate = delta/minutes if kind == 'heat_rates' else -delta/minutes*60
                rates = saved.get(kind, [])
                rates.append(dict(at=stamp.isoformat(), value=rate))
                saved[kind] = rates[-100:]
    saved['last'] = sample
    return True


def response_model(saved, moment):
    result = {}
    for kind, fallback in (('heat_rates', .25), ('cool_rates', .3)):
        rates = [r['value'] for r in saved.get(kind, [])
                 if 0 <= (moment-parse_iso(r['at'])).total_seconds() <= 7*86400]
        result[kind] = median(rates) if len(rates) >= 3 else fallback
        result[kind+'_basis'] = 'observed_cloud_response_estimate' if len(rates) >= 3 else 'fallback_estimate'
    # Cooling can contain unobserved water usage; it never proves tank inventory.
    result['heat_rates'] = max(.1, min(.6, result['heat_rates']))
    result['cool_rates'] = max(.1, min(2, result['cool_rates']))
    return result


def plan_event(config, moment, temperature, room, model):
    """Published shared prices; DST/unknown prices fall back to just-in-time."""
    morning = moment.replace(hour=6, minute=0, second=0, microsecond=0)
    evening = moment.replace(hour=18, minute=0, second=0, microsecond=0)
    if moment < morning+timedelta(hours=3):
        deadline, earliest, cutoff = morning, morning.replace(hour=0), morning+timedelta(hours=3)
    elif moment < evening+timedelta(hours=3):
        deadline, earliest, cutoff = evening, evening.replace(hour=16), evening+timedelta(hours=3)
    else:
        deadline = morning+timedelta(days=1)
        earliest, cutoff = deadline.replace(hour=0), deadline+timedelta(hours=3)
    rise = max(0, 45-temperature)
    heat_minutes = max(15, ceil(rise/model['heat_rates']))
    blocks = ceil(heat_minutes/30) if room < 21 else ceil(heat_minutes/45)
    duration = min(240, heat_minutes+max(0, blocks-1)*30+20)
    latest = max(earliest, deadline-timedelta(minutes=duration))
    selected, reason = max(latest, moment), 'just_in_time_unknown_prices'
    payload = load_priced_day(config, deadline.date().isoformat())
    periods = payload.get('periods') or []
    prices = [p.get('price_total_czk_kwh') for p in periods]
    valid = (payload.get('date') == deadline.date().isoformat()
             and len(prices) == 96 and all(finite(p) for p in prices)
             and deadline.replace(hour=0, minute=0).utcoffset()
             == (deadline.replace(hour=0, minute=0)+timedelta(days=1)).utcoffset()
             and all(p.get('start') == f'{i//4:02}:{i%4*15:02}' for i, p in enumerate(periods)))
    def cost(start):
        count = max(1, ceil(duration/15))
        index = start.hour*4+start.minute//15
        values = prices[index:min(96, index+count)]
        if not values:
            return float('inf')
        hold_hours = max(0, (deadline-start-timedelta(minutes=duration)).total_seconds()/3600)
        return sum(values)/len(values)*(1+model['cool_rates']*hold_hours/max(5, rise))
    if valid:
        baseline = cost(selected)
        candidates = [earliest+timedelta(minutes=15*i) for i in range(25)]
        candidates = [t for t in candidates if moment <= t <= latest]
        candidate = min(candidates, key=cost) if candidates else selected
        if baseline-cost(candidate) >= max(.6, abs(baseline)*.08):
            selected, reason = candidate, 'cheaper_earlier_loss_adjusted_estimate'
        else:
            reason = 'just_in_time_no_material_early_advantage'
    if moment > latest:
        reason = 'late_readiness_recovery'
    finish = max(selected, min(deadline, selected+timedelta(minutes=duration)))
    topup = max(earliest, deadline-timedelta(minutes=30))
    return dict(key=deadline.isoformat(), deadline=deadline.isoformat(), earliest=earliest.isoformat(),
                cutoff=cutoff.isoformat(), start=selected.isoformat(), primary_end=finish.isoformat(),
                final_check=topup.isoformat(), target_c=45, reason=reason, prices_valid=valid,
                estimated_heat_minutes=heat_minutes, estimated_total_minutes=duration,
                capacity_warning=duration > max(0, (deadline-max(earliest, moment)).total_seconds()/60),
                model=model, usable_hot_water_volume_known=False)


def service_plan(config, state, gates, moment, scheduled, scheduled_target):
    if not config.get('tng.dhw_service.enabled', False):
        return None
    path = config.data_dir/'dhw-service-state.json'
    saved = read_json(path, {}) or {}
    valid = observe(saved, state, gates, moment)
    hp = state.get('heatpump') or {}
    room, water = hp.get('room_temperature'), hp.get('boiler_temperature')
    model = response_model(saved, moment)
    manual = owner_boiler_window(config.get('tng.operation', {}), moment)
    # Preserve explicitly labelled hygiene, rather than inventing/retiring a hygiene cycle.
    dated = (config.get('tng.operation.date_overrides', {}) or {}).get(moment.date().isoformat(), {})
    operation = effective_schedule(config.get('tng.operation', {}), moment)
    labelled = any(w.get('hygiene') is True and w.get('mode') == 'boiler'
                   and w.get('from', '') <= moment.strftime('%H:%M') < w.get('to', '')
                   for w in operation.get('schedule', []))
    explicit_high = (finite(scheduled_target) and scheduled_target > 50
                     and moment.date().isoformat() in config.get('tng.boiler.date_overrides', {})
                     and moment.date().isoformat() in config.get('tng.operation.date_overrides', {}))
    hygiene = scheduled == 'boiler' and (dated.get('hygiene') is True or labelled or explicit_high)
    if hygiene:
        return None
    event = (dict(key='owner:'+manual['start'], start=manual['start'], earliest=manual['start'],
                  primary_end=manual['end'], final_check=manual['end'], deadline=manual['end'],
                  cutoff=manual['end'], target_c=manual['temperature'], reason='explicit_owner', model=model)
             if manual else plan_event(config, moment, water if valid else 20, room if valid else 20, model))
    if saved.get('event_key') != event['key']:
        saved['event_key'] = event['key']
        for key in ('complete', 'primary_done', 'active_at', 'recovering'):
            saved.pop(key, None)
    # Freeze a future start once selected: later temperature/price observations may
    # move an unstarted window earlier but must not keep pushing a needed window away.
    previous = saved.get('event')
    if previous and previous.get('key') == event['key'] and not manual:
        event['start'] = min(previous['start'], event['start'])
        event['primary_end'] = max(previous['primary_end'], event['primary_end'])
    saved['event'] = event
    target = min(45, event['target_c'])
    earliest, start, end, final, cutoff = [parse_iso(event[k]) for k in
                                          ('earliest', 'start', 'primary_end', 'final_check', 'cutoff')]
    if not manual and moment < start:
        # Warm water left over from the previous session does not complete a
        # future evening/morning preparation window before it has even started.
        saved.pop('primary_done', None)
        saved.pop('complete', None)
    if (not manual and valid and saved.get('primary_done') and not saved.get('complete')
            and water < target and moment >= parse_iso(event['deadline'])
            - timedelta(minutes=event['estimated_total_minutes'])):
        saved.pop('primary_done', None)
    available = (earliest <= moment < cutoff and (manual or not 9 <= moment.hour < 16)
                 and ((start <= moment < end and not saved.get('primary_done')) or moment >= final))
    samples = saved.get('samples', [])
    current_stamp = parse_iso((saved.get('last') or {}).get('at'))
    trend = [s for s in samples if current_stamp is not None
             and 600 <= (current_stamp-parse_iso(s['at'])).total_seconds() <= 900]
    falling = bool(valid and trend and trend[0]['room']-room >= .2-1e-8)
    stable = valid and (len(samples) < 2 or room >= samples[-2]['room'])
    permissions = (config.get('tng.write_enabled', False) and config.get('tng.boiler.enabled', False)
                   and config.get('tng.heating.enabled', False)
                   and config.get('tng.thermostat.enabled', False) and scheduled != 'off')
    active = parse_iso(saved.get('active_at'))
    reason, mode = 'waiting_for_window', 'heating'
    maximum = 30 if not valid or room < 21 else 45
    if active:
        elapsed = (moment-active).total_seconds()/60
        stop = (not permissions or not valid or not available or room <= 20.6 or falling
                or water >= target or not 0 <= elapsed < maximum)
        if stop:
            saved.pop('active_at', None)
            saved['recovering'] = True
            saved['heating_minutes'] = 0
            if valid and water >= target:
                saved['primary_done'] = True
                if manual or moment >= final:
                    saved['complete'] = True
            reason = ('stale_inputs' if not valid else 'room_limit' if room <= 20.6 or falling
                      else 'target_reached' if water >= target else 'block_finished_restore_heating')
        else:
            mode, reason = 'boiler', 'bounded_dhw'
    elif saved.get('recovering'):
        reason = 'recover_room_confirmed_heating'
        if saved.get('heating_minutes', 0) >= 30 and stable and room > 20.6 and not falling:
            saved.pop('recovering', None)
    if not saved.get('active_at') and not saved.get('recovering'):
        if valid and water >= target and moment >= start:
            saved['primary_done'] = True
            if manual or moment >= final:
                saved['complete'] = True
        if (permissions and valid and available and not saved.get('complete')
                and room > 20.6 and not falling and water < target):
            posted = parse_iso(gates.get('basic', {}).get('last_post_at'))
            already_boiler = (state.get('settings') or {}).get('boiler_on') is True
            inherited = posted if already_boiler and posted is not None and posted <= moment else moment
            inherited = max(inherited, earliest)
            if (moment-inherited).total_seconds() >= maximum*60:
                saved['recovering'] = True
                saved['heating_minutes'] = 0
                reason = 'inherited_block_finished_restore_heating'
            else:
                saved['active_at'] = inherited.isoformat()
                saved['heating_minutes'] = 0
                mode, reason = 'boiler', 'bounded_dhw'
        elif saved.get('complete'):
            reason = 'ready_no_continuous_maintenance'
        elif not valid:
            reason = 'stale_inputs'
        elif room <= 20.6 or falling:
            reason = 'room_limit'
    if scheduled == 'off':
        mode, reason = 'off', 'explicit_off'
    next_times = [t for t in (earliest, start, end, final, cutoff) if t > moment]
    if saved.get('active_at'):
        next_times.append(parse_iso(saved['active_at'])+timedelta(minutes=maximum))
    info = dict(phase='heating_water' if mode == 'boiler' else 'recovering' if saved.get('recovering') else 'waiting',
                reason=reason, event=event, target_c=target, measured_c=water if valid else None,
                room_c=room if valid else None, room_falling=falling, active_at=saved.get('active_at'),
                maximum_block_minutes=maximum, confirmed_heating_minutes=round(saved.get('heating_minutes', 0), 2),
                next_action_at=min(next_times).isoformat() if next_times else None,
                complete=bool(saved.get('complete')), deadline_ready_guaranteed=False)
    atomic_write_json(path, saved)
    return dict(mode=mode, target_c=target, priority=mode == 'boiler', info=info)
