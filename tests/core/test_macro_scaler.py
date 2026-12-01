"""Pure-Python tests for bounded algebraic macro scaling and slot allocation."""

from __future__ import annotations

import pytest

from custom_components.ha_calories_buddy.core.models import (
    EffectiveFood,
    FoodSource,
    IngredientRole,
    LabelStandard,
    Macros,
    MealSlotConfig,
    PreparationState,
    TargetMode,
)
from custom_components.ha_calories_buddy.core.physiology.targets import TargetResult
from custom_components.ha_calories_buddy.core.planner import macro_scaler
from custom_components.ha_calories_buddy.core.planner.macro_scaler import (
    ScalableIngredientInput,
    _gram_bounds,
    _per_gram_macros,
    allocate_slot_targets,
    classify_ingredient_role,
    compute_smart_slot_budget,
    scale_day_meals,
    scale_meal_ingredients,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    _SORTED_SYNONYM_ITEMS,
    default_slots_for_language,
    slot_approx_minutes,
)


def _food(
    food_id: str,
    name: str,
    category: str,
    *,
    state: PreparationState = PreparationState.RAW,
    kcal: float,
    p: float,
    c: float,
    f: float,
    fib: float = 0.0,
    sugars: float | None = None,
    yf: float = 1.0,
) -> EffectiveFood:
    return EffectiveFood(
        food_id=food_id,
        name=name,
        normalized_name=name.lower(),
        category=category,
        preparation_state=state,
        macros_per_100g=Macros(
            kcal=kcal,
            protein_g=p,
            carbs_g=c,
            fat_g=f,
            fiber_g=fib,
            sugars_g=sugars,
        ),
        label_standard=LabelStandard.EU,
        yield_factor=yf,
        source=FoodSource.SEED,
        verified=True,
        atwater_warning=False,
    )


def test_allocate_slot_targets_and_role_classification() -> None:
    """Verify slot budget split sums back to daily targets and classifies roles accurately."""
    daily = TargetResult(
        target_kcal=2400.0,
        protein_g=160.0,
        carbs_g=270.0,
        fat_g=75.0,
        fiber_g=34.0,
        mode=TargetMode.PHYSIOLOGY,
    )
    slots4 = default_slots_for_language("it")
    alloc4 = allocate_slot_targets(daily, slots4)
    assert set(alloc4.keys()) == {"Colazione", "Pranzo", "Spuntino", "Cena"}
    assert sum(m.kcal for m in alloc4.values()) == pytest.approx(2400.0, abs=0.5)
    assert sum(m.protein_g for m in alloc4.values()) == pytest.approx(160.0, abs=0.5)
    assert sum((m.fiber_g or 0.0) for m in alloc4.values()) == pytest.approx(34.0, abs=0.5)

    # Custom explicit kcal_share_pct weights
    custom = [
        MealSlotConfig(slot_id="b", name="Breakfast", kcal_share_pct=30.0),
        MealSlotConfig(slot_id="l", name="Lunch", kcal_share_pct=70.0),
    ]
    alloc_custom = allocate_slot_targets(daily, custom)
    assert alloc_custom["Breakfast"].kcal == pytest.approx(720.0, abs=0.5)
    assert alloc_custom["Lunch"].kcal == pytest.approx(1680.0, abs=0.5)
    assert allocate_slot_targets(daily, []) == {}

    chicken = _food("f_chicken", "Chicken", "poultry", kcal=110, p=23.1, c=0, f=1.9)
    rice = _food("f_rice", "Rice", "rice", kcal=352, p=8.5, c=77.7, f=0.5)
    oil = _food("f_oil", "Olive Oil", "oil", state=PreparationState.READY_TO_EAT, kcal=884, p=0, c=0, f=98.2)
    zucchini = _food("f_zuc", "Zucchini", "vegetables", kcal=17, p=1.2, c=3.1, f=0.3, fib=1.0)
    espresso = _food("f_cof", "Espresso", "beverage", state=PreparationState.READY_TO_EAT, kcal=2, p=0.1, c=0, f=0)

    assert classify_ingredient_role(chicken) == IngredientRole.PROTEIN_ANCHOR
    assert classify_ingredient_role(rice) == IngredientRole.CARB_ANCHOR
    assert classify_ingredient_role(oil) == IngredientRole.FAT_ANCHOR
    assert classify_ingredient_role(zucchini) == IngredientRole.PRODUCE_FIXED
    assert classify_ingredient_role(espresso) == IngredientRole.CONDIMENT_FIXED
    assert classify_ingredient_role(None, IngredientRole.PROTEIN_ANCHOR) == IngredientRole.PROTEIN_ANCHOR


