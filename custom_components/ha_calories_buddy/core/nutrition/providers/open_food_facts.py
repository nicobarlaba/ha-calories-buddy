"""Async Open Food Facts API client with EU Atwater validation."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections import OrderedDict
from typing import Any

import aiohttp

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    FoodItem,
    FoodPortion,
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
USER_AGENT = "ha-calories-buddy/0.1 (Home Assistant Custom Integration)"
OFF_PRODUCT_URL = "https://world.openfoodfacts.org/api/v2/product/{ean}.json"
OFF_SEARCH_URL = "https://world.openfoodfacts.org/cgi/search.pl"

_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503})
_DEFAULT_CACHE_MAX_ENTRIES = 512
_DEFAULT_HIT_TTL_S = 900.0
_DEFAULT_NEGATIVE_TTL_S = 300.0
_DEFAULT_RATE_LIMIT_RPM = 10.0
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

    def __len__(self) -> int:
        return len(self._entries)


class _AsyncTokenBucket:
    """Async token-bucket rate limiter driven by time.monotonic()."""

    def __init__(self, rate_limit_rpm: float) -> None:
        self._rate_per_s = float(rate_limit_rpm) / 60.0
        self._capacity = max(1.0, float(rate_limit_rpm))
        self._tokens = self._capacity
        self._last_refill: float | None = None
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Consume one token, sleeping asynchronously if the bucket is empty."""
        async with self._lock:
            now = time.monotonic()
            if self._last_refill is None:
                self._last_refill = now
            else:
                elapsed = max(0.0, now - self._last_refill)
                self._tokens = min(
                    self._capacity, self._tokens + elapsed * self._rate_per_s
                )
                self._last_refill = now

            wait_s = 0.0
            if self._tokens >= 1.0:
                self._tokens -= 1.0
            else:
                wait_s = (1.0 - self._tokens) / self._rate_per_s
                self._tokens -= 1.0

        if wait_s > 0.0:
            await asyncio.sleep(wait_s)


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
        return num if num >= 0.0 else None
    except (TypeError, ValueError):
        return None


def _infer_category_and_state(
    name: str, tags: list[str]
) -> tuple[str, PreparationState]:
    joined = " ".join(tags).lower() + " " + name.lower()
    if any(k in joined for k in ("olive-oil", "olio", "olive oil", "vegetable-oil")):
        return "oil", PreparationState.READY_TO_EAT
    if any(k in joined for k in ("basmati", "rice", "risi", "riso")):
        state = (
            PreparationState.COOKED
            if any(c in joined for c in ("cooked", "cotto", "steamed"))
            else PreparationState.RAW
        )
        return "rice", state
    if any(k in joined for k in ("pasta", "spaghetti", "penne", "fusilli")):
        state = (
            PreparationState.COOKED
            if any(c in joined for c in ("cooked", "cotta", "cotti"))
            else PreparationState.RAW
        )
        return "pasta", state
    if any(k in joined for k in ("lentil", "lenticch", "chickpea", "ceci", "bean", "fagiol")):
        if any(c in joined for c in ("canned", "in-tin", "scatola", "cooked", "bottl", "vetro")):
            return "legumes", PreparationState.COOKED
        return "legumes", PreparationState.RAW
    if any(k in joined for k in ("oat", "avena")):
        return "oats", PreparationState.RAW
    if any(k in joined for k in ("yogurt", "milk", "latte", "cheese", "formagg")):
        return "dairy", PreparationState.READY_TO_EAT
    if any(k in joined for k in ("chicken", "pollo", "turkey", "tacchino")):
        return "poultry", PreparationState.RAW
    if any(k in joined for k in ("salmon", "tuna", "tonno", "cod", "fish", "pesce")):
        if any(c in joined for c in ("canned", "scatola", "smoked", "affumicat")):
            return "fish", PreparationState.READY_TO_EAT
        return "fish", PreparationState.RAW
    if any(k in joined for k in ("bread", "pane", "fette")):
        return "bread", PreparationState.READY_TO_EAT
    return "other", PreparationState.READY_TO_EAT


