"""Integration tests for modular Wave 3 services, services.yaml parity, and error mapping."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import probatio as vol
import pytest
import yaml
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.const import (
    CONF_LLM_MODEL,
    CONF_LLM_PROVIDER,
    DOMAIN,
    LLM_PROVIDER_OLLAMA,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime
from tests.integration.conftest import setup_hub_and_persons

SERVICES_YAML_PATH = (
    Path(__file__).resolve().parents[2]
    / "custom_components"
    / "ha_calories_buddy"
    / "services.yaml"
)


def _extract_schema_markers(schema_obj: Any) -> dict[str, tuple[vol.Marker, Any]]:
    """Return a map of field_name -> (Marker, validator) from a probatio Schema."""
    assert isinstance(schema_obj, vol.Schema), f"Expected probatio.Schema, got {type(schema_obj)}"
    assert isinstance(schema_obj.schema, dict), "Expected dict-based service schema"
    fields: dict[str, tuple[vol.Marker, Any]] = {}
    for key, validator in schema_obj.schema.items():
        assert isinstance(key, vol.Marker), f"Schema key must be vol.Marker, got {key!r}"
        fields[str(key.schema)] = (key, validator)
    return fields


async def test_services_yaml_complete_parity_with_registered_services(
    hass: HomeAssistant,
) -> None:
    """Assert 100% 1:1 parity between services.yaml and registered HA domain services."""
    hub_entry, person_entries = await setup_hub_and_persons(hass)

    raw_yaml = yaml.safe_load(SERVICES_YAML_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw_yaml, dict)
    assert len(raw_yaml) == 23
    assert "save_food" in raw_yaml

    registered = hass.services.async_services_for_domain(DOMAIN)
    assert set(raw_yaml.keys()) == set(registered.keys())

    for svc_name, svc_doc in raw_yaml.items():
        assert isinstance(svc_doc, dict), f"{svc_name} definition must be a mapping"
        assert svc_doc.get("name"), f"{svc_name} missing name in services.yaml"
        assert svc_doc.get("description"), f"{svc_name} missing description in services.yaml"

        svc_obj = registered[svc_name]
        assert svc_obj.supports_response == SupportsResponse.OPTIONAL

        yaml_fields = svc_doc.get("fields", {})
        assert isinstance(yaml_fields, dict)
        schema_fields = _extract_schema_markers(svc_obj.schema)

        assert set(yaml_fields.keys()) == set(schema_fields.keys()), (
            f"Field mismatch for service '{svc_name}': "
            f"yaml-only={set(yaml_fields) - set(schema_fields)}, "
            f"schema-only={set(schema_fields) - set(yaml_fields)}"
        )

        for field_name, field_doc in yaml_fields.items():
            assert field_doc.get("name"), f"{svc_name}.{field_name} missing name"
            assert "selector" in field_doc, f"{svc_name}.{field_name} missing selector"

            marker, validator = schema_fields[field_name]
            yaml_required = bool(field_doc.get("required", False))
            schema_required = isinstance(marker, vol.Required)
            assert yaml_required == schema_required, (
                f"Required flag mismatch on {svc_name}.{field_name}: "
                f"yaml={yaml_required}, schema={schema_required}"
            )

            # Verify every documented select option is accepted by the schema validator
            selector = field_doc["selector"]
            if isinstance(selector, dict) and "select" in selector:
                options = selector["select"].get("options", [])
                assert options, f"{svc_name}.{field_name} select has empty options"
                field_schema = vol.Schema(validator)
                for option in options:
                    assert field_schema(option) == option, (
                        f"Option {option!r} failed validation on {svc_name}.{field_name}"
                    )

    # Confirm key Wave 3 fields exist in services.yaml
    assert "date" in raw_yaml["log_meal_item"]["fields"]
    assert "date" in raw_yaml["log_weight"]["fields"]
    assert "unspecified" in raw_yaml["update_meal_item"]["fields"]["state"]["selector"]["select"]["options"]
    assert "sugars_g_per_100g" in raw_yaml["save_food"]["fields"]
    assert "custom_portions" in raw_yaml["save_food"]["fields"]
    assert "merge_custom_portions" in raw_yaml["save_food"]["fields"]

    # Unloading all entries cleans up every registered domain service
    for entry in [*person_entries, hub_entry]:
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.services.async_services_for_domain(DOMAIN) == {}


async def test_services_wave3_meals_weight_and_state_flows(
    hass: HomeAssistant,
) -> None:
    """Test historical log_meal_item, historical/future log_weight, and update_meal_item unspecified state."""
    await setup_hub_and_persons(hass)
    runtime: DomainRuntime = hass.data[DOMAIN]
    today = dt_util.now().date()
    past_date = today - timedelta(days=3)
    future_date = today + timedelta(days=1)

    # 1. log_meal_item with historical date persists on past_date without altering today's totals
    past_resp = await hass.services.async_call(
        DOMAIN,
        "log_meal_item",
        {
            "person": "Marco",
            "food_id": "seed_apple",
            "quantity": 150,
            "unit": "g",
            "state": "ready_to_eat",
            "meal_slot": "Spuntino",
            "date": past_date.isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    assert past_resp is not None
    assert past_resp["meal_log"]["log_date"] == past_date.isoformat()
    assert past_resp["meal_log"]["total_macros"]["sugars_g"] > 0.0

    past_meals = await runtime.meal_repo.list_meals_for_date("person_marco", past_date)
    today_meals = await runtime.meal_repo.list_meals_for_date("person_marco", today)
    assert len(past_meals) == 1
    assert len(today_meals) == 0

    # 2. log_weight with historical date persists snapshot & computes EMA; future date raises ServiceValidationError
    wt_resp = await hass.services.async_call(
        DOMAIN,
        "log_weight",
        {
            "person": "Marco",
            "weight_kg": 81.4,
            "date": past_date.isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    assert wt_resp is not None
    assert wt_resp["snapshot"]["snap_date"] == past_date.isoformat()
    assert wt_resp["snapshot"]["weight_kg"] == pytest.approx(81.4)

    snaps = await runtime.profile_repo.get_biometric_snapshots_range(
        "person_marco", past_date, today
    )
    assert any(
        s.snap_date == past_date and s.weight_kg == pytest.approx(81.4)
        for s in snaps
    )

    with pytest.raises(ServiceValidationError, match="future date"):
        await hass.services.async_call(
            DOMAIN,
            "log_weight",
            {
                "person": "Marco",
                "weight_kg": 80.5,
                "date": future_date.isoformat(),
            },
            blocking=True,
            return_response=True,
        )

    # 3. update_meal_item supports state="unspecified" (resolves back to food's canonical state)
    rice_resp = await hass.services.async_call(
        DOMAIN,
        "log_meal_item",
        {
            "person": "Marco",
            "food_id": "seed_basmati_rice_raw",
            "quantity": 100,
            "unit": "g",
            "state": "cooked",
            "meal_slot": "Pranzo",
        },
        blocking=True,
        return_response=True,
    )
    assert rice_resp is not None
    log_id = rice_resp["meal_log"]["log_id"]
    item_id = rice_resp["meal_log"]["items"][0]["item_id"]
    assert rice_resp["meal_log"]["items"][0]["input_state"] == "cooked"
    cooked_ref_grams = rice_resp["meal_log"]["items"][0]["resolved_grams_ref"]
    assert cooked_ref_grams < 100.0

    upd_resp = await hass.services.async_call(
        DOMAIN,
        "update_meal_item",
        {
            "person": "Marco",
            "log_id": log_id,
            "item_id": item_id,
            "quantity": 100,
            "unit": "g",
            "state": "unspecified",
        },
        blocking=True,
        return_response=True,
    )
    assert upd_resp is not None
    updated_item = upd_resp["meal_log"]["items"][0]
    assert updated_item["input_quantity"] == pytest.approx(100.0)
    assert updated_item["input_state"] == "raw"
    assert updated_item["resolved_grams_ref"] == pytest.approx(100.0)

    # 4. delete_meal succeeds and deleting a nonexistent log_id raises HomeAssistantError
    del_resp = await hass.services.async_call(
        DOMAIN,
        "delete_meal",
        {"person": "Marco", "log_id": log_id},
        blocking=True,
        return_response=True,
    )
    assert del_resp == {"deleted": True, "log_id": log_id}

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "delete_meal",
            {"person": "Marco", "log_id": "nonexistent_log_id"},
            blocking=True,
            return_response=True,
        )
    assert not isinstance(exc_info.value, ServiceValidationError)


async def test_services_log_meal_text_with_historical_date(
    hass: HomeAssistant,
) -> None:
    """Verify log_meal_text forwards historical date and delegates through actions/meals."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_MODEL: "llama3.1:8b",
        },
    )
    past_date = (dt_util.now().date() - timedelta(days=2)).isoformat()
    parsed_json = json.dumps(
        {
            "meal_slot": "Cena",
            "items": [
                {
                    "name": "mela",
                    "quantity": 120,
                    "unit": "g",
                    "preparation_state": "ready_to_eat",
                }
            ],
        }
    )
    with patch(
        "custom_components.ha_calories_buddy.core.llm.ollama_client.OllamaClient._raw_structured_completion",
        return_value=parsed_json,
    ):
        resp = await hass.services.async_call(
            DOMAIN,
            "log_meal_text",
            {
                "person": "Marco",
                "text": "120g mela",
                "date": past_date,
                "meal_slot": "Cena",
            },
            blocking=True,
            return_response=True,
        )
    assert resp is not None
    assert resp["meal_log"]["log_date"] == past_date
    assert resp["meal_log"]["meal_slot"] == "Cena"


