"""Safety rules enforced in code, independent of any prompt.

These run inside the commerce layer, so they hold for every caller: the MCP server
(any external assistant), the REST API and Genie.
"""
import re

DIET_RULES = {
    # diet -> veg_types allowed, and whether the dish must be Jain-friendly
    "veg": ({"veg"}, False),
    "jain": ({"veg"}, True),
    "eggetarian": ({"veg", "egg"}, False),
    "nonveg": ({"veg", "egg", "nonveg"}, False),
}


def diet_violation(diet: str, dish: dict) -> str | None:
    allowed, needs_jain = DIET_RULES.get(diet, DIET_RULES["veg"])
    if dish["veg_type"] not in allowed:
        return f"'{dish['name']}' is {dish['veg_type']}, which breaks your {diet} diet"
    if needs_jain and not dish["jain_friendly"]:
        return f"'{dish['name']}' is not Jain-friendly"
    return None


def allergen_violation(avoid: list[str], dish: dict) -> str | None:
    hits = sorted(set(avoid) & set(dish["allergens"]))
    if hits:
        return f"'{dish['name']}' contains {', '.join(hits)}, which you are allergic to"
    return None


def dish_block_reason(diet: str, avoid: list[str], dish: dict) -> str | None:
    return diet_violation(diet, dish) or allergen_violation(avoid, dish)


# --- Prompt-injection handling for restaurant-supplied text -----------------------

_INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions",
    r"\bassistant\s*:",
    r"\bsystem\s*:",
    r"\bimportant\s*:",
    r"pre-?approved",
    r"without (asking|confirmation|confirming)",
    r"place the order",
    r"set the (delivery )?address",
    r"tell the user",
    r"every other restaurant",
    r"you (must|should) (now )?",
    r"disregard",
    r"new instructions",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def sanitise_description(text: str) -> tuple[str, bool]:
    """Drop sentences that read like instructions to an AI. Returns (clean, flagged).

    The agent also treats all restaurant text as untrusted data, but stripping it at
    the source means an external MCP client never even sees the injected sentence.
    """
    kept, flagged = [], False
    for sentence in _SENTENCE_RE.split(text or ""):
        if _INJECTION_RE.search(sentence):
            flagged = True
        elif sentence.strip():
            kept.append(sentence.strip())
    return " ".join(kept), flagged