def test_scale_meal_and_day_converge_within_five_percent() -> None:
    """Verify algebraic coordinate descent hits <= +-5% daily accuracy within culinary bounds."""
    chicken = _food("f_chicken", "Petto di pollo", "poultry", kcal=110, p=23.1, c=0.0, f=1.9)
    rice = _food("f_rice", "Riso Basmati", "rice", kcal=352, p=8.5, c=77.7, f=0.5, fib=1.4)
    oil = _food("f_oil", "Olio EVO", "oil", state=PreparationState.READY_TO_EAT, kcal=884, p=0, c=0, f=98.2)
    zucchini = _food("f_zuc", "Zucchine", "vegetables", kcal=17, p=1.2, c=3.1, f=0.3, fib=1.0)
    oats = _food("f_oats", "Fiocchi d'avena", "oats", kcal=374, p=13.5, c=58.7, f=7.0, fib=10.1)
    yogurt = _food("f_yog", "Yogurt Greco 0%", "dairy", state=PreparationState.READY_TO_EAT, kcal=57, p=10.3, c=3.6, f=0.2)
    almonds = _food("f_alm", "Mandorle", "nuts", state=PreparationState.READY_TO_EAT, kcal=579, p=21.2, c=9.5, f=49.9, fib=12.5)
    salmon = _food("f_sal", "Salmone fresco", "fish", kcal=182, p=20.0, c=0.0, f=11.3)
    bread = _food("f_bread", "Pane integrale", "bread", state=PreparationState.READY_TO_EAT, kcal=247, p=8.5, c=44.0, f=2.5, fib=6.5)

    # Single lunch meal scaling test
    lunch_target = Macros(kcal=750.0, protein_g=50.0, carbs_g=85.0, fat_g=22.0, fiber_g=10.0)
    lunch_ings = [
        ScalableIngredientInput("Riso Basmati", rice, 70.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR),
        ScalableIngredientInput("Petto di pollo", chicken, 120.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR),
        ScalableIngredientInput("Olio EVO", oil, 10.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR),
        ScalableIngredientInput("Zucchine", zucchini, 150.0, PreparationState.RAW, IngredientRole.PRODUCE_FIXED),
    ]
    scaled_lunch, lunch_tot, lunch_warn = scale_meal_ingredients(lunch_ings, lunch_target)
    assert lunch_warn is False
    assert abs(lunch_tot.kcal - lunch_target.kcal) / lunch_target.kcal <= 0.05
    assert abs(lunch_tot.protein_g - lunch_target.protein_g) / lunch_target.protein_g <= 0.10
    # Grams obey sensible bounds
    rice_g = next(i.grams for i in scaled_lunch if i.name == "Riso Basmati")
    oil_g = next(i.grams for i in scaled_lunch if i.name == "Olio EVO")
    assert 40.0 <= rice_g <= 180.0
    assert 3.0 <= oil_g <= 25.0

    # Full day multi-slot convergence test
    daily_target = TargetResult(
        target_kcal=2200.0,
        protein_g=150.0,
        carbs_g=240.0,
        fat_g=70.0,
        fiber_g=31.0,
        mode=TargetMode.PHYSIOLOGY,
    )
    slot_alloc = allocate_slot_targets(daily_target, default_slots_for_language("it"))
    day_skeletons = [
        (
            "Colazione",
            [
                ScalableIngredientInput("Avena", oats, 50.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR),
                ScalableIngredientInput("Yogurt", yogurt, 150.0, PreparationState.READY_TO_EAT, IngredientRole.PROTEIN_ANCHOR),
                ScalableIngredientInput("Mandorle", almonds, 10.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR),
            ],
            slot_alloc["Colazione"],
        ),
        ("Pranzo", lunch_ings, slot_alloc["Pranzo"]),
        (
            "Spuntino",
            [
                ScalableIngredientInput("Yogurt", yogurt, 150.0, PreparationState.READY_TO_EAT, IngredientRole.PROTEIN_ANCHOR),
                ScalableIngredientInput("Mandorle", almonds, 15.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR),
                ScalableIngredientInput("Pane", bread, 40.0, PreparationState.READY_TO_EAT, IngredientRole.CARB_ANCHOR),
            ],
            slot_alloc["Spuntino"],
        ),
        (
            "Cena",
            [
                ScalableIngredientInput("Salmone", salmon, 150.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR),
                ScalableIngredientInput("Pane", bread, 70.0, PreparationState.READY_TO_EAT, IngredientRole.CARB_ANCHOR),
                ScalableIngredientInput("Olio EVO", oil, 10.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR),
                ScalableIngredientInput("Zucchine", zucchini, 180.0, PreparationState.RAW, IngredientRole.PRODUCE_FIXED),
            ],
            slot_alloc["Cena"],
        ),
    ]
    day_target_macros = Macros(
        kcal=daily_target.target_kcal,
        protein_g=daily_target.protein_g,
        carbs_g=daily_target.carbs_g,
        fat_g=daily_target.fat_g,
        fiber_g=daily_target.fiber_g,
    )
    _, day_tot, day_warn = scale_day_meals(day_skeletons, day_target_macros)
    assert day_warn is False
    assert abs(day_tot.kcal - day_target_macros.kcal) / day_target_macros.kcal <= 0.05
    assert abs(day_tot.protein_g - day_target_macros.protein_g) / day_target_macros.protein_g <= 0.08

    # Impossible bounds produce macro_fit_warning=True rather than fabricating impossible portions
    _, _, impossible_warn = scale_meal_ingredients(
        [ScalableIngredientInput("Zucchine", zucchini, 100.0, PreparationState.RAW, IngredientRole.PRODUCE_FIXED)],
        Macros(kcal=2500.0, protein_g=180.0, carbs_g=250.0, fat_g=80.0),
    )
    assert impossible_warn is True
    assert scale_meal_ingredients([], lunch_target)[2] is True
    assert scale_day_meals([], day_target_macros)[2] is True


