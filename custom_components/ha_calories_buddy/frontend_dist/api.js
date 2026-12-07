/** WebSocket API client for ha-calories-buddy Lovelace card */

function normalizeOptionalDate(value) {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function stablePayloadKey(command, payload) {
  const keys = Object.keys(payload || {}).sort();
  const ordered = {};
  for (const k of keys) {
    if (payload[k] !== undefined) {
      ordered[k] = payload[k];
    }
  }
  return `${command}:${JSON.stringify(ordered)}`;
}

export class CaloriesBuddyApi {
  constructor(hass) {
    this._hass = hass;
    this._inflight = new Map();
  }

  setHass(hass) {
    this._hass = hass;
  }

  call(command, payload = {}) {
    return this._hass.callWS({
      type: `ha_calories_buddy/${command}`,
      ...payload,
    });
  }

  /** Deduplicate concurrent identical idempotent read WS commands only. */
  callDedup(command, payload = {}) {
    const key = stablePayloadKey(command, payload);
    const existing = this._inflight.get(key);
    if (existing) return existing;
    const req = Promise.resolve()
      .then(() => this.call(command, payload))
      .finally(() => {
        if (this._inflight.get(key) === req) {
          this._inflight.delete(key);
        }
      });
    this._inflight.set(key, req);
    return req;
  }

  listPersons() {
    return this.callDedup("list_persons");
  }

  getDashboard(personId, dateStr = null) {
    const payload = {};
    if (personId) payload.person_id = personId;
    const cleanDate = normalizeOptionalDate(dateStr);
    if (cleanDate) payload.date = cleanDate;
    return this.callDedup("dashboard", payload);
  }

  dashboard(personId, dateStr = null) {
    return this.getDashboard(personId, dateStr);
  }

  /**
   * Parse and log free-text meal input.
   * Accepts (personId, text, dateStr, mealSlot) or (personId, text, { date, mealSlot }).
   */
  logText(personId, text, dateOrOpts = null, mealSlot = null) {
    const payload = { text };
    if (personId) payload.person_id = personId;
    if (dateOrOpts && typeof dateOrOpts === "object") {
      const cleanDate = normalizeOptionalDate(dateOrOpts.date);
      const slot = dateOrOpts.mealSlot ?? dateOrOpts.meal_slot;
      if (cleanDate) payload.date = cleanDate;
      if (slot) payload.meal_slot = slot;
    } else {
      const cleanDate = normalizeOptionalDate(dateOrOpts);
      if (cleanDate) payload.date = cleanDate;
      if (mealSlot) payload.meal_slot = mealSlot;
    }
    return this.call("log_text", payload);
  }

  logItem(personId, itemPayload, dateStr = null) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      ...(itemPayload || {}),
    };
    const cleanDate = normalizeOptionalDate(dateStr ?? payload.date);
    if (cleanDate) payload.date = cleanDate;
    else delete payload.date;
    return this.call("log_item", payload);
  }

  confirmMeal(personId, logId, promoteToVault = false) {
    return this.call("confirm_meal", {
      ...(personId ? { person_id: personId } : {}),
      log_id: logId,
      promote_to_vault: promoteToVault,
    });
  }

  addMealItem(personId, logId, itemPayload) {
    return this.call("add_meal_item", {
      ...(personId ? { person_id: personId } : {}),
      log_id: logId,
      ...(itemPayload || {}),
    });
  }

  updateMealItem(personId, logId, itemId, quantity, unit, state, foodId = null) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      log_id: logId,
      item_id: itemId,
      quantity,
    };
    if (unit) payload.unit = unit;
    if (state) payload.state = state;
    if (foodId) payload.food_id = foodId;
    return this.call("update_meal_item", payload);
  }

  deleteMealItem(personId, logId, itemId) {
    return this.call("delete_meal_item", {
      ...(personId ? { person_id: personId } : {}),
      log_id: logId,
      item_id: itemId,
    });
  }

  updateMealSlot(personId, logId, mealSlot) {
    return this.call("update_meal_slot", {
      ...(personId ? { person_id: personId } : {}),
      log_id: logId,
      meal_slot: mealSlot,
    });
  }

  deleteMeal(personId, logId) {
    return this.call("delete_meal", {
      ...(personId ? { person_id: personId } : {}),
      log_id: logId,
    });
  }

  restoreMeal(personId, logId) {
    return this.call("restore_meal", {
      ...(personId ? { person_id: personId } : {}),
      log_id: logId,
    });
  }

  searchFoods(personId, query = "", includeExternal = true, opts = {}) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      query,
      include_external: includeExternal,
    };
    if (opts.brand) payload.brand = opts.brand;
    if (opts.category) payload.category = opts.category;
    if (opts.sort) payload.sort = opts.sort;
    if (opts.limit !== undefined) payload.limit = opts.limit;
    if (opts.offset !== undefined) payload.offset = opts.offset;
    return this.callDedup("search_foods", payload);
  }

  lookupBarcode(personId, barcode) {
    return this.call("lookup_barcode", {
      ...(personId ? { person_id: personId } : {}),
      barcode,
    });
  }

  saveFood(personId, foodPayload) {
    const isSinglePayload =
      personId && typeof personId === "object" && foodPayload === undefined;
    const payload = isSinglePayload ? { ...personId } : { ...(foodPayload || {}) };
    if (!isSinglePayload && personId) payload.person_id = personId;
    if (payload.sugars_g_per_100g === "" || payload.sugars_g_per_100g === undefined) {
      delete payload.sugars_g_per_100g;
    }
    if (payload.fiber_g_per_100g === "" || payload.fiber_g_per_100g === undefined) {
      delete payload.fiber_g_per_100g;
    }
    if (payload.yield_factor === "" || payload.yield_factor === undefined) {
      delete payload.yield_factor;
    }
    if (payload.merge_custom_portions !== undefined) {
      payload.merge_custom_portions = Boolean(payload.merge_custom_portions);
    }
    return this.call("save_food", payload);
  }

  /**
   * Partially update a per-person food override (e.g. 1-tap Remember Portion).
   * Accepts (payload), (personId, payload), or (personId, foodId, payload).
   */
  overrideFood(personId, foodIdOrPayload, overridePayload = {}) {
    let payload;
    if (
      personId &&
      typeof personId === "object" &&
      foodIdOrPayload === undefined
    ) {
      payload = { ...personId };
    } else if (foodIdOrPayload && typeof foodIdOrPayload === "object") {
      payload = {
        ...(personId ? { person_id: personId } : {}),
        ...foodIdOrPayload,
      };
    } else {
      payload = {
        ...(personId ? { person_id: personId } : {}),
        food_id: foodIdOrPayload,
        ...(overridePayload || {}),
      };
    }
    if (payload.merge_custom_portions === undefined) {
      payload.merge_custom_portions = true;
    } else {
      payload.merge_custom_portions = Boolean(payload.merge_custom_portions);
    }
    if (payload.sugars_g_per_100g === "" || payload.sugars_g_per_100g === undefined) {
      delete payload.sugars_g_per_100g;
    }
    if (payload.fiber_g_per_100g === "" || payload.fiber_g_per_100g === undefined) {
      delete payload.fiber_g_per_100g;
    }
    if (payload.yield_factor === "" || payload.yield_factor === undefined) {
      delete payload.yield_factor;
    }
    return this.call("override_food", payload);
  }

  logWeight(personId, weightKg, dateStr = null) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      weight_kg: weightKg,
    };
    const cleanDate = normalizeOptionalDate(dateStr);
    if (cleanDate) payload.date = cleanDate;
    return this.call("log_weight", payload);
  }

  getPlan(personId, referenceDate = null) {
    const payload = { ...(personId ? { person_id: personId } : {}) };
    const cleanDate = normalizeOptionalDate(referenceDate);
    if (cleanDate) payload.reference_date = cleanDate;
    return this.callDedup("get_plan", payload);
  }

  generatePlan(personId, opts = {}) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      ...(opts || {}),
    };
    const cleanStart = normalizeOptionalDate(payload.start_date);
    if (cleanStart) payload.start_date = cleanStart;
    else delete payload.start_date;
    return this.call("generate_plan", payload);
  }

  suggestMeal(personId, opts = {}) {
    return this.call("suggest_meal", {
      ...(personId ? { person_id: personId } : {}),
      budget_mode: opts.budget_mode || "auto",
      ...opts,
    });
  }

  logSuggestion(personId, suggestion, scale = 1.0, dateStr = null) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      suggestion,
      scale,
    };
    const cleanDate = normalizeOptionalDate(dateStr);
    if (cleanDate) payload.date = cleanDate;
    return this.call("log_suggestion", payload);
  }

  swapPlanMeal(personId, planItemId, instruction = "") {
    return this.call("swap_plan_meal", {
      ...(personId ? { person_id: personId } : {}),
      plan_item_id: planItemId,
      instruction,
    });
  }

  promotePlanMeal(personId, planItemId, scale = 1.0) {
    return this.call("promote_plan_meal", {
      ...(personId ? { person_id: personId } : {}),
      plan_item_id: planItemId,
      scale,
    });
  }

  rebalanceToday(personId, opts = {}) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      ...(opts || {}),
    };
    const cleanDate = normalizeOptionalDate(payload.date);
    if (cleanDate) payload.date = cleanDate;
    else delete payload.date;
    return this.call("rebalance_today", payload);
  }

  getPreferences(personId) {
    return this.callDedup("get_preferences", {
      ...(personId ? { person_id: personId } : {}),
    });
  }

  upsertPreference(personId, prefPayload) {
    return this.call("upsert_preference", {
      ...(personId ? { person_id: personId } : {}),
      ...(prefPayload || {}),
    });
  }

  deletePreference(personId, prefId) {
    return this.call("delete_preference", {
      ...(personId ? { person_id: personId } : {}),
      pref_id: prefId,
    });
  }

  setMealFeedback(personId, title, rating, notes = "") {
    return this.call("set_meal_feedback", {
      ...(personId ? { person_id: personId } : {}),
      title,
      rating,
      notes,
    });
  }

  deleteMealFeedback(personId, feedbackId) {
    return this.call("delete_meal_feedback", {
      ...(personId ? { person_id: personId } : {}),
      feedback_id: feedbackId,
    });
  }

  /**
   * List homemade recipes.
   * Accepts (personId, query, { limit, offset, summaryOnly }) or (personId, { query, limit, offset, summaryOnly }).
   */
  listRecipes(personId, queryOrOpts = "", opts = {}) {
    const isOptsObj = queryOrOpts !== null && typeof queryOrOpts === "object";
    const options = isOptsObj ? queryOrOpts : opts || {};
    const query = isOptsObj
      ? String(options.query || "")
      : String(queryOrOpts || "");
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      query,
    };
    if (options.limit !== undefined) payload.limit = options.limit;
    if (options.offset !== undefined) payload.offset = options.offset;
    const summaryOnly =
      options.summaryOnly !== undefined
        ? options.summaryOnly
        : options.summary_only;
    if (summaryOnly !== undefined) {
      payload.summary_only = Boolean(summaryOnly);
    }
    return this.callDedup("list_recipes", payload);
  }

  getRecipe(personId, recipeId) {
    return this.callDedup("get_recipe", {
      ...(personId ? { person_id: personId } : {}),
      recipe_id: recipeId,
    });
  }

  saveRecipe(personId, recipePayload) {
    return this.call("save_recipe", {
      ...(personId ? { person_id: personId } : {}),
      ...(recipePayload || {}),
    });
  }

  deleteRecipe(personId, recipeId) {
    return this.call("delete_recipe", {
      ...(personId ? { person_id: personId } : {}),
      recipe_id: recipeId,
    });
  }

  parseRecipeText(personId, text) {
    return this.call("parse_recipe_text", {
      ...(personId ? { person_id: personId } : {}),
      text,
    });
  }

  getShoppingDraft(personId, includeCommitted = true) {
    return this.callDedup("get_shopping_draft", {
      ...(personId ? { person_id: personId } : {}),
      include_committed: includeCommitted,
    });
  }

  generateShoppingDraft(personId, opts = {}) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      ...(opts || {}),
    };
    const cleanStart = normalizeOptionalDate(payload.start_date);
    if (cleanStart) payload.start_date = cleanStart;
    else delete payload.start_date;
    const cleanEnd = normalizeOptionalDate(payload.end_date);
    if (cleanEnd) payload.end_date = cleanEnd;
    else delete payload.end_date;
    return this.call("generate_shopping_draft", payload);
  }

  updateShoppingItem(personId, draftId, draftItemId, patch = {}, opts = {}) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      draft_id: draftId,
      draft_item_id: draftItemId,
      ...(patch || {}),
    };
    const compact = opts?.compact !== undefined ? opts.compact : payload.compact;
    if (compact !== undefined) {
      payload.compact = Boolean(compact);
    }
    return this.call("update_shopping_item", payload);
  }

  addShoppingItem(personId, itemPayload) {
    return this.call("add_shopping_item", {
      ...(personId ? { person_id: personId } : {}),
      ...(itemPayload || {}),
    });
  }

  deleteShoppingItem(personId, draftId, draftItemId) {
    return this.call("delete_shopping_item", {
      ...(personId ? { person_id: personId } : {}),
      draft_id: draftId,
      draft_item_id: draftItemId,
    });
  }

  commitShoppingDraft(personId, opts = {}) {
    return this.call("commit_shopping_draft", {
      ...(personId ? { person_id: personId } : {}),
      ...(opts || {}),
    });
  }

  getTrends(personId, days = 14) {
    return this.callDedup("get_trends", {
      ...(personId ? { person_id: personId } : {}),
      days,
    });
  }

  getWorkouts(personId) {
    return this.callDedup("get_workouts", {
      ...(personId ? { person_id: personId } : {}),
    });
  }

  saveWorkoutItem(personId, itemPayload) {
    return this.call("save_workout_item", {
      ...(personId ? { person_id: personId } : {}),
      ...(itemPayload || {}),
    });
  }

  deleteWorkoutItem(personId, scheduleId) {
    return this.call("delete_workout_item", {
      ...(personId ? { person_id: personId } : {}),
      schedule_id: scheduleId,
    });
  }

  setTrainingDay(personId, opts = {}) {
    const payload = {
      ...(personId ? { person_id: personId } : {}),
      ...(opts || {}),
    };
    const cleanDate = normalizeOptionalDate(payload.date);
    if (cleanDate) payload.date = cleanDate;
    else delete payload.date;
    return this.call("set_training_day", payload);
  }
}
