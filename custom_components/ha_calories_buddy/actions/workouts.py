"""Shared application actions for workout schedules and Training Day overrides."""

from __future__ import annotations

from datetime import date
from typing import Any

from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.actions.context import (
    ValidationError,
    ensure_dashboard_state,
    parse_iso_date,
    schedule_person_update,
)
from custom_components.ha_calories_buddy.actions.meals import (
    async_maybe_auto_rebalance_today,
)
from custom_components.ha_calories_buddy.core.models import (
    TrainingDayOverride,
    WorkoutActivityType,
    WorkoutScheduleItem,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData


async def async_get_workouts(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    include_schedule: bool = True,
) -> dict[str, Any]:
    """Return today's training-day status, optional weekly schedule, calendar & activities."""
    data = await ensure_dashboard_state(person_rt)
    profile = person_rt.profile
    schedule = (
        await runtime.workout_repo.list_schedule(profile.person_id)
        if include_schedule
        else []
    )
    override = await runtime.workout_repo.get_override(profile.person_id, data.today)
    return {
        "today": data.today.isoformat(),
        "is_training_day": data.is_training_day,
        "training_day_source": data.training_day_source,
        "has_manual_override": override is not None,
        "workout_calendar_entity": profile.entity_mappings.workout_calendar_entity,
        "activities_entity": profile.entity_mappings.activities_entity,
        "has_manual_training_targets": bool(
            profile.manual_targets is not None
            and profile.manual_targets.training_kcal is not None
        ),
        "schedule": [w.model_dump(mode="json") for w in schedule],
        "calendar_workouts": [
            w.model_dump(mode="json") for w in data.calendar_workouts
        ],
        "recent_activities": [
            a.model_dump(mode="json") for a in data.recent_activities
        ],
    }


async def _sync_after_today_training_change(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    target_date: date,
    prev_is_training: bool | None,
    reason: str,
    non_blocking_refresh: bool = False,
) -> None:
    """Refresh coordinator and run deterministic rebalance when today's training flag flips."""
    today = dt_util.now().date()
    if target_date != today:
        await schedule_person_update(
            runtime,
            person_rt.person_id,
            reason,
            refresh_coordinator=True,
            non_blocking_refresh=non_blocking_refresh,
        )
        return

    # Refresh first so targets and is_training_day reflect the updated schedule/override.
    # Note: False -> True flip is automatically rebalanced inside coordinator._async_update_data.
    await person_rt.coordinator.async_refresh()
    new_state = person_rt.coordinator.data
    new_is_training = new_state.is_training_day if new_state is not None else None

    flipped_to_rest = bool(
        prev_is_training is True and new_is_training is False
    )
    unknown_prev_change = prev_is_training is None and new_is_training is not None
    if flipped_to_rest or unknown_prev_change:
        rebal = await async_maybe_auto_rebalance_today(runtime, person_rt, today)
        if rebal is not None and rebal.updated_items:
            await person_rt.coordinator.async_refresh()

    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        refresh_coordinator=False,
    )


async def async_save_workout_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    weekday: int,
    title: str,
    schedule_id: str | None = None,
    activity_type: str = "strength",
    duration_min: int = 60,
    estimated_kcal: float | None = None,
    time_of_day: str = "18:00",
    notes: str = "",
    enabled: bool = True,
    reason: str = "ws_save_workout_item",
    non_blocking_refresh: bool = False,
) -> WorkoutScheduleItem:
    """Create or update a weekly recurring workout item, rebalancing today if affected."""
    clean_title = title.strip()
    if not clean_title:
        raise ValidationError("Workout title must not be empty")
    raw_type = (activity_type or "strength").strip().lower()
    try:
        act_type = WorkoutActivityType(raw_type)
    except ValueError:
        act_type = WorkoutActivityType.OTHER

    prev_is_training = (
        person_rt.coordinator.data.is_training_day
        if person_rt.coordinator.data is not None
        else None
    )
    clamped_weekday = max(0, min(6, int(weekday)))
    item = WorkoutScheduleItem(
        schedule_id=str(schedule_id or "").strip(),
        person_id=person_rt.person_id,
        weekday=clamped_weekday,
        title=clean_title,
        activity_type=act_type,
        duration_min=max(5, min(480, int(duration_min))),
        estimated_kcal=(
            float(estimated_kcal) if estimated_kcal is not None else None
        ),
        time_of_day=(time_of_day or "18:00").strip() or "18:00",
        notes=notes.strip(),
        enabled=bool(enabled),
    )
    saved = await runtime.workout_repo.upsert_schedule_item(item)

    today = dt_util.now().date()
    if clamped_weekday == today.weekday():
        await _sync_after_today_training_change(
            runtime,
            person_rt,
            target_date=today,
            prev_is_training=prev_is_training,
            reason=reason,
            non_blocking_refresh=non_blocking_refresh,
        )
    else:
        await schedule_person_update(
            runtime,
            person_rt.person_id,
            reason,
            refresh_coordinator=True,
            non_blocking_refresh=non_blocking_refresh,
        )
    return saved


async def async_delete_workout_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    schedule_id: str,
    reason: str = "ws_delete_workout_item",
    non_blocking_refresh: bool = False,
) -> bool:
    """Delete a recurring workout schedule item, rebalancing today if training status changed."""
    prev_is_training = (
        person_rt.coordinator.data.is_training_day
        if person_rt.coordinator.data is not None
        else None
    )
    deleted = await runtime.workout_repo.delete_schedule_item(
        person_rt.person_id, schedule_id.strip()
    )
    if not deleted:
        return False

    await _sync_after_today_training_change(
        runtime,
        person_rt,
        target_date=dt_util.now().date(),
        prev_is_training=prev_is_training,
        reason=reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return True


async def async_set_training_day(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    target_date: str | date | None = None,
    is_training_day: bool | None = None,
    clear_override: bool = False,
    source: str = "manual",
    reason: str = "ws_set_training_day",
    non_blocking_refresh: bool = False,
) -> dict[str, Any]:
    """Set or clear a daily Training Day override and trigger deterministic auto-rebalance for today."""
    today = dt_util.now().date()
    target_d = parse_iso_date(target_date, default=today)
    prev_is_training = (
        person_rt.coordinator.data.is_training_day
        if person_rt.coordinator.data is not None
        else None
    )

    cleared = False
    override: TrainingDayOverride | None = None
    if clear_override or is_training_day is None:
        cleared = await runtime.workout_repo.clear_override(
            person_rt.person_id, target_d
        )
    else:
        override = await runtime.workout_repo.set_override(
            TrainingDayOverride(
                person_id=person_rt.person_id,
                override_date=target_d,
                is_training_day=bool(is_training_day),
                source=source,
            )
        )

    await _sync_after_today_training_change(
        runtime,
        person_rt,
        target_date=target_d,
        prev_is_training=prev_is_training,
        reason=reason,
        non_blocking_refresh=non_blocking_refresh,
    )

    data = person_rt.coordinator.data
    return {
        "date": target_d.isoformat(),
        "cleared": cleared,
        "override": override.model_dump(mode="json") if override is not None else None,
        "is_training_day": data.is_training_day if data is not None else False,
        "training_day_source": data.training_day_source if data is not None else "rest",
        "kcal_target": data.targets.target_kcal if data is not None else 0.0,
        "carbs_target_g": data.targets.carbs_g if data is not None else 0.0,
    }
