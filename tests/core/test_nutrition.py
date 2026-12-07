"""Unit tests for deterministic nutrition math, Atwater, yield, units, and resolver."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from pydantic import BaseModel

from custom_components.ha_calories_buddy.core.llm.base import LLMClient
from custom_components.ha_calories_buddy.core.llm.prompts.meal_parse import (
    ParsedMealItemSchema,
    ParsedMealResponseSchema,
)
from custom_components.ha_calories_buddy.core.llm.prompts.recipe_parse import (
    ParsedRecipeIngredientSchema,
    ParsedRecipeSchema,
)
from custom_components.ha_calories_buddy.core.models import (
    ConfidenceLevel,
    EffectiveFood,
    FoodItem,
    FoodPortion,
    FoodSource,
    LabelStandard,
    LLMConfig,
    Macros,
    MealSlotConfig,
    PersonFoodOverride,
    PersonProfile,
    PreparationState,
    RecipeIngredientInput,
    WarningCode,
)
from custom_components.ha_calories_buddy.core.nutrition.atwater import check_atwater
from custom_components.ha_calories_buddy.core.nutrition.calculator import (
    compute_macros_for_grams,
    sum_macros,
)
from custom_components.ha_calories_buddy.core.nutrition.providers import (
    open_food_facts as off_mod,
)
from custom_components.ha_calories_buddy.core.nutrition.providers import usda as usda_mod
from custom_components.ha_calories_buddy.core.nutrition.providers.open_food_facts import (
    OpenFoodFactsProvider,
)
from custom_components.ha_calories_buddy.core.nutrition.providers.usda import USDAProvider
from custom_components.ha_calories_buddy.core.nutrition.recipes import RecipeService
from custom_components.ha_calories_buddy.core.nutrition.resolver import (
    FoodCandidateRequest,
    FoodResolver,
)
from custom_components.ha_calories_buddy.core.nutrition.units import (
    convert_to_grams,
    normalize_unit,
)
from custom_components.ha_calories_buddy.core.nutrition.yield_factors import (
    convert_to_reference_grams,
    resolve_preparation_state,
)
from custom_components.ha_calories_buddy.core.planner.meal_parser import (
    MealLoggingService,
)
from custom_components.ha_calories_buddy.core.storage.database import Database
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.profile_repo import ProfileRepository
from custom_components.ha_calories_buddy.core.storage.recipe_repo import RecipeRepository
from custom_components.ha_calories_buddy.core.storage.seeder import (
    normalize_text,
    seed_database_if_empty,
)
from tests.core.http_mock import FakeClientSession


class _StubLLMEstimator:
    async def estimate_food(
        self,
        name: str,
        brand: str | None,
        preparation_state: PreparationState,
        language: str,
    ) -> FoodItem | None:
        return FoodItem(
            food_id="llm_est_1",
            name=name,
            normalized_name=normalize_text(name),
            brand=brand,
            category="other",
            preparation_state=(
                PreparationState.READY_TO_EAT
                if preparation_state == PreparationState.UNSPECIFIED
                else preparation_state
            ),
            macros_per_100g=Macros(kcal=250.0, protein_g=10.0, carbs_g=30.0, fat_g=10.0),
            source=FoodSource.LLM_ESTIMATED,
        )


def test_atwater_eu_vs_us_and_warning() -> None:
    """Verify EU vs US fiber handling and Atwater typo detection."""
    eu_macros = Macros(kcal=116.0, protein_g=9.0, carbs_g=16.0, fat_g=0.4, fiber_g=7.9)
    res_eu = check_atwater(eu_macros, LabelStandard.EU)
    assert res_eu.warning is False

    us_macros = Macros(kcal=148.0, protein_g=10.0, carbs_g=24.0, fat_g=4.0, fiber_g=12.0)
    res_us = check_atwater(us_macros, LabelStandard.US)
    assert res_us.warning is False

    bad_macros = Macros(kcal=900.0, protein_g=10.0, carbs_g=5.0, fat_g=1.0)
    res_bad = check_atwater(bad_macros, LabelStandard.EU)
    assert res_bad.warning is True

    espresso = Macros(kcal=2.0, protein_g=0.1, carbs_g=0.0, fat_g=0.0)
    assert check_atwater(espresso, LabelStandard.EU).warning is False


def test_yield_conversions_and_ambiguity() -> None:
    """Verify raw/cooked conversions and category ambiguity heuristics."""
    ref_g = convert_to_reference_grams(200.0, PreparationState.COOKED, PreparationState.RAW, 2.5)
    assert ref_g == pytest.approx(80.0)

    ref_g_cooked = convert_to_reference_grams(
        100.0, PreparationState.RAW, PreparationState.COOKED, 2.4
    )
    assert ref_g_cooked == pytest.approx(240.0)

    state_rice, amb_rice = resolve_preparation_state(
        "rice", 80.0, PreparationState.UNSPECIFIED, PreparationState.RAW
    )
    assert state_rice == PreparationState.RAW
    assert amb_rice is False

    _, amb_big_rice = resolve_preparation_state(
        "rice", 260.0, PreparationState.UNSPECIFIED, PreparationState.RAW
    )
    assert amb_big_rice is True

    _, amb_legumes = resolve_preparation_state(
        "legumes", 250.0, PreparationState.UNSPECIFIED, PreparationState.COOKED
    )
    assert amb_legumes is True


def test_units_and_calculator() -> None:
    """Verify Italian/English unit normalization and macro math."""
    assert normalize_unit("cucchiaio") == "tbsp"
    assert normalize_unit("cucchiaini") == "tsp"
    assert normalize_unit("grammi") == "g"

    grams, unknown = convert_to_grams(2.0, "cucchiai", None)
    assert grams == 30.0
    assert unknown is False

    ml_grams, ml_unknown = convert_to_grams(200.0, "ml", None)
    assert ml_grams == 200.0
    assert ml_unknown is False

    _, unknown_custom = convert_to_grams(1.0, "manciata_ignota", None)
    assert unknown_custom is True

    m1 = compute_macros_for_grams(
        Macros(kcal=352.0, protein_g=8.5, carbs_g=77.7, fat_g=0.5, fiber_g=1.4), 80.0
    )
    assert m1.kcal == pytest.approx(281.6)
    total = sum_macros([m1, Macros(kcal=88.4, protein_g=0.0, carbs_g=0.0, fat_g=9.8)])
    assert total.kcal == pytest.approx(370.0)


@pytest.fixture
async def seeded_db(tmp_path: Path) -> AsyncIterator[Database]:
    db = Database(tmp_path / "nutrition.db")
    await db.initialize()
    await seed_database_if_empty(db)
    profile_repo = ProfileRepository(db)
    await profile_repo.upsert_person(
        PersonProfile(person_id="p_nico", config_entry_id="e_nico", display_name="Nico")
    )
    try:
        yield db
    finally:
        await db.close()


async def test_signature_lunch_scenario_with_off_and_seed(seeded_db: Database) -> None:
    """Test '80g riso basmati Scotti, 1 cucchiaio olio di oliva, 250g lenticchie cotte'."""
    food_repo = FoodRepository(seeded_db)
    http = FakeClientSession()
    http.add_get(
        off_mod.OFF_SEARCH_URL_IT,
        payload={
            "products": [
                {
                    "code": "8001800001111",
                    "product_name_it": "Riso Basmati",
                    "brands": "Scotti",
                    "categories_tags": ["en:rices", "en:basmati-rice"],
                    "nutriments": {
                        "energy-kcal_100g": 352,
                        "proteins_100g": 8.5,
                        "carbohydrates_100g": 77.7,
                        "fat_100g": 0.5,
                        "fiber_100g": 1.4,
                    },
                }
            ]
        },
        repeat=True,
    )

    off = OpenFoodFactsProvider(http.as_aiohttp_session())
    resolver = FoodResolver(food_repo, off_provider=off)

    rice = await resolver.resolve_item(
        person_id="p_nico",
        name="riso basmati",
        brand="Scotti",
        quantity=80.0,
        unit="g",
        state=PreparationState.UNSPECIFIED,
        language="it",
    )
    oil = await resolver.resolve_item(
        person_id="p_nico",
        name="olio di oliva",
        quantity=1.0,
        unit="cucchiaio",
        state=PreparationState.UNSPECIFIED,
        language="it",
    )
    lentils = await resolver.resolve_item(
        person_id="p_nico",
        name="lenticchie cotte",
        quantity=250.0,
        unit="g",
        state=PreparationState.COOKED,
        language="it",
    )
    ambiguous_lentils = await resolver.resolve_item(
        person_id="p_nico",
        name="lenticchie",
        quantity=250.0,
        unit="g",
        state=PreparationState.UNSPECIFIED,
        language="it",
    )

    assert rice.food_id == "off_8001800001111"
    assert rice.brand == "Scotti"
    assert rice.confidence == ConfidenceLevel.HIGH
    assert rice.macros.kcal == pytest.approx(281.6)
    assert rice.warning_code is None

    assert oil.resolved_grams_ref == 10.0
    assert oil.macros.kcal == pytest.approx(88.4)
    assert oil.confidence == ConfidenceLevel.HIGH

    assert lentils.resolved_grams_ref == 250.0
    assert lentils.macros.kcal == pytest.approx(290.0)
    assert lentils.confidence == ConfidenceLevel.HIGH
    assert lentils.warning_code is None

    assert ambiguous_lentils.warning_code == WarningCode.AMBIGUOUS_STATE
    assert ambiguous_lentils.confidence == ConfidenceLevel.MEDIUM

    # Custom person portion override changes 1 cucchiaio oil from 10g to 12g
    await food_repo.upsert_person_override(
        PersonFoodOverride(
            override_id="ovr_oil",
            person_id="p_nico",
            food_id="seed_olive_oil",
            custom_portions={"tbsp": 12.0},
        )
    )
    oil_custom = await resolver.resolve_item(
        person_id="p_nico",
        name="olio di oliva",
        quantity=1.0,
        unit="cucchiaio",
        language="it",
    )
    assert oil_custom.resolved_grams_ref == 12.0


async def test_barcode_atwater_usda_and_llm_fallback(seeded_db: Database) -> None:
    """Verify barcode caching, Atwater warning propagation, USDA, and LLM fallback."""
    food_repo = FoodRepository(seeded_db)
    http = FakeClientSession()
    http.add_get(
        "https://world.openfoodfacts.org/api/v2/product/1234567890123.json",
        payload={
            "status": 1,
            "product": {
                "code": "1234567890123",
                "product_name": "Weird Protein Bar",
                "brands": "TestBrand",
                "serving_quantity": 50,
                "nutriments": {
                    "energy-kcal_100g": 850,
                    "proteins_100g": 20.0,
                    "carbohydrates_100g": 15.0,
                    "fat_100g": 5.0,
                },
            },
        },
    )
    http.add_get(
        "https://world.openfoodfacts.org/cgi/search.pl",
        payload={"products": []},
        repeat=True,
    )
    http.add_get(
        "https://api.nal.usda.gov/fdc/v1/foods/search",
        payload={
            "foods": [
                {
                    "fdcId": 999,
                    "description": "Wild Bison Steak Raw",
                    "foodNutrients": [
                        {"nutrientId": 1008, "value": 109},
                        {"nutrientId": 1003, "value": 21.6},
                        {"nutrientId": 1005, "value": 0.0},
                        {"nutrientId": 1004, "value": 1.8},
                    ],
                }
            ]
        },
    )
    http.add_get(
        "https://api.nal.usda.gov/fdc/v1/foods/search",
        payload={"foods": []},
    )

    off = OpenFoodFactsProvider(http.as_aiohttp_session())
    usda = USDAProvider(http.as_aiohttp_session(), api_key="demo_key")
    resolver = FoodResolver(food_repo, off_provider=off, usda_provider=usda)

    bar_item = await resolver.resolve_item(
        person_id="p_nico",
        name="Weird Protein Bar",
        barcode="1234567890123",
        quantity=50.0,
        unit="g",
    )
    assert bar_item.warning_code == WarningCode.ATWATER_WARNING
    assert bar_item.food_id == "off_1234567890123"

    bison = await resolver.resolve_item(
        person_id="p_nico",
        name="Wild Bison Steak",
        quantity=200.0,
        unit="g",
        state=PreparationState.RAW,
    )
    assert bison.food_source == FoodSource.USDA
    assert bison.macros.kcal == pytest.approx(218.0)

    llm_item = await resolver.resolve_item(
        person_id="p_nico",
        name="Grandma Secret Pastry",
        quantity=100.0,
        unit="g",
        llm_estimator=_StubLLMEstimator(),
    )
    assert llm_item.food_id is None
    assert llm_item.confidence == ConfidenceLevel.LOW
    assert llm_item.warning_code == WarningCode.LLM_ESTIMATED
    assert llm_item.macros.kcal == 250.0

    # Network error handling in providers never raises unhandled exceptions
    http.add_get(
        "https://world.openfoodfacts.org/api/v2/product/9999999999999.json",
        exc=aiohttp.ClientError("offline"),
    )
    assert await off.lookup_barcode("9999999999999") is None


class _CountingSpyProvider:
    """Minimal FoodProvider test double counting search invocations directly."""

    def __init__(self, results: list[FoodItem] | None = None, enabled: bool = True) -> None:
        self._results = list(results or [])
        self.enabled = enabled
        self.search_calls: list[tuple[str, str | None, str, int]] = []

    async def lookup_barcode(self, ean: str) -> FoodItem | None:
        _ = ean
        return None

    async def search(
        self,
        query: str,
        brand: str | None = None,
        language: str = "en",
        limit: int = 5,
    ) -> list[FoodItem]:
        self.search_calls.append((query, brand, language, limit))
        return list(self._results[:limit])


class _ScriptedLLMClient(LLMClient):
    """In-memory LLMClient double backed by FakeClientSession."""

    def __init__(self, responses: list[str]) -> None:
        super().__init__(
            LLMConfig(provider="ollama", model="test", max_retries=0),
            FakeClientSession().as_aiohttp_session(),
        )
        self._responses = list(responses)

    async def _raw_structured_completion(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> str:
        _ = (system_prompt, user_prompt, response_model)
        return self._responses.pop(0) if self._responses else "{}"

    async def health_check(self) -> bool:
        return True


def _sample_off_product(code: str, name: str, brand: str = "TestBrand") -> dict[str, Any]:
    return {
        "code": code,
        "product_name": name,
        "brands": brand,
        "nutriments": {
            "energy-kcal_100g": 210,
            "proteins_100g": 12.0,
            "carbohydrates_100g": 25.0,
            "fat_100g": 6.0,
        },
    }


def _sample_usda_entry(fdc_id: int, description: str, gtin: str | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "fdcId": fdc_id,
        "description": description,
        "foodNutrients": [
            {"nutrientId": 1008, "value": 180},
            {"nutrientId": 1003, "value": 20.0},
            {"nutrientId": 1005, "value": 10.0},
            {"nutrientId": 1004, "value": 6.0},
        ],
    }
    if gtin is not None:
        entry["gtinUpc"] = gtin
    return entry


async def test_branded_miss_calls_off_only_once(seeded_db: Database) -> None:
    """Verify a branded FoodResolver miss queries OFF once and still falls through to USDA."""
    food_repo = FoodRepository(seeded_db)
    off_spy = _CountingSpyProvider(results=[])
    usda_hit = FoodItem(
        food_id="usda_branded_fallback_1",
        name="Hyper Rare Protein Crisp",
        normalized_name="hyper rare protein crisp",
        brand="GhostBrand",
        category="snack",
        preparation_state=PreparationState.READY_TO_EAT,
        macros_per_100g=Macros(kcal=320.0, protein_g=24.0, carbs_g=30.0, fat_g=10.0),
        label_standard=LabelStandard.US,
        source=FoodSource.USDA,
    )
    usda_spy = _CountingSpyProvider(results=[usda_hit])
    resolver = FoodResolver(food_repo, off_provider=off_spy, usda_provider=usda_spy)

    resolved = await resolver.resolve_item(
        person_id="p_nico",
        name="Hyper Rare Protein Crisp",
        brand="GhostBrand",
        quantity=50.0,
        unit="g",
        language="en",
    )

    assert len(off_spy.search_calls) == 1
    assert len(usda_spy.search_calls) == 1
    assert resolved.food_id == "usda_branded_fallback_1"
    assert resolved.food_source == FoodSource.USDA

    # Complete miss across both providers still queries OFF only once
    off_miss = _CountingSpyProvider(results=[])
    usda_miss = _CountingSpyProvider(results=[])
    resolver_miss = FoodResolver(food_repo, off_provider=off_miss, usda_provider=usda_miss)
    missed = await resolver_miss.resolve_item(
        person_id="p_nico",
        name="Completely Unknown Quantum Wafer",
        brand="NoSuchBrand",
        quantity=100.0,
        unit="g",
    )
    assert len(off_miss.search_calls) == 1
    assert len(usda_miss.search_calls) == 1
    assert missed.food_id is None


async def test_off_and_usda_ttl_negative_cache_and_rate_limiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OFF & USDA positive/negative TTL caches, shallow copies, LRU cap, and OFF rate limit."""
    clock = [1000.0]
    monkeypatch.setattr(off_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(usda_mod.time, "monotonic", lambda: clock[0])

    # 1. OpenFoodFactsProvider positive + negative cache (search & barcode) + shallow copy + TTL
    http_off = FakeClientSession()
    http_off.add_get(
        off_mod.OFF_SEARCH_URL,
        payload={"products": [_sample_off_product("8000001", "Oat Cookie")]},
    )
    http_off.add_get(
        off_mod.OFF_SEARCH_URL,
        payload={"products": []},
    )
    http_off.add_get(
        off_mod.OFF_PRODUCT_URL.format(ean="8000001"),
        payload={"status": 1, "product": _sample_off_product("8000001", "Oat Cookie")},
    )
    http_off.add_get(
        off_mod.OFF_PRODUCT_URL.format(ean="8000002"),
        payload={"status": 0},
    )

    off = OpenFoodFactsProvider(
        http_off.as_aiohttp_session(),
        rate_limit_rpm=None,
        backoff_base_s=0.0,
    )

    first_hits = await off.search("oat cookie", limit=3)
    assert len(first_hits) == 1
    assert len(http_off.requests) == 1
    # Mutating caller's returned list must not corrupt cached entry
    first_hits.clear()
    second_hits = await off.search("  Oat   Cookie ", limit=3)
    assert len(second_hits) == 1
    assert second_hits[0].food_id == "off_8000001"
    assert len(http_off.requests) == 1

    # Negative search cache prevents 2nd HTTP call
    assert await off.search("nonexistent_item_xyz", limit=3) == []
    assert len(http_off.requests) == 2
    assert await off.search("nonexistent_item_xyz", limit=3) == []
    assert len(http_off.requests) == 2

    # Barcode positive + negative cache
    bar_hit = await off.lookup_barcode("8000001")
    assert bar_hit is not None and bar_hit.food_id == "off_8000001"
    assert len(http_off.requests) == 3
    bar_hit_2 = await off.lookup_barcode("800-0001")
    assert bar_hit_2 is not None and bar_hit_2.food_id == "off_8000001"
    assert len(http_off.requests) == 3

    assert await off.lookup_barcode("8000002") is None
    assert len(http_off.requests) == 4
    assert await off.lookup_barcode("8000002") is None
    assert len(http_off.requests) == 4

    # Advance past negative TTL (300s) but below positive TTL (900s)
    clock[0] += 305.0
    http_off.add_get(
        off_mod.OFF_SEARCH_URL,
        payload={"products": [_sample_off_product("8000009", "Now Found")]},
    )
    assert len(await off.search("oat cookie", limit=3)) == 1
    assert len(http_off.requests) == 4  # positive cache still valid
    refreshed = await off.search("nonexistent_item_xyz", limit=3)
    assert len(refreshed) == 1
    assert len(http_off.requests) == 5  # negative cache expired

    # Advance past positive TTL (900s total from initial insert)
    clock[0] += 600.0
    http_off.add_get(
        off_mod.OFF_SEARCH_URL,
        payload={"products": [_sample_off_product("8000001", "Oat Cookie Refreshed")]},
    )
    refreshed_pos = await off.search("oat cookie", limit=3)
    assert refreshed_pos[0].name == "Oat Cookie Refreshed"
    assert len(http_off.requests) == 6

    # Bounded LRU eviction (max_entries=2)
    http_lru = FakeClientSession()
    http_lru.add_get(off_mod.OFF_SEARCH_URL, payload={"products": []}, repeat=True)
    off_lru = OpenFoodFactsProvider(
        http_lru.as_aiohttp_session(),
        rate_limit_rpm=None,
        backoff_base_s=0.0,
        cache_max_entries=2,
    )
    await off_lru.search("q1")
    await off_lru.search("q2")
    await off_lru.search("q3")
    assert len(http_lru.requests) == 3
    await off_lru.search("q2")  # still cached
    assert len(http_lru.requests) == 3
    await off_lru.search("q1")  # evicted -> triggers HTTP
    assert len(http_lru.requests) == 4

    # Token-bucket rate limiter on OFF search() (cache hits skip token consumption)
    sleep_calls: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(off_mod.asyncio, "sleep", _fake_sleep)
    http_rl = FakeClientSession()
    http_rl.add_get(off_mod.OFF_SEARCH_URL, payload={"products": []}, repeat=True)
    off_rl = OpenFoodFactsProvider(
        http_rl.as_aiohttp_session(),
        rate_limit_rpm=2.0,
        backoff_base_s=0.0,
    )
    await off_rl.search("rl_one")
    await off_rl.search("rl_two")
    assert sleep_calls == []
    # Cache hit does not consume a rate-limit token
    await off_rl.search("rl_one")
    assert sleep_calls == []
    # 3rd unique request exceeds 2 rpm bucket -> waits 30.0s
    await off_rl.search("rl_three")
    assert sleep_calls == [pytest.approx(30.0)]

    # 2. USDAProvider positive + negative cache (search & barcode) + shallow copy
    http_usda = FakeClientSession()
    http_usda.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={"foods": [_sample_usda_entry(101, "Roasted Almonds", gtin="012345678905")]},
    )
    http_usda.add_get(usda_mod.USDA_SEARCH_URL, payload={"foods": []})
    http_usda.add_get(usda_mod.USDA_SEARCH_URL, payload={"foods": []})

    usda = USDAProvider(
        http_usda.as_aiohttp_session(),
        api_key="demo_key",
        backoff_base_s=0.0,
    )
    u_first = await usda.search("roasted almonds", limit=3)
    assert len(u_first) == 1
    assert len(http_usda.requests) == 1
    u_first.clear()
    u_second = await usda.search("Roasted  Almonds", limit=3)
    assert len(u_second) == 1
    assert u_second[0].food_id == "usda_101"
    assert len(http_usda.requests) == 1

    # Negative search cache
    assert await usda.search("totally_missing_usda_food", limit=3) == []
    assert len(http_usda.requests) == 2
    assert await usda.search("totally_missing_usda_food", limit=3) == []
    assert len(http_usda.requests) == 2

    # Negative barcode cache
    assert await usda.lookup_barcode("0000000000000") is None
    assert len(http_usda.requests) == 3
    assert await usda.lookup_barcode("0000000000000") is None
    assert len(http_usda.requests) == 3


