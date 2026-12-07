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
OFF_SEARCH_URL_IT = "https://it.openfoodfacts.org/cgi/search.pl"

_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503})
_DEFAULT_CACHE_MAX_ENTRIES = 512
_DEFAULT_HIT_TTL_S = 900.0
_DEFAULT_NEGATIVE_TTL_S = 300.0
_DEFAULT_RATE_LIMIT_RPM = 10.0
_DEFAULT_BACKOFF_BASE_S = 0.4
_MAX_PORTION_GRAMS = 5000.0

_OFF_FIELDS = (
    "code,product_name,product_name_it,product_name_en,generic_name,generic_name_it,"
    "generic_name_en,brands,nutriments,serving_quantity,serving_size,product_quantity,"
    "product_quantity_unit,quantity,categories_tags,countries_tags,unique_scans_n,"
    "popularity_key,completeness"
)

_MULTIPACK_RE = re.compile(
    r"(\d+)\s*[x×\*]\s*(\d+(?:[.,]\d+)?)\s*(kg|g|gr|ml|cl|lt|l)\b",
    re.IGNORECASE,
)
_WEIGHT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(kg|g|gr|ml|cl|lt|l)\b",
    re.IGNORECASE,
)

_BEVERAGE_EXCLUDE_TOKENS = frozenset({"aceto", "vinegar", "lievito", "yeast"})
_BEVERAGE_NAME_TOKENS = frozenset(
    {
        "birra",
        "birre",
        "beer",
        "beers",
        "vino",
        "vini",
        "wine",
        "wines",
        "prosecco",
        "cola",
        "aranciata",
        "succo",
        "succhi",
        "juice",
        "juices",
        "cappuccino",
        "spritz",
    }
)
_ALCOHOL_CATEGORY_TAGS = frozenset(
    {
        "en:beers",
        "en:wines",
        "en:alcoholic-beverages",
        "en:spirits",
        "en:liqueurs",
        "en:ciders",
    }
)
_ALCOHOL_NAME_TOKENS = frozenset(
    {
        "birra",
        "birre",
        "beer",
        "beers",
        "vino",
        "vini",
        "wine",
        "wines",
        "prosecco",
        "spumante",
        "champagne",
        "spritz",
        "liquore",
        "liqueur",
        "amaro",
        "whisky",
        "whiskey",
        "rum",
        "vodka",
        "gin",
        "tequila",
        "brandy",
        "cognac",
        "grappa",
        "aperitivo",
        "vermouth",
        "cider",
        "sidro",
    }
)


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
    raw = value.strip().replace(",", ".") if isinstance(value, str) else value
    try:
        num = float(raw)
        return num if num >= 0.0 else None
    except (TypeError, ValueError):
        return None


def _convert_unit_to_grams(
    value: float, unit: str, category: str
) -> float | None:
    """Convert an OFF quantity value + unit into grams within sanity bounds."""
    if value <= 0.0:
        return None
    clean_unit = unit.strip().lower().rstrip(".")
    density = 0.92 if category == "oil" else 1.0
    if clean_unit in ("g", "gr", "gram", "grams"):
        grams = value
    elif clean_unit == "kg":
        grams = value * 1000.0
    elif clean_unit == "ml":
        grams = value * density
    elif clean_unit == "cl":
        grams = value * 10.0 * density
    elif clean_unit in ("l", "lt"):
        grams = value * 1000.0 * density
    else:
        return None
    if grams <= 0.0 or grams > _MAX_PORTION_GRAMS:
        return None
    return round(grams, 1)


