"""Unit tests for LLM providers, Gemini schema sanitization, repair retries, and hybrid meal logging."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import probatio as vol
import pytest
from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.core.llm import base as llm_base
from custom_components.ha_calories_buddy.core.llm.base import (
    LLMConnectionError,
    LLMSchemaValidationError,
    LLMTransientError,
    parse_retry_after,
)
from custom_components.ha_calories_buddy.core.llm.factory import create_llm_client
from custom_components.ha_calories_buddy.core.llm.gemini_client import (
    sanitize_gemini_schema,
)
from custom_components.ha_calories_buddy.core.llm.openai_compat import (
    _COMPAT_PROFILE_CACHE,
    _FORMAT_INDEX_CACHE,
    DEFAULT_COMPAT_MAX_TOKENS,
    OpenAICompatClient,
)
from custom_components.ha_calories_buddy.core.llm.prompts.food_estimate import (
    EstimatedFoodSchema,
    build_food_estimate_prompts,
    schema_to_estimated_food,
)
from custom_components.ha_calories_buddy.core.llm.prompts.meal_parse import (
    ParsedMealResponseSchema,
    build_meal_parse_prompts,
)
from custom_components.ha_calories_buddy.core.models import (
    ConfidenceLevel,
    FoodItem,
    LLMConfig,
    Macros,
    MealSlotConfig,
    MealStatus,
    PersonProfile,
    PreparationState,
    WarningCode,
)
from custom_components.ha_calories_buddy.core.nutrition.resolver import FoodResolver
from custom_components.ha_calories_buddy.core.planner.meal_parser import (
    MealLoggingService,
)
from custom_components.ha_calories_buddy.core.storage.database import Database
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.profile_repo import ProfileRepository
from custom_components.ha_calories_buddy.core.storage.seeder import seed_database_if_empty
from custom_components.ha_calories_buddy.ha_llm_client import (
    HAAITaskLLMClient,
    _compact_schema_json,
)
from tests.core.http_mock import FakeClientSession


@pytest.fixture(autouse=True)
def _clear_openai_format_cache() -> Iterator[None]:
    """Ensure OpenAI-compatible response_format & capability caches are isolated per test."""
    _FORMAT_INDEX_CACHE.clear()
    _COMPAT_PROFILE_CACHE.clear()
    yield
    _FORMAT_INDEX_CACHE.clear()
    _COMPAT_PROFILE_CACHE.clear()


def _sample_meal_payload() -> dict[str, Any]:
    return {
        "meal_slot": "Lunch",
        "items": [
            {
                "name": "basmati rice",
                "brand": "Scotti",
                "quantity": 80,
                "unit": "g",
                "preparation_state": "raw",
            }
        ],
    }


def test_gemini_schema_sanitizer_removes_unsupported_keys() -> None:
    """Verify Gemini sanitizer strips $defs/$ref/additionalProperties and handles nullables."""
    raw_schema = ParsedMealResponseSchema.model_json_schema()
    sanitized = sanitize_gemini_schema(raw_schema)

    serialized = json.dumps(sanitized)
    assert "$defs" not in serialized
    assert "$ref" not in serialized
    assert "additionalProperties" not in serialized
    assert '"title"' not in serialized

    item_props = sanitized["properties"]["items"]["items"]["properties"]
    assert item_props["brand"]["nullable"] is True
    assert item_props["brand"]["type"] == "STRING"
    assert "raw" in item_props["preparation_state"]["enum"]
    assert item_props["estimated_grams"]["nullable"] is True
    assert item_props["estimated_grams"]["type"] == "NUMBER"
    assert "exclusiveMinimum" not in serialized
    assert '"default"' not in serialized

    est_sanitized = sanitize_gemini_schema(EstimatedFoodSchema.model_json_schema())
    est_serialized = json.dumps(est_sanitized)
    assert "$defs" not in est_serialized
    assert "$ref" not in est_serialized
    assert "additionalProperties" not in est_serialized
    assert '"title"' not in est_serialized
    assert '"default"' not in est_serialized
    est_props = est_sanitized["properties"]
    assert est_props["sugars_g_per_100g"]["nullable"] is True
    assert est_props["sugars_g_per_100g"]["type"] == "NUMBER"
    for cat_hint in ("pizza", "prepared_meal", "bakery"):
        assert cat_hint in est_props["category"]["description"]


async def test_all_four_llm_providers_and_repair_loop() -> None:
    """Verify OpenAI, Ollama, Anthropic, Gemini clients and schema repair retries."""
    valid_payload = {
        "meal_slot": "Lunch",
        "items": [
            {
                "name": "basmati rice",
                "brand": "Scotti",
                "quantity": 80,
                "unit": "g",
                "preparation_state": "raw",
            }
        ],
    }

    http = FakeClientSession()
    session = http.as_aiohttp_session()
    assert create_llm_client(LLMConfig(provider="none"), session) is None

    # 1. OpenAI-compatible: fallback from json_schema 400 -> json_object 200, plus malformed JSON repair
    http.add_post("https://api.openai.com/v1/chat/completions", status=400, body_text="bad fmt")
    http.add_post(
        "https://api.openai.com/v1/chat/completions",
        payload={"choices": [{"message": {"content": "{bad json"}}]},
    )
    http.add_post(
        "https://api.openai.com/v1/chat/completions",
        payload={
            "choices": [
                {
                    "message": {
                        "content": f"```json\n{json.dumps(valid_payload)}\n```"
                    }
                }
            ]
        },
    )
    http.add_get("https://api.openai.com/v1/models", status=200, payload={"data": []})
    openai_client = create_llm_client(
        LLMConfig(provider="openai", api_key="k", model="gpt-4o-mini"), session
    )
    assert openai_client is not None
    assert await openai_client.health_check() is True
    res_oai = await openai_client.generate_structured(
        "sys", "usr", ParsedMealResponseSchema
    )
    assert res_oai.items[0].brand == "Scotti"

    # 2. Ollama native /api/chat + health_check
    http.add_post(
        "http://localhost:11434/api/chat",
        payload={"message": {"content": json.dumps(valid_payload)}},
    )
    http.add_get(
        "http://localhost:11434/api/tags",
        payload={"models": [{"name": "qwen2.5:14b"}]},
    )
    ollama_client = create_llm_client(
        LLMConfig(provider="ollama", model="qwen2.5:14b"), session
    )
    assert ollama_client is not None
    assert await ollama_client.health_check() is True
    res_oll = await ollama_client.generate_structured(
        "sys", "usr", ParsedMealResponseSchema
    )
    assert res_oll.items[0].quantity == 80.0

    # 3. Anthropic forced tool output + health_check
    http.add_post(
        "https://api.anthropic.com/v1/messages",
        payload={"content": [{"type": "tool_use", "input": valid_payload}]},
    )
    http.add_get("https://api.anthropic.com/v1/models", status=200, payload={"data": []})
    anth_client = create_llm_client(
        LLMConfig(provider="anthropic", api_key="ak", model="claude-sonnet-4-5"),
        session,
    )
    assert anth_client is not None
    assert await anth_client.health_check() is True
    res_anth = await anth_client.generate_structured(
        "sys", "usr", ParsedMealResponseSchema
    )
    assert res_anth.meal_slot == "Lunch"

    # 4. Gemini generateContent + health_check
    http.add_post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
        payload={
            "candidates": [
                {"content": {"parts": [{"text": json.dumps(valid_payload)}]}}
            ]
        },
    )
    http.add_get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        status=200,
        payload={"models": []},
    )
    gem_client = create_llm_client(
        LLMConfig(provider="gemini", api_key="gk", model="gemini-2.5-flash"),
        session,
    )
    assert gem_client is not None
    assert await gem_client.health_check() is True
    res_gem = await gem_client.generate_structured(
        "sys", "usr", ParsedMealResponseSchema
    )
    assert res_gem.items[0].preparation_state == PreparationState.RAW

    # 5. Exhausted retries raise LLMSchemaValidationError
    http.add_post(
        "http://localhost:11434/api/chat",
        payload={"message": {"content": "still invalid"}},
        repeat=True,
    )
    with pytest.raises(LLMSchemaValidationError):
        await ollama_client.generate_structured(
            "sys", "usr", ParsedMealResponseSchema
        )

    # 6. Network errors raise LLMConnectionError
    http_err = FakeClientSession()
    http_err.add_post("http://localhost:11434/api/chat", exc=aiohttp.ClientError("down"))
    down_client = create_llm_client(
        LLMConfig(provider="ollama", model="qwen2.5:14b"), http_err.as_aiohttp_session()
    )
    assert down_client is not None
    with pytest.raises(LLMConnectionError):
        await down_client.generate_structured("sys", "usr", ParsedMealResponseSchema)


async def test_hybrid_meal_logging_and_offline_manual_flow(tmp_path: Path) -> None:
    """Verify confirmed vs pending hybrid status, edits, vault promotion, and offline logging."""
    db = Database(tmp_path / "meal_service.db")
    await db.initialize()
    try:
        await seed_database_if_empty(db)
        profile_repo = ProfileRepository(db)
        food_repo = FoodRepository(db)
        meal_repo = MealRepository(db)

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

        http = FakeClientSession()
        llm_client = create_llm_client(
            LLMConfig(provider="ollama", model="qwen2.5:14b"), http.as_aiohttp_session()
        )
        resolver = FoodResolver(food_repo, off_provider=None)
        service = MealLoggingService(
            meal_repo=meal_repo,
            food_repo=food_repo,
            resolver=resolver,
            llm_client_getter=lambda _p: llm_client,
        )

        # Case A: Clear lunch from local seed -> immediate CONFIRMED
        high_conf_parse = {
            "meal_slot": "Pranzo",
            "items": [
                {
                    "name": "riso basmati",
                    "quantity": 80,
                    "unit": "g",
                    "preparation_state": "raw",
                },
                {
                    "name": "olio di oliva",
                    "quantity": 1,
                    "unit": "tbsp",
                    "preparation_state": "ready_to_eat",
                },
                {
                    "name": "lenticchie cotte",
                    "quantity": 250,
                    "unit": "g",
                    "preparation_state": "cooked",
                },
            ],
        }
        http.add_post(
            "http://localhost:11434/api/chat",
            payload={"message": {"content": json.dumps(high_conf_parse)}},
        )
        res_ok = await service.log_from_text(
            profile,
            "A pranzo 80g riso basmati, 1 cucchiaio olio di oliva, 250g lenticchie cotte",
        )
        assert res_ok.needs_confirmation is False
        assert res_ok.meal_log.status == MealStatus.CONFIRMED
        assert res_ok.meal_log.total_macros.kcal == pytest.approx(660.0, abs=1.0)
        assert "Pranzo registrato" in res_ok.summary_message

        # Update first item from 80g to 100g
        updated = await service.update_item_measurement(
            profile,
            res_ok.meal_log.log_id,
            res_ok.meal_log.items[0].item_id,
            quantity=100.0,
        )
        assert updated is not None
        assert updated.total_macros.kcal > res_ok.meal_log.total_macros.kcal

        # Case B: Unspecified lentils -> PENDING_CONFIRMATION
        ambiguous_parse = {
            "meal_slot": "Cena",
            "items": [
                {
                    "name": "lenticchie",
                    "quantity": 250,
                    "unit": "g",
                    "preparation_state": "unspecified",
                }
            ],
        }
        http.add_post(
            "http://localhost:11434/api/chat",
            payload={"message": {"content": json.dumps(ambiguous_parse)}},
        )
        res_amb = await service.log_from_text(profile, "A cena 250g lenticchie")
        assert res_amb.needs_confirmation is True
        assert res_amb.meal_log.status == MealStatus.PENDING_CONFIRMATION
        assert res_amb.warnings

        confirmed = await service.confirm_pending_meal(profile, res_amb.meal_log.log_id)
        assert confirmed is not None
        assert confirmed.status == MealStatus.CONFIRMED

        # Case C: LLM food estimation fallback + promote to Vault on confirmation
        est_parse = {
            "meal_slot": "Cena",
            "items": [
                {
                    "name": "Torta della Nonna Artigianale",
                    "quantity": 100,
                    "unit": "g",
                    "preparation_state": "ready_to_eat",
                }
            ],
        }
        est_food = {
            "name": "Torta della Nonna Artigianale",
            "category": "snack",
            "preparation_state": "ready_to_eat",
            "kcal_per_100g": 320.0,
            "protein_g_per_100g": 6.0,
            "carbs_g_per_100g": 42.0,
            "fat_g_per_100g": 14.0,
        }
        http.add_post(
            "http://localhost:11434/api/chat",
            payload={"message": {"content": json.dumps(est_parse)}},
        )
        http.add_post(
            "http://localhost:11434/api/chat",
            payload={"message": {"content": json.dumps(est_food)}},
        )
        res_est = await service.log_from_text(profile, "100g torta della nonna artigianale")
        assert res_est.needs_confirmation is True
        promoted = await service.confirm_pending_meal(
            profile, res_est.meal_log.log_id, promote_to_vault=True
        )
        assert promoted is not None
        assert promoted.status == MealStatus.CONFIRMED
        assert promoted.items[0].food_id is not None

        # Case D: Offline manual logging works when LLM is completely disabled
        offline_service = MealLoggingService(
            meal_repo=meal_repo,
            food_repo=food_repo,
            resolver=resolver,
            llm_client_getter=lambda _p: None,
        )
        manual_res = await offline_service.log_manual_item(
            profile,
            food_id="seed_greek_yogurt_0",
            quantity=150,
            unit="g",
            meal_slot="Pranzo",
            merge_existing_slot=False,
        )
        assert manual_res.meal_log.status == MealStatus.CONFIRMED
        assert manual_res.meal_log.total_macros.protein_g == pytest.approx(15.5, abs=0.2)
    finally:
        await db.close()


def test_parse_retry_after_handles_valid_clamped_and_invalid_values() -> None:
    """Verify Retry-After header parsing clamps numeric seconds and ignores invalid values."""
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("   ") is None
    assert parse_retry_after("0") == 0.0
    assert parse_retry_after("2.5") == 2.5
    assert parse_retry_after("15") == 15.0
    assert parse_retry_after("120") == 15.0
    assert parse_retry_after("-3") is None
    assert parse_retry_after("nan") is None
    assert parse_retry_after("inf") is None
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None


async def test_anthropic_max_tokens_8192_and_truncation_guard(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify Anthropic sends max_tokens=8192 and rejects truncated stop_reason=max_tokens."""
    valid_payload = _sample_meal_payload()
    http = FakeClientSession()
    http.add_post(
        "https://api.anthropic.com/v1/messages",
        payload={
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "input": valid_payload}],
        },
    )
    client = create_llm_client(
        LLMConfig(provider="anthropic", api_key="ak", model="claude-sonnet-4-5"),
        http.as_aiohttp_session(),
    )
    assert client is not None

    parsed = await client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert parsed.meal_slot == "Lunch"
    assert http.requests[0][2]["json"]["max_tokens"] == 8192

    # Truncated response must log anthropic_output_truncated and raise LLMConnectionError
    http.add_post(
        "https://api.anthropic.com/v1/messages",
        payload={
            "stop_reason": "max_tokens",
            "content": [{"type": "tool_use", "input": valid_payload}],
        },
    )
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(LLMConnectionError, match="truncated at max_tokens"),
    ):
        await client.generate_structured("sys", "usr", ParsedMealResponseSchema)

    assert any(rec.message == "anthropic_output_truncated" for rec in caplog.records)