async def test_off_and_usda_transient_429_and_503_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OFF & USDA retry once with short backoff on HTTP 429/500/502/503."""
    sleep_calls: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(off_mod.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(usda_mod.asyncio, "sleep", _fake_sleep)

    # OFF search: 429 -> 200 succeeds on 2nd attempt
    http_off = FakeClientSession()
    http_off.add_get(off_mod.OFF_SEARCH_URL, status=429, body_text="rate limited")
    http_off.add_get(
        off_mod.OFF_SEARCH_URL,
        payload={"products": [_sample_off_product("8001111", "Retry Pasta")]},
    )
    # OFF barcode: 503 -> 200 succeeds on 2nd attempt
    http_off.add_get(
        off_mod.OFF_PRODUCT_URL.format(ean="8002222"),
        status=503,
        body_text="unavailable",
    )
    http_off.add_get(
        off_mod.OFF_PRODUCT_URL.format(ean="8002222"),
        payload={"status": 1, "product": _sample_off_product("8002222", "Retry Yogurt")},
    )
    # OFF exhausted 503 -> 503 returns [] without negative-caching the transient failure
    http_off.add_get(off_mod.OFF_SEARCH_URL, status=503, body_text="down")
    http_off.add_get(off_mod.OFF_SEARCH_URL, status=503, body_text="still down")
    http_off.add_get(
        off_mod.OFF_SEARCH_URL,
        payload={"products": [_sample_off_product("8003333", "Recovered Bread")]},
    )

    off = OpenFoodFactsProvider(
        http_off.as_aiohttp_session(),
        rate_limit_rpm=None,
        backoff_base_s=0.25,
    )
    res_search = await off.search("retry pasta")
    assert len(res_search) == 1 and res_search[0].food_id == "off_8001111"

    res_bar = await off.lookup_barcode("8002222")
    assert res_bar is not None and res_bar.food_id == "off_8002222"

    assert await off.search("recovered bread") == []
    # Subsequent call recovers because transient 503 failure was not negative-cached
    recovered = await off.search("recovered bread")
    assert len(recovered) == 1 and recovered[0].food_id == "off_8003333"
    assert sleep_calls == [0.25, 0.25, 0.25]

    # USDA search: 429 -> 200 and 503 -> 200
    sleep_calls.clear()
    http_usda = FakeClientSession()
    http_usda.add_get(usda_mod.USDA_SEARCH_URL, status=429, body_text="too many")
    http_usda.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={"foods": [_sample_usda_entry(501, "Turkey Breast Raw")]},
    )
    http_usda.add_get(usda_mod.USDA_SEARCH_URL, status=503, body_text="busy")
    http_usda.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={"foods": [_sample_usda_entry(502, "Elk Steak Raw")]},
    )

    usda = USDAProvider(
        http_usda.as_aiohttp_session(),
        api_key="demo_key",
        backoff_base_s=0.15,
    )
    u1 = await usda.search("turkey breast")
    assert len(u1) == 1 and u1[0].food_id == "usda_501"
    u2 = await usda.search("elk steak")
    assert len(u2) == 1 and u2[0].food_id == "usda_502"
    assert len(http_usda.requests) == 4
    assert sleep_calls == [0.15, 0.15]


async def test_search_foods_paginated_parallel_providers_and_batch_barcode_collision(
    seeded_db: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify parallel OFF+USDA search, single batch upsert/hydrate, and barcode collision safety."""
    food_repo = FoodRepository(seeded_db)

    # Pre-seed a local food with a barcode that won't match query "unicorn crunch"
    await food_repo.upsert_global_food(
        FoodItem(
            food_id="existing_bar_owner",
            name="Preexisting Secret Bar",
            normalized_name="preexisting secret bar",
            barcode_ean="8009998887776",
            category="snack",
            preparation_state=PreparationState.READY_TO_EAT,
            macros_per_100g=Macros(kcal=400.0, protein_g=15.0, carbs_g=45.0, fat_g=16.0),
            source=FoodSource.MANUAL,
            verified=True,
        )
    )

    in_flight = 0
    max_in_flight = 0
    both_started = asyncio.Event()

    class _ParallelProvider:
        def __init__(self, items: list[FoodItem]) -> None:
            self._items = items
            self.enabled = True

        async def lookup_barcode(self, ean: str) -> FoodItem | None:
            _ = ean
            return None

        async def search(
            self,
            query: str,
            brand: str | None = None,
            language: str = "en",
            limit: int = 5,
        ) -> list[FoodItem]:
            nonlocal in_flight, max_in_flight
            _ = (query, brand, language, limit)
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            if in_flight >= 2:
                both_started.set()
            try:
                await asyncio.wait_for(both_started.wait(), timeout=1.0)
            finally:
                in_flight -= 1
            return list(self._items)

    off_items = [
        FoodItem(
            food_id="off_8009998887776",
            name="Unicorn Crunch Colliding Bar",
            normalized_name="unicorn crunch colliding bar",
            barcode_ean="8009998887776",
            category="snack",
            preparation_state=PreparationState.READY_TO_EAT,
            macros_per_100g=Macros(kcal=390.0, protein_g=16.0, carbs_g=42.0, fat_g=15.0),
            source=FoodSource.OPEN_FOOD_FACTS,
        ),
        FoodItem(
            food_id="off_new_cluster",
            name="Unicorn Crunch Clusters",
            normalized_name="unicorn crunch clusters",
            barcode_ean="8009998887777",
            category="snack",
            preparation_state=PreparationState.READY_TO_EAT,
            macros_per_100g=Macros(kcal=370.0, protein_g=10.0, carbs_g=60.0, fat_g=9.0),
            source=FoodSource.OPEN_FOOD_FACTS,
        ),
    ]
    usda_items = [
        # Duplicate barcode vs OFF's 2nd item -> deduped before upsert
        FoodItem(
            food_id="usda_dup_bc",
            name="Unicorn Crunch Clusters Duplicate",
            normalized_name="unicorn crunch clusters duplicate",
            barcode_ean="8009998887777",
            category="snack",
            preparation_state=PreparationState.READY_TO_EAT,
            macros_per_100g=Macros(kcal=370.0, protein_g=10.0, carbs_g=60.0, fat_g=9.0),
            source=FoodSource.USDA,
        ),
        FoodItem(
            food_id="usda_new_puffs",
            name="Unicorn Crunch Puffs",
            normalized_name="unicorn crunch puffs",
            category="snack",
            preparation_state=PreparationState.READY_TO_EAT,
            macros_per_100g=Macros(kcal=350.0, protein_g=12.0, carbs_g=58.0, fat_g=7.0),
            source=FoodSource.USDA,
        ),
    ]

    batch_upsert_calls = 0
    batch_hydrate_calls = 0
    orig_upsert = food_repo.upsert_global_foods_batch
    orig_hydrate = food_repo.get_effective_foods_by_ids

    async def _spied_upsert(
        foods: Any, *, replace_portions: bool = False
    ) -> list[FoodItem]:
        nonlocal batch_upsert_calls
        batch_upsert_calls += 1
        return await orig_upsert(foods, replace_portions=replace_portions)

    async def _spied_hydrate(
        food_ids: Any, person_id: str | None = None
    ) -> dict[str, Any]:
        nonlocal batch_hydrate_calls
        batch_hydrate_calls += 1
        return await orig_hydrate(food_ids, person_id=person_id)

    food_repo.upsert_global_foods_batch = _spied_upsert  # type: ignore[method-assign]
    food_repo.get_effective_foods_by_ids = _spied_hydrate  # type: ignore[method-assign]

    resolver = FoodResolver(
        food_repo,
        off_provider=_ParallelProvider(off_items),
        usda_provider=_ParallelProvider(usda_items),
    )

    hits, total = await resolver.search_foods_paginated(
        "unicorn crunch", person_id="p_nico", include_external=True, limit=10
    )

    assert max_in_flight == 2
    assert batch_upsert_calls == 0
    assert batch_hydrate_calls == 0
    assert total == 3
    assert [h.food_id for h in hits] == [
        "existing_bar_owner",
        "off_new_cluster",
        "usda_new_puffs",
    ]
    assert await food_repo.get_by_id("off_new_cluster") is None
    assert await food_repo.get_by_id("usda_new_puffs") is None

    materialized = await resolver.materialize_food(
        "off_new_cluster", person_id="p_nico"
    )
    assert materialized is not None and materialized.food_id == "off_new_cluster"
    assert await food_repo.get_by_id("off_new_cluster") is not None

    # Unexpected exception from one provider is logged while healthy provider still succeeds
    class _ExplodingProvider:
        enabled = True

        async def lookup_barcode(self, ean: str) -> FoodItem | None:
            _ = ean
            return None

        async def search(
            self,
            query: str,
            brand: str | None = None,
            language: str = "en",
            limit: int = 5,
        ) -> list[FoodItem]:
            _ = (query, brand, language, limit)
            raise RuntimeError("provider boom")

    healthy_item = FoodItem(
        food_id="usda_survivor_1",
        name="Xylophone Nebular Wafers",
        normalized_name="xylophone nebular wafers",
        category="grains",
        preparation_state=PreparationState.READY_TO_EAT,
        macros_per_100g=Macros(kcal=360.0, protein_g=14.0, carbs_g=64.0, fat_g=6.0),
        source=FoodSource.USDA,
    )
    res_partial = FoodResolver(
        food_repo,
        off_provider=_ExplodingProvider(),
        usda_provider=_CountingSpyProvider([healthy_item]),
    )
    with caplog.at_level(logging.WARNING):
        partial_hits, partial_total = await res_partial.search_foods_paginated(
            "xylophone nebular wafers", person_id="p_nico", include_external=True, limit=10
        )
    assert partial_total == 1
    assert [h.food_id for h in partial_hits] == ["usda_survivor_1"]
    assert any(rec.message == "external_food_search_failed" for rec in caplog.records)