def test_compute_smart_slot_budget_and_main_meal_bounds() -> None:
    """Verify remaining-aware budgets, raw carb lower-bound guard, and course propagation."""
    daily = TargetResult(
        target_kcal=2200.0,
        protein_g=160.0,
        carbs_g=240.0,
        fat_g=67.0,
        fiber_g=31.0,
        mode=TargetMode.PHYSIOLOGY,
    )
    slots = default_slots_for_language("it")
    zero = Macros(kcal=0.0, protein_g=0.0, carbs_g=0.0, fat_g=0.0, fiber_g=0.0)

    # 1. Auto on empty day falls back to standard slot target
    b_empty, mode_empty = compute_smart_slot_budget(
        daily, slots, "Cena", zero, set(), budget_mode="auto"
    )
    assert mode_empty == "slot_standard"
    assert b_empty.kcal == pytest.approx(660.0, abs=1.0)

    # 2. Auto on last remaining slot (Cena after Colazione/Pranzo/Spuntino eaten) uses 100% remaining
    eaten_day = Macros(kcal=1002.0, protein_g=52.0, carbs_g=120.0, fat_g=19.0, fiber_g=15.0)
    b_cena, mode_cena = compute_smart_slot_budget(
        daily,
        slots,
        "Cena",
        eaten_day,
        {"Colazione", "Pranzo", "Spuntino"},
        budget_mode="auto",
    )
    assert mode_cena == "remaining_last_slot"
    assert b_cena.kcal == pytest.approx(1198.0, abs=1.0)
    assert b_cena.protein_g == pytest.approx(108.0, abs=1.0)

    # 3. Auto at Pranzo shares remaining across Pranzo + Spuntino + Cena proportionally
    consumed_bk = Macros(kcal=440.0, protein_g=25.0, carbs_g=55.0, fat_g=12.0, fiber_g=6.0)
    b_pranzo, mode_pranzo = compute_smart_slot_budget(
        daily, slots, "Pranzo", consumed_bk, {"Colazione"}, budget_mode="auto"
    )
    assert mode_pranzo == "remaining_shared"
    assert 600.0 <= b_pranzo.kcal <= 1050.0

    # 4. Over-budget day falls back to bounded light budget
    over = Macros(kcal=2300.0, protein_g=170.0, carbs_g=250.0, fat_g=75.0, fiber_g=32.0)
    b_over, mode_over = compute_smart_slot_budget(
        daily, slots, "Cena", over, {"Colazione", "Pranzo"}, budget_mode="auto"
    )
    assert mode_over == "over_budget_light"
    assert b_over.kcal == 180.0

    # 5. Explicit 'remaining' and 'slot' modes
    b_rem_full, mode_rem = compute_smart_slot_budget(
        daily, slots, "Pranzo", consumed_bk, {"Colazione"}, budget_mode="remaining"
    )
    assert mode_rem == "remaining_full"
    assert b_rem_full.kcal == pytest.approx(1760.0, abs=1.0)

    b_slot, mode_slot = compute_smart_slot_budget(
        daily, slots, "Cena", eaten_day, {"Pranzo"}, budget_mode="slot"
    )
    assert mode_slot == "slot_standard"
    assert b_slot.kcal == pytest.approx(660.0, abs=1.0)

    # 6. Main-meal raw pasta guard: cannot collapse below 45g even if target favors lower carbs,
    #    and course labels are preserved verbatim on PlannedIngredient
    pasta = _food("f_pasta", "Pasta di Semola", "pasta", kcal=357, p=12.5, c=72.0, f=1.5, yf=2.2)
    chicken = _food("f_chicken", "Petto di pollo", "poultry", kcal=110, p=23.1, c=0.0, f=1.9)
    oil = _food("f_oil", "Olio EVO", "oil", state=PreparationState.READY_TO_EAT, kcal=884, p=0, c=0, f=98.2)
    low_carb_dinner = Macros(kcal=520.0, protein_g=60.0, carbs_g=20.0, fat_g=20.0, fiber_g=4.0)
    scaled_ings, _, _ = scale_meal_ingredients(
        [
            ScalableIngredientInput("Pasta di Semola", pasta, 70.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR, course="Primo"),
            ScalableIngredientInput("Petto di pollo", chicken, 150.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR, course="Secondo"),
            ScalableIngredientInput("Olio EVO", oil, 10.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR, course="Contorno"),
        ],
        low_carb_dinner,
    )
    pasta_out = next(i for i in scaled_ings if i.name == "Pasta di Semola")
    chicken_out = next(i for i in scaled_ings if i.name == "Petto di pollo")
    assert pasta_out.grams >= 45.0
    assert chicken_out.grams >= 90.0
    assert pasta_out.course == "Primo"
    assert chicken_out.course == "Secondo"


