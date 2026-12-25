"""Food categories, grounded in the dataset's own taxonomy.

In the supplied dataset every dish belongs to exactly one family and every family is sold only by restaurants of one cuisine: all dessert dishes
(Gulab Jamun, Rasmalai, ...) are served by Desserts-cuisine restaurants, every Chinese dish by Chinese ones, and so on, and a Desserts restaurant sells
nothing but desserts. So a category word the user (or the model) puts in a dish search, such as "dessert", "sweets" or "chinese food", can be answered
reliably from the restaurant's cuisine, which exact dish-name matching never could ("dessert" is not part of any dish name).

Only words with that dataset backing are mapped, and a mapping is used only if the cuisine actually exists in the data. Specific dish names, restaurant
names and unknown words are untouched: they keep matching by name exactly as before.
"""
import re

# alias -> canonical cuisine name as stored in restaurants.cuisine
CATEGORY_ALIASES: dict[str, str] = {
    "dessert": "Desserts", "desserts": "Desserts", "sweet": "Desserts", "sweets": "Desserts", "sweet dish": "Desserts", "pudding": "Desserts",
    "chinese": "Chinese", "indo chinese": "Chinese", "indochinese": "Chinese",
    "seafood": "Seafood", "sea food": "Seafood",
    "street food": "Street Food", "snack": "Street Food", "snacks": "Street Food",
    "healthy": "Healthy", "salad": "Healthy", "salads": "Healthy",
    "north indian": "North Indian", "south indian": "South Indian", "biryani": "Biryani", "biryanis": "Biryani",
}
_FILLER = {"food", "foods", "dish", "dishes", "item", "items", "something", "some", "a", "an", "the", "any", "type", "kind", "of", "cuisine", "options", "menu", "good", "nice", "please"}


def resolve_category(term: str | None, cuisines: set[str]) -> str | None:
    """The cuisine a category word stands for, or None (a dish name, a restaurant name, an unknown word, or a cuisine absent from the data)."""
    if not term:
        return None
    raw = " ".join(re.sub(r"[^a-z ]+", " ", term.lower()).split())
    stripped = " ".join(w for w in raw.split() if w not in _FILLER)
    for phrase in (raw, stripped):  # "street food" as written, then without filler words ("chinese food" -> "chinese")
        if not phrase:
            continue
        cuisine = CATEGORY_ALIASES.get(phrase) or next((c for c in cuisines if c.lower() == phrase), None)  # the cuisine's own name works in any case
        if cuisine in cuisines:
            return cuisine
    return None
