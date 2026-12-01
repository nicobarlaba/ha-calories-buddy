"""Per-person DataUpdateCoordinator syncing mapped HA sensors with domain core."""

from __future__ import annotations

import asyncio
import logging
import time as time_mod
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    AdaptiveState,
    BiometricSnapshot,
    CompletedActivity,
    DailyTotals,
    MealLog,
    MealPlanItem,
    PersonProfile,
    PlanItemStatus,
    ScheduledCalendarWorkout,
    TDEEEngineType,
    WorkoutScheduleItem,
)
from custom_components.ha_calories_buddy.core.physiology.bmr import calculate_bmr
from custom_components.ha_calories_buddy.core.physiology.targets import (
    TargetResult,
    calculate_daily_targets,
)
from custom_components.ha_calories_buddy.core.physiology.tdee import (
    TDEEResult,
    calculate_adaptive_tdee,
    calculate_static_tdee,
    calculate_wearable_dynamic_tdee,
    update_ema,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    default_slots_for_language,
    extract_logged_slot_keys,
    is_slot_expired_for_today,
)
from custom_components.ha_calories_buddy.core.storage.meal_repo import (
    compute_daily_totals_from_meals,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text
from custom_components.ha_calories_buddy.runtime import DomainRuntime
from custom_components.ha_calories_buddy.units_ha import (
    INVALID_STATES,
    read_body_fat_pct,
    read_energy_kcal,
    read_steps,
    read_weight_kg,
)

_LOGGER = get_logger(__name__)
_CALENDAR_CACHE_TTL_S = 900.0
_CALENDAR_FETCH_TIMEOUT_S = 5.0
_BUDGET_REACHED_KCAL = 100.0
_BUDGET_REACHED_PCT = 0.05


@dataclass
class PersonDashboardState:
    """Computed daily state exposed by sensors and WebSocket dashboard."""

    profile: PersonProfile
    today: date
    weight_kg: float
    body_fat_pct: float | None
    active_kcal: float | None
    total_kcal: float | None
    steps: int | None
    tdee: TDEEResult
    targets: TargetResult
    totals: DailyTotals
    meals: list[MealLog]
    planned_today: list[MealPlanItem]
    latest_weight_kg: float | None = None
    weight_source: str = "initial"
    weight_entity_id: str | None = None
    weight_entity_name: str | None = None
    weight_sensor_available: bool = False
    body_fat_source: str = "none"
    body_fat_entity_id: str | None = None
    body_fat_entity_name: str | None = None
    body_fat_sensor_available: bool = False
    weight_ema_kg: float | None = None
    body_fat_ema_pct: float | None = None
    is_training_day: bool = False
    training_day_source: str = "rest"
    today_workouts: list[WorkoutScheduleItem] = field(default_factory=list)
    calendar_workouts: list[ScheduledCalendarWorkout] = field(default_factory=list)
    calendar_workouts_by_date: dict[date, list[ScheduledCalendarWorkout]] = field(
        default_factory=dict
    )
    recent_activities: list[CompletedActivity] = field(default_factory=list)
    planned_today_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class DateDashboardContext:
    """Date-specific dashboard context supporting both today and historical/future dates."""

    target_date: date
    today: date
    is_today: bool
    tdee: TDEEResult
    targets: TargetResult
    meals: list[MealLog]
    totals: DailyTotals
    planned_items: list[MealPlanItem]
    planned_payload: list[dict[str, Any]]
    planned_today_meta: dict[str, Any]
    workouts: dict[str, Any]
    biometrics: dict[str, Any]
    latest_weight_kg: float | None
    is_training_day: bool
    training_day_source: str


def _entity_friendly_name(hass: HomeAssistant, entity_id: str | None) -> str | None:
    if not entity_id:
        return None
    st = hass.states.get(entity_id)
    if st is not None:
        fname = st.attributes.get("friendly_name")
        if isinstance(fname, str) and fname.strip():
            return fname.strip()
    return entity_id


def _parse_colon_duration_min(raw: str) -> float | None:
    parts = [p.strip() for p in raw.split(":")]
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 3:
        return round(nums[0] * 60.0 + nums[1] + nums[2] / 60.0, 1)
    if len(nums) == 2:
        return round(nums[0] + nums[1] / 60.0, 1)
    return None


def _parse_duration_min(raw: Any, *, default_unit: str = "auto") -> float | None:
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    if isinstance(raw, str) and ":" in raw:
        return _parse_colon_duration_min(raw)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val < 0.0:
        return None
    if default_unit == "min":
        return round(val, 1)
    if default_unit == "sec":
        if val > 86400.0:
            return round(val / 60000.0, 1)
        return round(val / 60.0, 1)
    if val > 20000.0:  # Garmin milliseconds
        return round(val / 60000.0, 1)
    if val > 240.0:  # Seconds
        return round(val / 60.0, 1)
    return round(val, 1)


def _activity_type_label(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("typeKey") or raw.get("type") or "other")
    return str(raw or "other")


def _parse_activity_start_time(raw: dict[str, Any]) -> str | None:
    """Extract an ISO start timestamp string from Garmin/Strava/generic activity payloads."""
    raw_start: Any = None
    for key in (
        "startTimeLocal",
        "start_date_local",
        "startTime",
        "start_time",
        "startTimeGMT",
    ):
        val = raw.get(key)
        if val is not None and str(val).strip():
            raw_start = val
            break

    if raw_start is not None:
        if isinstance(raw_start, (int, float)) and not isinstance(raw_start, bool):
            ts_val = float(raw_start)
            if ts_val > 1e12:
                ts_val /= 1000.0
            try:
                return dt_util.as_local(datetime.fromtimestamp(ts_val, tz=UTC)).isoformat()
            except (OSError, OverflowError, ValueError):
                return None
        return str(raw_start).strip()

    begin_ts = raw.get("beginTimestamp")
    if begin_ts is not None and not isinstance(begin_ts, bool):
        try:
            ts_val = float(begin_ts)
            if ts_val > 1e12:
                ts_val /= 1000.0
            return dt_util.as_local(datetime.fromtimestamp(ts_val, tz=UTC)).isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            return None
    return None


def _parse_single_activity(raw: dict[str, Any]) -> CompletedActivity | None:
    name = str(
        raw.get("activityName")
        or raw.get("name")
        or raw.get("title")
        or _activity_type_label(raw.get("activityType") or raw.get("type"))
    ).strip()
    if not name or name.lower() in INVALID_STATES:
        return None
    cal_raw = (
        raw.get("calories")
        if raw.get("calories") is not None
        else raw.get("activeKilocalories")
    )
    try:
        calories = (
            round(float(cal_raw), 1)
            if cal_raw is not None and not isinstance(cal_raw, bool)
            else None
        )
    except (TypeError, ValueError):
        calories = None
    dist_raw = (
        raw.get("distance")
        if raw.get("distance") is not None
        else raw.get("distance_km")
    )
    try:
        dist_val = (
            float(dist_raw)
            if dist_raw is not None and not isinstance(dist_raw, bool)
            else None
        )
        distance_km = (
            round(dist_val / 1000.0, 2)
            if dist_val is not None and raw.get("distance") is not None and dist_val > 100
            else (round(dist_val, 2) if dist_val is not None else None)
        )
    except (TypeError, ValueError):
        distance_km = None

    if raw.get("duration_min") is not None:
        duration_min = _parse_duration_min(raw.get("duration_min"), default_unit="min")
    elif raw.get("duration") is not None:
        duration_min = _parse_duration_min(raw.get("duration"), default_unit="auto")
    elif raw.get("moving_time") is not None:
        duration_min = _parse_duration_min(raw.get("moving_time"), default_unit="sec")
    elif raw.get("elapsed_time") is not None:
        duration_min = _parse_duration_min(raw.get("elapsed_time"), default_unit="sec")
    else:
        duration_min = None

    return CompletedActivity(
        activity_id=str(raw.get("activityId") or raw.get("id") or ""),
        name=name,
        activity_type=_activity_type_label(
            raw.get("activityType") or raw.get("activity_type") or raw.get("type")
        ),
        start_time=_parse_activity_start_time(raw),
        duration_min=duration_min,
        calories=calories,
        distance_km=distance_km,
    )


def _read_recent_activities(
    hass: HomeAssistant, entity_id: str | None
) -> list[CompletedActivity]:
    if not entity_id:
        return []
    st = hass.states.get(entity_id)
    if st is None or str(st.state).strip().lower() in INVALID_STATES:
        return []
    attrs: dict[str, Any] = dict(st.attributes) if st.attributes else {}
    out: list[CompletedActivity] = []

    raw_list: list[Any] | None = None
    for list_key in ("last_activities", "recent_activities", "activities"):
        cand = attrs.get(list_key)
        if isinstance(cand, list) and cand:
            raw_list = cand
            break

    if raw_list is not None:
        for entry in raw_list[:10]:
            if isinstance(entry, dict):
                parsed = _parse_single_activity(entry)
                if parsed is not None:
                    out.append(parsed)
        return out

    single_last = attrs.get("last_activity")
    if isinstance(single_last, dict):
        parsed = _parse_single_activity(single_last)
        if parsed is not None:
            out.append(parsed)
        return out

    if attrs.get("activityName") or attrs.get("activityType"):
        parsed = _parse_single_activity(dict(attrs))
        if parsed is not None:
            out.append(parsed)
    return out


def activity_local_date(act: CompletedActivity) -> date | None:
    """Resolve a CompletedActivity's local calendar date from its start_time."""
    raw = (act.start_time or "").strip()
    if not raw:
        return None
    try:
        numeric_ts = float(raw)
    except ValueError:
        numeric_ts = None
    if numeric_ts is not None:
        if numeric_ts > 1e12:
            numeric_ts /= 1000.0
        try:
            return dt_util.as_local(datetime.fromtimestamp(numeric_ts, tz=UTC)).date()
        except (OSError, OverflowError, ValueError):
            return None

    parsed_dt = dt_util.parse_datetime(raw)
    if parsed_dt is not None:
        if parsed_dt.tzinfo is not None:
            return dt_util.as_local(parsed_dt).date()
        return parsed_dt.date()

    if len(raw) >= 10:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None
    return None


def is_meaningful_activity_for_date(
    act: CompletedActivity, target_date: date
) -> bool:
    """Return True when a wearable activity occurred on target_date and is not micro-noise."""
    if activity_local_date(act) != target_date:
        return False
    dur = act.duration_min
    cal = act.calories
    if dur is not None and dur < 10.0 and (cal is None or cal < 50.0):
        return False
    if dur is None and cal is not None and cal < 50.0:
        return False
    return True


def filter_active_planned_today(
    planned_items: Sequence[MealPlanItem],
    meals: Sequence[MealLog],
    profile: PersonProfile,
    targets: TargetResult,
    totals: DailyTotals,
    *,
    target_date: date,
    today: date,
    now_time: time | None = None,
    auto_rebalanced: bool = False,
) -> tuple[list[MealPlanItem], list[dict[str, Any]], dict[str, Any]]:
    """Filter planned items for a date, hiding expired or budget-reached unlogged today slots.

    Always preserves ``covered_by_log=True`` items and non-``PLANNED`` items so Diary
    checkmarks and backward-compatible assertions remain intact at every hour.
    """
    logged_slots = extract_logged_slot_keys(list(meals))
    configured_slots = profile.meal_slots or default_slots_for_language(profile.language)
    is_today = target_date == today

    raw_remaining_kcal = targets.target_kcal - totals.consumed.kcal
    remaining_kcal = round(max(0.0, raw_remaining_kcal), 1)
    budget_reached = is_today and (
        raw_remaining_kcal < _BUDGET_REACHED_KCAL
        or (
            targets.target_kcal > 0.0
            and raw_remaining_kcal <= _BUDGET_REACHED_PCT * targets.target_kcal
        )
    )

    active_models: list[MealPlanItem] = []
    active_payloads: list[dict[str, Any]] = []
    expired_count = 0
    budget_suppressed_count = 0

    for item in planned_items:
        is_planned = item.status == PlanItemStatus.PLANNED
        covered = is_planned and normalize_text(item.meal_slot) in logged_slots

        if is_today and is_planned and not covered:
            if is_slot_expired_for_today(
                item.meal_slot,
                configured_slots,
                now_time=now_time,
                logged_slot_keys=logged_slots,
            ):
                expired_count += 1
                continue
            if budget_reached:
                budget_suppressed_count += 1
                continue

        active_models.append(item)
        item_dict = item.model_dump(mode="json")
        item_dict["covered_by_log"] = covered
        active_payloads.append(item_dict)

    meta: dict[str, Any] = {
        "expired_count": expired_count,
        "budget_reached": budget_reached,
        "budget_suppressed_count": budget_suppressed_count,
        "auto_rebalanced": bool(auto_rebalanced and is_today),
        "remaining_kcal": remaining_kcal,
    }
    return active_models, active_payloads, meta


def _extract_event_date_str(raw_start: Any) -> str:
    if isinstance(raw_start, dict):
        val = raw_start.get("dateTime") or raw_start.get("date") or ""
    else:
        val = raw_start or ""
    return str(val).strip()


def _build_biometrics_payload(
    *,
    weight_kg: float,
    weight_ema_kg: float | None,
    weight_source: str,
    weight_entity_id: str | None,
    weight_entity_name: str | None,
    weight_sensor_available: bool,
    body_fat_pct: float | None,
    body_fat_ema_pct: float | None,
    body_fat_source: str,
    body_fat_entity_id: str | None,
    body_fat_entity_name: str | None,
    body_fat_sensor_available: bool,
) -> dict[str, Any]:
    lean_mass_kg = (
        round(weight_kg * (1.0 - body_fat_pct / 100.0), 1)
        if body_fat_pct is not None and weight_kg > 0.0
        else None
    )
    fat_mass_kg = (
        round(weight_kg * (body_fat_pct / 100.0), 1)
        if body_fat_pct is not None and weight_kg > 0.0
        else None
    )
    return {
        "weight_kg": weight_kg,
        "weight_ema_kg": weight_ema_kg,
        "weight_source": weight_source,
        "weight_entity_id": weight_entity_id,
        "weight_entity_name": weight_entity_name,
        "weight_sensor_available": weight_sensor_available,
        "body_fat_pct": body_fat_pct,
        "body_fat_ema_pct": body_fat_ema_pct,
        "body_fat_source": body_fat_source,
        "body_fat_entity_id": body_fat_entity_id,
        "body_fat_entity_name": body_fat_entity_name,
        "body_fat_sensor_available": body_fat_sensor_available,
        "lean_mass_kg": lean_mass_kg,
        "fat_mass_kg": fat_mass_kg,
    }


class PersonNutritionCoordinator(DataUpdateCoordinator[PersonDashboardState]):
    """Coordinator calculating daily targets, TDEE, and intake for one person."""

    def __init__(
        self,
        hass: HomeAssistant,
        runtime: DomainRuntime,
        profile: PersonProfile,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{profile.person_id}",
            update_interval=timedelta(minutes=15),
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=2.5, immediate=True
            ),
        )
        self.runtime = runtime
        self.profile = profile
        self._unsubs: list[Callable[[], None]] = []
        self._calendar_cache_key: tuple[str, date] | None = None
        self._calendar_cache_ts: float = 0.0
        self._calendar_cache_value: (
            tuple[
                list[ScheduledCalendarWorkout],
                dict[date, list[ScheduledCalendarWorkout]],
            ]
            | None
        ) = None
        self._history_cache_key: tuple[str, date] | None = None
        self._history_past_snaps_28d: list[BiometricSnapshot] | None = None
        self._history_past_snaps_fp: tuple[Any, ...] | None = None
        self._history_intake_by_date: dict[date, float] | None = None
        self._auto_rebalanced_date: date | None = None

    def invalidate_calendar_cache(self) -> None:
        """Clear cached workout calendar events so the next refresh fetches fresh data."""
        self._calendar_cache_key = None
        self._calendar_cache_ts = 0.0
        self._calendar_cache_value = None

    def invalidate_history_cache(self) -> None:
        """Clear cached 28-day biometric and intake history windows."""
        self._history_cache_key = None
        self._history_past_snaps_28d = None
        self._history_past_snaps_fp = None
        self._history_intake_by_date = None

    def mark_auto_rebalanced(self, target_date: date) -> None:
        """Record that intraday auto-rebalance adjusted planned items on target_date."""
        self._auto_rebalanced_date = target_date

    def was_auto_rebalanced(self, target_date: date) -> bool:
        """Return True when intraday auto-rebalance adjusted planned items on target_date."""
        return self._auto_rebalanced_date == target_date

    def setup_listeners(self) -> None:
        """Subscribe to mapped HA biometric entities and daily rollover timers."""
        self._clear_listeners()
        mappings = self.profile.entity_mappings
        watched_candidates: list[str | None] = [
            mappings.weight_entity,
            mappings.body_fat_entity,
            mappings.workout_calendar_entity,
            mappings.activities_entity,
        ]
        if self.profile.tdee_engine != TDEEEngineType.STATIC:
            watched_candidates.extend(
                (mappings.active_kcal_entity, mappings.total_kcal_entity)
            )
        watched = list(dict.fromkeys(ent for ent in watched_candidates if ent))
        if watched:

            @callback
            def _on_entity_change(event: Event[EventStateChangedData]) -> None:
                entity_id = event.data.get("entity_id")
                old_state = event.data.get("old_state")
                new_state = event.data.get("new_state")
                cur_mappings = self.profile.entity_mappings
                if (
                    cur_mappings.workout_calendar_entity
                    and entity_id == cur_mappings.workout_calendar_entity
                ):
                    self.invalidate_calendar_cache()
                if (
                    entity_id
                    not in (
                        cur_mappings.activities_entity,
                        cur_mappings.workout_calendar_entity,
                    )
                    and old_state is not None
                    and new_state is not None
                    and old_state.state == new_state.state
                ):
                    return
                self.hass.async_create_task(self.async_request_refresh())

            self._unsubs.append(
                async_track_state_change_event(self.hass, watched, _on_entity_change)
            )

        async def _on_eod_snapshot(_now: object) -> None:
            await self.async_persist_today_snapshot()

        async def _on_midnight(_now: object) -> None:
            self.invalidate_history_cache()
            await self.async_request_refresh()

        self._unsubs.append(
            async_track_time_change(
                self.hass, _on_eod_snapshot, hour=23, minute=55, second=0
            )
        )
        self._unsubs.append(
            async_track_time_change(
                self.hass, _on_midnight, hour=0, minute=0, second=5
            )
        )

    def _clear_listeners(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    async def async_shutdown(self) -> None:
        """Cancel all state/time listeners and DataUpdateCoordinator refresh timers."""
        self._clear_listeners()
        await super().async_shutdown()

    @staticmethod
    def _snapshot_fingerprint(snap: BiometricSnapshot | None) -> tuple[Any, ...] | None:
        if snap is None:
            return None
        return (
            snap.snap_date,
            snap.weight_kg,
            snap.weight_ema_kg,
            snap.body_fat_pct,
            snap.body_fat_ema_pct,
            snap.active_kcal,
            snap.total_kcal,
        )

    async def _get_cached_past_snaps_28d(
        self,
        today: date,
        latest_snap: BiometricSnapshot | None = None,
    ) -> list[BiometricSnapshot]:
        cache_key = (self.profile.person_id, today)
        if self._history_cache_key != cache_key:
            self._history_cache_key = cache_key
            self._history_past_snaps_28d = None
            self._history_past_snaps_fp = None
            self._history_intake_by_date = None

        if (
            self._history_past_snaps_28d is not None
            and latest_snap is not None
            and latest_snap.snap_date < today
            and self._snapshot_fingerprint(latest_snap) != self._history_past_snaps_fp
        ):
            self._history_past_snaps_28d = None

        if self._history_past_snaps_28d is None:
            snaps = await self.runtime.profile_repo.get_recent_biometric_snapshots(
                self.profile.person_id, before_date=today, days=28
            )
            self._history_past_snaps_28d = snaps
            self._history_past_snaps_fp = self._snapshot_fingerprint(
                snaps[-1] if snaps else None
            )
        return self._history_past_snaps_28d

    async def _get_cached_intake_28d(self, today: date) -> dict[date, float]:
        cache_key = (self.profile.person_id, today)
        if self._history_cache_key != cache_key:
            self._history_cache_key = cache_key
            self._history_past_snaps_28d = None
            self._history_past_snaps_fp = None
            self._history_intake_by_date = None
        if self._history_intake_by_date is None:
            win_start = today - timedelta(days=28)
            win_end = today - timedelta(days=1)
            macros_map = await self.runtime.meal_repo.get_daily_macros_range(
                self.profile.person_id, win_start, win_end
            )
            self._history_intake_by_date = {d: m.kcal for d, m in macros_map.items()}
        return self._history_intake_by_date

    async def _fetch_calendar_workouts(
        self, today: date
    ) -> tuple[list[ScheduledCalendarWorkout], dict[date, list[ScheduledCalendarWorkout]]]:
        cal_entity = self.profile.entity_mappings.workout_calendar_entity
        if not cal_entity:
            return [], {}
        if not self.hass.services.has_service("calendar", "get_events"):
            return [], {}

        cache_key = (cal_entity, today)
        now_mono = time_mod.monotonic()
        if (
            self._calendar_cache_key == cache_key
            and self._calendar_cache_value is not None
            and (now_mono - self._calendar_cache_ts) < _CALENDAR_CACHE_TTL_S
        ):
            cached_flat, cached_by_date = self._calendar_cache_value
            return list(cached_flat), {k: list(v) for k, v in cached_by_date.items()}

        start_dt = datetime.combine(today, time.min, tzinfo=dt_util.DEFAULT_TIME_ZONE)
        end_dt = datetime.combine(
            today + timedelta(days=6), time.max, tzinfo=dt_util.DEFAULT_TIME_ZONE
        )
        try:
            async with asyncio.timeout(_CALENDAR_FETCH_TIMEOUT_S):
                resp = await self.hass.services.async_call(
                    "calendar",
                    "get_events",
                    {
                        "entity_id": cal_entity,
                        "start_date_time": start_dt.isoformat(),
                        "end_date_time": end_dt.isoformat(),
                    },
                    blocking=True,
                    return_response=True,
                )
        except Exception as exc:  # noqa: BLE001
            log_event(
                _LOGGER,
                logging.WARNING,
                "workout_calendar_fetch_failed",
                entity_id=cal_entity,
                error_type=type(exc).__name__,
            )
            if (
                self._calendar_cache_key == cache_key
                and self._calendar_cache_value is not None
            ):
                stale_flat, stale_by_date = self._calendar_cache_value
                return list(stale_flat), {k: list(v) for k, v in stale_by_date.items()}
            return [], {}

        flat: list[ScheduledCalendarWorkout] = []
        by_date: dict[date, list[ScheduledCalendarWorkout]] = {}
        if not isinstance(resp, dict):
            return flat, by_date
        ent_payload = resp.get(cal_entity)
        if ent_payload is None and len(resp) == 1:
            ent_payload = next(iter(resp.values()))
        if not isinstance(ent_payload, dict):
            return flat, by_date
        events_raw = ent_payload.get("events")
        if not isinstance(events_raw, list):
            return flat, by_date
        for ev in events_raw:
            if not isinstance(ev, dict):
                continue
            summary = str(ev.get("summary") or "").strip()
            if not summary:
                continue
            start_str = _extract_event_date_str(ev.get("start"))
            end_str = _extract_event_date_str(ev.get("end")) or None
            if len(start_str) < 10:
                continue
            try:
                ev_date = date.fromisoformat(start_str[:10])
            except ValueError:
                continue
            item = ScheduledCalendarWorkout(
                summary=summary,
                start=start_str,
                end=end_str,
                description=str(ev.get("description") or "").strip(),
            )
            flat.append(item)
            by_date.setdefault(ev_date, []).append(item)
        self._calendar_cache_key = cache_key
        self._calendar_cache_ts = time_mod.monotonic()
        self._calendar_cache_value = (
            list(flat),
            {k: list(v) for k, v in by_date.items()},
        )
        return flat, by_date

    async def _async_update_data(self) -> PersonDashboardState:
        prev_state = self.data
        local_now = dt_util.now()
        today = local_now.date()
        latest_snap = await self.runtime.profile_repo.get_latest_biometric_snapshot(
            self.profile.person_id
        )

        mappings = self.profile.entity_mappings
        live_weight = read_weight_kg(self.hass, mappings.weight_entity)
        live_bf = read_body_fat_pct(self.hass, mappings.body_fat_entity)
        live_active = read_energy_kcal(self.hass, mappings.active_kcal_entity)
        live_total = read_energy_kcal(self.hass, mappings.total_kcal_entity)
        live_steps = read_steps(self.hass, mappings.steps_entity)
        recent_activities = _read_recent_activities(self.hass, mappings.activities_entity)

        if live_weight is not None:
            weight_kg = live_weight
            weight_source = "sensor"
        elif latest_snap and latest_snap.weight_kg is not None:
            weight_kg = latest_snap.weight_kg
            weight_source = "snapshot"
        else:
            weight_kg = self.profile.initial_weight_kg
            weight_source = "initial"

        if live_bf is not None:
            body_fat_pct = live_bf
            body_fat_source = "sensor"
        elif latest_snap and latest_snap.body_fat_pct is not None:
            body_fat_pct = latest_snap.body_fat_pct
            body_fat_source = "snapshot"
        elif self.profile.body_fat_pct is not None:
            body_fat_pct = self.profile.body_fat_pct
            body_fat_source = "profile"
        else:
            body_fat_pct = None
            body_fat_source = "none"

        age_years = max(10, today.year - self.profile.birth_year)
        bmr_kcal, bmr_formula = calculate_bmr(
            weight_kg=weight_kg,
            height_cm=self.profile.height_cm,
            age_years=age_years,
            sex=self.profile.sex,
            body_fat_pct=body_fat_pct,
        )

        if self.profile.tdee_engine == TDEEEngineType.STATIC:
            if (
                latest_snap is not None
                and latest_snap.snap_date == today
                and latest_snap.weight_ema_kg is not None
            ):
                weight_ema_kg: float | None = latest_snap.weight_ema_kg
            else:
                prior_w_ema = (
                    latest_snap.weight_ema_kg
                    if latest_snap is not None
                    else None
                )
                weight_ema_kg = update_ema(prior_w_ema, weight_kg, alpha=0.12)

            if (
                latest_snap is not None
                and latest_snap.snap_date == today
                and latest_snap.body_fat_ema_pct is not None
            ):
                body_fat_ema_pct: float | None = latest_snap.body_fat_ema_pct
            else:
                prior_bf_ema = (
                    latest_snap.body_fat_ema_pct
                    if latest_snap is not None
                    else None
                )
                if body_fat_pct is not None:
                    body_fat_ema_pct = update_ema(prior_bf_ema, body_fat_pct, alpha=0.10)
                else:
                    body_fat_ema_pct = prior_bf_ema

            tdee_res = calculate_static_tdee(
                bmr_kcal=bmr_kcal,
                bmr_formula=bmr_formula,
                activity_level=self.profile.activity_level,
            )
        else:
            past_snaps_28d = await self._get_cached_past_snaps_28d(today, latest_snap)
            prior_w_ema = next(
                (
                    s.weight_ema_kg
                    for s in reversed(past_snaps_28d)
                    if s.weight_ema_kg is not None
                ),
                None,
            )
            weight_ema_kg = (
                latest_snap.weight_ema_kg
                if latest_snap is not None
                and latest_snap.snap_date == today
                and latest_snap.weight_ema_kg is not None
                else update_ema(prior_w_ema, weight_kg, alpha=0.12)
            )
            prior_bf_ema = next(
                (
                    s.body_fat_ema_pct
                    for s in reversed(past_snaps_28d)
                    if s.body_fat_ema_pct is not None
                ),
                None,
            )
            if (
                latest_snap is not None
                and latest_snap.snap_date == today
                and latest_snap.body_fat_ema_pct is not None
            ):
                body_fat_ema_pct = latest_snap.body_fat_ema_pct
            elif body_fat_pct is not None:
                body_fat_ema_pct = update_ema(prior_bf_ema, body_fat_pct, alpha=0.10)
            else:
                body_fat_ema_pct = prior_bf_ema

            if self.profile.tdee_engine == TDEEEngineType.ADAPTIVE:
                intake_by_date = await self._get_cached_intake_28d(today)
                prev_adaptive = await self.runtime.profile_repo.get_adaptive_state(
                    self.profile.person_id
                )
                tdee_res = calculate_adaptive_tdee(
                    bmr_kcal=bmr_kcal,
                    bmr_formula=bmr_formula,
                    activity_level=self.profile.activity_level,
                    past_snapshots=past_snaps_28d,
                    daily_intake_by_date=intake_by_date,
                    today_active_kcal=live_active,
                    today_total_kcal=live_total,
                    base_correction_factor=self.profile.wearable_correction_factor,
                    prev_adaptive_state=prev_adaptive,
                    today=today,
                )
                if tdee_res.adaptive_tdee_kcal is not None and (
                    prev_adaptive is None
                    or prev_adaptive.last_calibrated_date is None
                    or prev_adaptive.last_calibrated_date < today
                ):
                    await self.runtime.profile_repo.upsert_adaptive_state(
                        AdaptiveState(
                            person_id=self.profile.person_id,
                            last_calibrated_date=today,
                            adaptive_tdee_kcal=tdee_res.adaptive_tdee_kcal,
                            wearable_multiplier=(
                                tdee_res.wearable_multiplier
                                if tdee_res.wearable_multiplier is not None
                                else self.profile.wearable_correction_factor
                            ),
                            confidence=tdee_res.adaptive_confidence or "medium",
                        )
                    )
            else:
                past_snaps_7d = [
                    s
                    for s in past_snaps_28d
                    if s.snap_date >= today - timedelta(days=7)
                ]
                tdee_res = calculate_wearable_dynamic_tdee(
                    bmr_kcal=bmr_kcal,
                    bmr_formula=bmr_formula,
                    activity_level=self.profile.activity_level,
                    past_snapshots=past_snaps_7d,
                    today_active_kcal=live_active,
                    today_total_kcal=live_total,
                    correction_factor=self.profile.wearable_correction_factor,
                )

        cal_workouts, cal_by_date = await self._fetch_calendar_workouts(today)
        today_workouts = await self.runtime.workout_repo.get_scheduled_for_date(
            self.profile.person_id, today
        )
        day_override = await self.runtime.workout_repo.get_override(
            self.profile.person_id, today
        )
        today_activities = [
            act
            for act in recent_activities
            if is_meaningful_activity_for_date(act, today)
        ]

        if day_override is not None:
            is_training_day = day_override.is_training_day
            training_day_source = (
                "manual_on" if day_override.is_training_day else "manual_off"
            )
        elif cal_by_date.get(today):
            is_training_day = True
            training_day_source = "calendar"
        elif today_workouts:
            is_training_day = True
            training_day_source = "schedule"
        elif today_activities:
            is_training_day = True
            training_day_source = "activity"
        else:
            is_training_day = False
            training_day_source = "rest"

        targets = calculate_daily_targets(
            profile=self.profile,
            weight_kg=weight_kg,
            body_fat_pct=body_fat_pct,
            tdee_result=tdee_res,
            is_training_day=is_training_day,
        )

        # Deterministic auto-rebalance when today flips from Rest -> Training Day
        if (
            prev_state is not None
            and prev_state.today == today
            and not prev_state.is_training_day
            and is_training_day
        ):
            try:
                rebal = await self.runtime.rebalancer_service.rebalance_intraday(
                    self.profile,
                    target_date=today,
                    daily_targets=targets,
                    allow_llm_swap=False,
                    now_time=local_now.time(),
                )
                if rebal.updated_items:
                    self.mark_auto_rebalanced(today)
            except Exception as exc:  # noqa: BLE001
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    "training_day_flip_auto_rebalance_failed",
                    person_id=self.profile.person_id,
                    error_type=type(exc).__name__,
                )

        meals = await self.runtime.meal_repo.list_meals_for_date(
            self.profile.person_id, today
        )
        totals = compute_daily_totals_from_meals(meals, today)
        planned_pairs = await self.runtime.plan_repo.get_plan_items_for_range(
            self.profile.person_id, today, today
        )
        raw_planned = [item for _, item in planned_pairs]
        active_planned, _, planned_meta = filter_active_planned_today(
            raw_planned,
            meals,
            self.profile,
            targets,
            totals,
            target_date=today,
            today=today,
            now_time=local_now.time(),
            auto_rebalanced=self.was_auto_rebalanced(today),
        )

        return PersonDashboardState(
            profile=self.profile,
            today=today,
            weight_kg=weight_kg,
            body_fat_pct=body_fat_pct,
            active_kcal=live_active,
            total_kcal=live_total,
            steps=live_steps,
            tdee=tdee_res,
            targets=targets,
            totals=totals,
            meals=meals,
            planned_today=active_planned,
            latest_weight_kg=weight_kg,
            weight_source=weight_source,
            weight_entity_id=mappings.weight_entity or None,
            weight_entity_name=_entity_friendly_name(self.hass, mappings.weight_entity),
            weight_sensor_available=(live_weight is not None),
            body_fat_source=body_fat_source,
            body_fat_entity_id=mappings.body_fat_entity or None,
            body_fat_entity_name=_entity_friendly_name(
                self.hass, mappings.body_fat_entity
            ),
            body_fat_sensor_available=(live_bf is not None),
            weight_ema_kg=weight_ema_kg,
            body_fat_ema_pct=body_fat_ema_pct,
            is_training_day=is_training_day,
            training_day_source=training_day_source,
            today_workouts=today_workouts,
            calendar_workouts=cal_workouts,
            calendar_workouts_by_date=cal_by_date,
            recent_activities=recent_activities,
            planned_today_meta=planned_meta,
        )

    async def async_compute_date_context(
        self, target_date: date
    ) -> DateDashboardContext:
        """Compute exact dashboard context for today or any historical/future date."""
        if self.data is None:
            await self.async_refresh()
        state = self.data
        local_now = dt_util.now()
        today = state.today if state is not None else local_now.date()
        is_today = target_date == today
        mappings = self.profile.entity_mappings

        if is_today and state is not None:
            meals = await self.runtime.meal_repo.list_meals_for_date(
                self.profile.person_id, today
            )
            totals = compute_daily_totals_from_meals(meals, today)
            planned_pairs = await self.runtime.plan_repo.get_plan_items_for_range(
                self.profile.person_id, today, today
            )
            raw_planned = [item for _, item in planned_pairs]
            active_planned, planned_payload, planned_meta = filter_active_planned_today(
                raw_planned,
                meals,
                self.profile,
                state.targets,
                totals,
                target_date=today,
                today=today,
                now_time=local_now.time(),
                auto_rebalanced=self.was_auto_rebalanced(today),
            )
            biometrics = _build_biometrics_payload(
                weight_kg=state.weight_kg,
                weight_ema_kg=state.weight_ema_kg,
                weight_source=state.weight_source,
                weight_entity_id=state.weight_entity_id,
                weight_entity_name=state.weight_entity_name,
                weight_sensor_available=state.weight_sensor_available,
                body_fat_pct=state.body_fat_pct,
                body_fat_ema_pct=state.body_fat_ema_pct,
                body_fat_source=state.body_fat_source,
                body_fat_entity_id=state.body_fat_entity_id,
                body_fat_entity_name=state.body_fat_entity_name,
                body_fat_sensor_available=state.body_fat_sensor_available,
            )
            workouts = {
                "is_training_day": state.is_training_day,
                "source": state.training_day_source,
                "today_scheduled": [
                    w.model_dump(mode="json") for w in state.today_workouts
                ],
                "today_calendar": [
                    w.model_dump(mode="json")
                    for w in state.calendar_workouts_by_date.get(today, [])
                ],
            }
            return DateDashboardContext(
                target_date=today,
                today=today,
                is_today=True,
                tdee=state.tdee,
                targets=state.targets,
                meals=meals,
                totals=totals,
                planned_items=active_planned,
                planned_payload=planned_payload,
                planned_today_meta=planned_meta,
                workouts=workouts,
                biometrics=biometrics,
                latest_weight_kg=state.latest_weight_kg,
                is_training_day=state.is_training_day,
                training_day_source=state.training_day_source,
            )

        snaps = await self.runtime.profile_repo.get_biometric_snapshots_range(
            self.profile.person_id,
            target_date - timedelta(days=90),
            target_date,
        )
        day_snap = next(
            (s for s in reversed(snaps) if s.snap_date == target_date), None
        )
        w_snap = next(
            (s for s in reversed(snaps) if s.weight_kg is not None), None
        )
        w_ema_snap = next(
            (s for s in reversed(snaps) if s.weight_ema_kg is not None), None
        )
        bf_snap = next(
            (s for s in reversed(snaps) if s.body_fat_pct is not None), None
        )
        bf_ema_snap = next(
            (s for s in reversed(snaps) if s.body_fat_ema_pct is not None), None
        )

        if w_snap is not None and w_snap.weight_kg is not None:
            weight_kg = w_snap.weight_kg
            weight_source = "snapshot"
        else:
            weight_kg = self.profile.initial_weight_kg
            weight_source = "initial"
        weight_ema_kg = w_ema_snap.weight_ema_kg if w_ema_snap is not None else None

        if bf_snap is not None and bf_snap.body_fat_pct is not None:
            body_fat_pct: float | None = bf_snap.body_fat_pct
            body_fat_source = "snapshot"
        elif self.profile.body_fat_pct is not None:
            body_fat_pct = self.profile.body_fat_pct
            body_fat_source = "profile"
        else:
            body_fat_pct = None
            body_fat_source = "none"
        body_fat_ema_pct = (
            bf_ema_snap.body_fat_ema_pct if bf_ema_snap is not None else None
        )

        age_years = max(10, target_date.year - self.profile.birth_year)
        bmr_kcal, bmr_formula = calculate_bmr(
            weight_kg=weight_kg,
            height_cm=self.profile.height_cm,
            age_years=age_years,
            sex=self.profile.sex,
            body_fat_pct=body_fat_pct,
        )
        static_tdee = calculate_static_tdee(
            bmr_kcal=bmr_kcal,
            bmr_formula=bmr_formula,
            activity_level=self.profile.activity_level,
        )
        if (
            day_snap is not None
            and day_snap.computed_tdee is not None
            and day_snap.computed_tdee > 0.0
        ):
            tdee_res = TDEEResult(
                tdee_kcal=round(day_snap.computed_tdee, 1),
                bmr_kcal=round(bmr_kcal, 1),
                bmr_formula=bmr_formula,
                engine_used=self.profile.tdee_engine,
                adaptive_tdee_kcal=day_snap.adaptive_tdee_kcal,
                wearable_multiplier=day_snap.wearable_multiplier_used,
                fallback_to_static=False,
            )
        else:
            tdee_res = static_tdee

        day_override = await self.runtime.workout_repo.get_override(
            self.profile.person_id, target_date
        )
        day_scheduled = await self.runtime.workout_repo.get_scheduled_for_date(
            self.profile.person_id, target_date
        )
        cal_for_day = (
            list(state.calendar_workouts_by_date.get(target_date, []))
            if state is not None
            else []
        )
        acts_for_day = [
            act
            for act in (state.recent_activities if state is not None else [])
            if is_meaningful_activity_for_date(act, target_date)
        ]

        if day_override is not None:
            is_training_day = day_override.is_training_day
            training_day_source = (
                "manual_on" if day_override.is_training_day else "manual_off"
            )
        elif cal_for_day:
            is_training_day = True
            training_day_source = "calendar"
        elif day_scheduled:
            is_training_day = True
            training_day_source = "schedule"
        elif acts_for_day:
            is_training_day = True
            training_day_source = "activity"
        else:
            is_training_day = False
            training_day_source = "rest"

        targets = calculate_daily_targets(
            profile=self.profile,
            weight_kg=weight_kg,
            body_fat_pct=body_fat_pct,
            tdee_result=tdee_res,
            is_training_day=is_training_day,
        )

        meals = await self.runtime.meal_repo.list_meals_for_date(
            self.profile.person_id, target_date
        )
        totals = compute_daily_totals_from_meals(meals, target_date)
        planned_pairs = await self.runtime.plan_repo.get_plan_items_for_range(
            self.profile.person_id, target_date, target_date
        )
        raw_planned = [item for _, item in planned_pairs]
        active_planned, planned_payload, planned_meta = filter_active_planned_today(
            raw_planned,
            meals,
            self.profile,
            targets,
            totals,
            target_date=target_date,
            today=today,
            now_time=None,
            auto_rebalanced=False,
        )

        biometrics = _build_biometrics_payload(
            weight_kg=weight_kg,
            weight_ema_kg=weight_ema_kg,
            weight_source=weight_source,
            weight_entity_id=mappings.weight_entity or None,
            weight_entity_name=_entity_friendly_name(self.hass, mappings.weight_entity),
            weight_sensor_available=False,
            body_fat_pct=body_fat_pct,
            body_fat_ema_pct=body_fat_ema_pct,
            body_fat_source=body_fat_source,
            body_fat_entity_id=mappings.body_fat_entity or None,
            body_fat_entity_name=_entity_friendly_name(
                self.hass, mappings.body_fat_entity
            ),
            body_fat_sensor_available=False,
        )
        workouts = {
            "is_training_day": is_training_day,
            "source": training_day_source,
            "today_scheduled": [w.model_dump(mode="json") for w in day_scheduled],
            "today_calendar": [w.model_dump(mode="json") for w in cal_for_day],
        }
        return DateDashboardContext(
            target_date=target_date,
            today=today,
            is_today=False,
            tdee=tdee_res,
            targets=targets,
            meals=meals,
            totals=totals,
            planned_items=active_planned,
            planned_payload=planned_payload,
            planned_today_meta=planned_meta,
            workouts=workouts,
            biometrics=biometrics,
            latest_weight_kg=weight_kg,
            is_training_day=is_training_day,
            training_day_source=training_day_source,
        )

    async def async_persist_today_snapshot(
        self, override_weight_kg: float | None = None
    ) -> BiometricSnapshot:
        """Persist today's biometric values into SQLite (updating weight & BF EMA)."""
        state = self.data or await self._async_update_data()
        today = dt_util.now().date()
        weight_val = (
            override_weight_kg if override_weight_kg is not None else state.weight_kg
        )

        past_snaps = await self.runtime.profile_repo.get_recent_biometric_snapshots(
            self.profile.person_id, before_date=today, days=30
        )
        prev_w_ema = next(
            (s.weight_ema_kg for s in reversed(past_snaps) if s.weight_ema_kg is not None),
            None,
        )
        w_ema = update_ema(prev_w_ema, weight_val, alpha=0.12)

        prev_bf_ema = next(
            (
                s.body_fat_ema_pct
                for s in reversed(past_snaps)
                if s.body_fat_ema_pct is not None
            ),
            None,
        )
        bf_ema = (
            update_ema(prev_bf_ema, state.body_fat_pct, alpha=0.10)
            if state.body_fat_pct is not None
            else prev_bf_ema
        )

        snapshot = BiometricSnapshot(
            snapshot_id=f"snap_{self.profile.person_id}_{today.isoformat()}_{uuid.uuid4().hex[:6]}",
            person_id=self.profile.person_id,
            snap_date=today,
            weight_kg=round(weight_val, 2),
            weight_ema_kg=w_ema,
            body_fat_pct=state.body_fat_pct,
            body_fat_ema_pct=bf_ema,
            active_kcal=state.active_kcal,
            total_kcal=state.total_kcal,
            steps=state.steps,
            computed_tdee=state.tdee.tdee_kcal,
            target_kcal=state.targets.target_kcal,
            adaptive_tdee_kcal=state.tdee.adaptive_tdee_kcal,
            wearable_multiplier_used=state.tdee.wearable_multiplier,
        )
        await self.runtime.profile_repo.upsert_biometric_snapshot(snapshot)
        log_event(
            _LOGGER,
            logging.INFO,
            "biometric_snapshot_saved",
            person_id=self.profile.person_id,
            snap_date=today.isoformat(),
        )
        return snapshot
