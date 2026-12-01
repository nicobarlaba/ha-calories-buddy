"""Shared runtime resolution, error taxonomy, locking, and metadata helpers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.coordinator import PersonDashboardState
from custom_components.ha_calories_buddy.core.models import PersonProfile
from custom_components.ha_calories_buddy.identity import (
    PersonAmbiguousError,
    PersonNotFoundError,
    resolve_person,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData


class ActionError(Exception):
    """Base application-layer error mapped consistently across WS, Services, and Assist."""

    default_code: str = "action_failed"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code or self.default_code
        self.message = message


class RuntimeNotLoadedError(ActionError):
    """Raised when the integration runtime or person entry is not loaded."""

    default_code = "not_loaded"


class PersonResolutionError(ActionError):
    """Raised when person identity cannot be uniquely resolved."""

    default_code = "person_resolve_failed"


class DashboardUnavailableError(ActionError):
    """Raised when a person's coordinator dashboard state is unavailable."""

    default_code = "no_data"


class ResourceNotFoundError(ActionError):
    """Raised when a requested meal, food, recipe, plan, or draft item does not exist."""

    default_code = "not_found"


class ValidationError(ActionError):
    """Raised when semantic input validation fails inside an action handler."""

    default_code = "invalid_input"


class OperationFailedError(ActionError):
    """Raised when an upstream operation (LLM, todo, planner) fails."""

    default_code = "operation_failed"


def get_runtime(hass: HomeAssistant) -> DomainRuntime:
    """Safely retrieve the active DomainRuntime or raise RuntimeNotLoadedError."""
    runtime: DomainRuntime | None = hass.data.get(DOMAIN)
    if runtime is None:
        raise RuntimeNotLoadedError("ha-calories-buddy integration is not loaded")
    return runtime


def resolve_person_runtime(
    hass: HomeAssistant,
    *,
    explicit_person: str | None = None,
    context_user_id: str | None = None,
) -> tuple[DomainRuntime, PersonRuntimeData]:
    """Resolve both DomainRuntime and PersonRuntimeData safely without raw KeyErrors."""
    runtime = get_runtime(hass)
    try:
        profile = resolve_person(
            hass,
            explicit_person=explicit_person,
            context_user_id=context_user_id,
        )
    except (PersonNotFoundError, PersonAmbiguousError) as exc:
        raise PersonResolutionError(str(exc)) from exc

    person_rt = runtime.persons.get(profile.person_id)
    if person_rt is None:
        raise RuntimeNotLoadedError(f"Person profile is not active: {profile.person_id}")
    return runtime, person_rt


async def ensure_dashboard_state(
    person_rt: PersonRuntimeData,
) -> PersonDashboardState:
    """Return coordinator dashboard state, refreshing automatically if not yet populated."""
    if person_rt.coordinator.data is None:
        await person_rt.coordinator.async_refresh()
    state = person_rt.coordinator.data
    if state is None:
        raise DashboardUnavailableError("Dashboard state unavailable")
    return state


def parse_iso_date(
    raw: str | date | None,
    *,
    default: date | None = None,
    field_name: str = "date",
) -> date:
    """Parse an ISO YYYY-MM-DD date string or date object with structured ValidationError."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default if default is not None else dt_util.now().date()
    if isinstance(raw, date):
        return raw
    cleaned = raw.strip()
    if len(cleaned) != 10:
        raise ValidationError(f"Invalid {field_name}: expected YYYY-MM-DD")
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(f"Invalid {field_name}: expected YYYY-MM-DD") from exc


def validate_date_span(
    start_date: date,
    end_date: date,
    *,
    max_days: int = 31,
) -> tuple[date, date]:
    """Validate that start_date <= end_date and span does not exceed max_days."""
    if end_date < start_date:
        raise ValidationError("end_date must be on or after start_date")
    span_days = (end_date - start_date).days + 1
    if span_days > max_days:
        raise ValidationError(f"Date range cannot exceed {max_days} days")
    return start_date, end_date


@asynccontextmanager
async def llm_operation_lock(person_rt: PersonRuntimeData) -> AsyncIterator[None]:
    """Serialize concurrent LLM operations per person using PersonRuntimeData.llm_lock."""
    async with person_rt.llm_lock:
        yield


async def schedule_person_update(
    runtime: DomainRuntime,
    person_id: str,
    reason: str,
    *,
    refresh_coordinator: bool = True,
    non_blocking_refresh: bool = False,
) -> None:
    """Broadcast person update event and refresh coordinator synchronously or asynchronously."""
    await runtime.async_notify_person_updated(
        person_id,
        reason,
        refresh_coordinator=refresh_coordinator,
        non_blocking_refresh=non_blocking_refresh,
    )


def safe_person_payload(
    runtime: DomainRuntime, profile: PersonProfile
) -> dict[str, Any]:
    """Serialize PersonProfile without ever exposing secret API keys."""
    return {
        "person_id": profile.person_id,
        "display_name": profile.display_name,
        "ha_user_id": profile.ha_user_id,
        "ha_person_entity": profile.ha_person_entity,
        "language": profile.language,
        "goal_type": profile.goal_type.value,
        "target_mode": profile.target_mode.value,
        "tdee_engine": profile.tdee_engine.value,
        "target_weight_kg": profile.target_weight_kg,
        "target_body_fat_pct": profile.target_body_fat_pct,
        "has_manual_training_targets": bool(
            profile.manual_targets is not None
            and profile.manual_targets.training_kcal is not None
        ),
        "todo_entity": profile.entity_mappings.todo_entity,
        "workout_calendar_entity": profile.entity_mappings.workout_calendar_entity,
        "activities_entity": profile.entity_mappings.activities_entity,
        "llm_enabled": runtime.is_llm_enabled(profile),
        "meal_slots": [s.model_dump(mode="json") for s in profile.meal_slots],
    }


def list_safe_persons(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return safe serialized person profiles for all loaded persons (empty if unloaded)."""
    runtime: DomainRuntime | None = hass.data.get(DOMAIN)
    if runtime is None:
        return []
    return [
        safe_person_payload(runtime, prt.profile)
        for prt in runtime.persons.values()
    ]


async def build_food_meta_map(
    runtime: DomainRuntime,
    person_id: str,
    food_ids: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Batch-hydrate compact food metadata (portions, category, sugars) in one query."""
    unique_ids = list(dict.fromkeys(fid for fid in food_ids if fid))
    if not unique_ids:
        return {}
    foods = await runtime.food_repo.get_effective_foods_by_ids(
        unique_ids, person_id=person_id
    )
    return {
        fid: {
            "category": ef.category,
            "preparation_state": ef.preparation_state.value,
            "yield_factor": ef.yield_factor,
            "food_portions": dict(ef.food_portions),
            "person_portions": dict(ef.person_portions),
            "sugars_g": ef.macros_per_100g.sugars_g,
        }
        for fid, ef in foods.items()
    }
