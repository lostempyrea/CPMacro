"""Modular potion crafting package."""

from __future__ import annotations

from cpmacro.potions.base import PotionRecipe
from cpmacro.potions.crafter import PotionCrafter
from cpmacro.potions.rage_potion import RAGE_POTION_RECIPE

POTION_RECIPES: dict[str, PotionRecipe] = {
    RAGE_POTION_RECIPE.id: RAGE_POTION_RECIPE,
}


def get_potion_recipe(recipe_id: str = "rage_potion") -> PotionRecipe:
    """Return a registered ``PotionRecipe`` by id, defaulting to ``rage_potion``."""
    key = (recipe_id or "rage_potion").strip().lower()
    return POTION_RECIPES.get(key, RAGE_POTION_RECIPE)


__all__ = [
    "POTION_RECIPES",
    "PotionCrafter",
    "PotionRecipe",
    "RAGE_POTION_RECIPE",
    "get_potion_recipe",
]
