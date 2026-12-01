"""Shared application actions for meal logging, editing, confirmation, and weight."""

from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta

from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.actions.context import (
    OperationFailedError,
    ResourceNotFoundError,
    ValidationError,
    llm_operation_lock,
    parse_iso_date,
    schedule_person_update,
)
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    BiometricSnapshot,
    MealLog,
    PreparationState,
    RebalanceResult,
)
from custom_components.ha_calories_buddy.core.physiology.tdee import (
    recompute_biometric_emas,
)
from custom_components.ha_calories_buddy.core.planner.meal_parser import LogMealResult
from custom_components.ha_calories_buddy.notifications import (
    async_send_meal_notification,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData

_LOGGER = get_logger(__name__)


def _coerce_prep_state(
    raw: PreparationState | str | None,
    *,
    default: PreparationState | None = PreparationState.UNSPECIFIED,
) -> PreparationState | None:
    if raw is None:
        return default
    if isinstance(raw, PreparationState):
        return raw
    cleaned = raw.strip().lower()
    if not cleaned:
        return default
    try:
        return PreparationState(cleaned)
    except ValueError as exc:
        raise ValidationError(f"Invalid preparation state: {raw}") from exc


async def async_maybe_auto_rebalance_today(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    target_date: date,
) -> RebalanceResult | None:
    """Run deterministic intraday rebalance (0 LLM calls) on today mutations.

    For past dates (``target_date < today``), skips today's plan rebalance and
    invalidates the coordinator's 28-day history cache so Adaptive TDEE stays accurate.
    """
    local_now = dt_util.now()
    today = local_now.date()
    if target_date < today:
        person_rt.coordinator.invalidate_history_cache()
        return None
    if target_date > today:
        return None

    state = person_rt.coordinator.data
    if state is None:
        await person_rt.coordinator.async_refresh()
        state = person_rt.coordinator.data
    if state is None:
        return None

    try:
        rebal = await runtime.rebalancer_service.rebalance_intraday(
            person_rt.profile,
            target_date=today,
            daily_targets=state.targets,
            allow_llm_swap=False,
            now_time=local_now.time(),
        )
        if rebal.updated_items:
            person_rt.coordinator.mark_auto_rebalanced(today)
        return rebal
    except Exception as exc:  # noqa: BLE001
        log_event(
            _LOGGER,
            logging.WARNING,
            "auto_rebalance_today_failed",
            person_id=person_rt.person_id,
            error_type=type(exc).__name__,
        )
        return None


_maybe_auto_rebalance_today = async_maybe_auto_rebalance_today


async def async_log_meal_text(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    text: str,
    log_date: str | date | None = None,
    meal_slot: str | None = None,
    source_channel: str = "card_ai",
    reason: str = "ws_log_text",
    send_notification: bool = False,
    click_url: str | None = None,
    non_blocking_refresh: bool = False,
) -> LogMealResult:
    """Parse natural-language meal text via LLM, persist, and auto-rebalance today."""
    cleaned_text = text.strip()
    if not cleaned_text:
        raise ValidationError("Meal text must not be empty")

    local_now = dt_util.now()
    resolved_date = parse_iso_date(log_date, default=local_now.date())
    try:
        async with llm_operation_lock(person_rt):
            result = await runtime.logging_service.log_from_text(
                person_rt.profile,
                cleaned_text,
                log_date=resolved_date,
                meal_slot=meal_slot,
                source_channel=source_channel,
                current_local_time=local_now.strftime("%H:%M"),
            )
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="log_text_failed") from exc

    await async_maybe_auto_rebalance_today(runtime, person_rt, result.meal_log.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    if send_notification:
        await async_send_meal_notification(
            runtime.hass,
            person_rt.profile,
            result.meal_log,
            needs_confirmation=result.needs_confirmation,
            warnings=result.warnings,
            click_url=click_url,
        )
    return result


async def async_log_meal_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    quantity: float,
    unit: str = "g",
    state: PreparationState | str = PreparationState.UNSPECIFIED,
    food_id: str | None = None,
    barcode: str | None = None,
    name: str = "",
    meal_slot: str | None = None,
    log_date: str | date | None = None,
    source_channel: str = "card_manual",
    reason: str = "ws_log_item",
    non_blocking_refresh: bool = False,
) -> LogMealResult:
    """Log a single manual or barcode food item deterministically and auto-rebalance today."""
    if quantity <= 0.0:
        raise ValidationError("quantity must be greater than zero")
    resolved_date = parse_iso_date(log_date, default=dt_util.now().date())
    prep_state = _coerce_prep_state(state, default=PreparationState.UNSPECIFIED)
    assert prep_state is not None

    result = await runtime.logging_service.log_manual_item(
        person_rt.profile,
        food_id=food_id or None,
        barcode=barcode or None,
        name=name.strip(),
        quantity=float(quantity),
        unit=unit.strip() or "g",
        state=prep_state,
        meal_slot=meal_slot,
        log_date=resolved_date,
        source_channel=source_channel,
    )
    await async_maybe_auto_rebalance_today(runtime, person_rt, result.meal_log.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return result


async def async_confirm_meal(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    log_id: str,
    promote_to_vault: bool = False,
    reason: str = "ws_confirm_meal",
    non_blocking_refresh: bool = False,
) -> MealLog:
    """Confirm a pending meal, optionally promoting unlinked items to the Vault."""
    meal = await runtime.logging_service.confirm_pending_meal(
        person_rt.profile,
        log_id,
        promote_to_vault=promote_to_vault,
    )
    if meal is None:
        raise ResourceNotFoundError("Meal log not found")
    await async_maybe_auto_rebalance_today(runtime, person_rt, meal.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return meal


async def async_add_meal_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    log_id: str,
    quantity: float,
    unit: str = "g",
    state: PreparationState | str = PreparationState.UNSPECIFIED,
    food_id: str | None = None,
    barcode: str | None = None,
    name: str = "",
    brand: str | None = None,
    reason: str = "ws_add_meal_item",
    non_blocking_refresh: bool = False,
) -> MealLog:
    """Append an ingredient to an existing meal log and auto-rebalance today."""
    if quantity <= 0.0:
        raise ValidationError("quantity must be greater than zero")
    prep_state = _coerce_prep_state(state, default=PreparationState.UNSPECIFIED)
    assert prep_state is not None

    meal = await runtime.logging_service.add_item_to_meal(
        person_rt.profile,
        log_id,
        food_id=food_id or None,
        barcode=barcode or None,
        name=name.strip(),
        brand=brand or None,
        quantity=float(quantity),
        unit=unit.strip() or "g",
        state=prep_state,
    )
    if meal is None:
        raise ResourceNotFoundError("Meal log not found")
    await async_maybe_auto_rebalance_today(runtime, person_rt, meal.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return meal


async def async_update_meal_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    log_id: str,
    item_id: str,
    quantity: float,
    unit: str | None = None,
    state: PreparationState | str | None = None,
    food_id: str | None = None,
    reason: str = "ws_update_meal_item",
    non_blocking_refresh: bool = False,
) -> MealLog:
    """Update quantity/unit/state/food of a logged meal item and auto-rebalance today."""
    if quantity <= 0.0:
        raise ValidationError("quantity must be greater than zero")
    prep_state = _coerce_prep_state(state, default=None)

    meal = await runtime.logging_service.update_item_measurement(
        person_rt.profile,
        log_id,
        item_id,
        quantity=float(quantity),
        unit=unit,
        state=prep_state,
        food_id=food_id or None,
    )
    if meal is None:
        raise ResourceNotFoundError("Meal item not found")
    await async_maybe_auto_rebalance_today(runtime, person_rt, meal.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return meal


async def async_delete_meal_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    log_id: str,
    item_id: str,
    reason: str = "ws_delete_meal_item",
    non_blocking_refresh: bool = False,
) -> MealLog:
    """Remove a single ingredient from a logged meal and auto-rebalance today."""
    meal = await runtime.logging_service.remove_meal_item(
        person_rt.profile, log_id, item_id
    )
    if meal is None:
        raise ResourceNotFoundError("Meal item not found")
    await async_maybe_auto_rebalance_today(runtime, person_rt, meal.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return meal


async def async_update_meal_slot(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    log_id: str,
    meal_slot: str,
    reason: str = "ws_update_meal_slot",
    non_blocking_refresh: bool = False,
) -> MealLog:
    """Move a logged meal to a different configured meal slot and auto-rebalance today."""
    meal = await runtime.logging_service.change_meal_slot(
        person_rt.profile, log_id, meal_slot
    )
    if meal is None:
        raise ResourceNotFoundError("Meal log not found")
    await async_maybe_auto_rebalance_today(runtime, person_rt, meal.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return meal


async def async_delete_meal(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    log_id: str,
    reason: str = "ws_delete_meal",
    non_blocking_refresh: bool = False,
) -> bool:
    """Soft-delete a meal log, auto-rebalancing today and notifying ONLY when deleted."""
    existing = await runtime.meal_repo.get_meal_log(log_id)
    deleted = await runtime.meal_repo.soft_delete_meal(person_rt.person_id, log_id)
    if not deleted:
        return False

    if existing is not None and existing.person_id == person_rt.person_id:
        await async_maybe_auto_rebalance_today(runtime, person_rt, existing.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return True


async def async_restore_meal(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    log_id: str,
    reason: str = "ws_restore_meal",
    non_blocking_refresh: bool = False,
) -> bool:
    """Restore a soft-deleted meal log, auto-rebalancing today and notifying ONLY when restored."""
    restored = await runtime.meal_repo.restore_meal(person_rt.person_id, log_id)
    if not restored:
        return False

    meal = await runtime.meal_repo.get_meal_log(log_id)
    if meal is not None and meal.person_id == person_rt.person_id:
        await async_maybe_auto_rebalance_today(runtime, person_rt, meal.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return True


async def async_log_weight(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    weight_kg: float,
    log_date: str | date | None = None,
    reason: str = "ws_log_weight",
    non_blocking_refresh: bool = False,
) -> BiometricSnapshot:
    """Persist today's or a historical weigh-in, recomputing chronological EMAs on past dates."""
    if not (20.0 <= float(weight_kg) <= 350.0):
        raise ValidationError("weight_kg must be between 20.0 and 350.0 kg")

    today = dt_util.now().date()
    target_date = parse_iso_date(log_date, default=today)
    if target_date > today:
        raise ValidationError("Cannot log weight for a future date")

    if target_date == today:
        snap = await person_rt.coordinator.async_persist_today_snapshot(
            override_weight_kg=float(weight_kg)
        )
    else:
        raw_snap = BiometricSnapshot(
            snapshot_id=(
                f"snap_{person_rt.person_id}_{target_date.isoformat()}_{uuid.uuid4().hex[:6]}"
            ),
            person_id=person_rt.person_id,
            snap_date=target_date,
            weight_kg=round(float(weight_kg), 2),
        )
        await runtime.profile_repo.upsert_biometric_snapshot(raw_snap)

        span_start = min(target_date - timedelta(days=30), today - timedelta(days=120))
        all_snaps = await runtime.profile_repo.get_biometric_snapshots_range(
            person_rt.person_id, span_start, today
        )
        changed_emas = recompute_biometric_emas(all_snaps)
        if changed_emas:
            await runtime.profile_repo.update_biometric_emas(changed_emas)

        updated_map = {s.snap_date: s for s in changed_emas}
        snap = updated_map.get(target_date) or next(
            (s for s in all_snaps if s.snap_date == target_date),
            raw_snap,
        )
        person_rt.coordinator.invalidate_history_cache()

    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return snap