async def test_parallel_ingredient_resolution_recipes_and_meal_parser(
    seeded_db: Database,
) -> None:
    """Verify concurrent deduplicated resolution in RecipeService and ordered concurrency in MealLoggingService."""
    food_repo = FoodRepository(seeded_db)
    recipe_repo = RecipeRepository(seeded_db)
    meal_repo = MealRepository(seeded_db)
    profile_repo = ProfileRepository(seeded_db)

    profile = PersonProfile(
        person_id="p_nico",
        config_entry_id="e_nico",
        display_name="Nico",
        language="it",
        meal_slots=[
            MealSlotConfig(slot_id="lunch", name="Pranzo", approx_time="13:00"),
            MealSlotConfig(slot_id="dinner", name="Cena", approx_time="20:00"),
        ],
    )
    await profile_repo.upsert_person(profile)

    resolver = FoodResolver(food_repo)

    # 1. Direct resolve_candidates_batch + RecipeService.save_recipe dedup, concurrency & order
    orig_resolve_candidate = resolver.resolve_food_candidate
    candidate_calls: list[tuple[str | None, str, PreparationState]] = []
    cand_in_flight = 0
    cand_max_in_flight = 0

    async def _spied_resolve_candidate(**kwargs: Any) -> Any:
        nonlocal cand_in_flight, cand_max_in_flight
        candidate_calls.append(
            (kwargs.get("food_id"), str(kwargs.get("name", "")), kwargs["state"])
        )
        cand_in_flight += 1
        cand_max_in_flight = max(cand_max_in_flight, cand_in_flight)
        try:
            await asyncio.sleep(0.02)
            return await orig_resolve_candidate(**kwargs)
        finally:
            cand_in_flight -= 1

    resolver.resolve_food_candidate = _spied_resolve_candidate  # type: ignore[method-assign]

    batch_out = await resolver.resolve_candidates_batch(
        person_id=profile.person_id,
        requests=[
            FoodCandidateRequest(name="Olio di oliva", state=PreparationState.READY_TO_EAT),
            FoodCandidateRequest(name="Riso basmati", state=PreparationState.RAW),
            FoodCandidateRequest(name="  olio di oliva ", state=PreparationState.READY_TO_EAT),
            FoodCandidateRequest(name="Banana", state=PreparationState.READY_TO_EAT),
            FoodCandidateRequest(name="Uova intere", state=PreparationState.RAW),
            FoodCandidateRequest(name="Fiocchi d'avena", state=PreparationState.RAW),
        ],
        language="it",
    )
    assert len(batch_out) == 6
    assert all(f is not None for f in batch_out)
    assert batch_out[0] is not None and batch_out[2] is not None
    assert batch_out[0].food_id == batch_out[2].food_id
    # 6 requests with 1 duplicate -> exactly 5 unique lookups, bounded by Semaphore(4)
    assert len(candidate_calls) == 5
    assert 2 <= cand_max_in_flight <= 4

    # RecipeService.save_recipe with repeated ingredient preserves order and deduplicates
    candidate_calls.clear()
    cand_max_in_flight = 0
    recipe_service = RecipeService(
        recipe_repo=recipe_repo,
        food_repo=food_repo,
        resolver=resolver,
    )
    saved_recipe = await recipe_service.save_recipe(
        profile,
        name="Bowl bilanciata",
        servings=2,
        ingredients=[
            RecipeIngredientInput(
                food_id="seed_olive_oil",
                name="Olio extravergine di oliva",
                quantity=10,
                unit="g",
                state=PreparationState.READY_TO_EAT,
            ),
            RecipeIngredientInput(
                name="Riso basmati",
                quantity=80,
                unit="g",
                state=PreparationState.RAW,
            ),
            RecipeIngredientInput(
                food_id="seed_olive_oil",
                name="  olio extravergine di oliva ",
                quantity=15,
                unit="g",
                state=PreparationState.READY_TO_EAT,
            ),
            RecipeIngredientInput(
                name="Banana",
                quantity=120,
                unit="g",
                state=PreparationState.READY_TO_EAT,
            ),
            RecipeIngredientInput(
                name="Uova intere",
                quantity=2,
                unit="piece",
                state=PreparationState.RAW,
            ),
        ],
    )
    assert len(candidate_calls) == 4
    assert 2 <= cand_max_in_flight <= 4
    assert [i.sort_order for i in saved_recipe.ingredients] == [0, 1, 2, 3, 4]
    assert [i.input_quantity for i in saved_recipe.ingredients] == [10.0, 80.0, 15.0, 120.0, 2.0]
    assert saved_recipe.ingredients[0].food_id == "seed_olive_oil"
    assert saved_recipe.ingredients[2].food_id == "seed_olive_oil"

    # Missing ingredient still raises exact ValueError for the first missing item in order
    with pytest.raises(ValueError, match="Ingredient not found in Food Vault: First Missing Spice"):
        await recipe_service.save_recipe(
            profile,
            name="Bad Recipe",
            servings=1,
            ingredients=[
                RecipeIngredientInput(name="Banana", quantity=100, unit="g"),
                RecipeIngredientInput(name="First Missing Spice", quantity=5, unit="g"),
                RecipeIngredientInput(name="Second Missing Spice", quantity=5, unit="g"),
            ],
        )

    # RecipeService.parse_recipe_from_text deduplicates and preserves ingredient order
    candidate_calls.clear()
    cand_max_in_flight = 0
    parsed_recipe_json = ParsedRecipeSchema(
        name="Porridge banana bis",
        category="snack",
        servings=2,
        serving_unit="serving",
        ingredients=[
            ParsedRecipeIngredientSchema(
                name="Fiocchi d'avena", quantity=60, unit="g", preparation_state=PreparationState.RAW
            ),
            ParsedRecipeIngredientSchema(
                name="Banana", quantity=100, unit="g", preparation_state=PreparationState.READY_TO_EAT
            ),
            ParsedRecipeIngredientSchema(
                name="banana", quantity=50, unit="g", preparation_state=PreparationState.READY_TO_EAT
            ),
            ParsedRecipeIngredientSchema(
                name="Uova intere", quantity=1, unit="piece", preparation_state=PreparationState.RAW
            ),
        ],
    ).model_dump_json()
    ai_recipe_service = RecipeService(
        recipe_repo=recipe_repo,
        food_repo=food_repo,
        resolver=resolver,
        llm_client_getter=lambda _p: _ScriptedLLMClient([parsed_recipe_json]),
    )
    draft = await ai_recipe_service.parse_recipe_from_text(profile, "60g avena 100g banana 50g banana 1 uovo")
    assert len(candidate_calls) == 3
    assert 2 <= cand_max_in_flight <= 4
    assert [ing["quantity"] for ing in draft["ingredients"]] == [60.0, 100.0, 50.0, 1.0]
    assert draft["ingredients"][1]["food_id"] == draft["ingredients"][2]["food_id"]

    # 2. MealLoggingService.log_from_text resolves items concurrently and strictly preserves order
    meal_resolver = FoodResolver(food_repo)
    orig_resolve_item = meal_resolver.resolve_item
    item_delays = {
        "riso basmati": 0.05,
        "olio di oliva": 0.04,
        "lenticchie cotte": 0.03,
        "banana": 0.02,
        "uova intere": 0.01,
    }
    item_in_flight = 0
    item_max_in_flight = 0

    async def _spied_resolve_item(**kwargs: Any) -> Any:
        nonlocal item_in_flight, item_max_in_flight
        item_in_flight += 1
        item_max_in_flight = max(item_max_in_flight, item_in_flight)
        try:
            await asyncio.sleep(item_delays.get(str(kwargs.get("name", "")).lower(), 0.01))
            return await orig_resolve_item(**kwargs)
        finally:
            item_in_flight -= 1

    meal_resolver.resolve_item = _spied_resolve_item  # type: ignore[method-assign]

    parsed_meal_json = ParsedMealResponseSchema(
        meal_slot="Pranzo",
        items=[
            ParsedMealItemSchema(
                name="riso basmati", quantity=80, unit="g", preparation_state=PreparationState.RAW
            ),
            ParsedMealItemSchema(
                name="olio di oliva", quantity=10, unit="g", preparation_state=PreparationState.READY_TO_EAT
            ),
            ParsedMealItemSchema(
                name="lenticchie cotte", quantity=200, unit="g", preparation_state=PreparationState.COOKED
            ),
            ParsedMealItemSchema(
                name="banana", quantity=120, unit="g", preparation_state=PreparationState.READY_TO_EAT
            ),
            ParsedMealItemSchema(
                name="uova intere", quantity=2, unit="piece", preparation_state=PreparationState.RAW
            ),
        ],
    ).model_dump_json()

    logging_service = MealLoggingService(
        meal_repo=meal_repo,
        food_repo=food_repo,
        resolver=meal_resolver,
        llm_client_getter=lambda _p: _ScriptedLLMClient([parsed_meal_json]),
    )
    log_result = await logging_service.log_from_text(
        profile,
        "A pranzo 80g riso basmati, 10g olio, 200g lenticchie cotte, 120g banana, 2 uova",
    )
    assert 2 <= item_max_in_flight <= 4
    assert [it.input_quantity for it in log_result.meal_log.items] == [
        80.0,
        10.0,
        200.0,
        120.0,
        2.0,
    ]
    assert [it.food_id for it in log_result.meal_log.items] == [
        "seed_basmati_rice_raw",
        "seed_olive_oil",
        "seed_lentils_cooked",
        "seed_banana",
        "seed_whole_egg",
    ]


