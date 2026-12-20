"""Rage Potion recipe definition."""

from __future__ import annotations

from cpmacro.potions.base import IngredientSpec, PotionRecipe

RAGE_POTION_RECIPE = PotionRecipe(
    id="rage_potion",
    display_name="Rage Potion",
    search_query="Rage",
    ingredient_coord_keys=("speed_add_btn", "diaboli_add_btn", "rage_add_btn"),
    purge_targets=(
        ("Rage", "keep_rage_count"),
        ("Diaboli", "keep_diaboli_count"),
    ),
    row_filter_detector="detect_rage_row_filtered",
    selected_detector="detect_rage_recipe_selected",
    default_add_interval_ms=1000,
    default_craft_interval_ms=3000,
    ingredients=(
        IngredientSpec("Speed Potion", "speed_add_btn", 0.3843, is_base_potion=True),
        IngredientSpec("Diaboli", "diaboli_add_btn", 0.4333, aura_filter_name="Diaboli"),
        IngredientSpec("Rage", "rage_add_btn", 0.4824, aura_filter_name="Rage"),
    ),
)