async def test_openai_compat_schema_dedup_and_cross_instance_format_cache() -> None:
    """Verify schema is omitted when json_schema is active and fallback index caches across instances."""
    valid_payload = _sample_meal_payload()

    # 1. Endpoint supporting json_schema receives plain system_prompt without duplicated schema
    http_ok = FakeClientSession()
    http_ok.add_post(
        "https://api.openai.com/v1/chat/completions",
        payload={"choices": [{"message": {"content": json.dumps(valid_payload)}}]},
    )
    client_ok = OpenAICompatClient(
        LLMConfig(provider="openai", api_key="k", model="gpt-4o-mini"),
        http_ok.as_aiohttp_session(),
    )
    res_ok = await client_ok.generate_structured("plain sys", "usr", ParsedMealResponseSchema)
    assert res_ok.meal_slot == "Lunch"
    assert len(http_ok.requests) == 1
    req_json_ok = http_ok.requests[0][2]["json"]
    assert req_json_ok["response_format"]["type"] == "json_schema"
    assert req_json_ok["messages"][0]["content"] == "plain sys"

    # 2. Endpoint rejecting json_schema falls back to json_object (with schema) and caches index
    local_cfg = LLMConfig(
        provider="openai_compatible",
        base_url="http://local-vllm:8000/v1",
        model="qwen-local",
    )
    http_fb = FakeClientSession()
    http_fb.add_post(
        "http://local-vllm:8000/v1/chat/completions",
        status=400,
        body_text="json_schema unsupported",
    )
    http_fb.add_post(
        "http://local-vllm:8000/v1/chat/completions",
        payload={"choices": [{"message": {"content": json.dumps(valid_payload)}}]},
    )
    first_client = OpenAICompatClient(local_cfg, http_fb.as_aiohttp_session())
    res_fb1 = await first_client.generate_structured("plain sys", "usr", ParsedMealResponseSchema)
    assert res_fb1.meal_slot == "Lunch"
    assert len(http_fb.requests) == 2

    # Attempt 0 used json_schema -> plain system prompt
    assert http_fb.requests[0][2]["json"]["response_format"]["type"] == "json_schema"
    assert http_fb.requests[0][2]["json"]["messages"][0]["content"] == "plain sys"

    # Attempt 1 fell back to json_object -> schema included in system prompt
    assert http_fb.requests[1][2]["json"]["response_format"] == {"type": "json_object"}
    fb_sys = http_fb.requests[1][2]["json"]["messages"][0]["content"]
    assert fb_sys.startswith("plain sys")
    assert '"properties"' in fb_sys

    # 3. Second fresh OpenAICompatClient for same (base_url, model) reuses cached json_object directly
    http_second = FakeClientSession()
    http_second.add_post(
        "http://local-vllm:8000/v1/chat/completions",
        payload={"choices": [{"message": {"content": json.dumps(valid_payload)}}]},
    )
    second_client = OpenAICompatClient(local_cfg, http_second.as_aiohttp_session())
    res_fb2 = await second_client.generate_structured("plain sys", "usr", ParsedMealResponseSchema)
    assert res_fb2.meal_slot == "Lunch"
    assert len(http_second.requests) == 1
    assert http_second.requests[0][2]["json"]["response_format"] == {"type": "json_object"}
    assert '"properties"' in http_second.requests[0][2]["json"]["messages"][0]["content"]