def test_atwater_sugars_non_double_count_and_excess_guard() -> None:
    """Verify Atwater never double-counts sugars_g and flags sugars exceeding carbs."""
    # EU label: sugars are a sub-quota of available carbs (no double-count)
    eu_with_sugars = Macros(
        kcal=48.0, protein_g=0.9, carbs_g=11.0, fat_g=0.1, sugars_g=9.5
    )
    res_eu = check_atwater(eu_with_sugars, LabelStandard.EU)
    assert res_eu.expected_kcal == pytest.approx(48.5)
    assert res_eu.warning is False

    # US label: available carbs = total carbs - fiber; sugars <= available_carbs passes
    us_with_sugars = Macros(
        kcal=148.0, protein_g=10.0, carbs_g=24.0, fat_g=4.0, fiber_g=12.0, sugars_g=11.0
    )
    res_us = check_atwater(us_with_sugars, LabelStandard.US)
    assert res_us.warning is False

    # Boundary: sugars within +1.0g rounding tolerance passes; > +1.0g flags warning
    eu_within_tol = Macros(
        kcal=80.0, protein_g=5.0, carbs_g=15.0, fat_g=0.0, sugars_g=16.0
    )
    assert check_atwater(eu_within_tol, LabelStandard.EU).warning is False

    eu_excess_sugars = Macros(
        kcal=80.0, protein_g=5.0, carbs_g=15.0, fat_g=0.0, sugars_g=16.2
    )
    assert check_atwater(eu_excess_sugars, LabelStandard.EU).warning is True

    # US excess sugars relative to net/available carbs (24 - 12 = 12g)
    us_excess_sugars = Macros(
        kcal=148.0, protein_g=10.0, carbs_g=24.0, fat_g=4.0, fiber_g=12.0, sugars_g=13.5
    )
    assert check_atwater(us_excess_sugars, LabelStandard.US).warning is True