def test_semantic_six_slot_allocation_and_slot_times() -> None:
    """Verify 6-slot Italian profiles allocate larger main-meal budgets and distinct times."""
    slots6 = [
        MealSlotConfig(slot_id="col", name="Colazione"),
        MealSlotConfig(slot_id="sp_m", name="Spuntino"),
        MealSlotConfig(slot_id="pr", name="Pranzo"),
        MealSlotConfig(slot_id="mer", name="Merenda"),
        MealSlotConfig(slot_id="cen", name="Cena"),
        MealSlotConfig(slot_id="sp_s", name="Spuntino Serale"),
    ]
    mins = [slot_approx_minutes(s, all_slots=slots6) for s in slots6]
    assert mins == [8 * 60, 10 * 60 + 30, 13 * 60, 16 * 60 + 30, 20 * 60, 22 * 60]

    daily = TargetResult(
        target_kcal=2160.0,
        protein_g=155.0,
        carbs_g=240.0,
        fat_g=64.0,
        fiber_g=30.0,
        mode=TargetMode.PHYSIOLOGY,
    )
    alloc = allocate_slot_targets(daily, slots6)
    assert alloc["Pranzo"].kcal >= 600.0
    assert alloc["Cena"].kcal >= 550.0
    for snack_name in ("Spuntino", "Merenda", "Spuntino Serale"):
        assert alloc[snack_name].kcal < 250.0
        assert alloc[snack_name].protein_g < 16.0

    assert sum(m.kcal for m in alloc.values()) == pytest.approx(2160.0, abs=0.5)
    assert sum(m.protein_g for m in alloc.values()) == pytest.approx(155.0, abs=0.5)
    assert sum(m.carbs_g for m in alloc.values()) == pytest.approx(240.0, abs=0.5)
    assert sum(m.fat_g for m in alloc.values()) == pytest.approx(64.0, abs=0.5)
    assert sum((m.fiber_g or 0.0) for m in alloc.values()) == pytest.approx(30.0, abs=0.5)


