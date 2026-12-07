"""Optional async USDA FoodData Central client with US Atwater validation."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import OrderedDict
from typing import Any

import aiohttp

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    FoodItem,
    FoodSource,
    LabelStandard,
    Macros,
    PreparationState,
)
from custom_components.ha_calories_buddy.core.nutrition.atwater import check_atwater
from custom_components.ha_calories_buddy.core.nutrition.yield_factors import (
    default_yield_for_category,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text

_LOGGER = get_logger(__name__)
USDA_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"

NUTRIENT_ENERGY_KCAL = 1008
NUTRIENT_PROTEIN = 1003
NUTRIENT_CARBS = 1005
NUTRIENT_FAT = 1004
NUTRIENT_FIBER = 1079
NUTRIENT_SUGARS_TOTAL = 2000
NUTRIENT_SUGARS_NLEA = 1063

_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503})
_DEFAULT_CACHE_MAX_ENTRIES = 512
_DEFAULT_HIT_TTL_S = 900.0
_DEFAULT_NEGATIVE_TTL_S = 300.0
_DEFAULT_BACKOFF_BASE_S = 0.4


class _CacheMissType:
    """Sentinel distinguishing a cache miss from a cached None value."""


_CACHE_MISS = _CacheMissType()


class _BoundedTTLCache[K, V]:
    """Bounded LRU + TTL in-memory cache backed by OrderedDict and time.monotonic()."""

    def __init__(self, max_entries: int = _DEFAULT_CACHE_MAX_ENTRIES) -> None:
        self._max_entries = max(0, int(max_entries))
        self._entries: OrderedDict[K, tuple[float, V]] = OrderedDict()

    def get(self, key: K) -> V | _CacheMissType:
        """Return cached value if present and unexpired, else _CACHE_MISS."""
        entry = self._entries.get(key)
        if entry is None:
            return _CACHE_MISS
        expires_at, value = entry
        if time.monotonic() >= expires_at:
            del self._entries[key]
            return _CACHE_MISS
        self._entries.move_to_end(key)
        return value

    def set(self, key: K, value: V, ttl_s: float) -> None:
        """Store a value with TTL and evict oldest entries when exceeding max_entries."""
        if self._max_entries <= 0 or ttl_s <= 0.0:
            return
        expires_at = time.monotonic() + ttl_s
        self._entries[key] = (expires_at, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        """Remove all cached entries."""
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


class USDAProvider:
    """Async client for USDA FoodData Central with TTL/negative caching and retries."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str | None = None,
        timeout_s: float = 6.0,
        backoff_base_s: float = _DEFAULT_BACKOFF_BASE_S,
        cache_max_entries: int = _DEFAULT_CACHE_MAX_ENTRIES,
        hit_ttl_s: float = _DEFAULT_HIT_TTL_S,
        negative_ttl_s: float = _DEFAULT_NEGATIVE_TTL_S,
    ) -> None:
        self._session = session
        self._api_key = api_key.strip() if api_key and api_key.strip() else None
        self._timeout = aiohttp.ClientTimeout(total=timeout_s)
        self.backoff_base_s = max(0.0, float(backoff_base_s))
        self._hit_ttl_s = float(hit_ttl_s)
        self._negative_ttl_s = float(negative_ttl_s)
        self._search_cache: _BoundedTTLCache[tuple[str, int], list[FoodItem]] = (
            _BoundedTTLCache(max_entries=cache_max_entries)
        )
        self._barcode_cache: _BoundedTTLCache[str, FoodItem | None] = _BoundedTTLCache(
            max_entries=cache_max_entries
        )

    @property
    def enabled(self) -> bool:
        """Return True if a USDA API key is configured."""
        return bool(self._api_key)

    def set_api_key(self, api_key: str | None) -> None:
        """Update the API key in-place and clear caches if the value changed."""
        cleaned = api_key.strip() if api_key and api_key.strip() else None
        if cleaned != self._api_key:
            self._api_key = cleaned
            self._search_cache.clear()
            self._barcode_cache.clear()

    async def _get_json(
        self,
        params: dict[str, str | int],
    ) -> tuple[dict[str, Any] | None, bool]:
        """Execute USDA search GET with 1 retry on transient 429/5xx responses."""
        for attempt in range(2):
            retry_status: int | None = None
            try:
                async with self._session.get(
                    USDA_SEARCH_URL,
                    params=params,
                    timeout=self._timeout,
                ) as resp:
                    if resp.status == 200:
                        payload = await resp.json()
                        if isinstance(payload, dict):
                            return payload, False
                        return None, False
                    if resp.status == 404:
                        log_event(
                            _LOGGER,
                            logging.WARNING,
                            "usda_search_http_error",
                            status=resp.status,
                        )
                        return None, True
                    if resp.status in _TRANSIENT_HTTP_STATUSES and attempt == 0:
                        retry_status = resp.status
                    else:
                        log_event(
                            _LOGGER,
                            logging.WARNING,
                            "usda_search_http_error",
                            status=resp.status,
                        )
                        return None, False
            except (TimeoutError, aiohttp.ClientError, ValueError) as exc:
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    "usda_search_request_failed",
                    error_type=type(exc).__name__,
                )
                return None, False

            if retry_status is not None:
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    "usda_search_http_retry",
                    status=retry_status,
                    attempt=1,
                )
                if self.backoff_base_s > 0.0:
                    await asyncio.sleep(self.backoff_base_s)

        return None, False

    async def lookup_barcode(self, ean: str) -> FoodItem | None:
        """Search USDA by GTIN/UPC if enabled."""
        clean_ean = ean.strip()
        if not self._api_key or not clean_ean:
            return None

        cached = self._barcode_cache.get(clean_ean)
        if not isinstance(cached, _CacheMissType):
            return cached

        results, cacheable = await self._search_with_status(clean_ean, limit=1)
        item = results[0] if results else None
        if cacheable:
            ttl = self._hit_ttl_s if item is not None else self._negative_ttl_s
            self._barcode_cache.set(clean_ean, item, ttl)
        return item

    async def search(
        self,
        query: str,
        brand: str | None = None,
        language: str = "en",
        limit: int = 5,
    ) -> list[FoodItem]:
        """Search USDA FoodData Central foods."""
        _ = language
        results, _ = await self._search_with_status(query, brand=brand, limit=limit)
        return results

    async def _search_with_status(
        self,
        query: str,
        brand: str | None = None,
        limit: int = 5,
    ) -> tuple[list[FoodItem], bool]:
        """Execute cached USDA search returning (items, cacheable)."""
        if not self._api_key or not query.strip():
            return [], False

        terms = f"{query} {brand}".strip() if brand else query.strip()
        safe_limit = max(1, min(limit, 10))
        norm_terms = " ".join(terms.lower().split())
        cache_key = (norm_terms, safe_limit)

        cached = self._search_cache.get(cache_key)
        if not isinstance(cached, _CacheMissType):
            return list(cached), True

        params: dict[str, str | int] = {
            "api_key": self._api_key,
            "query": terms,
            "pageSize": safe_limit,
        }
        payload, is_definitive_miss = await self._get_json(params)
        if payload is None:
            if is_definitive_miss:
                self._search_cache.set(cache_key, [], self._negative_ttl_s)
                return [], True
            return [], False

        foods = payload.get("foods", [])
        if not isinstance(foods, list):
            self._search_cache.set(cache_key, [], self._negative_ttl_s)
            return [], True

        results: list[FoodItem] = []
        for entry in foods:
            if not isinstance(entry, dict):
                continue
            item = self._entry_to_food_item(entry)
            if item is not None:
                results.append(item)
            if len(results) >= safe_limit:
                break

        ttl = self._hit_ttl_s if results else self._negative_ttl_s
        self._search_cache.set(cache_key, list(results), ttl)
        return list(results), True

    @staticmethod
    def _entry_to_food_item(entry: dict[str, Any]) -> FoodItem | None:
        name = entry.get("description")
        if not isinstance(name, str) or not name.strip():
            return None
        name = name.strip()

        nutrients: dict[int, float] = {}
        for nut in entry.get("foodNutrients", []):
            nid = nut.get("nutrientId")
            val = nut.get("value")
            if isinstance(nid, int) and isinstance(val, (int, float)) and val >= 0:
                nutrients[nid] = float(val)

        if (
            NUTRIENT_ENERGY_KCAL not in nutrients
            or NUTRIENT_PROTEIN not in nutrients
            or NUTRIENT_CARBS not in nutrients
            or NUTRIENT_FAT not in nutrients
        ):
            return None

        sugars_val = nutrients.get(NUTRIENT_SUGARS_TOTAL)
        if sugars_val is None:
            sugars_val = nutrients.get(NUTRIENT_SUGARS_NLEA)

        total_carbs = round(nutrients[NUTRIENT_CARBS], 1)
        fiber_val = (
            round(nutrients[NUTRIENT_FIBER], 1)
            if NUTRIENT_FIBER in nutrients
            else None
        )
        raw_macros = Macros(
            kcal=round(nutrients[NUTRIENT_ENERGY_KCAL], 1),
            protein_g=round(nutrients[NUTRIENT_PROTEIN], 1),
            carbs_g=total_carbs,
            fat_g=round(nutrients[NUTRIENT_FAT], 1),
            fiber_g=fiber_val,
            sugars_g=round(sugars_val, 1) if sugars_val is not None else None,
        )
        atwater = check_atwater(raw_macros, LabelStandard.US)
        net_carbs = (
            max(0.0, round(total_carbs - fiber_val, 1))
            if fiber_val is not None
            else total_carbs
        )
        macros = Macros(
            kcal=raw_macros.kcal,
            protein_g=raw_macros.protein_g,
            carbs_g=net_carbs,
            fat_g=raw_macros.fat_g,
            fiber_g=raw_macros.fiber_g,
            sugars_g=raw_macros.sugars_g,
        )

        lower_name = name.lower()
        state = PreparationState.RAW
        if "cooked" in lower_name or "boiled" in lower_name or "grilled" in lower_name:
            state = PreparationState.COOKED
        elif "raw" not in lower_name:
            state = PreparationState.READY_TO_EAT

        category = "other"
        if "rice" in lower_name:
            category = "rice"
        elif "pasta" in lower_name:
            category = "pasta"
        elif "lentil" in lower_name or "bean" in lower_name or "chickpea" in lower_name:
            category = "legumes"
        elif "chicken" in lower_name or "turkey" in lower_name:
            category = "poultry"

        fdc_id = entry.get("fdcId")
        food_id = f"usda_{fdc_id}" if fdc_id else f"usda_{uuid.uuid4().hex[:12]}"
        brand = entry.get("brandOwner") or entry.get("brandName")

        return FoodItem(
            food_id=food_id,
            name=name,
            normalized_name=normalize_text(name),
            aliases=[normalize_text(name)],
            brand=str(brand).strip() if brand else None,
            barcode_ean=str(entry["gtinUpc"]).strip() if entry.get("gtinUpc") else None,
            category=category,
            preparation_state=state,
            macros_per_100g=macros,
            label_standard=LabelStandard.EU,
            yield_factor=default_yield_for_category(category),
            source=FoodSource.USDA,
            verified=False,
            atwater_warning=atwater.warning,
        )