def test_units_smart_portions_aliases_and_other_serving_removed() -> None:
    """Verify Wave 3 unit aliases, category defaults, scodella guard, and removed other.serving."""
    # New multilingual unit aliases
    assert normalize_unit("lattina") == "can"
    assert normalize_unit("lattine") == "can"
    assert normalize_unit("trancio") == "slice"
    assert normalize_unit("tranci") == "slice"
    assert normalize_unit("calice") == "cup"
    assert normalize_unit("calici") == "cup"
    assert normalize_unit("tazzina") == "cup"
    assert normalize_unit("tazzine") == "cup"
    assert normalize_unit("vaschetta") == "pack"
    assert normalize_unit("vaschette") == "pack"
    assert normalize_unit("bottle") == "bottle"
    assert normalize_unit("bottles") == "bottle"
    assert normalize_unit("bottiglia") == "bottle"
    assert normalize_unit("bottiglie") == "bottle"
    assert normalize_unit("pint") == "pint"
    assert normalize_unit("pints") == "pint"
    assert normalize_unit("pinta") == "pint"
    assert normalize_unit("pinte") == "pint"

    # Critical guard: "scodella" must remain unaliased for custom person portions
    assert normalize_unit("scodella") == "scodella"

    def _eff(category: str) -> EffectiveFood:
        return EffectiveFood(
            food_id=f"f_{category}",
            name=category,
            normalized_name=category,
            category=category,
            preparation_state=PreparationState.READY_TO_EAT,
            macros_per_100g=Macros(kcal=200.0, protein_g=10.0, carbs_g=20.0, fat_g=8.0),
            label_standard=LabelStandard.EU,
            yield_factor=1.0,
            source=FoodSource.MANUAL,
            verified=True,
            atwater_warning=False,
        )

    # "other"."serving" removed -> unknown_unit=True (no silent 100g default)
    grams_none, unknown_none = convert_to_grams(1.0, "serving", None)
    assert grams_none == 100.0
    assert unknown_none is True

    grams_other, unknown_other = convert_to_grams(1.0, "porzione", _eff("other"))
    assert grams_other == 100.0
    assert unknown_other is True

    grams_dairy_srv, unknown_dairy_srv = convert_to_grams(1.0, "serving", _eff("dairy"))
    assert grams_dairy_srv == 100.0
    assert unknown_dairy_srv is True

    # Locked category defaults
    assert convert_to_grams(1.0, "piece", _eff("pizza")) == (330.0, False)
    assert convert_to_grams(1.0, "serving", _eff("pizza")) == (330.0, False)
    assert convert_to_grams(2.0, "tranci", _eff("pizza")) == (170.0, False)

    assert convert_to_grams(1.0, "serving", _eff("prepared_meal")) == (300.0, False)
    assert convert_to_grams(1.0, "piece", _eff("prepared_meal")) == (250.0, False)
    assert convert_to_grams(1.0, "vaschetta", _eff("prepared_meal")) == (300.0, False)

    assert convert_to_grams(1.0, "piece", _eff("bakery")) == (70.0, False)
    assert convert_to_grams(1.0, "slice", _eff("bakery")) == (60.0, False)
    assert convert_to_grams(1.0, "serving", _eff("bakery")) == (70.0, False)

    assert convert_to_grams(1.0, "calice", _eff("beverage")) == (200.0, False)
    assert convert_to_grams(1.0, "lattina", _eff("beverage")) == (330.0, False)
    assert convert_to_grams(1.0, "bottiglia", _eff("beverage")) == (330.0, False)
    assert convert_to_grams(1.0, "pinta", _eff("beverage")) == (500.0, False)
    assert convert_to_grams(1.0, "pack", _eff("beverage")) == (200.0, False)
    assert convert_to_grams(1.0, "serving", _eff("beverage")) == (250.0, False)


