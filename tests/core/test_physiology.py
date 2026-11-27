"""Unit tests for BMR, static/wearable TDEE, macro targets, and safety guardrails."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from custom_components.ha_calories_buddy.core.models import (
    ActivityLevel,
    AdaptiveState,
    BiometricSnapshot,
    GoalType,
    Macros,
    ManualMacroTarget,
    PersonProfile,
    Sex,
    TargetMode,
    TDEEEngineType,
)
from custom_components.ha_calories_buddy.core.physiology.bmr import calculate_bmr
from custom_components.ha_calories_buddy.core.physiology.targets import (
    TargetResult,
    calculate_daily_targets,
)
from custom_components.ha_calories_buddy.core.physiology.tdee import (
    calculate_adaptive_tdee,
    calculate_static_tdee,
    calculate_wearable_dynamic_tdee,
    update_ema,
)
from custom_components.ha_calories_buddy.core.physiology.trends import (
    build_trends_summary,
)


def test_bmr_katch_mcardle_vs_mifflin() -> None:
    """Verify Katch-McArdle when BF% known and Mifflin-St Jeor fallback otherwise."""
    bmr_km, formula_km = calculate_bmr(
        weight_kg=80.0, height_cm=180.0, age_years=32, sex=Sex.MALE, body_fat_pct=15.0
    )
    # LBM = 68 kg -> 370 + 21.6 * 68 = 1838.8
    assert formula_km == "katch_mcardle"
    assert bmr_km == pytest.approx(1838.8)

    bmr_msj, formula_msj = calculate_bmr(
        weight_kg=80.0, height_cm=180.0, age_years=32, sex=Sex.MALE, body_fat_pct=None
    )
    # 10*80 + 6.25*180 - 5*32 + 5 = 800 + 1125 - 160 + 5 = 1770
    assert formula_msj == "mifflin_st_jeor"
    assert bmr_msj == pytest.approx(1770.0)


def test_wearable_dynamic_tdee_avoids_morning_bug_and_double_counting() -> None:
    """Verify 7-day baseline protects 09:00 morning budget and adds only excess workout burn."""
    today = date(2026, 11, 25)
    snapshots = [
        BiometricSnapshot(
            snapshot_id=f"s_{i}",
            person_id="p1",
            snap_date=today - timedelta(days=i),
            active_kcal=500.0,
            total_kcal=2300.0,
        )
        for i in range(1, 6)
    ]

    # At 09:00 AM Garmin reports only 150 active kcal -> budget uses 7-day baseline (2300), NOT 1950!
    morning = calculate_wearable_dynamic_tdee(
        bmr_kcal=1800.0,
        bmr_formula="mifflin_st_jeor",
        activity_level=ActivityLevel.MODERATE,
        past_snapshots=snapshots,
        today_active_kcal=150.0,
        today_total_kcal=900.0,
        correction_factor=1.0,
    )
    assert morning.fallback_to_static is False
    assert morning.wearable_baseline_kcal == pytest.approx(2300.0)
    assert morning.intraday_delta_kcal == 0.0
    assert morning.tdee_kcal == pytest.approx(2300.0)

    # Heavy workout day: 900 active kcal (+400 above 500 baseline), correction 0.9 -> +360
    workout = calculate_wearable_dynamic_tdee(
        bmr_kcal=1800.0,
        bmr_formula="mifflin_st_jeor",
        activity_level=ActivityLevel.MODERATE,
        past_snapshots=snapshots,
        today_active_kcal=900.0,
        correction_factor=0.9,
    )
    assert workout.wearable_baseline_kcal == pytest.approx(2070.0)
    assert workout.intraday_delta_kcal == pytest.approx(360.0)
    assert workout.tdee_kcal == pytest.approx(2430.0)

    # Fewer than 3 completed past snapshots -> falls back gracefully to static prior
    sparse = calculate_wearable_dynamic_tdee(
        bmr_kcal=1800.0,
        bmr_formula="mifflin_st_jeor",
        activity_level=ActivityLevel.MODERATE,
        past_snapshots=snapshots[:2],
        today_active_kcal=100.0,
    )
    assert sparse.fallback_to_static is True
    assert sparse.tdee_kcal == pytest.approx(1800.0 * 1.55)


def test_physiology_targets_lbm_and_safety_warnings() -> None:
    """Verify high-BF LBM protein anchoring, fat floor, and extreme deficit warnings."""
    tdee = calculate_static_tdee(1750.0, "mifflin_st_jeor", ActivityLevel.LIGHT)
    # 1750 * 1.375 = 2406.3
    profile = PersonProfile(
        person_id="p1",
        config_entry_id="e1",
        display_name="Alex",
        sex=Sex.MALE,
        initial_weight_kg=105.0,
        body_fat_pct=34.0,
        target_mode=TargetMode.PHYSIOLOGY,
        goal_type=GoalType.LOSE_WEIGHT,
        weekly_rate_kg=-0.8,  # -880 kcal/day -> >25% deficit warning
        tdee_engine=TDEEEngineType.STATIC,
    )
    res = calculate_daily_targets(profile, weight_kg=105.0, body_fat_pct=34.0, tdee_result=tdee)
    assert "excessive_deficit" in res.safety_warnings
    # LBM = 105 * 0.66 = 69.3 kg -> 2.2 * 69.3 = 152.5g protein (not 210g!)
    assert res.protein_g == pytest.approx(152.5, abs=0.5)
    assert res.fat_g >= 0.65 * 105.0 - 0.1
    assert res.carbs_g >= 0.0


def test_manual_targets_with_training_override() -> None:
    """Verify Manual / Nutritionist mode supports rest vs training day targets."""
    tdee = calculate_static_tdee(1700.0, "mifflin_st_jeor", ActivityLevel.MODERATE)
    profile = PersonProfile(
        person_id="p2",
        config_entry_id="e2",
        display_name="Giulia",
        sex=Sex.FEMALE,
        target_mode=TargetMode.MANUAL,
        manual_targets=ManualMacroTarget(
            kcal=1800.0,
            protein_g=130.0,
            carbs_g=180.0,
            fat_g=60.0,
            training_kcal=2100.0,
            training_carbs_g=250.0,
        ),
    )
    rest = calculate_daily_targets(profile, 60.0, None, tdee, is_training_day=False)
    train = calculate_daily_targets(profile, 60.0, None, tdee, is_training_day=True)

    assert rest.target_kcal == 1800.0
    assert rest.carbs_g == 180.0
    assert train.target_kcal == 2100.0
    assert train.carbs_g == 250.0
    assert train.protein_g == 130.0


def test_adaptive_tdee_span_guard_requires_at_least_seven_days() -> None:
    """Verify 4 weigh-ins spanning < 7 days stay in bootstrapping fallback instead of clamping."""
    today = date(2026, 11, 26)
    # 20 days of intake (window_days=20, adherence=100%), but 4 weigh-ins span only 3 days!
    intake = {today - timedelta(days=i): 2100.0 for i in range(1, 21)}
    clustered_snaps = [
        BiometricSnapshot(
            snapshot_id=f"c_{i}",
            person_id="p1",
            snap_date=today - timedelta(days=i),
            weight_kg=80.0 - 0.1 * (4 - i),
            active_kcal=500.0,
            total_kcal=2450.0,
        )
        for i in range(1, 5)  # span = 3 days (< 7)
    ]

    res = calculate_adaptive_tdee(
        bmr_kcal=1800.0,
        bmr_formula="mifflin_st_jeor",
        activity_level=ActivityLevel.MODERATE,
        past_snapshots=clustered_snaps,
        daily_intake_by_date=intake,
        today=today,
    )
    assert res.adaptive_confidence == "bootstrapping"
    assert res.fallback_engine == "wearable_dynamic"
    assert res.adaptive_tdee_kcal is None
    assert res.tdee_kcal == pytest.approx(2450.0)

    # Expanding weigh-ins to span 7 days allows adaptive calibration to engage
    spanned_snaps = [
        BiometricSnapshot(
            snapshot_id=f"sp_{offset}",
            person_id="p1",
            snap_date=today - timedelta(days=offset),
            weight_kg=80.0,
            weight_ema_kg=80.0,
            active_kcal=500.0,
            total_kcal=2450.0,
        )
        for offset in (8, 5, 3, 1)  # span = 7 days
    ]
    res_ok = calculate_adaptive_tdee(
        bmr_kcal=1800.0,
        bmr_formula="mifflin_st_jeor",
        activity_level=ActivityLevel.MODERATE,
        past_snapshots=spanned_snaps,
        daily_intake_by_date=intake,
        today=today,
    )
    assert res_ok.fallback_engine is None
    assert res_ok.adaptive_confidence == "medium"
    assert res_ok.adaptive_tdee_kcal is not None


def test_adaptive_tdee_preserves_partial_ema_continuity() -> None:
    """Verify a single missing weight_ema_kg or body_fat_ema_pct preserves prior stored EMAs."""
    today = date(2026, 11, 26)
    intake = {today - timedelta(days=i): 2000.0 for i in range(1, 16)}

    # Earlier snapshots carry stored weight_ema_kg reflecting prior history (84.0 -> 82.0),
    # while raw weight_kg is flat at 80.0 and ONLY the final snapshot has weight_ema_kg=None.
    snaps = [
        BiometricSnapshot(
            snapshot_id="e1",
            person_id="p1",
            snap_date=today - timedelta(days=15),
            weight_kg=80.0,
            weight_ema_kg=84.0,
        ),
        BiometricSnapshot(
            snapshot_id="e2",
            person_id="p1",
            snap_date=today - timedelta(days=10),
            weight_kg=80.0,
            weight_ema_kg=83.0,
        ),
        BiometricSnapshot(
            snapshot_id="e3",
            person_id="p1",
            snap_date=today - timedelta(days=5),
            weight_kg=80.0,
            weight_ema_kg=82.0,
        ),
        BiometricSnapshot(
            snapshot_id="e4",
            person_id="p1",
            snap_date=today - timedelta(days=1),
            weight_kg=80.0,
            weight_ema_kg=None,  # Missing EMA -> should continue from 82.0, NOT discard 84.0!
        ),
    ]
    # Expected: w_start=84.0, w_end=update_ema(82.0, 80.0, 0.12)=81.76, span=14
    expected_w_end = update_ema(82.0, 80.0, alpha=0.12)
    expected_raw_tdee = 2000.0 - ((expected_w_end - 84.0) * 7700.0 / 14.0)
    # Anchor = static prior = 1800 * 1.55 = 2790.0; elapsed=7 -> max_step=75.0
    anchor = 1800.0 * 1.55
    expected_delta = max(-75.0, min(75.0, (expected_raw_tdee - anchor) * 0.40))
    expected_tdee = round(anchor + expected_delta, 1)

    res = calculate_adaptive_tdee(
        bmr_kcal=1800.0,
        bmr_formula="mifflin_st_jeor",
        activity_level=ActivityLevel.MODERATE,
        past_snapshots=snaps,
        daily_intake_by_date=intake,
        today=today,
    )
    assert res.adaptive_tdee_kcal == pytest.approx(expected_tdee, abs=0.2)
    # If stored EMAs had been discarded, delta_w would be 0 and calibrated TDEE would drop below 2790
    assert res.adaptive_tdee_kcal is not None and res.adaptive_tdee_kcal > anchor


def test_adaptive_tdee_two_compartment_date_and_intake_alignment() -> None:
    """Verify two-compartment model aligns weights/span to bf_snaps and intake to weigh-in window."""
    today = date(2026, 11, 26)
    # Weigh-ins span 20 days (-21..-1): weight_ema drops 80.0 -> 78.5 (-21..-11), then 78.5 -> 78.0 (-11..-1).
    # Body-fat readings only exist over the final 10-day span (-11..-1): BF drops 20.0% -> 19.0%.
    snaps = [
        BiometricSnapshot(
            snapshot_id="w_start",
            person_id="p1",
            snap_date=today - timedelta(days=21),
            weight_kg=80.0,
            weight_ema_kg=80.0,
        ),
        BiometricSnapshot(
            snapshot_id="w_mid",
            person_id="p1",
            snap_date=today - timedelta(days=16),
            weight_kg=79.2,
            weight_ema_kg=79.2,
        ),
        BiometricSnapshot(
            snapshot_id="bf_1",
            person_id="p1",
            snap_date=today - timedelta(days=11),
            weight_kg=78.5,
            weight_ema_kg=78.5,
            body_fat_pct=20.0,
            body_fat_ema_pct=20.0,
        ),
        BiometricSnapshot(
            snapshot_id="bf_2",
            person_id="p1",
            snap_date=today - timedelta(days=8),
            weight_kg=78.3,
            weight_ema_kg=78.3,
            body_fat_pct=19.6,
            body_fat_ema_pct=19.6,
        ),
        BiometricSnapshot(
            snapshot_id="bf_3",
            person_id="p1",
            snap_date=today - timedelta(days=4),
            weight_kg=78.1,
            weight_ema_kg=78.1,
            body_fat_pct=19.3,
            body_fat_ema_pct=19.3,
        ),
        BiometricSnapshot(
            snapshot_id="bf_4",
            person_id="p1",
            snap_date=today - timedelta(days=1),
            weight_kg=78.0,
            weight_ema_kg=78.0,
            body_fat_pct=19.0,
            body_fat_ema_pct=19.0,
        ),
    ]
    # Add high intake days BEFORE weigh_snaps[0] (-28..-22) to verify intake window alignment ignores them!
    intake: dict[date, float] = {}
    for days_ago in range(28, 21, -1):
        intake[today - timedelta(days=days_ago)] = 3600.0
    for days_ago in range(21, 0, -1):
        intake[today - timedelta(days=days_ago)] = 2100.0

    prev_state = AdaptiveState(
        person_id="p1",
        last_calibrated_date=today - timedelta(days=14),  # max_step = 150.0
        adaptive_tdee_kcal=2600.0,
        wearable_multiplier=1.0,
        confidence="medium",
    )
    res = calculate_adaptive_tdee(
        bmr_kcal=1800.0,
        bmr_formula="mifflin_st_jeor",
        activity_level=ActivityLevel.MODERATE,
        past_snapshots=snaps,
        daily_intake_by_date=intake,
        prev_adaptive_state=prev_state,
        today=today,
    )
    assert res.two_compartment_used is True

    # Expected using bf_snaps aligned weights (78.5 -> 78.0) and bf_span_days=10, avg_intake=2100.0
    fm_start = 78.5 * 0.20
    lm_start = 78.5 - fm_start
    fm_end = 78.0 * 0.19
    lm_end = 78.0 - fm_end
    stored_per_day = ((fm_end - fm_start) * 9400.0 + (lm_end - lm_start) * 1800.0) / 10.0
    raw_tdee = 2100.0 - stored_per_day
    expected_cal = round(2600.0 + max(-150.0, min(150.0, (raw_tdee - 2600.0) * 0.40)), 1)
    assert res.adaptive_tdee_kcal == pytest.approx(expected_cal, abs=0.2)


def test_trends_seeds_fallback_ema_from_pre_window_snapshots() -> None:
    """Verify trends.py seeds running weight & BF EMAs chronologically from pre-window history."""
    today = date(2026, 11, 26)
    profile = PersonProfile(
        person_id="p_trend",
        config_entry_id="ce_trend",
        display_name="Nico",
        sex=Sex.MALE,
        initial_weight_kg=82.0,
        goal_type=GoalType.LOSE_WEIGHT,
        weekly_rate_kg=-0.4,
    )
    # 7-day window is [today - 6, today]; provide pre-window snapshots before start_date
    snapshots = [
        BiometricSnapshot(
            snapshot_id="pre_1",
            person_id="p_trend",
            snap_date=today - timedelta(days=12),
            weight_kg=84.0,
            weight_ema_kg=84.0,
            body_fat_pct=21.0,
            body_fat_ema_pct=21.0,
        ),
        BiometricSnapshot(
            snapshot_id="pre_2",
            person_id="p_trend",
            snap_date=today - timedelta(days=9),
            weight_kg=82.0,
            weight_ema_kg=None,  # Computes from pre_1 EMA 84.0 -> 83.76
            body_fat_pct=20.0,
            body_fat_ema_pct=None,  # Computes from pre_1 EMA 21.0 -> 20.9
        ),
        BiometricSnapshot(
            snapshot_id="in_1",
            person_id="p_trend",
            snap_date=today - timedelta(days=6),
            weight_kg=80.0,
            weight_ema_kg=None,  # Must continue from pre_2 EMA, NOT reset to 80.0!
            body_fat_pct=19.0,
            body_fat_ema_pct=None,
        ),
        BiometricSnapshot(
            snapshot_id="in_2",
            person_id="p_trend",
            snap_date=today,
            weight_kg=79.5,
            weight_ema_kg=None,
            body_fat_pct=18.8,
            body_fat_ema_pct=None,
        ),
    ]
    tdee = calculate_static_tdee(1800.0, "mifflin_st_jeor", ActivityLevel.MODERATE)
    targets = TargetResult(
        target_kcal=2200.0,
        protein_g=160.0,
        carbs_g=240.0,
        fat_g=67.0,
        fiber_g=31.0,
        mode=TargetMode.PHYSIOLOGY,
    )
    summary = build_trends_summary(
        profile=profile,
        snapshots=snapshots,
        daily_macros={today: Macros(kcal=2150, protein_g=158, carbs_g=230, fat_g=65, fiber_g=30)},
        current_tdee=tdee,
        current_targets=targets,
        today=today,
        days=7,
    )
    assert len(summary.points) == 7
    pre2_w_ema = update_ema(84.0, 82.0, alpha=0.12)
    pre2_bf_ema = update_ema(21.0, 20.0, alpha=0.10)
    expected_in1_w_ema = update_ema(pre2_w_ema, 80.0, alpha=0.12)
    expected_in1_bf_ema = update_ema(pre2_bf_ema, 19.0, alpha=0.10)

    first_point = summary.points[0]
    assert first_point.point_date == today - timedelta(days=6)
    assert first_point.weight_ema_kg == pytest.approx(expected_in1_w_ema)
    assert first_point.body_fat_ema_pct == pytest.approx(expected_in1_bf_ema)
    assert first_point.weight_ema_kg != pytest.approx(80.0)
    assert first_point.kcal_target == pytest.approx(2200.0)
    assert summary.points[-1].kcal_target == pytest.approx(2200.0)