class OpenFoodFactsProvider:
    """Async Open Food Facts client with TTL/negative caching, rate limiting, and retries."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        timeout_s: float = 6.0,
        rate_limit_rpm: float | None = _DEFAULT_RATE_LIMIT_RPM,
        backoff_base_s: float = _DEFAULT_BACKOFF_BASE_S,
        cache_max_entries: int = _DEFAULT_CACHE_MAX_ENTRIES,
        hit_ttl_s: float = _DEFAULT_HIT_TTL_S,
        negative_ttl_s: float = _DEFAULT_NEGATIVE_TTL_S,
    ) -> None:
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout_s)
        self.backoff_base_s = max(0.0, float(backoff_base_s))
        self._hit_ttl_s = float(hit_ttl_s)
        self._negative_ttl_s = float(negative_ttl_s)
        self._search_cache: _BoundedTTLCache[tuple[str, str, int], list[FoodItem]] = (
            _BoundedTTLCache(max_entries=cache_max_entries)
        )
        self._barcode_cache: _BoundedTTLCache[str, FoodItem | None] = _BoundedTTLCache(
            max_entries=cache_max_entries
        )
        self._search_limiter: _AsyncTokenBucket | None = (
            _AsyncTokenBucket(rate_limit_rpm)
            if rate_limit_rpm is not None and rate_limit_rpm > 0.0
            else None
        )

    async def _get_json(
        self,
        url: str,
        *,
        params: dict[str, str | int],
        event_prefix: str,
        rate_limited: bool,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Execute GET with optional search rate limit and 1 retry on transient 429/5xx."""
        for attempt in range(2):
            if rate_limited and self._search_limiter is not None:
                await self._search_limiter.acquire()

            retry_status: int | None = None
            try:
                async with self._session.get(
                    url,
                    params=params,
                    headers={"User-Agent": USER_AGENT},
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
                            f"{event_prefix}_http_error",
                            status=resp.status,
                        )
                        return None, True
                    if resp.status in _TRANSIENT_HTTP_STATUSES and attempt == 0:
                        retry_status = resp.status
                    else:
                        log_event(
                            _LOGGER,
                            logging.WARNING,
                            f"{event_prefix}_http_error",
                            status=resp.status,
                        )
                        return None, False
            except (TimeoutError, aiohttp.ClientError, ValueError) as exc:
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    f"{event_prefix}_request_failed",
                    error_type=type(exc).__name__,
                )
                return None, False

            if retry_status is not None:
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    f"{event_prefix}_http_retry",
                    status=retry_status,
                    attempt=1,
                )
                if self.backoff_base_s > 0.0:
                    await asyncio.sleep(self.backoff_base_s)

        return None, False

    async def lookup_barcode(self, ean: str) -> FoodItem | None:
        """Fetch product details from Open Food Facts by EAN/UPC code."""
        clean_ean = re.sub(r"\D", "", ean)
        if not clean_ean:
            return None

        cached = self._barcode_cache.get(clean_ean)
        if not isinstance(cached, _CacheMissType):
            return cached

        url = OFF_PRODUCT_URL.format(ean=clean_ean)
        params: dict[str, str | int] = {
            "fields": (
                "code,product_name,product_name_it,product_name_en,brands,"
                "nutriments,serving_quantity,categories_tags"
            )
        }
        payload, is_definitive_miss = await self._get_json(
            url,
            params=params,
            event_prefix="off_barcode",
            rate_limited=False,
        )
        if payload is None:
            if is_definitive_miss:
                self._barcode_cache.set(clean_ean, None, self._negative_ttl_s)
            return None

        item: FoodItem | None = None
        if payload.get("status") == 1 and isinstance(payload.get("product"), dict):
            item = self._product_to_food_item(payload["product"], language="it")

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
        """Search Open Food Facts products by text and optional brand."""
        terms = f"{query} {brand}".strip() if brand else query.strip()
        if not terms:
            return []

        safe_limit = max(1, min(limit, 20))
        norm_terms = " ".join(terms.lower().split())
        norm_lang = language.strip().lower() or "en"
        cache_key = (norm_terms, norm_lang, safe_limit)

        cached = self._search_cache.get(cache_key)
        if not isinstance(cached, _CacheMissType):
            return list(cached)

        params: dict[str, str | int] = {
            "search_terms": terms,
            "search_simple": 1,
            "action": "process",
            "json": 1,
            "page_size": safe_limit,
            "fields": (
                "code,product_name,product_name_it,product_name_en,brands,"
                "nutriments,serving_quantity,categories_tags"
            ),
        }
        payload, is_definitive_miss = await self._get_json(
            OFF_SEARCH_URL,
            params=params,
            event_prefix="off_search",
            rate_limited=True,
        )
        if payload is None:
            if is_definitive_miss:
                self._search_cache.set(cache_key, [], self._negative_ttl_s)
            return []

        products = payload.get("products", [])
        if not isinstance(products, list):
            self._search_cache.set(cache_key, [], self._negative_ttl_s)
            return []

        items: list[FoodItem] = []
        for prod in products:
            if not isinstance(prod, dict):
                continue
            item = self._product_to_food_item(prod, language=language)
            if item is not None:
                items.append(item)
            if len(items) >= safe_limit:
                break

        ttl = self._hit_ttl_s if items else self._negative_ttl_s
        self._search_cache.set(cache_key, list(items), ttl)
        return list(items)

    @staticmethod
    def _product_to_food_item(
        product: dict[str, Any], language: str
    ) -> FoodItem | None:
        nutriments = product.get("nutriments")
        if not isinstance(nutriments, dict):
            return None

        name = (
            product.get(f"product_name_{language}")
            or product.get("product_name_it")
            or product.get("product_name_en")
            or product.get("product_name")
        )
        if not isinstance(name, str) or not name.strip():
            return None
        name = name.strip()

        kcal = _to_float(nutriments.get("energy-kcal_100g"))
        if kcal is None:
            kj = _to_float(nutriments.get("energy-kj_100g"))
            if kj is None and nutriments.get("energy_unit") == "kJ":
                kj = _to_float(nutriments.get("energy_100g"))
            if kj is not None:
                kcal = round(kj / 4.184, 1)

        protein = _to_float(nutriments.get("proteins_100g"))
        carbs = _to_float(nutriments.get("carbohydrates_100g"))
        fat = _to_float(nutriments.get("fat_100g"))
        fiber = _to_float(nutriments.get("fiber_100g"))

        if kcal is None or protein is None or carbs is None or fat is None:
            return None

        macros = Macros(
            kcal=round(kcal, 1),
            protein_g=round(protein, 1),
            carbs_g=round(carbs, 1),
            fat_g=round(fat, 1),
            fiber_g=round(fiber, 1) if fiber is not None else None,
        )
        atwater = check_atwater(macros, LabelStandard.EU)

        brands_raw = product.get("brands")
        brand = (
            brands_raw.split(",")[0].strip()
            if isinstance(brands_raw, str) and brands_raw.strip()
            else None
        )
        barcode_raw = product.get("code")
        barcode = str(barcode_raw).strip() if barcode_raw else None

        tags = product.get("categories_tags") or []
        if not isinstance(tags, list):
            tags = []
        category, state = _infer_category_and_state(name, [str(t) for t in tags])
        yield_factor = default_yield_for_category(category)

        food_id = f"off_{barcode}" if barcode else f"off_{uuid.uuid4().hex[:12]}"
        portions: list[FoodPortion] = []
        serving_qty = _to_float(product.get("serving_quantity"))
        if serving_qty is not None and serving_qty > 0.0:
            portions.append(
                FoodPortion(
                    food_id=food_id,
                    unit_name="serving",
                    grams=round(serving_qty, 1),
                    description="Package serving",
                )
            )

        return FoodItem(
            food_id=food_id,
            name=name,
            normalized_name=normalize_text(name),
            aliases=[normalize_text(name)],
            brand=brand,
            barcode_ean=barcode,
            category=category,
            preparation_state=state,
            macros_per_100g=macros,
            label_standard=LabelStandard.EU,
            yield_factor=yield_factor,
            source=FoodSource.OPEN_FOOD_FACTS,
            verified=False,
            atwater_warning=atwater.warning,
            portions=portions,
        )
