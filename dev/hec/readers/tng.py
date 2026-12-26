"""Reader a zapisovač tepelného čerpadla TNG (tngsmart.cz).

Přenos ověřené logiky z prototypu `tng_controller.py`. Zachováno beze změny:

* přihlášení do ASP.NET WebForms a doplnění cookies TimeZone/acceptCookies,
* čtení stavu z HTML stránek MyThermostat a MyInstallations,
* telemetrie z /api/HeatPumpData s hodnotami v desetinách °C,
* **change-gate**: po zápisu se čeká na cyklus `LastSettingsNotConfirmed`
  false → true → false a na minimální interval 900 s. Bez toho se do TNG
  nesmí zapisovat – je to ochrana čerpadla, ne optimalizace.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite
from pathlib import Path
from urllib.parse import urljoin
from uuid import uuid4
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from ..controller.schedules import (
    effective_schedule,
    owner_boiler_window,
    scheduled_operation,
    scheduled_value,
)
from ..controller.thermal import ThermalPlanner
from ..core.logging_setup import register_secrets
from ..core.model import Sample
from ..core.secrets import collect_secret_values, expand_tree
from ..core.thermostat import room_setpoint
from ..core.timeutil import now_local, parse_iso, to_iso
from ..storage.base import atomic_write_json, read_json
from ..storage.history import merge_history
from .base import BaseReader

SCALAR_RE = re.compile(
    r'["\']?([A-Za-z_][A-Za-z0-9_]*)["\']?\s*:\s*(true|false|null|-?\d+(?:\.\d+)?|["\'][^"\']*["\'])',
    re.I)
WANTED_WORDS = ("temp", "heat", "boiler", "thermostat", "outside", "outdoor", "room", "water",
                "sensor", "boost", "pool", "regulation", "curve", "confirmed", "available",
                "incoming", "changed")
HEATPUMP_RE = re.compile(r'HeatPump\s*=\s*(\{.*?\});\s*CurrentHeatPumpHash', re.S)


def _fmt_temp(val: float | int | None) -> str:
    if val is None:
        return "-"
    if isinstance(val, (int, float)):
        fval = float(val)
        if fval.is_integer():
            return f"{int(fval)}C"
        return f"{fval:.1f}C"
    return f"{val}C"


def _fmt_bool(val: bool | None) -> str:
    if val is None:
        return "-"
    return "true" if val else "false"


def _format_txt_table(headers: list[str], row: list[str]) -> str:
    widths = [max(len(h), len(r)) for h, r in zip(headers, row, strict=False)]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    header_line = "| " + " | ".join(f"{h:<{w}}" for h, w in zip(headers, widths, strict=False)) + " |"
    row_line = "| " + " | ".join(f"{r:<{w}}" for r, w in zip(row, widths, strict=False)) + " |"
    return f"{sep}\n{header_line}\n{sep}\n{row_line}\n{sep}"


class TngReader(BaseReader):
    name = "tng"

    def __init__(self, config, storage=None, session=None, connect=None):
        self.connect = connect if connect is not None else self._load_connect(config)
        self.tng = self.connect.get("tng", {})
        register_secrets(collect_secret_values(self.connect))
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": self.tng.get("user_agent", "")})
        self.state_path = Path(config.data_dir) / "tng_runtime_state.json"
        self.change_gate = {
            "basic": {"last_post_at": None, "awaiting_confirmation": False,
                      "seen_pending": False, "last_requested": None},
            "thermostat": {"last_post_at": None, "awaiting_confirmation": False,
                           "seen_pending": False, "last_requested": None},
        }
        self.telemetry_state = {"last_sample_time": None}
        self.comfort_state = {}
        self.price_shift_state = {}
        self.price_shift_status = None
        self.planner = ThermalPlanner()
        self.pending_sent: dict[str, str] = {}
        self._telemetry_records: list[dict] = []
        self._pending_audit_day: str | None = None
        super().__init__(config, storage)
        self._load_state()

    # --- konfigurace a stav -------------------------------------------------
    @staticmethod
    def _load_connect(config) -> dict:
        path = Path(config.get("tng.connect_file", "connect.json"))
        if not path.is_absolute():
            path = config.root / path
        data = read_json(path, {}) or {}
        return expand_tree(data)

    def interval_seconds(self) -> int:
        if any(g.get('awaiting_confirmation') for g in getattr(self, 'change_gate', {}).values()):
            return min(60, int(self.config.get('polling.tng_seconds', 300)))
        if getattr(self, 'dhw_service_status', {}).get('phase') in ('heating_water', 'recovering'):
            return min(60, int(self.config.get('polling.tng_seconds', 300)))
        status = getattr(self, 'floor_check_status', {})
        if self.config.get('tng.floor_check.enabled', False) and status.get('phase') in (
                'preparing','requesting','testing','reheating','restoring'):
            return 60
        return int(self.config.get("polling.tng_seconds", 300))

    def _next_boundary_seconds(self, moment: datetime) -> float | None:
        """Sekundy do nejbližší hranice rozvrhu (bez ní by změna čekala až na
        další pravidelný check, klidně několik minut). Prototyp totéž řešil
        kontrolou signatury rozvrhu každou vteřinu; tady stačí naplánovat
        probuzení readeru přesně na hranici okna."""
        boundaries: set[str] = set()
        for name in ("boiler", "heating", "thermostat", "operation"):
            section = effective_schedule(self.config.get(f"tng.{name}", {}), moment)
            if name != 'operation' and not section.get("enabled"):
                continue
            for window in section.get("schedule", []) or []:
                boundaries.add(window.get("from"))
                boundaries.add(window.get("to"))
        boundaries.discard(None)
        floor_at = parse_iso(getattr(self, 'floor_check_status', {}).get('next_check_at'))
        nearest = None
        extra = [parse_iso(getattr(self, 'dhw_service_status', {}).get('next_action_at'))]
        owner = owner_boiler_window(self.config.get('tng.operation', {}), moment)
        if owner:
            extra.append(parse_iso(owner['end']))
        for boundary in extra:
            if boundary is not None and boundary > moment:
                seconds = (boundary-moment).total_seconds()
                nearest = seconds if nearest is None else min(nearest, seconds)
        if floor_at is not None and moment.tzinfo is not None and floor_at > moment:
            seconds = (floor_at-moment).total_seconds()
            nearest = seconds if nearest is None else min(nearest, seconds)
        if not boundaries:
            return nearest

        base = moment.replace(second=0, microsecond=0)
        for hhmm in boundaries:
            try:
                hour, minute = (int(part) for part in hhmm.split(":"))
            except (ValueError, AttributeError):
                continue
            if hour == 24 and minute == 0:
                candidate = (base + timedelta(days=1)).replace(hour=0, minute=0)
            elif 0 <= hour <= 23 and 0 <= minute <= 59:
                candidate = base.replace(hour=hour, minute=minute)
            else:
                continue
            if candidate <= moment:
                candidate += timedelta(days=1)
            delta = (candidate - moment).total_seconds()
            if nearest is None or delta < nearest:
                nearest = delta
        return nearest

    def schedule_next(self, monotonic_now: float) -> None:
        super().schedule_next(monotonic_now)
        self.status.interval_seconds = self.interval_seconds()
        if not self.config.get("tng.write_enabled", False):
            return
        boundary = self._next_boundary_seconds(now_local())
        if boundary is not None:
            self._next_at = min(self._next_at, monotonic_now + max(1.0, boundary))

    def _load_state(self) -> None:
        saved = read_json(self.state_path, {}) or {}
        self.comfort_state = saved.get('comfort', {}) if isinstance(saved.get('comfort'), dict) else {}
        self.price_shift_state = saved.get('price_shift', {}) if isinstance(saved.get('price_shift'), dict) else {}
        for kind in ("basic", "thermostat"):
            if isinstance(saved.get(kind), dict):
                for key in ("last_post_at", "awaiting_confirmation", "seen_pending", "last_requested"):
                    if key in saved[kind]:
                        self.change_gate[kind][key] = saved[kind][key]
        if isinstance(saved.get("telemetry"), dict):
            self.telemetry_state["last_sample_time"] = saved["telemetry"].get("last_sample_time")
            self.telemetry_state['audit_day'] = saved['telemetry'].get('audit_day')

    def _save_state(self) -> None:
        atomic_write_json(self.state_path, {
            "basic": self.change_gate["basic"],
            "thermostat": self.change_gate["thermostat"],
            "telemetry": self.telemetry_state,
            "comfort": self.comfort_state,
            "price_shift": self.price_shift_state,
        })

    # --- HTTP --------------------------------------------------------------
    @property
    def timeout(self) -> int:
        return int(self.config.get("tng.request_timeout_seconds", 30))

    def url(self, key: str) -> str:
        endpoint = self.tng["endpoints"][key].format(
            thermostat_key=self.tng.get("thermostat_key", ""),
            basic_key=self.tng.get("basic_key", ""),
            thermostat_id=self.tng.get("thermostat_id", ""),
            heatpump_hash=self.tng.get("heatpump_hash", ""),
            from_ms="{from_ms}", to_ms="{to_ms}")
        return urljoin(self.tng["base_url"], endpoint)

    def login(self) -> None:
        response = self.session.get(self.tng["login_url"], timeout=self.timeout)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")

        def field(name: str) -> str:
            element = soup.find("input", {"name": name})
            return element.get("value", "") if element else ""

        body = {
            "__EVENTTARGET": "", "__EVENTARGUMENT": "",
            "__VIEWSTATE": field("__VIEWSTATE"),
            "__VIEWSTATEGENERATOR": field("__VIEWSTATEGENERATOR"),
            "ctl00$MainContent$UserName": self.tng["username"],
            "ctl00$MainContent$Password": self.tng["password"],
            "ctl00$MainContent$ctl01": "Log In",
        }
        response = self.session.post(
            self.tng["login_url"], data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=self.timeout)
        response.raise_for_status()
        if ".AspNet.ApplicationCookie" not in self.session.cookies:
            raise RuntimeError("TNG login failed: authentication cookie missing")
        self.session.cookies.set(self.tng["timezone_cookie_name"],
                                 self.tng["timezone_cookie_value"], domain="tngsmart.cz", path="/")
        self.session.cookies.set("acceptCookies",
                                 "true" if self.tng.get("accept_cookies", True) else "false",
                                 domain="tngsmart.cz", path="/")
        self.log.info("login_ok")

    def ensure_login(self) -> None:
        if ".AspNet.ApplicationCookie" not in self.session.cookies:
            self.login()

    def _get(self, url: str, accept: str | None = None):
        headers = copy.deepcopy(self.tng.get("headers", {}))
        if accept:
            headers["Accept"] = accept
        response = self.session.get(url, headers=headers, timeout=self.timeout)
        if response.status_code in (401, 403) or "Please Sign In" in getattr(response, "text", ""):
            self.session.cookies.clear()
            self.login()
            response = self.session.get(url, headers=headers, timeout=self.timeout)
        response.raise_for_status()
        return response

    # --- čtení -------------------------------------------------------------
    def read(self) -> dict:
        self.ensure_login()
        state = self.read_state()
        if self.config.get("tng.write_enabled", False):
            try:
                self.apply(state)
            except Exception as exc:                          # noqa: BLE001 – izolace zápisu od čtení
                # Telemetrie z read_state() je už bezpečně natažená a její kurz
                # posunutý; selhání POSTu ji nesmí zahodit. Gate zůstává
                # neoznačený (_mark_posted se volá až po úspěšném post_json),
                # takže další check zápis bezpečně zopakuje.
                self.log.warning("apply_failed | error=%s: %s", type(exc).__name__, exc)
        self.log_status(state)
        settings = state.get("settings") or {}
        heatpump = state.get("heatpump") or {}
        return {
            "outside_temperature": heatpump.get("outside_temperature"),
            "water_output_temperature": heatpump.get("water_output_temperature"),
            "boiler_temperature": heatpump.get("boiler_temperature"),
            "room_temperature": heatpump.get("room_temperature"),
            "sample_time": heatpump.get("sample_time"),
            "boiler_on": settings.get("boiler_on"),
            "boiler_set_temperature": settings.get("boiler_set_temperature"),
            "heating_on": settings.get("heating_on"),
            "external_circulation_pump": settings.get('external_circulation_pump'),
            "heating_set_temperature": settings.get("heating_set_temperature"),
            "heating_mode": settings.get("heating_mode"),
            "equit_curve": settings.get("equit_curve"),
            "pending_change": settings.get("last_settings_not_confirmed"),
            "write_enabled": bool(self.config.get("tng.write_enabled", False))
                and (not getattr(self.planner, "central_controller", False) or self.planner.enabled),
            "comfort_guard_active": bool(self.comfort_state.get('active'))
                and bool(self.config.get('tng.heating.enabled', False))
                and self._comfort_operation(now_local()) == 'heating',
            "price_shift": self.price_shift_status,
        }

    def read_state(self) -> dict:
        page = self._get(self.url("thermostat_page"))
        out: dict = {"timestamp": to_iso(now_local()), "http": page.status_code}

        raw: dict = {}
        for match in SCALAR_RE.finditer(page.text):
            key, value = match.group(1), match.group(2)
            if not any(word in key.lower() for word in WANTED_WORDS):
                continue
            lowered = value.lower()
            if lowered == "true":
                value = True
            elif lowered == "false":
                value = False
            elif lowered == "null":
                value = None
            elif value[:1] in ("'", '"'):
                value = value[1:-1]
            else:
                try:
                    value = float(value) if "." in value else int(value)
                except ValueError:
                    pass
            raw[key] = value
        # Current cloud pages wrap temperature settings in FloatValue/ByteArray.
        # Decode only these named objects; never use the requested target as readback.
        for key in ("DayTemperature", "NightTemperature"):
            pattern = rf'"{key}"\s*:\s*(\{{)'
            for match in re.finditer(pattern, page.text):
                try:
                    setting, _ = json.JSONDecoder().raw_decode(page.text[match.start(1):])
                except ValueError:
                    continue
                value = setting.get("FloatValue") if isinstance(setting, dict) else None
                if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
                    raw[key] = value
        out["tng"] = raw
        for key in ("LastSettingsNotConfirmed", "DayTemperature", "NightTemperature"):
            if key in raw:
                out[key] = raw[key]

        out["settings"] = self._read_settings()
        out["heatpump"], samples = self._read_telemetry()
        self._telemetry_records = self._telemetry_history(samples, out["settings"])
        self._audit_history()
        return out

    def _audit_history(self) -> None:
        """Revisit one historical day per existing poll to discover source corrections."""
        if self.storage is None:
            return
        days = self.storage.days(self.name)
        if not days:
            return
        day = self.telemetry_state.get('audit_day') or days[0]
        start = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo(self.config.get('system.timezone', 'Europe/Prague')))
        end = start + timedelta(days=1)
        today = now_local().date()
        if start.date() >= today:
            start = datetime.fromisoformat(days[0]).replace(tzinfo=start.tzinfo)
            end = start + timedelta(days=1)
        endpoint = self.tng['endpoints']['heatpump_data'].format(
            heatpump_hash=self.tng.get('heatpump_hash', ''),
            from_ms=int(start.timestamp() * 1000), to_ms=int(end.timestamp() * 1000))
        try:
            samples = self._get(urljoin(self.tng['base_url'], endpoint), accept='*/*').json().get('First') or []
            self._telemetry_records.extend(self._telemetry_history(samples, {}))
            self._pending_audit_day = end.date().isoformat()
        except Exception as exc:  # noqa: BLE001 - a historical audit must not discard current telemetry
            self.log.warning('history_audit_failed | day=%s error=%s', day, type(exc).__name__)

    def _read_settings(self) -> dict:
        endpoint = self.tng["endpoints"].get(
            "installations_page", "/Pages/Account/MyInstallations?HeatPumpHash={heatpump_hash}")
        url = urljoin(self.tng["base_url"],
                      endpoint.format(heatpump_hash=self.tng.get("heatpump_hash", "")))
        response = self._get(url, accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
        match = HEATPUMP_RE.search(response.text)
        if not match:
            self.log.warning("settings_not_found | page=MyInstallations")
            return {}

        heatpump = json.loads(match.group(1))
        settings = heatpump.get("Settings") or {}
        boiler_set = settings.get("BoilerSet") or {}
        boiler_temp = settings.get("BoilerTemp") or {}
        heat_set = settings.get("HeatSet") or {}
        heat_temp = settings.get("HeatTemp_Const") or {}
        return {
            "boiler_on": boiler_set.get("Boiler"),
            "boiler_set_temperature": boiler_temp.get("FloatValue", boiler_temp.get("ShortValue")),
            "boiler_sensor": boiler_set.get("Sensor"),
            "boiler_boost": boiler_set.get("Boost"),
            "heating_on": heat_set.get("Heat"),
            "external_circulation_pump": heat_set.get("ExternalCirculationPump"),
            "heating_set_temperature": heat_temp.get("FloatValue", heat_temp.get("ShortValue")),
            "heating_mode": heat_set.get("HeatingMode"),
            "equit_curve": settings.get("EquitCurve"),
            "last_settings_not_confirmed": heatpump.get("LastSettingsNotConfirmed"),
            "advanced_settings_not_confirmed": heatpump.get("AdvancedSettingsNotConfirmed"),
        }

    def _read_telemetry(self) -> tuple[dict, list[dict]]:
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        bootstrap = int(self.config.get("tng.telemetry_bootstrap_seconds", 3600))
        overlap = int(self.config.get("tng.telemetry_overlap_seconds", 120))
        from_ms = now_ms - bootstrap * 1000
        cursor = parse_iso(self.telemetry_state.get("last_sample_time"))
        if cursor is not None:
            from_ms = max(0, int(cursor.timestamp() * 1000) - overlap * 1000)

        endpoint = self.tng["endpoints"]["heatpump_data"].format(
            heatpump_hash=self.tng.get("heatpump_hash", ""), from_ms=from_ms, to_ms=now_ms)
        response = self._get(urljoin(self.tng["base_url"], endpoint), accept="*/*")
        samples = response.json().get("First") or []
        if not samples:
            self.log.warning("telemetry_empty | from_ms=%s to_ms=%s", from_ms, now_ms)
            return {"sample_time": None}, []

        last = max(samples, key=lambda row: parse_iso(row.get('time')) or datetime.min.replace(tzinfo=UTC))
        return {
            "sample_time": last.get("time"),
            "outside_temperature": self._tenths(last, "t"),
            "water_output_temperature": self._tenths(last, "tw"),
            "boiler_temperature": self._tenths(last, "tb"),
            "room_temperature": self._tenths(last, "tt"),
        }, samples

    @staticmethod
    def _tenths(sample: dict, key: str):
        """Telemetrie TNG chodí v desetinách stupně."""
        value = sample.get(key)
        return None if value is None else value / 10.0

    def _telemetry_history(self, samples: list[dict], settings: dict) -> list[dict]:
        """Keep overlap for corrections; persistence owns dedup and the cursor."""
        records: list[dict] = []

        for sample in samples:
            stamp = parse_iso(sample.get("time"))
            if stamp is None:
                continue
            records.append({
                "timestamp": to_iso(stamp.astimezone(ZoneInfo(self.config.get('system.timezone', 'Europe/Prague')))),
                "source": self.name,
                "sample_time": sample.get("time"),
                "outside_temperature": self._tenths(sample, "t"),
                "water_output_temperature": self._tenths(sample, "tw"),
                "boiler_temperature": self._tenths(sample, "tb"),
                "room_temperature": self._tenths(sample, "tt"),
                "boiler_on": None,
                "boiler_set_temperature": None,
                "boiler_sensor": None,
                "boiler_boost": None,
                "heating_on": None,
                "heating_set_temperature": None,
                "heating_mode": None,
                "equit_curve": None,
            })
        return records

    def _persist(self, values: dict, sample: Sample) -> None:
        if self.storage is None:
            return
        self.storage.write_current(self.name, sample.to_dict())
        merge_history(self.storage, self.name, self._telemetry_records)
        before = dict(self.telemetry_state)
        if self._telemetry_records:
            newest = max(self._telemetry_records, key=lambda row: parse_iso(row['sample_time']))['sample_time']
            previous = self.telemetry_state.get('last_sample_time')
            if previous is None or parse_iso(newest) > parse_iso(previous):
                self.telemetry_state['last_sample_time'] = newest
        if self._pending_audit_day:
            self.telemetry_state['audit_day'] = self._pending_audit_day
        if before != self.telemetry_state:
            try:
                self._save_state()
            except Exception:
                self.telemetry_state = before
                raise

    def history_targets(self, values: dict, sample: Sample) -> list[tuple[str, dict]]:
        return [(self.name, record) for record in self._telemetry_records]

    # --- change-gate --------------------------------------------------------
    def _seconds_since_last_post(self, kind: str) -> float | None:
        value = self.change_gate[kind].get("last_post_at")
        if not value:
            return None

        stamp = parse_iso(value)
        if stamp is None:
            self.log.warning(
                "invalid_last_post_at | kind=%s value=%r | fail_safe_elapsed=0",
                kind, value
            )
            return 0.0

        return max(0.0, (now_local() - stamp).total_seconds())

    def _gate_update(self, kind: str, pending_flag) -> None:
        """Sleduje potvrzovací cyklus TNG: po zápisu má přijít TRUE a pak FALSE."""
        gate = self.change_gate[kind]
        if not gate["awaiting_confirmation"]:
            return
        if pending_flag is True:
            if not gate["seen_pending"]:
                gate["seen_pending"] = True
                self._save_state()
                self.log.info("TNG_CONFIRM | phase=TRUE | gate=WAITING_FALSE")
                self._confirmation_audit(kind, 'pending_seen')
            return
        if pending_flag is False and gate["seen_pending"]:
            gate["awaiting_confirmation"] = False
            gate["seen_pending"] = False
            self._save_state()
            self.log.info("TNG_CONFIRM | phase=FALSE | confirmed=true | gate=GUARD")
            self._confirmation_audit(kind, 'confirmed_cycle')
        elif pending_flag is False:
            # Restart procesu mohl fázi TRUE minout; po uplynutí guardu stačí FALSE.
            elapsed = self._seconds_since_last_post(kind)
            minimum = int(self.config.get("tng.minimum_change_interval_seconds", 900))
            if elapsed is not None and elapsed >= minimum:
                gate["awaiting_confirmation"] = False
                self._save_state()
                self.log.info("TNG_CONFIRM_RECOVERY | pending=false | elapsed=%ds | confirmed=true", int(elapsed))
                self._confirmation_audit(kind, 'confirmed_recovery')

    def _gate_status(self, kind: str, pending_flag: bool | None) -> str:
        gate = self.change_gate[kind]
        awaiting = gate["awaiting_confirmation"]
        seen = gate["seen_pending"]
        elapsed = self._seconds_since_last_post(kind)
        minimum = int(self.config.get("tng.minimum_change_interval_seconds", 900))

        if awaiting:
            if not seen:
                return "WAITING_TRUE"
            return "WAITING_FALSE"

        if pending_flag is True:
            return "TNG_PENDING"

        if elapsed is not None and elapsed < minimum:
            return f"GUARD elapsed={int(elapsed)}s/{minimum}s"

        return "READY"

    def _next_schedule_target(self, section: dict, moment: datetime) -> str | None:
        original_section = section
        section = effective_schedule(section, moment)
        if not section or not section.get("enabled"):
            return None
        schedule = section.get("schedule") or []
        if not schedule:
            return None

        boundaries: set[str] = set()
        for window in schedule:
            if window.get("from"):
                boundaries.add(window["from"])
            if window.get("to"):
                boundaries.add(window["to"])

        if not boundaries:
            return None

        base = moment.replace(second=0, microsecond=0)
        nearest_dt: datetime | None = None

        for hhmm in boundaries:
            try:
                hour, minute = (int(part) for part in hhmm.split(":"))
            except (ValueError, AttributeError):
                continue
            if hour == 24 and minute == 0:
                candidate = (base + timedelta(days=1)).replace(hour=0, minute=0)
            elif 0 <= hour <= 23 and 0 <= minute <= 59:
                candidate = base.replace(hour=hour, minute=minute)
            else:
                continue
            if candidate <= moment:
                candidate += timedelta(days=1)
            if nearest_dt is None or candidate < nearest_dt:
                nearest_dt = candidate

        if nearest_dt is None:
            return None

        time_str = nearest_dt.strftime("%H:%M")
        temp_after = scheduled_value(original_section, nearest_dt + timedelta(seconds=1))
        if temp_after is None:
            return None
        return f"{time_str}->{_fmt_temp(temp_after)}"

    def log_status(self, state: dict, moment: datetime | None = None) -> None:
        try:
            moment = moment or now_local()
            heatpump = state.get("heatpump") or {}
            settings = state.get("settings") or {}
            boiler_section = self.config.section("tng.boiler") or self.config.get("tng.boiler", {})
            heating_section = self.config.section("tng.heating") or self.config.get("tng.heating", {})

            boiler = heatpump.get("boiler_temperature")
            boiler_set = settings.get("boiler_set_temperature")
            boiler_target = scheduled_value(boiler_section, moment) if boiler_section.get("enabled") else None
            outside = heatpump.get("outside_temperature")
            water = heatpump.get("water_output_temperature")
            room = heatpump.get("room_temperature")
            pending = settings.get("last_settings_not_confirmed")
            gate = self._gate_status("basic", pending)
            next_boiler = self._next_schedule_target(boiler_section, moment)

            parts_boiler = [
                "TNG_STATUS",
                f"boiler={_fmt_temp(boiler)}",
                f"set={_fmt_temp(boiler_set)}",
                f"target={_fmt_temp(boiler_target)}",
                f"outside={_fmt_temp(outside)}",
                f"water={_fmt_temp(water)}",
                f"pending={_fmt_bool(pending)}",
                f"gate={gate}",
            ]
            if next_boiler:
                parts_boiler.append(f"next={next_boiler}")

            headers_boiler = ["Boiler", "Set", "Target", "Outside", "Water", "Pending", "Gate", "Next"]
            row_boiler = [
                _fmt_temp(boiler),
                _fmt_temp(boiler_set),
                _fmt_temp(boiler_target),
                _fmt_temp(outside),
                _fmt_temp(water),
                _fmt_bool(pending),
                gate,
                next_boiler or "-",
            ]
            table_boiler = _format_txt_table(headers_boiler, row_boiler)

            heating_set = settings.get("heating_set_temperature")
            heating_target = scheduled_value(heating_section, moment) if heating_section.get("enabled") else None
            next_heating = self._next_schedule_target(heating_section, moment)

            parts_heating = [
                "TNG_HEATING_STATUS",
                f"water={_fmt_temp(water)}",
                f"room={_fmt_temp(room)}",
                f"set={_fmt_temp(heating_set)}",
                f"target={_fmt_temp(heating_target)}",
                f"outside={_fmt_temp(outside)}",
                f"pending={_fmt_bool(pending)}",
                f"gate={gate}",
            ]
            if next_heating:
                parts_heating.append(f"next={next_heating}")

            headers_heating = ["Water", "Room", "Set", "Target", "Outside", "Pending", "Gate", "Next"]
            row_heating = [
                _fmt_temp(water),
                _fmt_temp(room),
                _fmt_temp(heating_set),
                _fmt_temp(heating_target),
                _fmt_temp(outside),
                _fmt_bool(pending),
                gate,
                next_heating or "-",
            ]
            table_heating = _format_txt_table(headers_heating, row_heating)

            self.log.info(
                "\n" +
                " | ".join(parts_boiler) + "\n" + table_boiler + "\n" +
                " | ".join(parts_heating) + "\n" + table_heating
            )
        except Exception as exc:  # noqa: BLE001
            self.log.warning("status_log_failed | error=%s", exc)

    def can_post(self, kind: str, pending_flag) -> tuple[bool, str]:
        self._gate_update(kind, pending_flag)
        gate = self.change_gate[kind]
        if pending_flag is True:
            return False, "TNG reports LastSettingsNotConfirmed=true"
        if gate["awaiting_confirmation"]:
            return False, "waiting for TNG confirmation cycle TRUE -> FALSE"
        minimum = int(self.config.get("tng.minimum_change_interval_seconds", 900))
        elapsed = self._seconds_since_last_post(kind)
        if elapsed is not None and elapsed < minimum:
            return False, f"minimum change interval not reached ({int(elapsed)}s/{minimum}s)"
        return True, "ok"

    def _mark_posted(self, kind: str, requested: dict | None = None) -> None:
        gate = self.change_gate[kind]
        gate["last_post_at"] = to_iso(now_local())
        gate["awaiting_confirmation"] = True
        gate["seen_pending"] = False
        gate["last_requested"] = requested
        self._save_state()

    # --- zápis --------------------------------------------------------------
    def command_status(self) -> dict:
        return {kind: {key: gate.get(key) for key in
                       ('last_post_at', 'awaiting_confirmation', 'seen_pending', 'last_requested')}
                for kind, gate in self.change_gate.items()}

    def _confirmation_audit(self, kind, phase):
        if self.storage:
            try:
                self.storage.append('tng_commands', {'timestamp': to_iso(now_local()),
                    'source': 'tng_commands', 'kind': kind, 'phase': phase,
                    'last_post_at': self.change_gate[kind]['last_post_at'],
                    'requested': self.change_gate[kind]['last_requested']})
            except OSError as exc:
                self.log.warning('command_audit_failed | error=%s', type(exc).__name__)

    def _command_audit(self, record: dict, *, publish: bool = True) -> None:
        if self.storage is None:
            return
        try:
            self.storage.append('tng_commands', record)
            if publish:
                self.storage.write_current('tng_command', record)
        except Exception as exc:  # noqa: BLE001 - diagnostics cannot change control
            # An audit failure must not change the established device gate.
            self.log.warning('command_audit_failed | error=%s', type(exc).__name__)

    def post_json(self, endpoint: str, payload: dict, kind: str) -> int:
        # Persist only known setting fields, never URL/hash/cookies/credentials.
        allowed = {'HeatSet', 'HeatTemp_Const', 'BoilerSet', 'BoilerTemp', 'PoolSet', 'PoolTemp',
                   'HeatTempEqCustom_P20', 'HeatTempEqCustom_P10', 'HeatTempEqCustom_P0',
                   'HeatTempEqCustom_M10', 'HeatTempEqCustom_M20', 'AccSecure', 'DayTemperature'}
        record = {'timestamp': to_iso(now_local()), 'source': 'tng_commands',
                  'command_id': uuid4().hex, 'kind': kind, 'endpoint': endpoint,
                  'requested': {k: copy.deepcopy(v) for k, v in payload.items() if k in allowed},
                  'write_enabled': bool(self.config.get('tng.write_enabled', False)),
                  'phase': 'requested'}
        self._command_audit(record)
        try:
            status = self._post_json_http(endpoint, payload, kind)
        except Exception as exc:  # noqa: BLE001 - audit and re-raise original behavior
            self._command_audit({**record, 'timestamp': to_iso(now_local()),
                                 'phase': 'failed', 'error_type': type(exc).__name__})
            raise
        self._command_audit({**record, 'timestamp': to_iso(now_local()), 'http_status': status,
                             'phase': 'sent' if record['write_enabled'] else 'dry_run'})
        return status

    def _post_json_http(self, endpoint: str, payload: dict, kind: str) -> int:
        self.ensure_login()
        headers = copy.deepcopy(self.tng.get("headers", {}))
        headers["Content-Type"] = "application/json; charset=UTF-8"
        if not self.config.get("tng.write_enabled", False):
            self.log.info("dry_run | kind=%s payload=%s", kind,
                          json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            return 204

        response = self.session.post(self.url(endpoint), headers=headers, json=payload,
                                     timeout=self.timeout)
        if response.status_code in (401, 403):
            self.session.cookies.clear()
            self.login()
            response = self.session.post(self.url(endpoint), headers=headers, json=payload,
                                         timeout=self.timeout)
        self.log.info("post | kind=%s http=%s", kind, response.status_code)
        if response.status_code != 204:
            raise RuntimeError(f"{kind}: expected HTTP 204, got {response.status_code}")
        return response.status_code

    def apply(self, state: dict | None = None, *, moment: datetime | None = None) -> list[str]:
        """Srovná nastavení TNG s rozvrhem. Vrací seznam provedených nebo přeskočených akcí."""
        moment = moment or now_local()
        state = state or {}
        settings = state.get("settings") or {}
        heatpump = state.get("heatpump") or {}
        actions: list[str] = []
        pump = settings.get('external_circulation_pump')
        pump_signature = (pump, settings.get('heating_on'), settings.get('boiler_on'))
        if pump_signature != getattr(self, '_pump_observation', None):
            self._command_audit(dict(timestamp=to_iso(moment), source='tng_commands',
                                     phase='circulation_configuration',
                                     external_circulation_pump=pump,
                                     heating_on=settings.get('heating_on'), boiler_on=settings.get('boiler_on'),
                                     pending=settings.get('last_settings_not_confirmed'),
                                     origin='cloud_settings_readback', pump_run_measured=False), publish=False)
            self._pump_observation = pump_signature
        # Let the sole resolver see the confirmation from THIS read, rather
        # than retaining a restoring cycle until a later polling pass.
        self._gate_update("basic", settings.get("last_settings_not_confirmed"))
        self._gate_update("thermostat", state.get("LastSettingsNotConfirmed"))
        plan = self.planner.prepare_tng(self, state, moment)
        if plan is None:
            return ['skip:controller:disabled']
        boiler = self.config.section("tng.boiler") or self.config.get("tng.boiler", {})
        heating = self.config.get("tng.heating", {})
        thermostat = self.config.get("tng.thermostat", {})

        if boiler.get("enabled") or heating.get("enabled"):
            payload = copy.deepcopy(self.config.get("tng.basic_settings_template", {}))
            matches = True
            if isinstance(settings.get('external_circulation_pump'), bool):
                payload.setdefault('HeatSet', {})['ExternalCirculationPump'] = settings['external_circulation_pump']
            mode = plan['mode']
            if mode is not None:
                heat_on = mode == "heating" and bool(heating.get("enabled"))
                boiler_on = mode == "boiler" and bool(boiler.get("enabled"))
                payload.setdefault("HeatSet", {})["Heat"] = heat_on
                payload.setdefault("BoilerSet", {})["Boiler"] = boiler_on
                if (settings.get("heating_on") != heat_on
                        or settings.get("boiler_on") != boiler_on):
                    matches = False
            if boiler.get("enabled"):
                desired = plan['boiler_temperature']
                if mode is not None and mode != "boiler":
                    desired = settings.get("boiler_set_temperature", desired)
                payload["BoilerTemp"] = desired
                if settings.get("boiler_set_temperature") != desired:
                    matches = False
            if heating.get("enabled"):
                desired = plan['heating_temperature']
                if mode is not None and mode != "heating":
                    desired = settings.get("heating_set_temperature", desired)
                payload["HeatTemp_Const"] = desired
                if settings.get("heating_set_temperature") != desired:
                    matches = False

            signature = json.dumps(payload, sort_keys=True)
            pending = settings.get("last_settings_not_confirmed")
            self._gate_update("basic", pending)
            if matches:
                self.pending_sent.pop("basic", None)
            elif (self.pending_sent.get("basic") == signature
                  and self.change_gate["basic"]["awaiting_confirmation"]):
                actions.append("skip:basic:awaiting_confirmation")
                if boiler.get("enabled") and settings.get("boiler_set_temperature") != payload.get("BoilerTemp"):
                    current_str = _fmt_temp(settings.get("boiler_set_temperature"))
                    target_str = _fmt_temp(payload.get("BoilerTemp"))
                    self.log.info("TNG_SET_BOILER_SKIP | current_set=%s | target=%s | reason=waiting_for_confirmation",
                                  current_str, target_str)
                if heating.get("enabled") and settings.get("heating_set_temperature") != payload.get("HeatTemp_Const"):
                    current_str = _fmt_temp(settings.get("heating_set_temperature"))
                    target_str = _fmt_temp(payload.get("HeatTemp_Const"))
                    self.log.info("TNG_SET_HEATING_SKIP | current_set=%s | target=%s | reason=waiting_for_confirmation",
                                  current_str, target_str)
            else:
                allowed, reason = self.can_post("basic", pending)
                if allowed:
                    if boiler.get("enabled") and settings.get("boiler_set_temperature") != payload.get("BoilerTemp"):
                        current_str = _fmt_temp(settings.get("boiler_set_temperature"))
                        target_str = _fmt_temp(payload.get("BoilerTemp"))
                        actual_str = _fmt_temp(heatpump.get("boiler_temperature"))
                        self.log.info("TNG_SET_BOILER | current_set=%s | target=%s | actual=%s",
                                      current_str, target_str, actual_str)

                    if heating.get("enabled") and settings.get("heating_set_temperature") != payload.get("HeatTemp_Const"):
                        current_str = _fmt_temp(settings.get("heating_set_temperature"))
                        target_str = _fmt_temp(payload.get("HeatTemp_Const"))
                        actual_str = _fmt_temp(heatpump.get("water_output_temperature"))
                        self.log.info("TNG_SET_HEATING | current_set=%s | target=%s | actual=%s",
                                      current_str, target_str, actual_str)

                    self.post_json("basic_settings", payload, "BASIC_SETTINGS")
                    self.pending_sent["basic"] = signature
                    self._mark_posted("basic", {"boiler_temperature": payload.get("BoilerTemp"),
                                                "heating_temperature": payload.get("HeatTemp_Const")})

                    if boiler.get("enabled") and settings.get("boiler_set_temperature") != payload.get("BoilerTemp"):
                        target_str = _fmt_temp(payload.get("BoilerTemp"))
                        gate_str = self._gate_status("basic", pending)
                        self.log.info("TNG_SET_BOILER_OK | target=%s | http=204 | gate=%s",
                                      target_str, gate_str)

                    if heating.get("enabled") and settings.get("heating_set_temperature") != payload.get("HeatTemp_Const"):
                        target_str = _fmt_temp(payload.get("HeatTemp_Const"))
                        gate_str = self._gate_status("basic", pending)
                        self.log.info("TNG_SET_HEATING_OK | target=%s | http=204 | gate=%s",
                                      target_str, gate_str)
                    actions.append("post:basic")
                else:
                    actions.append(f"skip:basic:{reason}")
                    if boiler.get("enabled") and settings.get("boiler_set_temperature") != payload.get("BoilerTemp"):
                        current_str = _fmt_temp(settings.get("boiler_set_temperature"))
                        target_str = _fmt_temp(payload.get("BoilerTemp"))
                        minimum = int(self.config.get("tng.minimum_change_interval_seconds", 900))
                        elapsed = self._seconds_since_last_post("basic")
                        if "minimum change interval" in reason or (elapsed is not None and elapsed < minimum and not self.change_gate["basic"]["awaiting_confirmation"]):
                            elapsed_str = f"{int(elapsed)}s" if elapsed is not None else "0s"
                            self.log.info("TNG_SET_BOILER_SKIP | current_set=%s | target=%s | reason=minimum_interval | elapsed=%s | minimum=%ds",
                                          current_str, target_str, elapsed_str, minimum)
                        else:
                            self.log.info("TNG_SET_BOILER_SKIP | current_set=%s | target=%s | reason=waiting_for_confirmation",
                                          current_str, target_str)

                    if heating.get("enabled") and settings.get("heating_set_temperature") != payload.get("HeatTemp_Const"):
                        current_str = _fmt_temp(settings.get("heating_set_temperature"))
                        target_str = _fmt_temp(payload.get("HeatTemp_Const"))
                        minimum = int(self.config.get("tng.minimum_change_interval_seconds", 900))
                        elapsed = self._seconds_since_last_post("basic")
                        if "minimum change interval" in reason or (elapsed is not None and elapsed < minimum and not self.change_gate["basic"]["awaiting_confirmation"]):
                            elapsed_str = f"{int(elapsed)}s" if elapsed is not None else "0s"
                            self.log.info("TNG_SET_HEATING_SKIP | current_set=%s | target=%s | reason=minimum_interval | elapsed=%s | minimum=%ds",
                                          current_str, target_str, elapsed_str, minimum)
                        else:
                            self.log.info("TNG_SET_HEATING_SKIP | current_set=%s | target=%s | reason=waiting_for_confirmation",
                                          current_str, target_str)

        if thermostat.get("enabled"):
            payload = copy.deepcopy(self.config.get("tng.thermostat_settings_template", {}))
            # Defense at the sole writer boundary, also for legacy schedules.
            floor_active = (plan.get('floor_check') or {}).get('phase') in ('requesting', 'testing', 'reheating')
            payload['DayTemperature'] = room_setpoint(plan['room_target'], maximum=24 if floor_active else 21.7)
            if 'NightTemperature' in payload:
                night = room_setpoint(payload['NightTemperature'])
                # Preserve an already-supported JSON representation/signature.
                if night != payload['NightTemperature']:
                    payload['NightTemperature'] = night
            signature = json.dumps(payload, sort_keys=True)
            signature_hash = sha256(signature.encode()).hexdigest()
            pending = state.get("LastSettingsNotConfirmed")
            self._gate_update("thermostat", pending)
            actual_target = state.get("DayTemperature")
            if (pending is False and not self.change_gate["thermostat"]["awaiting_confirmation"]
                    and (self.change_gate["thermostat"].get("last_requested") or {}).get("payload_signature") == signature_hash
                    and isinstance(actual_target, (int, float)) and not isinstance(actual_target, bool)
                    and isinstance(plan["room_target"], (int, float))
                    and abs(actual_target - payload["DayTemperature"]) < 0.05):
                # A confirmed matching readback survives restart without a
                # redundant POST that would reopen the 900s confirmation gate.
                self.pending_sent["thermostat"] = signature
                actions.append("skip:thermostat:confirmed_readback")
            elif (self.pending_sent.get("thermostat") == signature
                    and self.change_gate["thermostat"]["awaiting_confirmation"]):
                actions.append("skip:thermostat:awaiting_confirmation")
            elif self.pending_sent.get("thermostat") != signature:
                allowed, reason = self.can_post("thermostat", pending)
                if allowed:
                    self.post_json("thermostat_settings", payload, "THERMOSTAT_SETTINGS")
                    self.pending_sent["thermostat"] = signature
                    self._mark_posted("thermostat", {"day_temperature": payload.get("DayTemperature"),
                                                     "payload_signature": signature_hash})
                    actions.append("post:thermostat")
                else:
                    actions.append(f"skip:thermostat:{reason}")
        return actions

    def _comfort_operation(self, moment: datetime) -> str | None:
        mode = scheduled_operation(self.config.get('tng.operation', {}), moment)
        if (mode == 'boiler' and self.comfort_state.get('active')
                and self.config.get('tng.heating.enabled', False)):
            return 'heating'
        return mode

    def request_boiler_temperature(self, temperature: float, state: dict) -> tuple[bool, str]:
        """Jednorázový požadavek controlleru na teplotu TUV – prochází stejným gate."""
        if getattr(self.planner, 'central_controller', False):
            return False, 'central_controller_required'
        settings = (state or {}).get("settings") or {}
        heatpump = (state or {}).get("heatpump") or {}
        mode = self._comfort_operation(now_local())
        if mode is not None and mode != "boiler":
            return False, "exclusive_operation_window"
        if settings.get("boiler_set_temperature") == temperature:
            return False, "already_set"
        allowed, reason = self.can_post("basic", settings.get("last_settings_not_confirmed"))
        if not allowed:
            current_str = _fmt_temp(settings.get("boiler_set_temperature"))
            target_str = _fmt_temp(temperature)
            minimum = int(self.config.get("tng.minimum_change_interval_seconds", 900))
            elapsed = self._seconds_since_last_post("basic")
            if "minimum change interval" in reason or (elapsed is not None and elapsed < minimum and not self.change_gate["basic"]["awaiting_confirmation"]):
                elapsed_str = f"{int(elapsed)}s" if elapsed is not None else "0s"
                self.log.info("TNG_SET_BOILER_SKIP | current_set=%s | target=%s | reason=minimum_interval | elapsed=%s | minimum=%ds",
                              current_str, target_str, elapsed_str, minimum)
            else:
                self.log.info("TNG_SET_BOILER_SKIP | current_set=%s | target=%s | reason=waiting_for_confirmation",
                              current_str, target_str)
            return False, reason

        current_str = _fmt_temp(settings.get("boiler_set_temperature"))
        target_str = _fmt_temp(temperature)
        actual_str = _fmt_temp(heatpump.get("boiler_temperature"))
        self.log.info("TNG_SET_BOILER | current_set=%s | target=%s | actual=%s",
                      current_str, target_str, actual_str)

        payload = copy.deepcopy(self.config.get("tng.basic_settings_template", {}))
        payload["BoilerTemp"] = temperature
        if mode is not None:
            payload.setdefault("HeatSet", {})["Heat"] = False
            payload.setdefault("BoilerSet", {})["Boiler"] = True
            if settings.get("heating_set_temperature") is not None:
                payload["HeatTemp_Const"] = settings["heating_set_temperature"]
        self.post_json("basic_settings", payload, "BASIC_SETTINGS")
        self._mark_posted("basic", {"boiler_temperature": temperature})

        gate_str = self._gate_status("basic", settings.get("last_settings_not_confirmed"))
        self.log.info("TNG_SET_BOILER_OK | target=%s | http=204 | gate=%s",
                      target_str, gate_str)
        return True, "ok"

    def request_heating_temperature(self, temperature: float, state: dict) -> tuple[bool, str]:
        """Jednorázový požadavek controlleru na konstantní teplotu topení – prochází stejným gate."""
        if getattr(self.planner, 'central_controller', False):
            return False, 'central_controller_required'
        settings = (state or {}).get("settings") or {}
        heatpump = (state or {}).get("heatpump") or {}
        mode = self._comfort_operation(now_local())
        if mode is not None and mode != "heating":
            return False, "exclusive_operation_window"
        if settings.get("heating_set_temperature") == temperature:
            return False, "already_set"
        allowed, reason = self.can_post("basic", settings.get("last_settings_not_confirmed"))
        if not allowed:
            current_str = _fmt_temp(settings.get("heating_set_temperature"))
            target_str = _fmt_temp(temperature)
            minimum = int(self.config.get("tng.minimum_change_interval_seconds", 900))
            elapsed = self._seconds_since_last_post("basic")
            if "minimum change interval" in reason or (elapsed is not None and elapsed < minimum and not self.change_gate["basic"]["awaiting_confirmation"]):
                elapsed_str = f"{int(elapsed)}s" if elapsed is not None else "0s"
                self.log.info("TNG_SET_HEATING_SKIP | current_set=%s | target=%s | reason=minimum_interval | elapsed=%s | minimum=%ds",
                              current_str, target_str, elapsed_str, minimum)
            else:
                self.log.info("TNG_SET_HEATING_SKIP | current_set=%s | target=%s | reason=waiting_for_confirmation",
                              current_str, target_str)
            return False, reason

        current_str = _fmt_temp(settings.get("heating_set_temperature"))
        target_str = _fmt_temp(temperature)
        actual_str = _fmt_temp(heatpump.get("water_output_temperature"))
        self.log.info("TNG_SET_HEATING | current_set=%s | target=%s | actual=%s",
                      current_str, target_str, actual_str)

        payload = copy.deepcopy(self.config.get("tng.basic_settings_template", {}))
        payload["HeatTemp_Const"] = temperature
        if mode is not None:
            payload.setdefault("HeatSet", {})["Heat"] = True
            payload.setdefault("BoilerSet", {})["Boiler"] = False
            if settings.get("boiler_set_temperature") is not None:
                payload["BoilerTemp"] = settings["boiler_set_temperature"]
        self.post_json("basic_settings", payload, "BASIC_SETTINGS")
        self._mark_posted("basic", {"heating_temperature": temperature})

        gate_str = self._gate_status("basic", settings.get("last_settings_not_confirmed"))
        self.log.info("TNG_SET_HEATING_OK | target=%s | http=204 | gate=%s",
                      target_str, gate_str)
        return True, "ok"
