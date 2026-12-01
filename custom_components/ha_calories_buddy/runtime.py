"""Runtime state containers for ha-calories-buddy."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import aiohttp
from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.const import (
    EVENT_DATA_UPDATED,
    LLM_PROVIDER_HA_AI_TASK,
    LLM_PROVIDER_NONE,
)
from custom_components.ha_calories_buddy.core.llm.base import LLMClient
from custom_components.ha_calories_buddy.core.llm.factory import create_llm_client
from custom_components.ha_calories_buddy.core.models import LLMConfig, PersonProfile
from custom_components.ha_calories_buddy.core.nutrition.providers.open_food_facts import (
    OpenFoodFactsProvider,
)
from custom_components.ha_calories_buddy.core.nutrition.providers.usda import USDAProvider
from custom_components.ha_calories_buddy.core.nutrition.recipes import RecipeService
from custom_components.ha_calories_buddy.core.nutrition.resolver import FoodResolver
from custom_components.ha_calories_buddy.core.planner.meal_parser import (
    MealLoggingService,
)
from custom_components.ha_calories_buddy.core.planner.meal_planner import (
    MealPlannerService,
)
from custom_components.ha_calories_buddy.core.planner.preferences import (
    PreferenceEngine,
)
from custom_components.ha_calories_buddy.core.planner.rebalancer import (
    MealRebalancerService,
)
from custom_components.ha_calories_buddy.core.planner.shopping import (
    ShoppingListService,
)
from custom_components.ha_calories_buddy.core.storage.database import Database
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.plan_repo import (
    MealPlanRepository,
)
from custom_components.ha_calories_buddy.core.storage.preference_repo import (
    PreferenceRepository,
)
from custom_components.ha_calories_buddy.core.storage.profile_repo import ProfileRepository
from custom_components.ha_calories_buddy.core.storage.recipe_repo import RecipeRepository
from custom_components.ha_calories_buddy.core.storage.shopping_repo import (
    ShoppingRepository,
)
from custom_components.ha_calories_buddy.core.storage.workout_repo import (
    WorkoutRepository,
)
from custom_components.ha_calories_buddy.ha_llm_client import HAAITaskLLMClient

if TYPE_CHECKING:
    from custom_components.ha_calories_buddy.coordinator import (
        PersonNutritionCoordinator,
    )


@dataclass
class HubRuntimeData:
    """Global household hub runtime configuration."""

    entry_id: str
    llm_config: LLMConfig
    language: str = "en"
    usda_api_key: str | None = None
    global_baseline_notes: str = ""


@dataclass
class PersonRuntimeData:
    """Per-person runtime container linking ConfigEntry, Profile, and Coordinator."""

    entry_id: str
    person_id: str
    profile: PersonProfile
    llm_config: LLMConfig | None
    coordinator: PersonNutritionCoordinator
    backfilled_days: int = 0
    backfill_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    llm_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class DomainRuntime:
    """Shared integration runtime state stored in hass.data[DOMAIN]."""

    hass: HomeAssistant
    db: Database
    food_repo: FoodRepository
    meal_repo: MealRepository
    profile_repo: ProfileRepository
    preference_repo: PreferenceRepository
    plan_repo: MealPlanRepository
    recipe_repo: RecipeRepository
    shopping_repo: ShoppingRepository
    workout_repo: WorkoutRepository
    preference_engine: PreferenceEngine
    session: aiohttp.ClientSession
    off_provider: OpenFoodFactsProvider
    usda_provider: USDAProvider
    resolver: FoodResolver
    logging_service: MealLoggingService
    planner_service: MealPlannerService
    rebalancer_service: MealRebalancerService
    recipe_service: RecipeService
    shopping_service: ShoppingListService
    hub: HubRuntimeData | None = None
    persons: dict[str, PersonRuntimeData] = field(default_factory=dict)
    frontend_registered: bool = False
    services_registered: bool = False
    ws_registered: bool = False
    llm_api_unsub: Callable[[], None] | None = None
    notify_action_unsub: Callable[[], None] | None = None
    stop_unsub: Callable[[], None] | None = None

    @classmethod
    def create(
        cls,
        hass: HomeAssistant,
        db: Database,
        session: aiohttp.ClientSession,
        *,
        usda_api_key: str | None = None,
    ) -> DomainRuntime:
        """Build repositories, providers, and core services once with late-bound getters."""
        runtime_box: list[DomainRuntime] = []

        def _get_global_notes() -> str:
            if runtime_box and runtime_box[0].hub is not None:
                return runtime_box[0].hub.global_baseline_notes
            return ""

        def _get_llm_client(profile: PersonProfile) -> LLMClient | None:
            if not runtime_box:
                return None
            return runtime_box[0].get_effective_llm_client(profile)

        food_repo = FoodRepository(db)
        meal_repo = MealRepository(db)
        profile_repo = ProfileRepository(db)
        preference_repo = PreferenceRepository(db)
        plan_repo = MealPlanRepository(db)
        recipe_repo = RecipeRepository(db)
        shopping_repo = ShoppingRepository(db)
        workout_repo = WorkoutRepository(db)
        preference_engine = PreferenceEngine(
            preference_repo,
            meal_repo,
            global_notes_getter=_get_global_notes,
        )
        off_provider = OpenFoodFactsProvider(session)
        usda_provider = USDAProvider(session, api_key=usda_api_key)
        resolver = FoodResolver(
            food_repo=food_repo,
            off_provider=off_provider,
            usda_provider=usda_provider,
        )
        logging_service = MealLoggingService(
            meal_repo=meal_repo,
            food_repo=food_repo,
            resolver=resolver,
            llm_client_getter=_get_llm_client,
        )
        planner_service = MealPlannerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            preference_engine=preference_engine,
            resolver=resolver,
            llm_client_getter=_get_llm_client,
            recipe_repo=recipe_repo,
        )
        rebalancer_service = MealRebalancerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            resolver=resolver,
            planner_service=planner_service,
        )
        recipe_service = RecipeService(
            recipe_repo=recipe_repo,
            food_repo=food_repo,
            resolver=resolver,
            llm_client_getter=_get_llm_client,
        )
        shopping_service = ShoppingListService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            food_repo=food_repo,
            shopping_repo=shopping_repo,
            preference_engine=preference_engine,
        )

        runtime = cls(
            hass=hass,
            db=db,
            food_repo=food_repo,
            meal_repo=meal_repo,
            profile_repo=profile_repo,
            preference_repo=preference_repo,
            plan_repo=plan_repo,
            recipe_repo=recipe_repo,
            shopping_repo=shopping_repo,
            workout_repo=workout_repo,
            preference_engine=preference_engine,
            session=session,
            off_provider=off_provider,
            usda_provider=usda_provider,
            resolver=resolver,
            logging_service=logging_service,
            planner_service=planner_service,
            rebalancer_service=rebalancer_service,
            recipe_service=recipe_service,
            shopping_service=shopping_service,
        )
        runtime_box.append(runtime)
        return runtime

    def get_effective_llm_config(self, profile: PersonProfile) -> LLMConfig:
        """Resolve per-person LLM override or fall back to Hub default."""
        person_rt = self.persons.get(profile.person_id)
        if (
            profile.llm_override_enabled
            and person_rt is not None
            and person_rt.llm_config is not None
        ):
            return person_rt.llm_config
        if self.hub is not None:
            return self.hub.llm_config
        return LLMConfig(provider=LLM_PROVIDER_NONE)

    def get_effective_llm_client(self, profile: PersonProfile) -> LLMClient | None:
        """Instantiate an async LLMClient for the given person, or None if disabled."""
        cfg = self.get_effective_llm_config(profile)
        if (cfg.provider or "").strip().lower() == LLM_PROVIDER_HA_AI_TASK:
            return HAAITaskLLMClient(self.hass, cfg, self.session)
        return create_llm_client(cfg, self.session)

    def is_llm_enabled(self, profile: PersonProfile) -> bool:
        """Return True when an active LLM provider is configured for this person."""
        cfg = self.get_effective_llm_config(profile)
        return cfg.provider not in ("", LLM_PROVIDER_NONE, "disabled")

    async def async_notify_person_updated(
        self,
        person_id: str,
        reason: str,
        *,
        refresh_coordinator: bool = True,
        non_blocking_refresh: bool = False,
    ) -> None:
        """Optionally refresh coordinator state and broadcast a live UI update event."""
        if refresh_coordinator:
            person_rt = self.persons.get(person_id)
            if person_rt is not None:
                if non_blocking_refresh:
                    self.hass.async_create_task(person_rt.coordinator.async_refresh())
                else:
                    await person_rt.coordinator.async_refresh()
        self.hass.bus.async_fire(
            EVENT_DATA_UPDATED,
            {"person_id": person_id, "reason": reason},
        )

    def update_usda_api_key(self, api_key: str | None) -> None:
        """Update the USDA provider API key in-place without rebuilding services."""
        self.usda_provider.set_api_key(api_key)