async def test_off_sugars_portion_synthesis_multipack_and_category_inference() -> None:
    """Verify OFF fields, sugars_100g, multipack/whole-unit portions, and category priority."""
    http = FakeClientSession()
    pizza_barcode = "8001112223334"
    http.add_get(
        off_mod.OFF_PRODUCT_URL.format(ean=pizza_barcode),
        payload={
            "status": 1,
            "product": {
                "code": pizza_barcode,
                "product_name_it": "Pizza Margherita con Mozzarella",
                "brands": "ItalPizza",
                "categories_tags": ["en:cheeses", "en:breads", "en:pizzas"],
                "product_quantity": "350",
                "product_quantity_unit": "g",
                "quantity": "350 g",
                "nutriments": {
                    "energy-kcal_100g": 245,
                    "proteins_100g": 10.5,
                    "carbohydrates_100g": 32.0,
                    "sugars_100g": 3.4,
                    "fat_100g": 8.2,
                    "fiber_100g": 2.1,
                },
            },
        },
    )
    http.add_get(
        off_mod.OFF_SEARCH_URL_IT,
        payload={
            "products": [
                {
                    "code": "8002221110001",
                    "product_name_it": "Yogurt Greco 2%",
                    "categories_tags": ["en:dairies", "en:yogurts"],
                    "quantity": "2 x 125g",
                    "product_quantity": "250",
                    "product_quantity_unit": "g",
                    "nutriments": {
                        "energy-kcal_100g": 73,
                        "proteins_100g": 9.9,
                        "carbohydrates_100g": 3.8,
                        "sugars_100g": 3.8,
                        "fat_100g": 2.0,
                    },
                },
                {
                    "code": "8002221110002",
                    "product_name_it": "Birra Lager 6-pack",
                    "categories_tags": ["en:beers"],
                    "quantity": "6 x 33 cl",
                    "nutriments": {
                        "energy-kcal_100g": 42,
                        "proteins_100g": 0.4,
                        "carbohydrates_100g": 3.2,
                        "sugars_100g": 0.0,
                        "fat_100g": 0.0,
                    },
                },
                {
                    "code": "8002221110003",
                    "product_name_it": "Coca-Cola Zero",
                    "categories_tags": ["en:sodas"],
                    "quantity": "1,5 L",
                    "nutriments": {
                        "energy-kcal_100g": 0.3,
                        "proteins_100g": 0.0,
                        "carbohydrates_100g": 0.0,
                        "sugars_100g": 0.0,
                        "fat_100g": 0.0,
                    },
                },
                {
                    "code": "8002221110004",
                    "product_name_it": "Lasagne alla Bolognese",
                    "categories_tags": ["en:pastas", "en:prepared-meals"],
                    "serving_size": "1 tray (320 g)",
                    "product_quantity": "640",
                    "product_quantity_unit": "g",
                    "nutriments": {
                        "energy-kcal_100g": 162,
                        "proteins_100g": 8.0,
                        "carbohydrates_100g": 15.0,
                        "fat_100g": 7.8,
                    },
                },
                {
                    "code": "8002221110005",
                    "product_name_it": "Focaccia all'olio",
                    "categories_tags": ["en:breads"],
                    "quantity": "100 g",
                    "nutriments": {
                        "energy-kcal_100g": 290,
                        "proteins_100g": 7.5,
                        "carbohydrates_100g": 45.0,
                        "sugars_100g": 2.0,
                        "fat_100g": 8.5,
                    },
                },
            ]
        },
    )

    off = OpenFoodFactsProvider(
        http.as_aiohttp_session(), rate_limit_rpm=None, backoff_base_s=0.0
    )

    pizza = await off.lookup_barcode(pizza_barcode)
    assert pizza is not None
    assert pizza.category == "pizza"
    assert pizza.preparation_state == PreparationState.READY_TO_EAT
    assert pizza.macros_per_100g.sugars_g == pytest.approx(3.4)
    pizza_portions = {p.unit_name: p.grams for p in pizza.portions}
    assert pizza_portions == {"pack": 350.0, "piece": 350.0, "serving": 350.0}

    # Verify requested OFF fields include all portion metadata fields
    barcode_fields = str(http.requests[0][2]["params"]["fields"])
    for req_field in (
        "serving_size",
        "product_quantity",
        "product_quantity_unit",
        "quantity",
    ):
        assert req_field in barcode_fields

    hits = await off.search("wave3 test", language="it", limit=10)
    assert len(hits) == 5
    search_fields = str(http.requests[1][2]["params"]["fields"])
    assert "product_quantity_unit" in search_fields

    yogurt, beer, cola_big, lasagne, focaccia = hits

    # Dairy multipack: 2 x 125g -> piece=125, pack=250, serving=125
    assert yogurt.category == "dairy"
    assert yogurt.macros_per_100g.sugars_g == pytest.approx(3.8)
    assert {p.unit_name: p.grams for p in yogurt.portions} == {
        "piece": 125.0,
        "pack": 250.0,
        "serving": 125.0,
    }

    # Beverage multipack: 6 x 33 cl -> piece=330, pack=1980, can=330, serving=330
    assert beer.category == "beverage"
    assert beer.macros_per_100g.sugars_g == pytest.approx(0.0)
    assert {p.unit_name: p.grams for p in beer.portions} == {
        "piece": 330.0,
        "pack": 1980.0,
        "can": 330.0,
        "serving": 330.0,
    }

    # Large 1.5L bottle: pack=1500g, MUST NOT synthesize can/serving
    assert cola_big.category == "beverage"
    assert cola_big.macros_per_100g.sugars_g == pytest.approx(0.0)
    assert {p.unit_name: p.grams for p in cola_big.portions} == {"pack": 1500.0}

    # Prepared meal beats pasta; serving_size parsed; missing sugars stays None
    assert lasagne.category == "prepared_meal"
    assert lasagne.preparation_state == PreparationState.READY_TO_EAT
    assert lasagne.macros_per_100g.sugars_g is None
    assert {p.unit_name: p.grams for p in lasagne.portions} == {
        "serving": 320.0,
        "pack": 640.0,
        "piece": 640.0,
    }

    # Bakery beats oil and bread
    assert focaccia.category == "bakery"
    assert {p.unit_name: p.grams for p in focaccia.portions} == {
        "pack": 100.0,
        "piece": 100.0,
        "serving": 100.0,
    }

    # Category inference guards: no false beverage matches on substrings or modifiers
    assert off_mod._infer_category_and_state("Cioccolato al Latte", [])[0] == "dairy"
    assert off_mod._infer_category_and_state("Rucola Fresca", [])[0] == "other"
    assert off_mod._infer_category_and_state("Carne di Bovino", [])[0] == "other"
    assert off_mod._infer_category_and_state("Aceto di Vino", [])[0] == "other"
    assert off_mod._infer_category_and_state("Lievito di Birra", [])[0] == "other"
    assert off_mod._infer_category_and_state("Poké Bowl Salmone", [])[0] == "prepared_meal"
    assert off_mod._infer_category_and_state("Tiramisù", [])[0] == "bakery"

    # Oil density on ml pack and >5000g sanity cap
    oil_item = OpenFoodFactsProvider._product_to_food_item(
        {
            "code": "8003331",
            "product_name": "Olio Extravergine di Oliva",
            "product_quantity": 500,
            "product_quantity_unit": "ml",
            "nutriments": {
                "energy-kcal_100g": 884,
                "proteins_100g": 0.0,
                "carbohydrates_100g": 0.0,
                "fat_100g": 100.0,
            },
        },
        language="it",
    )
    assert oil_item is not None
    assert {p.unit_name: p.grams for p in oil_item.portions} == {"pack": 460.0}

    huge_item = OpenFoodFactsProvider._product_to_food_item(
        {
            "code": "8003332",
            "product_name": "Bulk Catering Flour",
            "quantity": "10 kg",
            "nutriments": {
                "energy-kcal_100g": 360,
                "proteins_100g": 10.0,
                "carbohydrates_100g": 75.0,
                "fat_100g": 1.5,
            },
        },
        language="en",
    )
    assert huge_item is not None
    assert huge_item.portions == []