async def test_ollama_sends_num_ctx_8192() -> None:
    """Verify Ollama /api/chat payload requests options.num_ctx == 8192."""
    valid_payload = _sample_meal_payload()
    http = FakeClientSession()
    http.add_post(
        "http://localhost:11434/api/chat",
        payload={"message": {"content": json.dumps(valid_payload)}},
    )
    client = create_llm_client(
        LLMConfig(provider="ollama", model="qwen2.5:14b", temperature=0.3),
        http.as_aiohttp_session(),
    )
    assert client is not None

    res = await client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res.items[0].quantity == 80.0
    sent_options = http.requests[0][2]["json"]["options"]
    assert sent_options == {"temperature": 0.3, "num_ctx": 8192}


async def test_transient_http_429_and_503_retries_succeed_across_providers(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify transient 429/503/529 responses retry and succeed on the 2nd attempt."""
    valid_payload = _sample_meal_payload()

    # 1. OpenAI-compatible 429 -> 200
    http_oai = FakeClientSession()
    http_oai.add_post(
        "https://api.openai.com/v1/chat/completions", status=429, body_text="rate limited"
    )
    http_oai.add_post(
        "https://api.openai.com/v1/chat/completions",
        payload={"choices": [{"message": {"content": json.dumps(valid_payload)}}]},
    )
    oai_client = create_llm_client(
        LLMConfig(provider="openai", api_key="k", model="gpt-4o-mini"),
        http_oai.as_aiohttp_session(),
    )
    assert oai_client is not None
    oai_client._transient_backoff_base_s = 0.0
    with caplog.at_level(logging.WARNING):
        res_oai = await oai_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res_oai.meal_slot == "Lunch"
    assert len(http_oai.requests) == 2
    assert any(rec.message == "llm_transient_retry" for rec in caplog.records)

    # 2. Anthropic 529 -> 200
    http_anth = FakeClientSession()
    http_anth.add_post(
        "https://api.anthropic.com/v1/messages", status=529, body_text="overloaded"
    )
    http_anth.add_post(
        "https://api.anthropic.com/v1/messages",
        payload={"content": [{"type": "tool_use", "input": valid_payload}]},
    )
    anth_client = create_llm_client(
        LLMConfig(provider="anthropic", api_key="ak", model="claude-sonnet-4-5"),
        http_anth.as_aiohttp_session(),
    )
    assert anth_client is not None
    anth_client._transient_backoff_base_s = 0.0
    res_anth = await anth_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res_anth.meal_slot == "Lunch"
    assert len(http_anth.requests) == 2

    # 3. Ollama 503 -> 200
    http_oll = FakeClientSession()
    http_oll.add_post("http://localhost:11434/api/chat", status=503, body_text="busy")
    http_oll.add_post(
        "http://localhost:11434/api/chat",
        payload={"message": {"content": json.dumps(valid_payload)}},
    )
    oll_client = create_llm_client(
        LLMConfig(provider="ollama", model="qwen2.5:14b"),
        http_oll.as_aiohttp_session(),
    )
    assert oll_client is not None
    oll_client._transient_backoff_base_s = 0.0
    res_oll = await oll_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res_oll.items[0].name == "basmati rice"
    assert len(http_oll.requests) == 2

    # 4. Gemini 429 with Retry-After header -> 200 (capture sleep delay without waiting)
    sleep_calls: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(llm_base.asyncio, "sleep", _fake_sleep)

    class _HeaderResponse:
        def __init__(
            self,
            status: int,
            payload: Any = None,
            body_text: str = "",
            headers: dict[str, str] | None = None,
        ) -> None:
            self.status = status
            self._payload = payload
            self._body_text = body_text
            self.headers = headers or {}

        async def json(self) -> Any:
            return self._payload

        async def text(self) -> str:
            return self._body_text

    class _HeaderSession:
        def __init__(self, responses: list[_HeaderResponse]) -> None:
            self._responses = list(responses)

        def post(self, _url: str, **_kwargs: Any) -> Any:
            resp = self._responses.pop(0)

            class _Ctx:
                async def __aenter__(self) -> _HeaderResponse:
                    return resp

                async def __aexit__(self, *args: object) -> None:
                    return None

            return _Ctx()

    gem_session = _HeaderSession(
        [
            _HeaderResponse(status=429, body_text="quota", headers={"Retry-After": "3"}),
            _HeaderResponse(
                status=200,
                payload={
                    "candidates": [
                        {"content": {"parts": [{"text": json.dumps(valid_payload)}]}}
                    ]
                },
            ),
        ]
    )
    gem_client = create_llm_client(
        LLMConfig(provider="gemini", api_key="gk", model="gemini-2.5-flash"),
        cast(aiohttp.ClientSession, gem_session),
    )
    assert gem_client is not None
    gem_client._transient_backoff_base_s = 0.0
    res_gem = await gem_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res_gem.meal_slot == "Lunch"
    assert sleep_calls == [3.0]

    # 5. Exhausting >2 transient retries raises LLMTransientError (subclass of LLMConnectionError)
    http_fail = FakeClientSession()
    http_fail.add_post(
        "http://localhost:11434/api/chat", status=503, body_text="still down", repeat=True
    )
    fail_client = create_llm_client(
        LLMConfig(provider="ollama", model="qwen2.5:14b"),
        http_fail.as_aiohttp_session(),
    )
    assert fail_client is not None
    fail_client._transient_backoff_base_s = 0.0
    with pytest.raises(LLMTransientError):
        await fail_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert len(http_fail.requests) == 3


async def test_wall_clock_budget_and_ha_ai_task_client_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify compact schema caching, wall-clock timeout clamping, and broader HA error wrapping."""
    _compact_schema_json.cache_clear()
    compact_first = _compact_schema_json(ParsedMealResponseSchema)
    compact_second = _compact_schema_json(ParsedMealResponseSchema)
    assert compact_first == compact_second
    assert compact_first == json.dumps(
        ParsedMealResponseSchema.model_json_schema(),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert '": ' not in compact_first
    assert _compact_schema_json.cache_info().hits >= 1

    # Mock monotonic clock to verify wall-clock deadline cap across HAAITaskLLMClient retries
    clock = [1000.0]
    monkeypatch.setattr(llm_base.time, "monotonic", lambda: clock[0])

    observed_timeouts: list[float | None] = []
    real_timeout = asyncio.timeout

    def _recording_timeout(delay: float | None) -> Any:
        observed_timeouts.append(delay)
        return real_timeout(delay)

    monkeypatch.setattr(
        "custom_components.ha_calories_buddy.ha_llm_client.asyncio.timeout",
        _recording_timeout,
    )

    valid_payload = _sample_meal_payload()
    call_count = 0

    async def _fake_async_call(
        domain: str,
        service: str,
        service_data: dict[str, Any],
        **_kwargs: Any,
    ) -> dict[str, Any]:
        nonlocal call_count
        assert domain == "ai_task"
        assert service == "generate_data"
        assert compact_first in service_data["instructions"]
        call_count += 1
        if call_count == 1:
            # Advance 50s of the 90s budget (max(60 * 1.5, 60 + 30) = 90s)
            clock[0] += 50.0
            return {"data": "malformed json"}
        return {"data": valid_payload}

    fake_hass = SimpleNamespace(
        services=SimpleNamespace(
            has_service=lambda d, s: d == "ai_task" and s == "generate_data",
            async_call=_fake_async_call,
        )
    )
    ha_client = HAAITaskLLMClient(
        cast(HomeAssistant, fake_hass),
        LLMConfig(provider="ha_ai_task", timeout_s=60.0, max_retries=2),
        FakeClientSession().as_aiohttp_session(),
    )
    parsed = await ha_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert parsed.meal_slot == "Lunch"
    # Attempt 1 got full 60s timeout; attempt 2 clamped to remaining 40s of the 90s budget
    assert observed_timeouts == [60.0, 40.0]

    # When wall-clock budget is already exhausted after attempt 1, attempt 2 must not start
    clock[0] = 2000.0
    attempts_when_expired = 0

    async def _slow_invalid_call(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal attempts_when_expired
        attempts_when_expired += 1
        clock[0] += 95.0
        return {"data": "still bad"}

    fake_hass_expired = SimpleNamespace(
        services=SimpleNamespace(
            has_service=lambda d, s: d == "ai_task" and s == "generate_data",
            async_call=_slow_invalid_call,
        )
    )
    expired_client = HAAITaskLLMClient(
        cast(HomeAssistant, fake_hass_expired),
        LLMConfig(provider="ha_ai_task", timeout_s=60.0, max_retries=2),
        FakeClientSession().as_aiohttp_session(),
    )
    with pytest.raises(LLMConnectionError, match="wall-clock budget"):
        await expired_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert attempts_when_expired == 1

    # Broader exceptions (vol.Invalid, ValueError, RuntimeError) are wrapped into LLMConnectionError
    for exc_to_raise in (
        vol.Invalid("invalid schema"),
        ValueError("bad value"),
        RuntimeError("ha task boom"),
    ):

        async def _failing_call(
            *_args: Any, _exc: Exception = exc_to_raise, **_kwargs: Any
        ) -> dict[str, Any]:
            raise _exc

        fake_hass_err = SimpleNamespace(
            services=SimpleNamespace(
                has_service=lambda d, s: d == "ai_task" and s == "generate_data",
                async_call=_failing_call,
            )
        )
        err_client = HAAITaskLLMClient(
            cast(HomeAssistant, fake_hass_err),
            LLMConfig(provider="ha_ai_task", timeout_s=60.0, max_retries=0),
            FakeClientSession().as_aiohttp_session(),
        )
        with pytest.raises(LLMConnectionError, match="HA AI Task failed"):
            await err_client.generate_structured("sys", "usr", ParsedMealResponseSchema)


def test_food_estimate_and_meal_parse_prompts_wave3() -> None:
    """Verify Wave 3 sugars propagation/clamping and estimated_grams prompt instructions."""
    sys_est, _ = build_food_estimate_prompts(
        name="Cornetto alla Crema",
        brand=None,
        preparation_state=PreparationState.READY_TO_EAT,
        language="it",
    )
    assert "sugars_g_per_100g" in sys_est

    # Normal sugars propagation
    food_ok = schema_to_estimated_food(
        EstimatedFoodSchema(
            name="Cornetto alla Crema",
            category="bakery",
            kcal_per_100g=380.0,
            protein_g_per_100g=7.0,
            carbs_g_per_100g=48.0,
            fat_g_per_100g=18.0,
            fiber_g_per_100g=2.0,
            sugars_g_per_100g=18.5,
        )
    )
    assert food_ok.category == "bakery"
    assert food_ok.macros_per_100g.sugars_g == pytest.approx(18.5)

    # Sugars exceeding carbs are defensively clamped to carbs_g_per_100g
    food_clamped = schema_to_estimated_food(
        EstimatedFoodSchema(
            name="Weird Sweet",
            category="snack",
            kcal_per_100g=200.0,
            protein_g_per_100g=2.0,
            carbs_g_per_100g=20.0,
            fat_g_per_100g=10.0,
            sugars_g_per_100g=28.0,
        )
    )
    assert food_clamped.macros_per_100g.sugars_g == pytest.approx(20.0)

    # Zero sugars vs None sugars remain distinct
    food_zero = schema_to_estimated_food(
        EstimatedFoodSchema(
            name="Grilled Steak",
            category="red_meat",
            kcal_per_100g=180.0,
            protein_g_per_100g=26.0,
            carbs_g_per_100g=0.0,
            fat_g_per_100g=8.0,
            sugars_g_per_100g=0.0,
        )
    )
    assert food_zero.macros_per_100g.sugars_g == pytest.approx(0.0)

    food_none = schema_to_estimated_food(
        EstimatedFoodSchema(
            name="Unknown Dish",
            kcal_per_100g=180.0,
            protein_g_per_100g=10.0,
            carbs_g_per_100g=20.0,
            fat_g_per_100g=6.0,
        )
    )
    assert food_none.macros_per_100g.sugars_g is None

    profile = PersonProfile(
        person_id="p_prompt",
        config_entry_id="ce_prompt",
        display_name="Prompt",
        language="it",
    )
    sys_parse, _ = build_meal_parse_prompts(profile, "1 pizza margherita e 1 pinta di birra")
    assert "estimated_grams" in sys_parse
    assert "bottle" in sys_parse
    assert "pint" in sys_parse


async def test_meal_parser_estimated_grams_and_sugars_propagation(
    tmp_path: Path,
) -> None:
    """Verify log_from_text estimated_grams, confirm_pending_meal promotion, and unlinked scaling preserve sugars_g."""
    db = Database(tmp_path / "meal_parser_wave3.db")
    await db.initialize()
    try:
        profile_repo = ProfileRepository(db)
        food_repo = FoodRepository(db)
        meal_repo = MealRepository(db)

        profile = PersonProfile(
            person_id="p_w3",
            config_entry_id="ce_w3",
            display_name="Wave3",
            language="it",
            meal_slots=[
                MealSlotConfig(slot_id="lunch", name="Pranzo", approx_time="13:00"),
                MealSlotConfig(slot_id="dinner", name="Cena", approx_time="20:00"),
            ],
        )
        await profile_repo.upsert_person(profile)

        await food_repo.upsert_global_food(
            FoodItem(
                food_id="vault_stew",
                name="House Stew",
                name_it="Spezzatino della Casa",
                normalized_name="house stew",
                aliases=["spezzatino della casa", "house stew"],
                category="other",
                preparation_state=PreparationState.READY_TO_EAT,
                macros_per_100g=Macros(
                    kcal=150.0,
                    protein_g=14.0,
                    carbs_g=10.0,
                    fat_g=6.0,
                    fiber_g=1.5,
                    sugars_g=2.5,
                ),
                verified=True,
            )
        )

        http = FakeClientSession()
        llm_client = create_llm_client(
            LLMConfig(provider="ollama", model="qwen2.5:14b"), http.as_aiohttp_session()
        )
        resolver = FoodResolver(food_repo, off_provider=None)
        service = MealLoggingService(
            meal_repo=meal_repo,
            food_repo=food_repo,
            resolver=resolver,
            llm_client_getter=lambda _p: llm_client,
        )

        # 1. Parsed item with estimated_grams triggers ESTIMATED_PORTION + PENDING_CONFIRMATION + IT warning
        est_portion_parse = {
            "meal_slot": "Pranzo",
            "items": [
                {
                    "name": "spezzatino della casa",
                    "quantity": 1,
                    "unit": "serving",
                    "preparation_state": "ready_to_eat",
                    "estimated_grams": 280.0,
                }
            ],
        }
        http.add_post(
            "http://localhost:11434/api/chat",
            payload={"message": {"content": json.dumps(est_portion_parse)}},
        )
        res_est_portion = await service.log_from_text(
            profile, "A pranzo 1 porzione di spezzatino della casa"
        )
        assert res_est_portion.needs_confirmation is True
        assert res_est_portion.meal_log.status == MealStatus.PENDING_CONFIRMATION
        logged_item = res_est_portion.meal_log.items[0]
        assert logged_item.resolved_grams_ref == pytest.approx(280.0)
        assert logged_item.confidence == ConfidenceLevel.MEDIUM
        assert logged_item.warning_code == WarningCode.ESTIMATED_PORTION
        assert logged_item.macros.sugars_g == pytest.approx(7.0)
        assert any(
            "Peso porzione stimato dall'AI" in w for w in res_est_portion.warnings
        )

        # 2. Unlinked LLM-estimated item: update_item_measurement scales sugars_g, promote_to_vault preserves sugars_g
        llm_parse = {
            "meal_slot": "Cena",
            "items": [
                {
                    "name": "Dolce Artigianale Unico",
                    "quantity": 1,
                    "unit": "serving",
                    "preparation_state": "ready_to_eat",
                    "estimated_grams": 150.0,
                }
            ],
        }
        llm_food_est = {
            "name": "Dolce Artigianale Unico",
            "category": "bakery",
            "preparation_state": "ready_to_eat",
            "kcal_per_100g": 340.0,
            "protein_g_per_100g": 6.0,
            "carbs_g_per_100g": 45.0,
            "fat_g_per_100g": 15.0,
            "fiber_g_per_100g": 2.0,
            "sugars_g_per_100g": 22.0,
        }
        http.add_post(
            "http://localhost:11434/api/chat",
            payload={"message": {"content": json.dumps(llm_parse)}},
        )
        http.add_post(
            "http://localhost:11434/api/chat",
            payload={"message": {"content": json.dumps(llm_food_est)}},
        )
        res_llm = await service.log_from_text(profile, "A cena 1 porzione di dolce artigianale unico")
        assert res_llm.needs_confirmation is True
        unlinked = res_llm.meal_log.items[0]
        assert unlinked.food_id is None
        # bakery.serving category default = 70g -> sugars = 22.0 * 0.7 = 15.4g
        assert unlinked.resolved_grams_ref == pytest.approx(70.0)
        assert unlinked.macros.sugars_g == pytest.approx(15.4)

        # Scale quantity from 1 -> 2 on unlinked item: sugars_g doubles to 30.8g
        scaled = await service.update_item_measurement(
            profile,
            res_llm.meal_log.log_id,
            unlinked.item_id,
            quantity=2.0,
        )
        assert scaled is not None
        assert scaled.items[0].resolved_grams_ref == pytest.approx(140.0)
        assert scaled.items[0].macros.sugars_g == pytest.approx(30.8)
        assert scaled.total_macros.sugars_g == pytest.approx(30.8)

        # Promote unlinked item to Global Vault: sugars_per_100g == 22.0g preserved!
        promoted = await service.confirm_pending_meal(
            profile, res_llm.meal_log.log_id, promote_to_vault=True
        )
        assert promoted is not None
        assert promoted.status == MealStatus.CONFIRMED
        promoted_food_id = promoted.items[0].food_id
        assert promoted_food_id is not None
        vault_food = await food_repo.get_by_id(promoted_food_id)
        assert vault_food is not None
        assert vault_food.macros_per_100g.sugars_g == pytest.approx(22.0)
    finally:
        await db.close()


def test_strip_markdown_json_fences_handles_think_blocks() -> None:
    """Verify <think> blocks (closed, stray closing, unclosed, nested decoys) strip cleanly."""
    payload = '{"meal_slot":"Lunch","items":[]}'

    # 1. Closed think block containing decoy JSON & markdown fence
    raw_decoy = (
        "<think>\nLet's examine {\"fake\": true}\n```json\n{\"bad\": 1}\n```\n</think>\n"
        f"```json\n{payload}\n```"
    )
    assert llm_base.strip_markdown_json_fences(raw_decoy) == payload

    # 2. Empty think block + mixed-case multiple blocks
    raw_multi = f"<THINK></THINK><think>notes</think>\n{payload}"
    assert llm_base.strip_markdown_json_fences(raw_multi) == payload

    # 3. Prompt-prefilled stray closing </think> (llama.cpp Jinja template case)
    raw_prefill = f"reasoning about pasta and olive oil\n</think>\n{payload}"
    assert llm_base.strip_markdown_json_fences(raw_prefill) == payload

    # 4. Valid JSON starting at char 0 containing literal "</think>" string must NOT be truncated
    literal_json = '{"meal_slot":"Lunch","note":"a </think> b"}'
    assert llm_base.strip_markdown_json_fences(literal_json) == literal_json

    # 5. Unclosed leading <think> truncation returns ""
    assert llm_base.strip_markdown_json_fences("<think>infinite loop {\"x\": 1}") == ""


async def test_openai_compat_local_defaults_and_sse_streaming() -> None:
    """Verify local openai_compatible defaults, SSE reassembly across UTF-8 splits, and cloud isolation."""
    llama_url = "http://llama.lab.nicotina/v1/chat/completions"
    http = FakeClientSession()
    chunks = [
        ": ping\n\n",
        'data: {"choices":[{"delta":{"reasoning_content":"ignored thought"}}]}\n\n',
        'data: {"choices":[{"delta":{"content":null}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"{\\"meal_slot\\":\\"Colazione\\",\\"items\\":[{\\"name\\":\\"caff',
        b'\xc3\xa8 pi\xc3\xb9 latte\\",\\"quantity\\":200,\\"unit\\":\\"ml\\",\\"preparation_state\\":\\"ready_to_eat\\"}]}"}}]}\n\n',
        'data: {"choices":[],"usage":{"total_tokens":42}}\n\n',
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
        "data: [DONE]\n\n",
    ]
    http.add_post(llama_url, stream_chunks=chunks)
    client = OpenAICompatClient(
        LLMConfig(
            provider="openai_compatible",
            base_url="http://llama.lab.nicotina/v1",
            model="qwen4-35b-a3b",
        ),
        http.as_aiohttp_session(),
    )
    res = await client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res.meal_slot == "Colazione"
    assert res.items[0].name == "caffè più latte"

    req = http.requests[0][2]
    assert req["json"]["max_tokens"] == DEFAULT_COMPAT_MAX_TOKENS
    assert req["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert req["json"]["reasoning_effort"] == "none"
    assert req["json"]["stream"] is True
    assert "text/event-stream" in req["headers"]["Accept"]

    # Official OpenAI cloud must NOT send local thinking/stream/max_tokens overrides by default
    http_cloud = FakeClientSession()
    http_cloud.add_post(
        "https://api.openai.com/v1/chat/completions",
        payload={"choices": [{"message": {"content": json.dumps(_sample_meal_payload())}}]},
    )
    cloud_client = OpenAICompatClient(
        LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o-mini"),
        http_cloud.as_aiohttp_session(),
    )
    await cloud_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    cloud_json = http_cloud.requests[0][2]["json"]
    assert "max_tokens" not in cloud_json
    assert "chat_template_kwargs" not in cloud_json
    assert "reasoning_effort" not in cloud_json
    assert "stream" not in cloud_json


async def test_openai_compat_non_sse_json_fallback_when_stream_ignored() -> None:
    """Verify server returning application/json despite stream=True parses cleanly."""
    url = "http://local-proxy:8080/v1/chat/completions"
    http = FakeClientSession()
    http.add_post(
        url,
        headers={"Content-Type": "application/json"},
        payload={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": None,
                        "reasoning_content": "thinking only",
                    },
                }
            ]
        },
    )
    http.add_post(
        url,
        headers={"Content-Type": "application/json"},
        payload={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps(_sample_meal_payload())},
                }
            ]
        },
    )
    client = OpenAICompatClient(
        LLMConfig(
            provider="openai_compatible",
            base_url="http://local-proxy:8080/v1",
            model="qwen-proxy",
            max_retries=1,
        ),
        http.as_aiohttp_session(),
    )
    res = await client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res.meal_slot == "Lunch"
    assert len(http.requests) == 2