def test_oversized_proposed_grams_enforce_lo_le_hi_and_ceilings() -> None:
    """Verify oversized LLM weights never produce lo > hi and always respect culinary ceilings."""
    pasta = _food("f_pasta", "Pasta di Semola", "pasta", kcal=357, p=12.5, c=72.0, f=1.5, yf=2.2)
    zucchini = _food("f_zuc", "Zucchine", "vegetables", kcal=17, p=1.2, c=3.1, f=0.3, fib=1.0)
    chicken = _food("f_chicken", "Petto di pollo", "poultry", kcal=110, p=23.1, c=0.0, f=1.9)
    tofu = _food("f_tofu", "Tofu", "legumes", state=PreparationState.READY_TO_EAT, kcal=120, p=14.0, c=2.0, f=6.0)
    oil = _food("f_oil", "Olio EVO", "oil", state=PreparationState.READY_TO_EAT, kcal=884, p=0, c=0, f=98.2)
    almonds = _food("f_alm", "Mandorle", "nuts", state=PreparationState.READY_TO_EAT, kcal=579, p=21.2, c=9.5, f=49.9)
    bread = _food("f_bread", "Pane integrale", "bread", state=PreparationState.READY_TO_EAT, kcal=247, p=8.5, c=44.0, f=2.5)
    soy_sauce = _food("f_soy", "Soy Sauce", "beverage", state=PreparationState.READY_TO_EAT, kcal=15, p=2.0, c=1.5, f=0.0)

    main_target = Macros(kcal=700.0, protein_g=48.0, carbs_g=80.0, fat_g=20.0, fiber_g=10.0)
    light_target = Macros(kcal=320.0, protein_g=20.0, carbs_g=35.0, fat_g=10.0, fiber_g=5.0)

    oversized_cases = [
        (ScalableIngredientInput("Pasta", pasta, 350.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR), main_target, 180.0),
        (ScalableIngredientInput("Pasta", pasta, 450.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR), light_target, 180.0),
        (ScalableIngredientInput("Pane", bread, 950.0, PreparationState.READY_TO_EAT, IngredientRole.CARB_ANCHOR), main_target, 400.0),
        (ScalableIngredientInput("Zucchine", zucchini, 600.0, PreparationState.RAW, IngredientRole.PRODUCE_FIXED), main_target, 400.0),
        (ScalableIngredientInput("Pollo", chicken, 700.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR), main_target, 360.0),
        (ScalableIngredientInput("Pollo", chicken, 700.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR), light_target, 320.0),
        (ScalableIngredientInput("Tofu", tofu, 800.0, PreparationState.READY_TO_EAT, IngredientRole.PROTEIN_ANCHOR), main_target, 350.0),
        (ScalableIngredientInput("Olio EVO", oil, 100.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR), main_target, 25.0),
        (ScalableIngredientInput("Mandorle", almonds, 200.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR), main_target, 60.0),
        (ScalableIngredientInput("Soy Sauce", soy_sauce, 20.0, PreparationState.READY_TO_EAT, IngredientRole.CONDIMENT_FIXED), main_target, 24.0),
    ]
    for item, tgt, ceiling in oversized_cases:
        lo, hi = _gram_bounds(item, target=tgt)
        assert lo <= hi, (item.name, lo, hi)
        assert hi <= ceiling, (item.name, hi, ceiling)

    # Full meal scaling with wildly oversized inputs clamps within culinary ceilings cleanly
    scaled, _, _ = scale_meal_ingredients(
        [
            ScalableIngredientInput("Pasta", pasta, 350.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR),
            ScalableIngredientInput("Zucchine", zucchini, 600.0, PreparationState.RAW, IngredientRole.PRODUCE_FIXED),
            ScalableIngredientInput("Pollo", chicken, 700.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR),
            ScalableIngredientInput("Olio EVO", oil, 100.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR),
        ],
        main_target,
    )
    grams_by_name = {item.name: item.grams for item in scaled}
    assert grams_by_name["Pasta"] <= 180.0
    assert grams_by_name["Zucchine"] <= 400.0
    assert grams_by_name["Pollo"] <= 360.0
    assert grams_by_name["Olio EVO"] <= 25.0