async def test_usda_sugars_extraction_and_set_api_key() -> None:
    """Verify USDA sugars (2000 -> fallback 1063) and in-place set_api_key cache invalidation."""
    http = FakeClientSession()
    http.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={
            "foods": [
                {
                    "fdcId": 2001,
                    "description": "Honeycrisp Apple Raw",
                    "foodNutrients": [
                        {"nutrientId": 1008, "value": 52},
                        {"nutrientId": 1003, "value": 0.3},
                        {"nutrientId": 1005, "value": 13.8},
                        {"nutrientId": 1004, "value": 0.2},
                        {"nutrientId": 1079, "value": 2.4},
                        {"nutrientId": 2000, "value": 10.4},
                        {"nutrientId": 1063, "value": 9.9},
                    ],
                },
                {
                    "fdcId": 2002,
                    "description": "Plain Seltzer Zero Sugar",
                    "foodNutrients": [
                        {"nutrientId": 1008, "value": 0},
                        {"nutrientId": 1003, "value": 0.0},
                        {"nutrientId": 1005, "value": 0.0},
                        {"nutrientId": 1004, "value": 0.0},
                        {"nutrientId": 2000, "value": 0.0},
                        {"nutrientId": 1063, "value": 5.0},
                    ],
                },
                {
                    "fdcId": 2003,
                    "description": "Legacy NLEA Yogurt",
                    "foodNutrients": [
                        {"nutrientId": 1008, "value": 60},
                        {"nutrientId": 1003, "value": 5.0},
                        {"nutrientId": 1005, "value": 6.0},
                        {"nutrientId": 1004, "value": 1.5},
                        {"nutrientId": 1063, "value": 4.7},
                    ],
                },
                {
                    "fdcId": 2004,
                    "description": "Chicken Breast Raw",
                    "foodNutrients": [
                        {"nutrientId": 1008, "value": 110},
                        {"nutrientId": 1003, "value": 23.0},
                        {"nutrientId": 1005, "value": 0.0},
                        {"nutrientId": 1004, "value": 1.2},
                    ],
                },
            ]
        },
    )
    http.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={"foods": [_sample_usda_entry(2010, "Barcode Match", gtin="012345678905")]},
    )
    http.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={"foods": [_sample_usda_entry(2011, "Refreshed After Key Change")]},
    )
    http.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={"foods": [_sample_usda_entry(2012, "Refreshed Barcode", gtin="012345678905")]},
    )

    usda = USDAProvider(
        http.as_aiohttp_session(), api_key="key_alpha", backoff_base_s=0.0
    )
    assert usda.enabled is True

    items = await usda.search("mixed", limit=5)
    assert [it.macros_per_100g.sugars_g for it in items] == [10.4, 0.0, 4.7, None]
    assert items[0].macros_per_100g.carbs_g == pytest.approx(11.4)
    assert items[0].label_standard == LabelStandard.EU
    assert http.requests[0][2]["params"]["api_key"] == "key_alpha"

    bc_item = await usda.lookup_barcode("012345678905")
    assert bc_item is not None and bc_item.food_id == "usda_2010"
    assert len(http.requests) == 2

    # Same key (with extra spaces) keeps both caches warm
    usda.set_api_key("  key_alpha ")
    assert len(await usda.search("mixed", limit=5)) == 4
    assert await usda.lookup_barcode("012345678905") is not None
    assert len(http.requests) == 2

    # Changing API key invalidates search and barcode caches
    usda.set_api_key("key_beta")
    assert usda.enabled is True
    refreshed = await usda.search("mixed", limit=5)
    assert refreshed[0].food_id == "usda_2011"
    assert http.requests[2][2]["params"]["api_key"] == "key_beta"

    refreshed_bc = await usda.lookup_barcode("012345678905")
    assert refreshed_bc is not None and refreshed_bc.food_id == "usda_2012"
    assert http.requests[3][2]["params"]["api_key"] == "key_beta"

    # Clearing key disables provider and clears caches
    usda.set_api_key("   ")
    assert usda.enabled is False
    assert await usda.search("mixed", limit=5) == []
    assert await usda.lookup_barcode("012345678905") is None
    assert len(http.requests) == 4


async def test_resolver_six_level_portions_and_birra_minimal_db(
    tmp_path: Path,
) -> None:
    """Verify 6-level portion resolution and 'birra'/liquid-unit fallback on minimal DB."""
    db = Database(tmp_path / "minimal_resolver.db")
    await db.initialize()
    try:
        profile_repo = ProfileRepository(db)
        food_repo = FoodRepository(db)
        await profile_repo.upsert_person(
            PersonProfile(
                person_id="p_min",
                config_entry_id="ce_min",
                display_name="Minimal",
                language="it",
            )
        )

        # Minimal DB deliberately omits seed_beer_lager so "birra" must bypass yeast
        await food_repo.upsert_global_foods_batch(
            [
                FoodItem(
                    food_id="min_yeast",
                    name="Fresh Baker's Yeast",
                    name_it="Lievito di Birra Fresco",
                    normalized_name=normalize_text("Fresh Baker's Yeast"),
                    aliases=["lievito di birra", "lievito di birra fresco"],
                    category="other",
                    macros_per_100g=Macros(
                        kcal=105.0, protein_g=8.4, carbs_g=18.1, fat_g=1.9
                    ),
                    verified=True,
                ),
                FoodItem(
                    food_id="min_orange",
                    name="Orange",
                    name_it="Arancia",
                    normalized_name="orange",
                    aliases=["arancia", "orange"],
                    category="fruit",
                    macros_per_100g=Macros(
                        kcal=47.0, protein_g=0.9, carbs_g=11.8, fat_g=0.1, sugars_g=9.4
                    ),
                    verified=True,
                ),
                FoodItem(
                    food_id="min_stew",
                    name="Homemade Stew",
                    name_it="Spezzatino Casalingo",
                    normalized_name="homemade stew",
                    aliases=["spezzatino casalingo", "homemade stew"],
                    category="other",
                    macros_per_100g=Macros(
                        kcal=150.0, protein_g=14.0, carbs_g=8.0, fat_g=7.0, sugars_g=2.0
                    ),
                    verified=True,
                ),
                FoodItem(
                    food_id="min_pizza",
                    name="Pizza Margherita",
                    name_it="Pizza Margherita",
                    normalized_name="pizza margherita",
                    aliases=["pizza margherita"],
                    category="pizza",
                    macros_per_100g=Macros(
                        kcal=250.0, protein_g=11.0, carbs_g=33.0, fat_g=8.0, sugars_g=3.5
                    ),
                    verified=True,
                ),
            ]
        )

        off_beer = FoodItem(
            food_id="off_beer_1",
            name="Birra Moretti Lager",
            normalized_name="birra moretti lager",
            aliases=["birra moretti lager"],
            category="beverage",
            preparation_state=PreparationState.READY_TO_EAT,
            macros_per_100g=Macros(
                kcal=42.0, protein_g=0.4, carbs_g=3.2, fat_g=0.0, sugars_g=0.0
            ),
            source=FoodSource.OPEN_FOOD_FACTS,
            portions=[
                FoodPortion(
                    food_id="off_beer_1",
                    unit_name="can",
                    grams=330.0,
                    description="Single beverage container",
                ),
                FoodPortion(
                    food_id="off_beer_1",
                    unit_name="serving",
                    grams=330.0,
                    description="Single beverage serving",
                ),
            ],
        )
        off_spy = _CountingSpyProvider(results=[off_beer])
        resolver = FoodResolver(food_repo, off_provider=off_spy)

        # Level 1: Mass/volume ignores estimated_grams
        lvl1_mass = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_stew",
            name="Homemade Stew",
            quantity=200.0,
            unit="g",
            estimated_grams=999.0,
        )
        assert lvl1_mass.resolved_grams_ref == 200.0
        assert lvl1_mass.confidence == ConfidenceLevel.HIGH
        assert lvl1_mass.warning_code is None
        assert lvl1_mass.macros.sugars_g == pytest.approx(4.0)

        lvl1_vol = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_stew",
            name="Homemade Stew",
            quantity=250.0,
            unit="ml",
            estimated_grams=999.0,
        )
        assert lvl1_vol.resolved_grams_ref == 250.0
        assert lvl1_vol.warning_code is None

        # Level 4: Specific category default (pizza.piece=330g) beats estimated_grams
        lvl4 = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_pizza",
            name="Pizza Margherita",
            quantity=1.0,
            unit="piece",
            estimated_grams=500.0,
        )
        assert lvl4.resolved_grams_ref == 330.0
        assert lvl4.confidence == ConfidenceLevel.HIGH
        assert lvl4.warning_code is None

        # Level 3: food_portions beats category default and estimated_grams
        pizza_with_portion = await food_repo.get_by_id("min_pizza")
        assert pizza_with_portion is not None
        pizza_with_portion.portions = [
            FoodPortion(
                food_id="min_pizza",
                unit_name="piece",
                grams=360.0,
                description="Artisanal pie",
            )
        ]
        await food_repo.upsert_global_food(pizza_with_portion, replace_portions=True)
        lvl3 = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_pizza",
            name="Pizza Margherita",
            quantity=1.0,
            unit="piece",
            estimated_grams=500.0,
        )
        assert lvl3.resolved_grams_ref == 360.0
        assert lvl3.warning_code is None

        # Level 2: person_portions beats food_portions, category default, and estimated_grams
        await food_repo.upsert_person_override(
            PersonFoodOverride(
                override_id="ovr_min_pizza",
                person_id="p_min",
                food_id="min_pizza",
                custom_portions={"piece": 400.0, "scodella": 90.0},
            )
        )
        lvl2 = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_pizza",
            name="Pizza Margherita",
            quantity=1.0,
            unit="piece",
            estimated_grams=500.0,
        )
        assert lvl2.resolved_grams_ref == 400.0
        assert lvl2.warning_code is None

        lvl2_scodella = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_pizza",
            name="Pizza Margherita",
            quantity=2.0,
            unit="scodella",
            estimated_grams=500.0,
        )
        assert lvl2_scodella.resolved_grams_ref == 180.0
        assert lvl2_scodella.warning_code is None

        # Level 5: unknown_unit + estimated_grams -> WarningCode.ESTIMATED_PORTION + MEDIUM
        lvl5 = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_stew",
            name="Homemade Stew",
            quantity=1.0,
            unit="serving",
            estimated_grams=280.0,
        )
        assert lvl5.resolved_grams_ref == 280.0
        assert lvl5.confidence == ConfidenceLevel.MEDIUM
        assert lvl5.warning_code == WarningCode.ESTIMATED_PORTION
        assert lvl5.warning_detail is not None and "280g" in lvl5.warning_detail
        assert lvl5.macros.kcal == pytest.approx(420.0)

        # Level 6: unknown_unit without estimated_grams -> 100g fallback + UNKNOWN_UNIT
        lvl6 = await resolver.resolve_item(
            person_id="p_min",
            food_id="min_stew",
            name="Homemade Stew",
            quantity=1.0,
            unit="serving",
            estimated_grams=None,
        )
        assert lvl6.resolved_grams_ref == 100.0
        assert lvl6.confidence == ConfidenceLevel.MEDIUM
        assert lvl6.warning_code == WarningCode.UNKNOWN_UNIT

        # "birra" on minimal DB bypasses "Lievito di Birra" and hits OFF
        beer_resolved = await resolver.resolve_item(
            person_id="p_min",
            name="birra",
            quantity=1.0,
            unit="lattina",
            language="it",
        )
        assert beer_resolved.food_id == "off_beer_1"
        assert beer_resolved.food_source == FoodSource.OPEN_FOOD_FACTS
        assert beer_resolved.resolved_grams_ref == 330.0
        assert len(off_spy.search_calls) == 1

        # Liquid unit ("bottles" / "bicchiere") forwarded to find_best_match skips solid Orange -> LLM
        resolver_no_off = FoodResolver(food_repo, off_provider=None)
        juice_bottles = await resolver_no_off.resolve_item(
            person_id="p_min",
            name="spremuta arancia",
            quantity=1.0,
            unit="bottles",
            language="it",
            llm_estimator=_StubLLMEstimator(),
        )
        assert juice_bottles.food_source == FoodSource.LLM_ESTIMATED
        assert juice_bottles.food_id is None

        juice_glass = await resolver_no_off.resolve_item(
            person_id="p_min",
            name="spremuta arancia",
            quantity=1.0,
            unit="bicchiere",
            language="it",
            llm_estimator=_StubLLMEstimator(),
        )
        assert juice_glass.food_source == FoodSource.LLM_ESTIMATED
        assert juice_glass.food_id is None
    finally:
        await db.close()


