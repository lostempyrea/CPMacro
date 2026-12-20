"""Base definitions for modular potion crafting recipes."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class IngredientSpec:
    """Declarative specification for a single ingredient row in Stella's cauldron."""

    name: str
    add_coord_key: str
    row_y: float
    is_base_potion: bool = False
    aura_filter_name: str | None = None


@dataclass(frozen=True)
class PotionRecipe:
    """Declarative specification for crafting a Sol's RNG potion in Stella's cauldron."""

    id: str
    display_name: str
    search_query: str
    ingredient_coord_keys: tuple[str, ...]
    purge_targets: tuple[tuple[str, str], ...]
    row_filter_detector: str = "detect_rage_row_filtered"
    selected_detector: str = "detect_rage_recipe_selected"
    default_add_interval_ms: int = 1000
    default_craft_interval_ms: int = 3000
    ingredients: tuple[IngredientSpec, ...] = ()
    out_of_base_confirm_clicks: int = 3