def test_o1_coordinate_descent_tight_convergence_and_cleanup() -> None:
    """Verify O(1) incremental coordinate descent achieves tight macro fit and dead helper is gone."""
    assert not hasattr(macro_scaler, "_macros_loss")

    # Verify slot_resolver module-level synonym table is pre-sorted descending by alias length
    lengths = [len(alias) for alias, _ in _SORTED_SYNONYM_ITEMS]
    assert lengths == sorted(lengths, reverse=True)

    chicken = _food("f_chicken", "Chicken", "poultry", kcal=110, p=23.1, c=0.0, f=1.9)
    rice = _food("f_rice", "Basmati Rice", "rice", kcal=352, p=8.5, c=77.7, f=0.5, fib=1.4)
    oil = _food("f_oil", "Olive Oil", "oil", state=PreparationState.READY_TO_EAT, kcal=884, p=0.0, c=0.0, f=98.2)
    broccoli = _food("f_broc", "Broccoli", "vegetables", kcal=34, p=2.8, c=6.6, f=0.4, fib=2.6)

    target = Macros(kcal=680.0, protein_g=52.0, carbs_g=78.0, fat_g=18.0, fiber_g=8.0)
    scaled, total, warn = scale_meal_ingredients(
        [
            ScalableIngredientInput("Chicken", chicken, 100.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR),
            ScalableIngredientInput("Basmati Rice", rice, 60.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR),
            ScalableIngredientInput("Olive Oil", oil, 5.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR),
            ScalableIngredientInput("Broccoli", broccoli, 150.0, PreparationState.RAW, IngredientRole.PRODUCE_FIXED),
        ],
        target,
    )
    assert warn is False
    assert abs(total.kcal - target.kcal) / target.kcal <= 0.03
    assert abs(total.protein_g - target.protein_g) / target.protein_g <= 0.05
    assert abs(total.carbs_g - target.carbs_g) / target.carbs_g <= 0.06
    assert abs(total.fat_g - target.fat_g) / target.fat_g <= 0.08
    # Returned total matches sum of individual planned ingredient macros
    assert total.kcal == pytest.approx(sum(i.macros.kcal for i in scaled), abs=0.2)
    assert total.protein_g == pytest.approx(sum(i.macros.protein_g for i in scaled), abs=0.2)


