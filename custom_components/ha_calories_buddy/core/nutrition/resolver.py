"""Four-tier Food Resolution Waterfall and deterministic item computation."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    ConfidenceLevel,
    EffectiveFood,
    FoodItem,
    FoodSource,
    LabelStandard,
    Macros,
    PreparationState,
    WarningCode,
)
from custom_components.ha_calories_buddy.core.nutrition.calculator import (
    compute_macros_for_grams,
)
from custom_components.ha_calories_buddy.core.nutrition.providers.base import FoodProvider
from custom_components.ha_calories_buddy.core.nutrition.providers.open_food_facts import (
    OpenFoodFactsProvider,
)
from custom_components.ha_calories_buddy.core.nutrition.units import (
    convert_to_grams,
    normalize_unit,
)
from custom_components.ha_calories_buddy.core.nutrition.yield_factors import (
    convert_to_reference_grams,
    resolve_preparation_state,
)
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text

_LOGGER = get_logger(__name__)
_STAGED_EXTERNAL_TTL_S = 1800.0
_STAGED_EXTERNAL_MAX_ENTRIES = 512

_RAW_STRICT_LIQUID_UNITS = frozenset(
    {
        "glass",
        "bicchiere",
        "bicchieri",
        "calice",
        "calici",
        "lattina",
        "lattine",
    }
)


class LLMEstimatorProtocol(Protocol):
    """Protocol for last-resort LLM food macro estimation."""

    async def estimate_food(
        self,
        name: str,
        brand: str | None,
        preparation_state: PreparationState,
        language: str,
    ) -> FoodItem | None:
        """Estimate nutrition per 100g when structured sources have no match."""


@dataclass(frozen=True, slots=True)
class FoodCandidateRequest:
    """Single food candidate lookup input for deduplicated batch resolution."""

    name: str
    brand: str | None = None
    food_id: str | None = None
    state: PreparationState = PreparationState.UNSPECIFIED


@dataclass(frozen=True, slots=True)
class FoodSearchResult:
    """Search results plus metadata indicating whether external lookup ran."""

    foods: list[EffectiveFood]
    total_count: int
    external_searched: bool = False
    external_skipped_reason: str | None = None


class ResolvedMealItem(BaseModel):
    """Fully resolved, deterministically computed meal item ready for persistence."""

    food_id: str | None = None
    display_name: str
    brand: str | None = None
    input_quantity: float
    input_unit: str
    input_state: PreparationState
    effective_state: PreparationState
    resolved_grams_ref: float
    macros: Macros
    confidence: ConfidenceLevel
    warning_code: WarningCode | None = None
    warning_detail: str | None = None
    food_source: FoodSource | None = None


class FoodResolver:
    """Resolve food items in strict waterfall order and compute exact macros."""

    def __init__(
        self,
        food_repo: FoodRepository,
        off_provider: FoodProvider | None = None,
        usda_provider: FoodProvider | None = None,
    ) -> None:
        self._food_repo = food_repo
        self._off = off_provider
        self._usda = usda_provider
        self._staged_external: OrderedDict[str, tuple[float, FoodItem]] = OrderedDict()

    def _stage_external_food(self, food: FoodItem) -> None:
        now = time.monotonic()
        expired = [k for k, (exp, _) in self._staged_external.items() if exp <= now]
        for k in expired:
            self._staged_external.pop(k, None)
        self._staged_external[food.food_id] = (now + _STAGED_EXTERNAL_TTL_S, food)
        self._staged_external.move_to_end(food.food_id)
        while len(self._staged_external) > _STAGED_EXTERNAL_MAX_ENTRIES:
            self._staged_external.popitem(last=False)

    def _get_staged_external_food(self, food_id: str) -> FoodItem | None:
        entry = self._staged_external.get(food_id)
        if entry is None:
            return None
        expires_at, food = entry
        if expires_at <= time.monotonic():
            self._staged_external.pop(food_id, None)
            return None
        self._staged_external.move_to_end(food_id)
        return food

    async def materialize_food(
        self,
        food_id: str,
        *,
        person_id: str | None = None,
    ) -> EffectiveFood | None:
        """Return persisted EffectiveFood or persist a staged external hit on demand."""
        existing = await self._food_repo.get_effective_food(
            food_id, person_id=person_id
        )
        if existing is not None:
            self._staged_external.pop(food_id, None)
            return existing

        staged = self._get_staged_external_food(food_id)
        if staged is None:
            if food_id.startswith("off_") and food_id[4:].isdigit():
                return await self.lookup_barcode(food_id[4:], person_id=person_id)
            return None

        saved = await self._food_repo.upsert_global_food(staged)
        self._staged_external.pop(food_id, None)
        return await self._food_repo.get_effective_food(
            saved.food_id, person_id=person_id
        )

    async def lookup_barcode(
        self,
        barcode: str,
        person_id: str | None = None,
        *,
        language: str = "it",
    ) -> EffectiveFood | None:
        """Resolve barcode via local Vault first, then Open Food Facts / USDA (auto-caching)."""
        existing = await self._food_repo.get_by_barcode(barcode, person_id=person_id)
        if existing is not None:
            return existing

        if self._off is not None:
            if isinstance(self._off, OpenFoodFactsProvider):
                external = await self._off.lookup_barcode(barcode, language=language)
            else:
                external = await self._off.lookup_barcode(barcode)
            if external is not None:
                saved = await self._food_repo.upsert_global_food(external)
                return await self._food_repo.get_effective_food(
                    saved.food_id, person_id=person_id
                )

        if self._usda is not None and getattr(self._usda, "enabled", True):
            usda_item = await self._usda.lookup_barcode(barcode)
            if usda_item is not None:
                saved = await self._food_repo.upsert_global_food(usda_item)
                return await self._food_repo.get_effective_food(
                    saved.food_id, person_id=person_id
                )
        return None

    async def search_foods(
        self,
        query: str,
        person_id: str | None = None,
        brand: str | None = None,
        language: str = "en",
        include_external: bool = True,
        limit: int = 15,
    ) -> list[EffectiveFood]:
        """Search local Vault and optionally merge external Open Food Facts hits."""
        result = await self.search_foods_detailed(
            query=query,
            person_id=person_id,
            brand=brand,
            language=language,
            include_external=include_external,
            limit=limit,
            offset=0,
        )
        return result.foods

    async def search_foods_paginated(
        self,
        query: str = "",
        person_id: str | None = None,
        brand: str | None = None,
        category: str | None = None,
        language: str = "en",
        include_external: bool = True,
        limit: int = 20,
        offset: int = 0,
        sort: str = "relevance",
    ) -> tuple[list[EffectiveFood], int]:
        """Search or browse local Vault with pagination and optional staged external backfill."""
        result = await self.search_foods_detailed(
            query=query,
            person_id=person_id,
            brand=brand,
            category=category,
            language=language,
            include_external=include_external,
            limit=limit,
            offset=offset,
            sort=sort,
        )
        return result.foods, result.total_count

    async def search_foods_detailed(
        self,
        query: str = "",
        person_id: str | None = None,
        brand: str | None = None,
        category: str | None = None,
        language: str = "en",
        include_external: bool = True,
        limit: int = 20,
        offset: int = 0,
        sort: str = "relevance",
    ) -> FoodSearchResult:
        """Search local Vault and merge ephemeral external hits without DB write pollution."""
        safe_limit = max(1, min(100, int(limit)))
        safe_offset = max(0, int(offset))
        local, total_count = await self._food_repo.list_foods_paginated(
            person_id=person_id,
            query=query,
            brand=brand,
            category=category,
            sort=sort,
            limit=safe_limit,
            offset=safe_offset,
            language=language,
        )
        has_usda = bool(self._usda is not None and getattr(self._usda, "enabled", True))
        if not query.strip():
            return FoodSearchResult(
                foods=local,
                total_count=total_count,
                external_searched=False,
                external_skipped_reason=None,
            )

        skipped_reason: str | None = None
        if not include_external:
            skipped_reason = "disabled"
        elif self._off is None and not has_usda:
            skipped_reason = "no_providers"
        elif safe_offset > 0:
            skipped_reason = "offset"
        elif category and category not in ("", "all"):
            skipped_reason = "category_filtered"

        if skipped_reason is not None:
            return FoodSearchResult(
                foods=local,
                total_count=total_count,
                external_searched=False,
                external_skipped_reason=skipped_reason,
            )

        seen_ids = {f.food_id for f in local}
        seen_barcodes = {
            f.barcode_ean.strip()
            for f in local
            if f.barcode_ean and f.barcode_ean.strip()
        }
        external_quota = min(8, max(3, safe_limit // 3))
        free_slots = max(0, safe_limit - len(local))
        ext_limit = min(safe_limit, max(free_slots, external_quota))

        providers: list[FoodProvider] = []
        if self._off is not None:
            providers.append(self._off)
        if has_usda and self._usda is not None:
            providers.append(self._usda)

        raw_results: list[list[FoodItem] | BaseException] = await asyncio.gather(
            *(
                provider.search(
                    query,
                    brand=brand,
                    language=language,
                    limit=ext_limit,
                )
                for provider in providers
            ),
            return_exceptions=True,
        )

        new_items: list[FoodItem] = []
        pending_ids = set(seen_ids)
        pending_barcodes = set(seen_barcodes)
        for provider, result in zip(providers, raw_results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    "external_food_search_failed",
                    provider=type(provider).__name__,
                    error_type=type(result).__name__,
                )
                continue
            for ext in result:
                if len(new_items) >= ext_limit:
                    break
                clean_bc = (
                    ext.barcode_ean.strip()
                    if ext.barcode_ean and ext.barcode_ean.strip()
                    else None
                )
                if ext.food_id in pending_ids or (
                    clean_bc is not None and clean_bc in pending_barcodes
                ):
                    continue
                new_items.append(ext)
                pending_ids.add(ext.food_id)
                if clean_bc is not None:
                    pending_barcodes.add(clean_bc)

        ext_results: list[EffectiveFood] = []
        if new_items:
            candidate_barcodes = [
                bc
                for ext in new_items
                if ext.barcode_ean and (bc := ext.barcode_ean.strip())
            ]
            existing_by_barcode = (
                await self._food_repo.get_effective_foods_by_barcodes(
                    candidate_barcodes, person_id=person_id
                )
                if candidate_barcodes
                else {}
            )
            for ext in new_items:
                clean_bc = (
                    ext.barcode_ean.strip()
                    if ext.barcode_ean and ext.barcode_ean.strip()
                    else None
                )
                existing_eff = (
                    existing_by_barcode.get(clean_bc)
                    if clean_bc is not None
                    else None
                )
                if existing_eff is not None:
                    eff = existing_eff
                else:
                    self._stage_external_food(ext)
                    eff = self._food_to_effective_ephemeral(ext)

                eff_bc = (
                    eff.barcode_ean.strip()
                    if eff.barcode_ean and eff.barcode_ean.strip()
                    else None
                )
                if eff.food_id in seen_ids or (
                    eff_bc is not None and eff_bc in seen_barcodes
                ):
                    continue
                ext_results.append(eff)
                seen_ids.add(eff.food_id)
                if eff_bc is not None:
                    seen_barcodes.add(eff_bc)

        if len(local) + len(ext_results) <= safe_limit:
            merged = [*local, *ext_results]
            added_ext = len(ext_results)
        else:
            ext_keep_count = min(len(ext_results), ext_limit)
            max_local = max(0, safe_limit - ext_keep_count)
            kept_local = local[:max_local]
            kept_ext = ext_results[:ext_keep_count]
            merged = [*kept_local, *kept_ext]
            added_ext = len(kept_ext)

        return FoodSearchResult(
            foods=merged[:safe_limit],
            total_count=total_count + added_ext,
            external_searched=True,
            external_skipped_reason=None,
        )

    async def list_vault_foods(
        self,
        person_id: str | None = None,
        limit: int = 120,
    ) -> list[EffectiveFood]:
        """List local Food Vault staples cleanly without exposing internal repositories."""
        return await self._food_repo.list_foods(person_id=person_id, limit=limit)

    async def resolve_food_candidate(
        self,
        *,
        person_id: str,
        name: str,
        brand: str | None = None,
        food_id: str | None = None,
        state: PreparationState = PreparationState.UNSPECIFIED,
        language: str = "en",
        llm_estimator: LLMEstimatorProtocol | None = None,
    ) -> EffectiveFood | None:
        """Resolve the best EffectiveFood candidate for planning/recipe ingredient scaling."""
        resolved = await self._resolve_food_entity(
            person_id=person_id,
            name=name,
            brand=brand,
            state=state,
            barcode=None,
            food_id=food_id,
            language=language,
        )
        if resolved is None and llm_estimator is not None:
            estimated = await llm_estimator.estimate_food(
                name=name,
                brand=brand,
                preparation_state=state,
                language=language,
            )
            if estimated is not None:
                resolved = self._food_to_effective_unpersisted(estimated)
        return resolved

    async def resolve_candidates_batch(
        self,
        *,
        person_id: str,
        requests: Sequence[FoodCandidateRequest],
        language: str = "en",
        llm_estimator: LLMEstimatorProtocol | None = None,
        max_concurrency: int = 4,
    ) -> list[EffectiveFood | None]:
        """Resolve candidate foods concurrently with deduplication and preserved order."""
        if not requests:
            return []

        key_order: list[tuple[str | None, str, str, PreparationState]] = []
        unique_requests: dict[
            tuple[str | None, str, str, PreparationState], FoodCandidateRequest
        ] = {}
        request_keys: list[tuple[str | None, str, str, PreparationState]] = []

        for req in requests:
            key = (
                req.food_id or None,
                normalize_text(req.name),
                normalize_text(req.brand) if req.brand else "",
                req.state,
            )
            request_keys.append(key)
            if key not in unique_requests:
                unique_requests[key] = req
                key_order.append(key)

        sem = asyncio.Semaphore(max(1, int(max_concurrency)))

        async def _resolve_one(
            key: tuple[str | None, str, str, PreparationState],
        ) -> tuple[tuple[str | None, str, str, PreparationState], EffectiveFood | None]:
            req = unique_requests[key]
            async with sem:
                resolved = await self.resolve_food_candidate(
                    person_id=person_id,
                    name=req.name,
                    brand=req.brand,
                    food_id=req.food_id,
                    state=req.state,
                    language=language,
                    llm_estimator=llm_estimator,
                )
            return key, resolved

        pairs = await asyncio.gather(*(_resolve_one(key) for key in key_order))
        resolved_by_key = dict(pairs)
        return [resolved_by_key[key] for key in request_keys]

    async def resolve_item(
        self,
        *,
        person_id: str,
        name: str,
        quantity: float,
        unit: str = "g",
        state: PreparationState = PreparationState.UNSPECIFIED,
        brand: str | None = None,
        barcode: str | None = None,
        food_id: str | None = None,
        language: str = "en",
        llm_estimator: LLMEstimatorProtocol | None = None,
        estimated_grams: float | None = None,
    ) -> ResolvedMealItem:
        """Resolve one meal item through the 4-tier waterfall and compute macros."""
        canonical_unit = normalize_unit(unit)
        clean_raw_unit = unit.strip().lower().rstrip(".")
        match_unit = (
            clean_raw_unit
            if clean_raw_unit in _RAW_STRICT_LIQUID_UNITS
            else canonical_unit
        )
        effective_food = await self._resolve_food_entity(
            person_id=person_id,
            name=name,
            brand=brand,
            state=state,
            barcode=barcode,
            food_id=food_id,
            language=language,
            unit=match_unit,
        )

        # Tier 4: Last-resort LLM estimation (never blindly saved as verified)
        if effective_food is None and llm_estimator is not None:
            estimated = await llm_estimator.estimate_food(
                name=name,
                brand=brand,
                preparation_state=state,
                language=language,
            )
            if estimated is not None:
                effective_food = self._food_to_effective_unpersisted(estimated)

        if effective_food is None:
            log_event(
                _LOGGER,
                logging.INFO,
                "food_resolution_missed",
                has_brand=bool(brand),
            )
            return ResolvedMealItem(
                food_id=None,
                display_name=f"{name} ({brand})" if brand else name,
                brand=brand,
                input_quantity=quantity,
                input_unit=canonical_unit,
                input_state=state,
                effective_state=state,
                resolved_grams_ref=0.0,
                macros=Macros(kcal=0.0, protein_g=0.0, carbs_g=0.0, fat_g=0.0),
                confidence=ConfidenceLevel.LOW,
                warning_code=WarningCode.LLM_ESTIMATED,
                warning_detail="Food not found in database or LLM offline",
                food_source=None,
            )

        # Levels 1-4: mass/vol, person_portions, food_portions, specific category defaults
        input_grams, unknown_unit = convert_to_grams(
            quantity, canonical_unit, effective_food
        )
        # Level 5: LLM-estimated total grams for unrecognized household/count portions
        used_estimated_portion = False
        if (
            unknown_unit
            and quantity > 0.0
            and estimated_grams is not None
            and estimated_grams > 0.0
        ):
            input_grams = round(float(estimated_grams), 2)
            used_estimated_portion = True
            unknown_unit = False

        effective_state, is_ambiguous = resolve_preparation_state(
            category=effective_food.category,
            input_grams=input_grams,
            input_state=state,
            ref_state=effective_food.preparation_state,
        )
        ref_grams = convert_to_reference_grams(
            input_grams=input_grams,
            effective_state=effective_state,
            ref_state=effective_food.preparation_state,
            yield_factor=effective_food.yield_factor,
        )
        macros = compute_macros_for_grams(effective_food.macros_per_100g, ref_grams)

        confidence = ConfidenceLevel.HIGH
        warning_code: WarningCode | None = None
        warning_detail: str | None = None

        if effective_food.source == FoodSource.LLM_ESTIMATED:
            confidence = ConfidenceLevel.LOW
            warning_code = WarningCode.LLM_ESTIMATED
            warning_detail = "Nutritional values estimated by AI; please verify"
        elif effective_food.atwater_warning and not effective_food.verified:
            confidence = ConfidenceLevel.MEDIUM
            warning_code = WarningCode.ATWATER_WARNING
            warning_detail = "Product label calories diverge from macro sum"
        elif is_ambiguous:
            confidence = ConfidenceLevel.MEDIUM
            warning_code = WarningCode.AMBIGUOUS_STATE
            warning_detail = "Raw vs cooked weight was not specified"
        elif used_estimated_portion:
            confidence = ConfidenceLevel.MEDIUM
            warning_code = WarningCode.ESTIMATED_PORTION
            warning_detail = (
                f"Estimated weight ({round(input_grams)}g) for "
                f"{quantity:g} {canonical_unit}; please verify"
            )
        elif unknown_unit:
            confidence = ConfidenceLevel.MEDIUM
            warning_code = WarningCode.UNKNOWN_UNIT
            warning_detail = f"Unknown unit '{canonical_unit}' defaulted to 100g"

        return ResolvedMealItem(
            food_id=(
                None
                if effective_food.source == FoodSource.LLM_ESTIMATED
                else effective_food.food_id
            ),
            display_name=effective_food.localized_name(language),
            brand=effective_food.brand or brand,
            input_quantity=quantity,
            input_unit=canonical_unit,
            input_state=state,
            effective_state=effective_state,
            resolved_grams_ref=round(ref_grams, 2),
            macros=macros,
            confidence=confidence,
            warning_code=warning_code,
            warning_detail=warning_detail,
            food_source=effective_food.source,
        )

    async def _resolve_food_entity(
        self,
        *,
        person_id: str,
        name: str,
        brand: str | None,
        state: PreparationState,
        barcode: str | None,
        food_id: str | None,
        language: str,
        unit: str | None = None,
    ) -> EffectiveFood | None:
        if food_id:
            by_id = await self.materialize_food(
                food_id, person_id=person_id
            )
            if by_id is not None:
                return by_id

        if barcode:
            by_barcode = await self.lookup_barcode(
                barcode, person_id=person_id, language=language
            )
            if by_barcode is not None:
                return by_barcode

        preferred_state = None if state == PreparationState.UNSPECIFIED else state
        off_searched = False

        # Tier 1 & 2 (strict brand when a brand was explicitly requested)
        if brand:
            branded_local = await self._food_repo.find_best_match(
                name,
                brand=brand,
                person_id=person_id,
                preferred_state=preferred_state,
                strict_brand=True,
                unit=unit,
            )
            if branded_local is not None:
                return branded_local

            # Try Open Food Facts specifically for the requested brand before generic fallback
            if self._off is not None:
                off_searched = True
                off_hits = await self._off.search(
                    name, brand=brand, language=language, limit=3
                )
                norm_brand = normalize_text(brand)
                branded_hits = [
                    h
                    for h in off_hits
                    if h.brand and norm_brand in normalize_text(h.brand)
                ]
                chosen = branded_hits[0] if branded_hits else (off_hits[0] if off_hits else None)
                if chosen is not None:
                    saved = await self._food_repo.upsert_global_food(chosen)
                    return await self._food_repo.get_effective_food(
                        saved.food_id, person_id=person_id
                    )

        # Tier 1 & 2 (unbranded / general Vault match)
        local_match = await self._food_repo.find_best_match(
            name,
            brand=brand,
            person_id=person_id,
            preferred_state=preferred_state,
            strict_brand=False,
            unit=unit,
        )
        if local_match is not None:
            return local_match

        # Tier 3: Open Food Facts (unless already queried above) -> optional USDA
        tier3_providers: list[FoodProvider] = []
        if self._off is not None and not off_searched:
            tier3_providers.append(self._off)
        if self._usda is not None and getattr(self._usda, "enabled", True):
            tier3_providers.append(self._usda)

        for provider in tier3_providers:
            hits = await provider.search(name, brand=brand, language=language, limit=3)
            if hits:
                chosen = hits[0]
                saved = await self._food_repo.upsert_global_food(chosen)
                return await self._food_repo.get_effective_food(
                    saved.food_id, person_id=person_id
                )

        return None

    @staticmethod
    def _food_to_effective_ephemeral(food: FoodItem) -> EffectiveFood:
        return EffectiveFood(
            food_id=food.food_id,
            name=food.name,
            name_it=food.name_it,
            normalized_name=food.normalized_name,
            aliases=food.aliases,
            brand=food.brand,
            barcode_ean=food.barcode_ean,
            category=food.category,
            preparation_state=food.preparation_state,
            macros_per_100g=food.macros_per_100g,
            label_standard=food.label_standard,
            yield_factor=food.yield_factor,
            source=food.source,
            verified=food.verified,
            atwater_warning=food.atwater_warning,
            food_portions={p.unit_name: p.grams for p in food.portions},
        )

    @classmethod
    def _food_to_effective_unpersisted(cls, food: FoodItem) -> EffectiveFood:
        return cls._food_to_effective_ephemeral(
            food.model_copy(
                update={
                    "source": FoodSource.LLM_ESTIMATED,
                    "label_standard": LabelStandard.EU,
                }
            )
        )