async def test_openai_compat_cached_param_fallback_matrix() -> None:
    """Verify field-guided 400/422 downgrades and cross-instance capability caching."""
    valid_str = json.dumps(_sample_meal_payload())

    # 1. Reject chat_template_kwargs -> keeps reasoning_effort + json_schema and caches
    url_groq = "http://groq-proxy/v1/chat/completions"
    http1 = FakeClientSession()
    http1.add_post(url_groq, status=400, body_text="unknown field chat_template_kwargs")
    http1.add_post(
        url_groq, payload={"choices": [{"message": {"content": valid_str}}]}
    )
    c1 = OpenAICompatClient(
        LLMConfig(provider="openai_compatible", base_url="http://groq-proxy/v1", model="qwen3"),
        http1.as_aiohttp_session(),
    )
    await c1.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert "chat_template_kwargs" not in http1.requests[1][2]["json"]
    assert http1.requests[1][2]["json"]["reasoning_effort"] == "none"
    assert http1.requests[1][2]["json"]["response_format"]["type"] == "json_schema"

    http1_next = FakeClientSession()
    http1_next.add_post(
        url_groq, payload={"choices": [{"message": {"content": valid_str}}]}
    )
    c1_next = OpenAICompatClient(
        LLMConfig(provider="openai_compatible", base_url="http://groq-proxy/v1", model="qwen3"),
        http1_next.as_aiohttp_session(),
    )
    await c1_next.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert "chat_template_kwargs" not in http1_next.requests[0][2]["json"]
    assert http1_next.requests[0][2]["json"]["reasoning_effort"] == "none"

    # 2. Reject reasoning_effort -> keeps chat_template_kwargs + json_schema
    url_vllm = "http://old-vllm/v1/chat/completions"
    http2 = FakeClientSession()
    http2.add_post(url_vllm, status=422, body_text="invalid reasoning_effort")
    http2.add_post(
        url_vllm, payload={"choices": [{"message": {"content": valid_str}}]}
    )
    c2 = OpenAICompatClient(
        LLMConfig(provider="openai_compatible", base_url="http://old-vllm/v1", model="qwen"),
        http2.as_aiohttp_session(),
    )
    await c2.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert http2.requests[1][2]["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "reasoning_effort" not in http2.requests[1][2]["json"]
    assert http2.requests[1][2]["json"]["response_format"]["type"] == "json_schema"

    # 3. Proxy rejecting max_tokens -> switches to max_completion_tokens, then none
    url_oai_proxy = "http://litellm/v1/chat/completions"
    http3 = FakeClientSession()
    http3.add_post(
        url_oai_proxy,
        status=400,
        body_text="Use 'max_completion_tokens' instead of 'max_tokens'",
    )
    http3.add_post(
        url_oai_proxy,
        status=400,
        body_text="max_completion_tokens exceeds context",
    )
    http3.add_post(
        url_oai_proxy, payload={"choices": [{"message": {"content": valid_str}}]}
    )
    c3 = OpenAICompatClient(
        LLMConfig(provider="openai_compatible", base_url="http://litellm/v1", model="o3-proxy"),
        http3.as_aiohttp_session(),
    )
    await c3.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert "max_completion_tokens" in http3.requests[1][2]["json"]
    assert "max_tokens" not in http3.requests[1][2]["json"]
    assert "max_completion_tokens" not in http3.requests[2][2]["json"]
    assert "max_tokens" not in http3.requests[2][2]["json"]

    # 4. Proxy mentioning "upstream error" must NOT falsely disable stream; "streaming not supported" DOES
    url_stream = "http://nostream/v1/chat/completions"
    http4 = FakeClientSession()
    http4.add_post(url_stream, status=400, body_text="streaming is not supported")
    http4.add_post(
        url_stream, payload={"choices": [{"message": {"content": valid_str}}]}
    )
    c4 = OpenAICompatClient(
        LLMConfig(provider="openai_compatible", base_url="http://nostream/v1", model="m1"),
        http4.as_aiohttp_session(),
    )
    await c4.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert "stream" not in http4.requests[1][2]["json"]

    url_upstream = "http://upstream-err/v1/chat/completions"
    http5 = FakeClientSession()
    http5.add_post(url_upstream, status=400, body_text="upstream error")
    http5.add_post(
        url_upstream, payload={"choices": [{"message": {"content": valid_str}}]}
    )
    c5 = OpenAICompatClient(
        LLMConfig(provider="openai_compatible", base_url="http://upstream-err/v1", model="m2"),
        http5.as_aiohttp_session(),
    )
    await c5.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert http5.requests[1][2]["json"]["stream"] is True


async def test_openai_compat_sse_truncation_and_midstream_error_guards(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify finish_reason=length fails fast and mid-stream SSE errors map cleanly."""
    url = "http://llama-trunc/v1/chat/completions"
    http = FakeClientSession()
    http.add_sse_post(
        url,
        [
            {"choices": [{"delta": {"content": '{"meal_slot":"Lunch"'}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
            "[DONE]",
        ],
    )
    client = OpenAICompatClient(
        LLMConfig(
            provider="openai_compatible",
            base_url="http://llama-trunc/v1",
            model="qwen4-35b-a3b",
        ),
        http.as_aiohttp_session(),
    )
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(LLMConnectionError, match="truncated at max_tokens"),
    ):
        await client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert any(rec.message == "openai_compat_output_truncated" for rec in caplog.records)
    assert ("http://llama-trunc/v1", "qwen4-35b-a3b") in _COMPAT_PROFILE_CACHE

    # Non-SSE JSON truncation guard
    http_json = FakeClientSession()
    http_json.add_post(
        url,
        payload={
            "choices": [{"finish_reason": "length", "message": {"content": "{}"}}]
        },
    )
    with pytest.raises(LLMConnectionError, match="truncated at max_tokens"):
        await OpenAICompatClient(
            LLMConfig(
                provider="openai_compatible",
                base_url="http://llama-trunc/v1",
                model="qwen4-35b-a3b",
            ),
            http_json.as_aiohttp_session(),
        ).generate_structured("sys", "usr", ParsedMealResponseSchema)

    # Mid-stream 503 transient error -> retries and succeeds; mid-stream 400 -> LLMConnectionError
    url_err = "http://llama-stream-err/v1/chat/completions"
    http_err = FakeClientSession()
    http_err.add_sse_post(
        url_err,
        [{"error": {"message": "overloaded", "code": 503}}],
    )
    http_err.add_sse_post(
        url_err,
        [
            {"choices": [{"delta": {"content": json.dumps(_sample_meal_payload())}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            "data: [DONE]\n\n",
        ],
    )
    err_client = OpenAICompatClient(
        LLMConfig(
            provider="openai_compatible",
            base_url="http://llama-stream-err/v1",
            model="qwen4",
        ),
        http_err.as_aiohttp_session(),
    )
    err_client._transient_backoff_base_s = 0.0
    res = await err_client.generate_structured("sys", "usr", ParsedMealResponseSchema)
    assert res.meal_slot == "Lunch"

    http_400 = FakeClientSession()
    http_400.add_sse_post(
        url_err,
        [{"error": {"message": "bad model", "code": 400}}],
    )
    with pytest.raises(LLMConnectionError, match="bad model"):
        await OpenAICompatClient(
            LLMConfig(
                provider="openai_compatible",
                base_url="http://llama-stream-err/v1",
                model="qwen4",
            ),
            http_400.as_aiohttp_session(),
        ).generate_structured("sys", "usr", ParsedMealResponseSchema)