def _parse_weight_grams(raw: Any, category: str) -> float | None:
    """Parse a single weight/volume token (e.g. '330 g', '33 cl', '1 bar (45 g)')."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    match = _WEIGHT_RE.search(raw)
    if match is None:
        return None
    val = _to_float(match.group(1))
    if val is None:
        return None
    return _convert_unit_to_grams(val, match.group(2), category)


def _parse_multipack_grams(
    raw: Any, category: str
) -> tuple[float | None, float | None]:
    """Parse multipack declarations like '2 x 125g' -> (single_unit_g, total_pack_g)."""
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    match = _MULTIPACK_RE.search(raw)
    if match is None:
        return None, None
    count = int(match.group(1))
    if count < 2:
        return None, None
    unit_val = _to_float(match.group(2))
    if unit_val is None:
        return None, None
    unit_g = _convert_unit_to_grams(unit_val, match.group(3), category)
    if unit_g is None:
        return None, None
    total_raw = unit_g * count
    total_g = round(total_raw, 1) if total_raw <= _MAX_PORTION_GRAMS else None
    return unit_g, total_g


def _infer_category_and_state(
    name: str, tags: list[str]
) -> tuple[str, PreparationState]:
    joined = " ".join(tags).lower() + " " + name.lower()
    norm_joined = normalize_text(joined)
    tokens = frozenset(norm_joined.split())

    if "en:pizzas" in joined or any(
        k in norm_joined for k in ("pizza", "pinsa", "calzone")
    ):
        return "pizza", PreparationState.READY_TO_EAT
    if any(
        t in joined for t in ("en:viennoiseries", "en:pastries", "en:croissants")
    ) or any(
        k in norm_joined
        for k in (
            "cornetto",
            "croissant",
            "brioche",
            "focaccia",
            "muffin",
            "donut",
            "ciambella",
            "torta",
            "cake",
            "plumcake",
            "tiramisu",
        )
    ):
        return "bakery", PreparationState.READY_TO_EAT
    if (
        any(
            t in joined
            for t in ("en:meals", "en:prepared-meals", "en:sandwiches", "en:burgers")
        )
        or any(
            k in norm_joined
            for k in (
                "lasagn",
                "piadina",
                "panino",
                "sandwich",
                "tramezzino",
                "burrito",
                "kebab",
                "hamburger",
                "cheeseburger",
            )
        )
        or "poke" in tokens
    ):
        return "prepared_meal", PreparationState.READY_TO_EAT
    if not (tokens & _BEVERAGE_EXCLUDE_TOKENS) and (
        any(
            t in joined
            for t in (
                "en:beverages",
                "en:beers",
                "en:wines",
                "en:sodas",
                "en:juices",
            )
        )
        or bool(tokens & _BEVERAGE_NAME_TOKENS)
    ):
        return "beverage", PreparationState.READY_TO_EAT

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

    async def lookup_barcode(
        self, ean: str, language: str = "it"
    ) -> FoodItem | None:
        """Fetch product details from Open Food Facts by EAN/UPC code."""
        clean_ean = re.sub(r"\D", "", ean)
        if not clean_ean:
            return None

        norm_lang = language.strip().lower() or "it"
        cache_key = f"{clean_ean}:{norm_lang}"
        cached = self._barcode_cache.get(cache_key)
        if not isinstance(cached, _CacheMissType):
            return cached

        url = OFF_PRODUCT_URL.format(ean=clean_ean)
        params: dict[str, str | int] = {"fields": _OFF_FIELDS}
        payload, is_definitive_miss = await self._get_json(
            url,
            params=params,
            event_prefix="off_barcode",
            rate_limited=False,
        )
        if payload is None:
            if is_definitive_miss:
                self._barcode_cache.set(cache_key, None, self._negative_ttl_s)
            return None

        item: FoodItem | None = None
        if payload.get("status") == 1 and isinstance(payload.get("product"), dict):
            item = self._product_to_food_item(payload["product"], language=norm_lang)

        ttl = self._hit_ttl_s if item is not None else self._negative_ttl_s
        self._barcode_cache.set(cache_key, item, ttl)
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

        search_url = OFF_SEARCH_URL_IT if norm_lang == "it" else OFF_SEARCH_URL
        fetch_page_size = min(40, max(15, safe_limit * 3))
        params: dict[str, str | int] = {
            "search_terms": terms,
            "search_simple": 1,
            "action": "process",
            "json": 1,
            "sort_by": "unique_scans_n",
            "page_size": fetch_page_size,
            "fields": _OFF_FIELDS,
        }
        if norm_lang == "it":
            params["lc"] = "it"
            params["cc"] = "it"
        payload, is_definitive_miss = await self._get_json(
            search_url,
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
            item = self._product_to_food_item(
                prod, language=norm_lang, strict_sanity=True
            )
            if item is not None:
                items.append(item)
            if len(items) >= safe_limit:
                break

        ttl = self._hit_ttl_s if items else self._negative_ttl_s
        self._search_cache.set(cache_key, list(items), ttl)
        return list(items)

    @staticmethod
    def _product_to_food_item(
        product: dict[str, Any],
        language: str,
        *,
        strict_sanity: bool = False,
    ) -> FoodItem | None:
        nutriments = product.get("nutriments")
        if not isinstance(nutriments, dict):
            return None

        raw_lang = product.get(f"product_name_{language}") if language else None
        raw_it = product.get("product_name_it")
        raw_en = product.get("product_name_en")
        raw_default = product.get("product_name")
        name = raw_lang or raw_it or raw_en or raw_default
        if not isinstance(name, str) or not name.strip():
            return None
        name = name.strip()
        name_it = raw_it.strip() if isinstance(raw_it, str) and raw_it.strip() else None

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
        sugars = _to_float(nutriments.get("sugars_100g"))
        alcohol_raw = _to_float(nutriments.get("alcohol_100g"))
        alcohol_g = (
            round(alcohol_raw, 1)
            if alcohol_raw is not None and 0.0 < alcohol_raw <= 80.0
            else None
        )

        if kcal is None or protein is None or carbs is None or fat is None:
            return None

        if strict_sanity and (
            kcal > 950.0
            or protein > 100.5
            or carbs > 100.5
            or fat > 100.5
            or (protein + carbs + fat) > 105.0
            or (kcal == 0.0 and (protein + carbs + fat) > 5.0)
            or (fiber is not None and fiber > 100.5)
            or (sugars is not None and sugars > 100.5)
        ):
            return None

        tags = product.get("categories_tags") or []
        if not isinstance(tags, list):
            tags = []
        tags_list = [str(t) for t in tags]
        lower_tags = {t.lower() for t in tags_list}
        name_tokens = frozenset(normalize_text(name).split())
        is_alcoholic = bool(lower_tags & _ALCOHOL_CATEGORY_TAGS) or bool(
            name_tokens & _ALCOHOL_NAME_TOKENS
        )

        macros = Macros(
            kcal=round(kcal, 1),
            protein_g=round(protein, 1),
            carbs_g=round(carbs, 1),
            fat_g=round(fat, 1),
            fiber_g=round(fiber, 1) if fiber is not None else None,
            sugars_g=round(sugars, 1) if sugars is not None else None,
        )
        atwater = check_atwater(
            macros,
            LabelStandard.EU,
            alcohol_g=alcohol_g,
            is_alcoholic_beverage=is_alcoholic,
        )
        if (
            strict_sanity
            and not is_alcoholic
            and alcohol_g is None
            and atwater.expected_kcal > 30.0
            and atwater.delta_kcal > 200.0
            and atwater.delta_pct > 0.65
        ):
            return None

        brands_raw = product.get("brands")
        brand = (
            brands_raw.split(",")[0].strip()
            if isinstance(brands_raw, str) and brands_raw.strip()
            else None
        )
        barcode_raw = product.get("code")
        barcode = str(barcode_raw).strip() if barcode_raw else None

        category, state = _infer_category_and_state(name, tags_list)
        yield_factor = default_yield_for_category(category)

        alias_candidates = [
            name,
            raw_it,
            raw_en,
            raw_default,
            product.get("generic_name"),
            product.get("generic_name_it"),
        ]
        aliases = list(
            dict.fromkeys(
                norm
                for cand in alias_candidates
                if isinstance(cand, str)
                and cand.strip()
                and (norm := normalize_text(cand))
            )
        )

        food_id = f"off_{barcode}" if barcode else f"off_{uuid.uuid4().hex[:12]}"
        portions = OpenFoodFactsProvider._extract_portions(food_id, product, category)

        return FoodItem(
            food_id=food_id,
            name=name,
            name_it=name_it,
            normalized_name=normalize_text(name),
            aliases=aliases or [normalize_text(name)],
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

    @staticmethod
    def _extract_portions(
        food_id: str,
        product: dict[str, Any],
        category: str,
    ) -> list[FoodPortion]:
        """Extract serving/pack/multipack portions and synthesize whole-unit defaults."""
        portions: list[FoodPortion] = []
        seen_units: set[str] = set()

        def _add_portion(unit_name: str, grams: float | None, description: str) -> None:
            if grams is None or grams <= 0.0 or grams > _MAX_PORTION_GRAMS:
                return
            key = unit_name.lower()
            if key in seen_units:
                return
            seen_units.add(key)
            portions.append(
                FoodPortion(
                    food_id=food_id,
                    unit_name=key,
                    grams=round(grams, 1),
                    description=description,
                )
            )

        serving_qty = _to_float(product.get("serving_quantity"))
        if serving_qty is not None and 0.0 < serving_qty <= _MAX_PORTION_GRAMS:
            serving_g: float | None = round(serving_qty, 1)
        else:
            serving_g = _parse_weight_grams(product.get("serving_size"), category)
        _add_portion("serving", serving_g, "Package serving")

        quantity_str = product.get("quantity")
        mp_piece_g, mp_total_g = _parse_multipack_grams(quantity_str, category)
        _add_portion("piece", mp_piece_g, "Single unit from multipack")

        pack_g: float | None = None
        prod_qty = _to_float(product.get("product_quantity"))
        if prod_qty is not None and prod_qty > 0.0:
            prod_unit_raw = product.get("product_quantity_unit")
            prod_unit = (
                prod_unit_raw.strip()
                if isinstance(prod_unit_raw, str) and prod_unit_raw.strip()
                else "g"
            )
            pack_g = _convert_unit_to_grams(prod_qty, prod_unit, category)
        if pack_g is None:
            pack_g = mp_total_g
        if pack_g is None:
            pack_g = _parse_weight_grams(quantity_str, category)
        _add_portion("pack", pack_g, "Full package")

        unit_w = mp_piece_g if mp_piece_g is not None else pack_g
        if unit_w is not None:
            if (
                category in {"pizza", "prepared_meal", "bakery"}
                and 30.0 <= unit_w <= 1200.0
            ):
                _add_portion("piece", unit_w, "Whole item")
                _add_portion("serving", unit_w, "Whole item serving")
            elif category == "dairy" and 80.0 <= unit_w <= 250.0:
                _add_portion("serving", unit_w, "Single container serving")
            elif category == "beverage" and 150.0 <= unit_w <= 600.0:
                if unit_w <= 550.0:
                    _add_portion("can", unit_w, "Single beverage container")
                _add_portion("serving", unit_w, "Single beverage serving")

        return portions