async def test_services_save_food_sugars_and_custom_portions(
    hass: HomeAssistant,
) -> None:
    """Verify save_food service saves sugars, merges custom portions, and supports person overrides."""
    await setup_hub_and_persons(hass)

    # 1. Create global food with sugars_g_per_100g & custom_portions
    created = await hass.services.async_call(
        DOMAIN,
        "save_food",
        {
            "person": "Marco",
            "name": "Artisan Sourdough",
            "brand": "Forno Test",
            "kcal_per_100g": 250.0,
            "protein_g_per_100g": 9.0,
            "carbs_g_per_100g": 48.0,
            "fat_g_per_100g": 1.5,
            "fiber_g_per_100g": 4.0,
            "sugars_g_per_100g": 3.2,
            "category": "bread",
            "preparation_state": "ready_to_eat",
            "custom_portions": {"slice": 40.0},
            "scope": "global",
        },
        blocking=True,
        return_response=True,
    )
    assert created is not None
    food = created["food"]
    assert food is not None
    food_id = food["food_id"]
    assert food["macros_per_100g"]["sugars_g"] == pytest.approx(3.2)
    assert food["food_portions"] == {"slice": 40.0}

    # 2. Merge additional custom portion on global food without erasing prior portion
    merged = await hass.services.async_call(
        DOMAIN,
        "save_food",
        {
            "person": "Marco",
            "food_id": food_id,
            "name": "Artisan Sourdough",
            "kcal_per_100g": 250.0,
            "protein_g_per_100g": 9.0,
            "carbs_g_per_100g": 48.0,
            "fat_g_per_100g": 1.5,
            "fiber_g_per_100g": 4.0,
            "sugars_g_per_100g": 3.2,
            "category": "bread",
            "custom_portions": {"loaf": 500.0},
            "merge_custom_portions": True,
            "scope": "global",
        },
        blocking=True,
        return_response=True,
    )
    assert merged is not None
    assert merged["food"]["food_portions"] == {"slice": 40.0, "loaf": 500.0}

    # 3. Save per-person override with sugars + custom portion merge
    overridden = await hass.services.async_call(
        DOMAIN,
        "save_food",
        {
            "person": "Marco",
            "food_id": food_id,
            "name": "Artisan Sourdough",
            "preferred_alias": "My Sourdough",
            "kcal_per_100g": 240.0,
            "protein_g_per_100g": 9.5,
            "carbs_g_per_100g": 45.0,
            "fat_g_per_100g": 1.5,
            "sugars_g_per_100g": 2.4,
            "custom_portions": {"thick_slice": 55.0},
            "merge_custom_portions": True,
            "scope": "person",
        },
        blocking=True,
        return_response=True,
    )
    assert overridden is not None
    ovr_food = overridden["food"]
    assert ovr_food["has_override"] is True
    assert ovr_food["preferred_alias"] == "My Sourdough"
    assert ovr_food["macros_per_100g"]["sugars_g"] == pytest.approx(2.4)
    assert ovr_food["person_portions"] == {"thick_slice": 55.0}

    # 4. Person override on nonexistent food_id maps ResourceNotFoundError -> HomeAssistantError
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "save_food",
            {
                "person": "Marco",
                "food_id": "missing_food_id",
                "name": "Missing",
                "kcal_per_100g": 100.0,
                "protein_g_per_100g": 5.0,
                "carbs_g_per_100g": 10.0,
                "fat_g_per_100g": 2.0,
                "scope": "person",
            },
            blocking=True,
            return_response=True,
        )
    assert not isinstance(exc_info.value, ServiceValidationError)