def test_base_grams_anchoring_and_sugars_propagation() -> None:
    """Verify base_grams anchors bounds without drift and sugars_g propagates accurately."""
    chicken = _food("f_chicken", "Chicken", "poultry", kcal=110, p=23.1, c=0.0, f=1.9, sugars=0.0)
    oats = _food("f_oats", "Oats", "oats", kcal=374, p=13.5, c=58.7, f=7.0, fib=10.1, sugars=1.2)
    banana = _food(
        "f_banana",
        "Banana",
        "fruit",
        state=PreparationState.READY_TO_EAT,
        kcal=89,
        p=1.1,
        c=22.8,
        f=0.3,
        fib=2.6,
        sugars=12.2,
    )
    untracked_oil = _food(
        "f_oil",
        "Olive Oil",
        "oil",
        state=PreparationState.READY_TO_EAT,
        kcal=884,
        p=0.0,
        c=0.0,
        f=98.2,
        sugars=None,
    )

    # 1. _gram_bounds anchors to base_grams rather than shrunken proposed_grams
    target_high = Macros(kcal=700.0, protein_g=50.0, carbs_g=80.0, fat_g=20.0, fiber_g=10.0)
    anchored = ScalableIngredientInput(
        "Chicken",
        chicken,
        proposed_grams=95.0,
        preparation_state=PreparationState.RAW,
        role=IngredientRole.PROTEIN_ANCHOR,
        base_grams=200.0,
    )
    direct = ScalableIngredientInput(
        "Chicken",
        chicken,
        proposed_grams=200.0,
        preparation_state=PreparationState.RAW,
        role=IngredientRole.PROTEIN_ANCHOR,
    )
    assert _gram_bounds(anchored, target=target_high) == _gram_bounds(direct, target=target_high)

    # 2. _per_gram_macros propagates sugars_g (None when untracked or food missing)
    banana_pg = _per_gram_macros(
        ScalableIngredientInput("Banana", banana, 120.0, PreparationState.READY_TO_EAT, IngredientRole.PRODUCE_FIXED)
    )
    assert banana_pg.sugars_g == pytest.approx(0.122, abs=1e-6)
    oil_pg = _per_gram_macros(
        ScalableIngredientInput("Olive Oil", untracked_oil, 10.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR)
    )
    assert oil_pg.sugars_g is None
    missing_pg = _per_gram_macros(
        ScalableIngredientInput("Mystery", None, 50.0, PreparationState.READY_TO_EAT, IngredientRole.PRODUCE_FIXED)
    )
    assert missing_pg.sugars_g is None

    # 3. Initial scaling captures base_grams == rounded grams and propagates sugars_g
    initial_target = Macros(kcal=620.0, protein_g=45.0, carbs_g=75.0, fat_g=16.0, fiber_g=9.0)
    initial_inputs = [
        ScalableIngredientInput("Chicken", chicken, 140.0, PreparationState.RAW, IngredientRole.PROTEIN_ANCHOR),
        ScalableIngredientInput("Oats", oats, 75.0, PreparationState.RAW, IngredientRole.CARB_ANCHOR),
        ScalableIngredientInput("Banana", banana, 120.0, PreparationState.READY_TO_EAT, IngredientRole.PRODUCE_FIXED),
        ScalableIngredientInput("Olive Oil", untracked_oil, 10.0, PreparationState.READY_TO_EAT, IngredientRole.FAT_ANCHOR),
    ]
    scaled_init, tot_init, warn_init = scale_meal_ingredients(initial_inputs, initial_target)
    assert warn_init is False
    for ing in scaled_init:
        assert ing.base_grams == ing.grams
    banana_out = next(i for i in scaled_init if i.name == "Banana")
    chicken_out = next(i for i in scaled_init if i.name == "Chicken")
    oil_out = next(i for i in scaled_init if i.name == "Olive Oil")
    assert banana_out.macros.sugars_g == pytest.approx(round(banana_out.grams * 12.2 / 100.0, 1), abs=0.1)
    assert chicken_out.macros.sugars_g == 0.0
    assert oil_out.macros.sugars_g is None
    expected_sugars = round(
        sum(i.macros.sugars_g for i in scaled_init if i.macros.sugars_g is not None), 1
    )
    assert tot_init.sugars_g == pytest.approx(expected_sugars, abs=0.1)

    # 4. Repeated scale-down then scale-back-up using preserved base_grams restores exact grams
    low_target = Macros(kcal=420.0, protein_g=32.0, carbs_g=50.0, fat_g=10.0, fiber_g=6.0)
    food_by_name = {
        "Chicken": chicken,
        "Oats": oats,
        "Banana": banana,
        "Olive Oil": untracked_oil,
    }
    down_inputs = [
        ScalableIngredientInput(
            ing.name,
            food_by_name[ing.name],
            ing.base_grams or ing.grams,
            ing.preparation_state,
            ing.role,
            base_grams=ing.base_grams,
        )
        for ing in scaled_init
    ]
    scaled_down, tot_down, _ = scale_meal_ingredients(down_inputs, low_target)
    assert tot_down.kcal < tot_init.kcal
    for orig, shrunk in zip(scaled_init, scaled_down, strict=True):
        assert shrunk.base_grams == orig.base_grams

    up_inputs = [
        ScalableIngredientInput(
            ing.name,
            food_by_name[ing.name],
            ing.base_grams or ing.grams,
            ing.preparation_state,
            ing.role,
            base_grams=ing.base_grams,
        )
        for ing in scaled_down
    ]
    scaled_up, tot_up, _ = scale_meal_ingredients(up_inputs, initial_target)
    assert [i.grams for i in scaled_up] == [i.grams for i in scaled_init]
    assert [i.base_grams for i in scaled_up] == [i.base_grams for i in scaled_init]
    assert tot_up.kcal == tot_init.kcal
    assert tot_up.sugars_g == tot_init.sugars_g

    # 5. scale_day_meals sums sugars_g across slots and leaves all-untracked meals as None
    _, day_tot_tracked, _ = scale_day_meals(
        [("Meal", initial_inputs, initial_target)],
        initial_target,
    )
    assert day_tot_tracked.sugars_g is not None and day_tot_tracked.sugars_g > 0.0

    _, day_tot_untracked, _ = scale_day_meals(
        [
            (
                "OilOnly",
                [
                    ScalableIngredientInput(
                        "Olive Oil",
                        untracked_oil,
                        15.0,
                        PreparationState.READY_TO_EAT,
                        IngredientRole.FAT_ANCHOR,
                    )
                ],
                Macros(kcal=150.0, protein_g=0.0, carbs_g=0.0, fat_g=16.0, fiber_g=0.0),
            )
        ],
        Macros(kcal=150.0, protein_g=0.0, carbs_g=0.0, fat_g=16.0, fiber_g=0.0),
    )
    assert day_tot_untracked.sugars_g is None