async def test_search_ephemeral_staging_non_starvation_and_expired_fallback(
    seeded_db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Search never starves external lookup or writes to SQLite until materialized."""
    food_repo = FoodRepository(seeded_db)
    for idx in range(6):
        await food_repo.upsert_global_food(
            FoodItem(
                food_id=f"local_biscotto_{idx}",
                name=f"Biscotti Classici {idx}",
                normalized_name=normalize_text(f"Biscotti Classici {idx}"),
                aliases=[f"biscotti {idx}"],
                category="bakery",
                preparation_state=PreparationState.READY_TO_EAT,
                macros_per_100g=Macros(kcal=450, protein_g=7.0, carbs_g=70.0, fat_g=15.0),
                source=FoodSource.MANUAL,
                verified=True,
            )
        )

    http = FakeClientSession()
    http.add_get(
        off_mod.OFF_SEARCH_URL_IT,
        payload={
            "products": [
                {
                    "code": "8076809512345",
                    "product_name_it": "Biscotti Mulino Bianco Macine",
                    "brands": "Mulino Bianco",
                    "nutriments": {
                        "energy-kcal_100g": 482,
                        "proteins_100g": 6.5,
                        "carbohydrates_100g": 65.0,
                        "fat_100g": 21.0,
                    },
                }
            ]
        },
    )
    http.add_get(
        off_mod.OFF_PRODUCT_URL.format(ean="8076809512345"),
        payload={
            "status": 1,
            "product": {
                "code": "8076809512345",
                "product_name_it": "Biscotti Mulino Bianco Macine",
                "brands": "Mulino Bianco",
                "nutriments": {
                    "energy-kcal_100g": 482,
                    "proteins_100g": 6.5,
                    "carbohydrates_100g": 65.0,
                    "fat_100g": 21.0,
                },
            },
        },
    )
    off = OpenFoodFactsProvider(
        http.as_aiohttp_session(), rate_limit_rpm=None, backoff_base_s=0.0
    )
    resolver = FoodResolver(food_repo, off_provider=off)

    clock = [5000.0]
    monkeypatch.setattr("custom_components.ha_calories_buddy.core.nutrition.resolver.time.monotonic", lambda: clock[0])

    # Local already has >= limit (4) hits, yet external search still runs via reserved slots.
    res = await resolver.search_foods_detailed(
        "biscotti mulino",
        person_id="p_nico",
        language="it",
        include_external=True,
        limit=4,
    )
    assert res.external_searched is True
    assert res.external_skipped_reason is None
    assert any(f.food_id == "off_8076809512345" for f in res.foods)
    assert await food_repo.get_by_id("off_8076809512345") is None

    # After TTL expires (>1800s), materialize_food falls back to barcode lookup for off_<digits>.
    clock[0] += 1900.0
    mat = await resolver.materialize_food("off_8076809512345", person_id="p_nico")
    assert mat is not None and mat.food_id == "off_8076809512345"
    assert await food_repo.get_by_id("off_8076809512345") is not None


async def test_off_it_search_params_and_strict_sanity_rejection() -> None:
    """Verify IT OFF search parameters and strict macro sanity filtering."""
    http = FakeClientSession()
    http.add_get(
        off_mod.OFF_SEARCH_URL_IT,
        payload={
            "products": [
                {
                    "code": "800000000001",
                    "product_name_it": "Prodotto Corrotto Kcal",
                    "nutriments": {
                        "energy-kcal_100g": 1800,
                        "proteins_100g": 10.0,
                        "carbohydrates_100g": 20.0,
                        "fat_100g": 5.0,
                    },
                },
                {
                    "code": "800000000002",
                    "product_name_it": "Prodotto Corrotto Zero Kcal",
                    "nutriments": {
                        "energy-kcal_100g": 0.0,
                        "proteins_100g": 15.0,
                        "carbohydrates_100g": 10.0,
                        "fat_100g": 5.0,
                    },
                },
                {
                    "code": "800000000003",
                    "product_name_it": "Prodotto Somma Macro > 105",
                    "nutriments": {
                        "energy-kcal_100g": 600,
                        "proteins_100g": 40.0,
                        "carbohydrates_100g": 40.0,
                        "fat_100g": 40.0,
                    },
                },
                {
                    "code": "800000000004",
                    "product_name_it": "Biscotto Valido IT",
                    "product_name_en": "Valid IT Biscuit",
                    "nutriments": {
                        "energy-kcal_100g": 450,
                        "proteins_100g": 7.0,
                        "carbohydrates_100g": 65.0,
                        "fat_100g": 18.0,
                    },
                },
            ]
        },
    )
    off = OpenFoodFactsProvider(
        http.as_aiohttp_session(), rate_limit_rpm=None, backoff_base_s=0.0
    )
    hits = await off.search("biscotto", language="it", limit=5)
    assert len(hits) == 1
    assert hits[0].food_id == "off_800000000004"
    assert hits[0].name_it == "Biscotto Valido IT"
    assert "valid it biscuit" in hits[0].aliases

    url, params = http.requests[0][1], http.requests[0][2]["params"]
    assert url == off_mod.OFF_SEARCH_URL_IT
    assert params["lc"] == "it"
    assert params["cc"] == "it"
    assert params["sort_by"] == "unique_scans_n"
    assert params["page_size"] == 15


def test_atwater_alcohol_and_beverage_exemption() -> None:
    """Alcohol macros and unlabelled alcoholic beverages avoid false Atwater warnings."""
    beer_macros = Macros(kcal=43.0, protein_g=0.5, carbs_g=3.5, fat_g=0.0)
    assert check_atwater(beer_macros, LabelStandard.EU, is_alcoholic_beverage=False).warning is True
    assert check_atwater(beer_macros, LabelStandard.EU, alcohol_g=3.8).warning is False
    assert check_atwater(beer_macros, LabelStandard.EU, is_alcoholic_beverage=True).warning is False


async def test_resolver_lookup_barcode_falls_back_to_usda(
    seeded_db: Database,
) -> None:
    """Barcode lookup falls back to USDA when local Vault and OFF miss."""
    food_repo = FoodRepository(seeded_db)
    off_http = FakeClientSession()
    off_http.add_get(
        off_mod.OFF_PRODUCT_URL.format(ean="012345678905"),
        payload={"status": 0},
    )
    usda_http = FakeClientSession()
    usda_http.add_get(
        usda_mod.USDA_SEARCH_URL,
        payload={
            "foods": [
                {
                    "fdcId": 77701,
                    "description": "US Trail Mix Bar",
                    "gtinUpc": "012345678905",
                    "foodNutrients": [
                        {"nutrientId": 1008, "value": 410},
                        {"nutrientId": 1003, "value": 12.0},
                        {"nutrientId": 1005, "value": 52.0},
                        {"nutrientId": 1004, "value": 16.0},
                        {"nutrientId": 1079, "value": 6.0},
                    ],
                }
            ]
        },
    )
    off = OpenFoodFactsProvider(
        off_http.as_aiohttp_session(), rate_limit_rpm=None, backoff_base_s=0.0
    )
    usda = USDAProvider(
        usda_http.as_aiohttp_session(), api_key="key_bc", backoff_base_s=0.0
    )
    resolver = FoodResolver(food_repo, off_provider=off, usda_provider=usda)

    hit = await resolver.lookup_barcode("012345678905", person_id="p_nico")
    assert hit is not None
    assert hit.food_id == "usda_77701"
    assert hit.source == FoodSource.USDA
    assert hit.macros_per_100g.carbs_g == pytest.approx(46.0)
    assert hit.label_standard == LabelStandard.EU
