"""Shared application actions for shopping drafts, compact item updates, and todo sync."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.actions.context import (
    OperationFailedError,
    ResourceNotFoundError,
    ValidationError,
    parse_iso_date,
    schedule_person_update,
    validate_date_span,
)
from custom_components.ha_calories_buddy.core.models import (
    ShoppingDraft,
    ShoppingDraftItem,
)
from custom_components.ha_calories_buddy.core.planner.shopping import (
    aisle_for_category,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.shopping_bridge import (
    async_commit_draft_to_todo,
)

_MAX_SHOPPING_SPAN_DAYS = 31


async def async_get_shopping_draft(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    include_committed: bool = True,
) -> dict[str, Any]:
    """Fetch the latest shopping draft and configured HA todo.* entity."""
    draft = await runtime.shopping_repo.get_latest_draft(
        person_rt.person_id,
        include_committed=include_committed,
    )
    return {
        "draft": draft.model_dump(mode="json") if draft is not None else None,
        "todo_entity": person_rt.profile.entity_mappings.todo_entity,
    }


async def async_generate_shopping_draft(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    include_household: bool = False,
    reason: str = "ws_generate_shopping_draft",
) -> ShoppingDraft:
    """Generate a consolidated shopping draft across a bounded date span (<= 31 days)."""
    today = dt_util.now().date()
    start_d = parse_iso_date(start_date, default=today, field_name="start_date")
    end_d = parse_iso_date(
        end_date, default=start_d + timedelta(days=6), field_name="end_date"
    )
    validate_date_span(start_d, end_d, max_days=_MAX_SHOPPING_SPAN_DAYS)

    profiles = (
        [prt.profile for prt in runtime.persons.values()]
        if include_household and runtime.persons
        else [person_rt.profile]
    )
    draft = await runtime.shopping_service.generate_draft(
        person_rt.profile, profiles, start_d, end_d
    )
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        refresh_coordinator=False,
    )
    return draft


async def async_update_shopping_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    draft_id: str,
    draft_item_id: str,
    label: str | None = None,
    quantity: float | None = None,
    unit: str | None = None,
    aisle: str | None = None,
    brand: str | None = None,
    update_brand: bool = False,
    checked: bool | None = None,
    compact: bool = False,
) -> dict[str, Any]:
    """Update a shopping draft item, returning either a compact delta or full draft."""
    del person_rt
    if quantity is not None and float(quantity) <= 0.0:
        raise ValidationError("quantity must be greater than zero")

    clean_draft_id = draft_id.strip()
    clean_item_id = draft_item_id.strip()
    qty_arg = float(quantity) if quantity is not None else None

    if compact:
        compact_res = await runtime.shopping_repo.update_draft_item_compact(
            clean_draft_id,
            clean_item_id,
            label=label,
            quantity=qty_arg,
            unit=unit,
            aisle=aisle,
            brand=brand,
            update_brand=update_brand,
            checked=checked,
        )
        if compact_res is None:
            raise ResourceNotFoundError("Shopping item not found")
        updated_item, checked_count, total_count = compact_res
        return {
            "item": updated_item.model_dump(mode="json"),
            "draft_id": clean_draft_id,
            "checked_count": checked_count,
            "total_count": total_count,
        }

    updated_draft = await runtime.shopping_repo.update_draft_item(
        clean_draft_id,
        clean_item_id,
        label=label,
        quantity=qty_arg,
        unit=unit,
        aisle=aisle,
        brand=brand,
        update_brand=update_brand,
        checked=checked,
    )
    if updated_draft is None:
        raise ResourceNotFoundError("Shopping item not found")

    matched_item = next(
        (it for it in updated_draft.items if it.draft_item_id == clean_item_id),
        None,
    )
    checked_count = sum(1 for it in updated_draft.items if it.checked)
    total_count = len(updated_draft.items)
    return {
        "draft": updated_draft.model_dump(mode="json"),
        "item": matched_item.model_dump(mode="json") if matched_item is not None else None,
        "draft_id": updated_draft.draft_id,
        "checked_count": checked_count,
        "total_count": total_count,
    }


async def async_add_shopping_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    label: str,
    draft_id: str | None = None,
    quantity: float = 1.0,
    unit: str = "pcs",
    aisle: str | None = None,
    brand: str | None = None,
    reason: str | None = None,
) -> ShoppingDraft:
    """Append a manual grocery item to the specified or latest ShoppingDraft."""
    clean_label = label.strip()
    if not clean_label:
        raise ValidationError("label must not be empty")
    if float(quantity) <= 0.0:
        raise ValidationError("quantity must be greater than zero")

    today = dt_util.now().date()
    target_draft_id = (draft_id or "").strip()
    if not target_draft_id:
        existing = await runtime.shopping_repo.get_latest_draft(person_rt.person_id)
        if existing is None:
            existing = await runtime.shopping_repo.save_draft(
                ShoppingDraft(
                    draft_id=f"draft_{uuid.uuid4().hex[:12]}",
                    person_id=person_rt.person_id,
                    start_date=today,
                    end_date=today + timedelta(days=6),
                    scope_person_ids=[person_rt.person_id],
                    items=[],
                )
            )
        target_draft_id = existing.draft_id

    item = ShoppingDraftItem(
        draft_item_id=f"sitem_{uuid.uuid4().hex[:10]}",
        draft_id=target_draft_id,
        label=clean_label,
        brand=(brand or "").strip() or None,
        quantity=max(0.1, float(quantity)),
        unit=(unit or "pcs").strip() or "pcs",
        category="other",
        aisle=(aisle or "").strip() or aisle_for_category("other"),
        checked=True,
    )
    updated = await runtime.shopping_repo.add_draft_item(target_draft_id, item)
    if updated is None:
        raise ResourceNotFoundError("Shopping draft not found")
    if reason:
        await schedule_person_update(
            runtime,
            person_rt.person_id,
            reason,
            refresh_coordinator=False,
        )
    return updated


async def async_delete_shopping_item(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    draft_id: str,
    draft_item_id: str,
) -> ShoppingDraft:
    """Remove an item from an existing ShoppingDraft."""
    del person_rt
    updated = await runtime.shopping_repo.delete_draft_item(
        draft_id.strip(), draft_item_id.strip()
    )
    if updated is None:
        raise ResourceNotFoundError("Shopping item not found")
    return updated


async def async_commit_shopping_draft(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    draft_id: str | None = None,
    todo_entity: str | None = None,
) -> dict[str, Any]:
    """Commit checked shopping draft items to HA todo.* with concurrency & partial failure reporting."""
    try:
        return await async_commit_draft_to_todo(
            runtime.hass,
            runtime,
            person_rt.profile,
            draft_id=draft_id or None,
            todo_entity_override=todo_entity or None,
        )
    except HomeAssistantError as exc:
        raise OperationFailedError(str(exc), code="commit_shopping_failed") from exc
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="commit_shopping_failed") from exc
