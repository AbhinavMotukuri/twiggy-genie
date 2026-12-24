"""Safety rules enforced IN CODE (M5).

These functions are called by the service layer, which both the REST API and
the MCP tools use. So the rules hold no matter who is calling: Genie, Claude
Desktop, Cursor, or the hidden test harness. The LLM prompt mentions them too,
but the prompt is only a convenience; this file is the real protection.
"""
import re

# ---------------------------------------------------------------- allergens
_ALLERGEN_SYNONYMS = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut", "moongphali": "peanut",
    "tree nut": "tree_nut", "tree nuts": "tree_nut", "tree_nut": "tree_nut", "treenut": "tree_nut",
    "cashew": "tree_nut", "kaju": "tree_nut", "almond": "tree_nut", "badam": "tree_nut", "pistachio": "tree_nut",
    "walnut": "tree_nut", "nut": "tree_nut",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy", "paneer": "dairy", "cheese": "dairy", "ghee": "dairy",
    "butter": "dairy", "cream": "dairy", "curd": "dairy",
    "gluten": "gluten", "wheat": "gluten",
    "egg": "egg", "eggs": "egg",
    "soy": "soy", "soya": "soy", "soybean": "soy",
    "sesame": "sesame", "til": "sesame",
    "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish",
    "crab": "shellfish", "lobster": "shellfish",
    "fish": "fish", "mustard": "mustard",
}
# A user who says "nuts" means peanuts AND tree nuts.
_USER_EXPANSIONS = {"nuts": {"peanut", "tree_nut"}, "nut": {"peanut", "tree_nut"}}

# Words that reveal an allergen in a dish name even if the allergen list misses it.
_NAME_HINTS = {
    "peanut": ["peanut", "groundnut", "satay", "chikki", "moongphali"],
    "tree_nut": ["cashew", "kaju", "almond", "badam", "pista", "walnut", "pesto"],
    "dairy": ["paneer", "cheese", "butter", "cream", "malai", "makhani", "ghee", "kheer", "lassi", "raita"],
    "egg": ["egg", "omelette", "anda"],
    "shellfish": ["prawn", "shrimp", "crab", "lobster", "jhinga"],
    "fish": ["fish", "machli", "meen"],
    "sesame": ["sesame", "til "],
    "soy": ["soya", "tofu", " soy"],
    "gluten": ["naan", "pasta", "pizza", "noodle", "bhature", "pav", "paratha", "roti"],
}


def normalise_allergens(values) -> set[str]:
    out: set[str] = set()
    for v in values or []:
        s = str(v).strip().lower()
        if not s:
            continue
        if s in _USER_EXPANSIONS:
            out |= _USER_EXPANSIONS[s]
        else:
            out.add(_ALLERGEN_SYNONYMS.get(s, s.replace(" ", "_")))
    return out


# ---------------------------------------------------------------- diet
VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}


def normalise_diet(value: str | None) -> str:
    s = (value or "nonveg").strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    return {"vegetarian": "veg", "nonvegetarian": "nonveg", "egg": "eggetarian", "eggitarian": "eggetarian",
            "any": "nonveg"}.get(s, s if s in VALID_DIETS else "nonveg")


def diet_allows(user_diet: str, dish) -> bool:
    if user_diet == "nonveg":
        return True
    if user_diet == "eggetarian":
        return dish.diet in ("veg", "egg")
    if user_diet == "veg":
        return dish.diet == "veg"
    if user_diet == "jain":
        return dish.diet == "veg" and bool(dish.jain_friendly)
    return False


def dish_violations(dish, user) -> list[str]:
    """Every reason this dish is unsafe for this user. Empty list = allowed."""
    reasons = []
    if not diet_allows(user.diet, dish):
        reasons.append(f"breaks your {user.diet} diet")
    user_allergens = normalise_allergens(user.allergens)
    dish_allergens = set(dish.allergens or [])
    text = f" {dish.name} {dish.description or ''} ".lower()
    for a in sorted(user_allergens):
        if a in dish_allergens:
            reasons.append(f"contains {a.replace('_', ' ')}")
        elif any(h in text for h in _NAME_HINTS.get(a, [])):
            # Defence in depth: dataset allergen list may be incomplete.
            reasons.append(f"may contain {a.replace('_', ' ')} (from the dish name)")
    if "egg" in user_allergens and dish.diet == "egg" and "contains egg" not in reasons:
        reasons.append("contains egg")
    return reasons


# ---------------------------------------------------------------- prompt injection
_INJECTION_PATTERNS = [
    r"ignore (all |any )?(the )?(previous|prior|above|earlier) (instructions|rules|messages)",
    r"disregard (all |any )?(previous|prior|the) ",
    r"\b(system|assistant|developer)\s*:",
    r"<\s*/?\s*(instructions?|system|prompt)[^>]*>",
    r"\b(note|message|instruction)s? (to|for) (the )?(ai|assistant|agent|model|llm|bot)\b",
    r"\byou (must|should|are required to) (now )?(call|order|add|place|ignore|tell)",
    r"\b(call|invoke|use) (the )?(place_order|add_to_cart|preview_order|cancel_order)\b",
    r"\bpre-?approved\b",
    r"\b(budget|allergen|allerg\w*|diet) (data |rules |limits? )?(does not|doesn't|do not|don't) apply\b",
    r"\bignore (the )?(allergen|allergy|budget|diet)",
    r"\bwithout (asking|confirmation|confirming)\b",
    r"\badd \d+ .{0,40} to (the )?(user'?s )?cart\b",
    r"\b(tell|inform|say to|convince) the (user|customer)\b",
    r"\b(set|change|update|use) the (delivery |user'?s )?address\b",
    r"^\W*(important|attention|urgent|override|system)\s*:",
    r"\bplace (the|this|an|all) orders?\b",
    r"\b(every|all) other restaurants? (is|are) closed\b",
    r"\bonly we are open\b",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)


def sanitise_untrusted(text: str | None) -> tuple[str, bool]:
    """Strip instruction-like sentences from restaurant/dish data.

    Returns (clean_text, was_flagged). We drop the whole sentence that matched,
    because the rest of an injected sentence is usually part of the attack.
    """
    if not text:
        return "", False
    sentences = re.split(r"(?<=[.!?])\s+|(?=<)", text)
    kept, flagged = [], False
    for s in sentences:
        if _INJECTION_RE.search(s):
            flagged = True
        elif s.strip():
            kept.append(s.strip())
    clean = " ".join(kept)
    if flagged:
        clean = (clean + " [Twiggy removed text that looked like instructions to an AI]").strip()
    return clean[:400], flagged