async def test_services_action_error_mapping_logging_and_strict_validation(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify ActionError -> ServiceValidationError/HomeAssistantError mapping, logs, and probatio checks."""
    await setup_hub_and_persons(hass)
    today = dt_util.now().date()
    caplog.set_level(logging.WARNING, logger="custom_components.ha_calories_buddy.services.common")

    # 1. PersonResolutionError -> ServiceValidationError + low-cardinality structured warning
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "lookup_barcode",
            {"barcode": "8001234567890", "person": "person_unknown"},
            blocking=True,
            return_response=True,
        )
    rec_person = caplog.records[-1]
    assert rec_person.getMessage() == "service_call_failed"
    assert rec_person.__dict__["structured"] == {
        "service": "lookup_barcode",
        "error_code": "person_resolve_failed",
        "error_type": "PersonResolutionError",
    }

    # 2. ValidationError (date span > 31 days) -> ServiceValidationError
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "create_shopping_draft",
            {
                "person": "Marco",
                "start_date": today.isoformat(),
                "end_date": (today + timedelta(days=45)).isoformat(),
            },
            blocking=True,
            return_response=True,
        )
    rec_val = caplog.records[-1]
    assert rec_val.getMessage() == "service_call_failed"
    assert rec_val.__dict__["structured"]["service"] == "create_shopping_draft"
    assert rec_val.__dict__["structured"]["error_type"] == "ValidationError"

    # 3. ResourceNotFoundError -> HomeAssistantError (not ServiceValidationError)
    with pytest.raises(HomeAssistantError) as not_found_exc:
        await hass.services.async_call(
            DOMAIN,
            "promote_plan_meal",
            {"person": "Marco", "plan_item_id": "nonexistent_plan_item"},
            blocking=True,
            return_response=True,
        )
    assert not isinstance(not_found_exc.value, ServiceValidationError)
    assert caplog.records[-1].__dict__["structured"]["error_type"] == "ResourceNotFoundError"

    # 4. OperationFailedError (LLM disabled on Hub) -> HomeAssistantError (not ServiceValidationError)
    with pytest.raises(HomeAssistantError) as op_exc:
        await hass.services.async_call(
            DOMAIN,
            "log_meal_text",
            {"person": "Marco", "text": "100g pasta"},
            blocking=True,
            return_response=True,
        )
    assert not isinstance(op_exc.value, ServiceValidationError)
    assert caplog.records[-1].__dict__["structured"]["error_type"] == "OperationFailedError"

    # 5. Strict probatio schema rejections across domain services
    invalid_calls: list[tuple[str, dict[str, Any]]] = [
        ("log_meal_item", {"person": "Marco", "food_id": "seed_apple", "quantity": 0}),
        ("log_meal_item", {"person": "Marco", "food_id": "seed_apple", "quantity": 50, "date": "2026/05/01"}),
        ("update_meal_item", {"person": "Marco", "log_id": "x", "item_id": "y", "quantity": 50, "state": "fried"}),
        ("log_weight", {"person": "Marco", "weight_kg": 10.0}),
        ("rebalance_today", {"person": "Marco", "spread_days": 9}),
        ("generate_meal_plan", {"person": "Marco", "num_days": 14}),
        ("suggest_meal", {"person": "Marco", "budget_mode": "invalid_mode"}),
        ("set_preference", {"person": "Marco", "scope": "person", "target_type": "ingredient", "target_value": "nuts", "stance": "hate"}),
        ("save_recipe", {"person": "Marco", "name": "Empty", "ingredients": []}),
        ("save_food", {"person": "Marco", "name": "Bad Sugar", "kcal_per_100g": 100, "protein_g_per_100g": 5, "carbs_g_per_100g": 10, "fat_g_per_100g": 2, "sugars_g_per_100g": -1.0}),
        ("save_food", {"person": "Marco", "name": "Bad Portion", "kcal_per_100g": 100, "protein_g_per_100g": 5, "carbs_g_per_100g": 10, "fat_g_per_100g": 2, "custom_portions": {"cup": 0}}),
        ("save_workout_schedule", {"person": "Marco", "weekday": 9, "title": "Bad Day"}),
        ("save_workout_schedule", {"person": "Marco", "weekday": 1, "title": "Bad Time", "time_of_day": "25:99"}),
        ("save_workout_schedule", {"person": "Marco", "weekday": 1, "title": "Bad Activity", "activity_type": "skydiving"}),
    ]
    for svc_name, payload in invalid_calls:
        with pytest.raises(vol.Invalid, match=r".+"):
            await hass.services.async_call(
                DOMAIN,
                svc_name,
                payload,
                blocking=True,
                return_response=True,
            )

    # 6. Valid mobility workout schedule & set_preference work cleanly
    wk = await hass.services.async_call(
        DOMAIN,
        "save_workout_schedule",
        {
            "person": "Marco",
            "weekday": 2,
            "title": "Morning Mobility",
            "activity_type": "mobility",
            "duration_min": 30,
            "time_of_day": "07:30",
        },
        blocking=True,
        return_response=True,
    )
    assert wk is not None
    assert wk["workout"]["activity_type"] == "mobility"

    pref = await hass.services.async_call(
        DOMAIN,
        "set_preference",
        {
            "person": "Marco",
            "scope": "person",
            "target_type": "ingredient",
            "target_value": "peanuts",
            "stance": "allergy",
            "notes": "strict",
        },
        blocking=True,
        return_response=True,
    )
    assert pref is not None
    assert pref["preference"]["stance"] == "allergy"
