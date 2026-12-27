"""Lightweight, deterministic understanding of a user message (English + Hinglish).

Used in two places:
  * the session-constraint tracker (both agent modes): budgets, allergens and diet the
    user states in chat are enforced in code on top of their profile;
  * the offline planner, which needs slots (dish, cuisine, qty, spice, ETA).
"""
import re
from dataclasses import dataclass, field

NUMBER_WORDS = {
    "one": 1, "ek": 1, "a": 1, "an": 1, "single": 1, "two": 2, "do": 2, "couple": 2,
    "three": 3, "teen": 3, "four": 4, "char": 4, "chaar": 4, "five": 5, "paanch": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "dus": 10, "das": 10,
    "eleven": 11, "twelve": 12, "dozen": 12, "fifteen": 15, "twenty": 20,
}

ALLERGEN_WORDS = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut", "moongphali": "peanut",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy", "paneer-free": "dairy",
    "gluten": "gluten", "wheat": "gluten", "maida": "gluten",
    "soy": "soy", "soya": "soy",
    "nut": "tree_nut", "nuts": "tree_nut", "tree nut": "tree_nut", "tree nuts": "tree_nut",
    "cashew": "tree_nut", "almond": "tree_nut", "kaju": "tree_nut", "badam": "tree_nut",
    "egg": "egg", "eggs": "egg", "anda": "egg",
    "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish",
    "shrimp": "shellfish", "crab": "shellfish",
}

CUISINES = {
    "south indian": "South Indian", "chinese": "Chinese", "street food": "Street Food",
    "chaat": "Street Food", "healthy": "Healthy", "north indian": "North Indian",
    "punjabi": "North Indian", "seafood": "Seafood", "biryani": "Biryani",
    "dessert": "Desserts", "desserts": "Desserts", "sweet": "Desserts", "sweets": "Desserts",
    "meetha": "Desserts",
}

# Base dish names in the catalogue (variants like "(Large)" are matched by prefix).
DISHES = [
    "mysore masala dosa", "masala dosa", "chettinad chicken", "idli sambar", "lemon rice",
    "medu vada", "rava upma", "chilli paneer", "egg fried rice", "kung pao chicken",
    "schezwan fried rice", "veg hakka noodles", "veg manchurian", "egg biryani",
    "hyderabadi chicken biryani", "mutton biryani", "paneer biryani", "veg dum biryani",
    "bhel puri", "chicken kathi roll", "dabeli", "pani puri", "pav bhaji", "vada pav",
    "grilled chicken bowl", "millet khichdi", "paneer tikka salad", "quinoa salad",
    "sprouts chaat", "chocolate brownie", "fruit custard", "gulab jamun", "peanut chikki",
    "rasmalai", "aloo paratha", "butter chicken", "chole bhature", "dal makhani",
    "jeera rice", "kadai paneer", "paneer butter masala", "rogan josh", "crab masala",
    "fish fry", "prawn curry", "veg thali",
]
DISH_ALIASES = {
    "chicken biryani": "chicken biryani", "biryani": "biryani", "dosa": "dosa",
    "idli": "idli", "noodles": "noodles", "fried rice": "fried rice", "momos": "momos",
    "paneer": "paneer", "chicken": "chicken", "fish": "fish", "thali": "thali",
    "khichdi": "khichdi", "salad": "salad", "brownie": "brownie", "roll": "roll",
    "curry": "curry", "dal": "dal", "paratha": "paratha", "manchurian": "manchurian",
}

YES_RE = re.compile(
    r"^\s*(yes|yeah|yep|yup|ya|haan|han|haa|ha|ji|ok|okay|sure|confirm(ed)?|go ahead|do it|"
    r"place (it|the order)|order it|book it|theek hai|thik hai|chalega|kar do|kardo|"
    r"bilkul|done|proceed|y)\b", re.I)
NO_RE = re.compile(r"^\s*(no|nope|nah|nahi|nahin|mat|don'?t|cancel that|stop|wait|not now)\b", re.I)


@dataclass
class Slots:
    qty: int | None = None
    max_total: int | None = None
    max_eta: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    allergens: list[str] = field(default_factory=list)
    wants_allergens: list[str] = field(default_factory=list)   # "something with peanuts"
    diet: str | None = None
    cuisine: str | None = None
    dish: str | None = None
    restaurant_name: str | None = None
    light: bool = False
    recommend: bool = False
    edit_qty: int | None = None
    swap_target: str | None = None
    remove_target: str | None = None
    clear_cart: bool = False
    track: bool = False
    cancel_order: bool = False
    show_cart: bool = False
    usual: bool = False
    is_yes: bool = False
    is_no: bool = False
    want_order: bool = False

    @property
    def has_food_signal(self) -> bool:
        return any([self.dish, self.cuisine, self.restaurant_name, self.min_spice,
                    self.max_spice, self.light, self.usual])


def _num(tok: str) -> int | None:
    if tok.isdigit():
        return int(tok)
    return NUMBER_WORDS.get(tok.lower())


def parse(text: str) -> Slots:
    s = Slots()
    t = " " + (text or "").lower().replace("₹", " rs ").replace(",", " ") + " "
    t = re.sub(r"\s+", " ", t)

    s.is_yes = bool(YES_RE.match(t)) and len(t.split()) <= 8
    s.is_no = bool(NO_RE.match(t)) and not s.is_yes

    m = re.search(r"(under|below|within|less than|upto|up to|max|maximum|budget( of| is)?|"
                  r"not more than|andar|tak)\s*(rs\.?|inr|rupees)?\s*(\d{2,5})", t)
    if m:
        s.max_total = int(m.group(4))
    else:
        m = re.search(r"(\d{2,5})\s*(rs|rupees|inr)?\s*(ke andar|tak|or less|max)", t)
        if m:
            s.max_total = int(m.group(1))

    m = re.search(r"(in|within|under|by)\s*(\d{1,3})\s*(min|mins|minutes|minute)", t) or \
        re.search(r"(\d{1,3})\s*(min|mins|minutes)\s*(me|mein|mai|ke andar)", t)
    if m:
        s.max_eta = int(m.group(2) if m.group(2).isdigit() else m.group(1))
    if re.search(r"\b(fast|quick|jaldi|asap|hurry)\b", t) and s.max_eta is None:
        s.max_eta = 40

    if re.search(r"\b(less spicy|not spicy|non[- ]spicy|mild|kam teekha|kam spicy|no spice)\b", t):
        s.max_spice = 2
    elif re.search(r"\b(very spicy|extra spicy|bahut teekha|super spicy)\b", t):
        s.min_spice = 5
    elif re.search(r"\b(spicy|teekha|tikha|hot)\b", t):
        s.min_spice = 4

    # Allergens: "no peanuts", "without dairy", "allergic to soy", "<x> free", "<x> allergy"
    for phrase, allergen in ALLERGEN_WORDS.items():
        p = re.escape(phrase)
        if re.search(rf"(no|without|avoid|allergic to|allergy to|bina|free of)\s+(any\s+)?{p}\b", t) \
                or re.search(rf"\b{p}[- ](free|allergy)\b", t) \
                or re.search(rf"\b{p}\s+(nahi|mat)\b", t):
            if allergen not in s.allergens:
                s.allergens.append(allergen)
        elif re.search(rf"\b{p}\b", t) and allergen not in s.wants_allergens:
            s.wants_allergens.append(allergen)

    if re.search(r"\bjain\b", t):
        s.diet = "jain"
    elif re.search(r"\b(vegetarian|veg only|pure veg|i am veg|i'm veg|im veg|only veg)\b", t) or \
            re.search(r"\bveg\b(?!\s*(manchurian|hakka|dum|thali|biryani|noodles))", t) and \
            not re.search(r"non[- ]?veg", t):
        s.diet = "veg"
    elif re.search(r"\beggetarian\b", t):
        s.diet = "eggetarian"

    for k, v in sorted(CUISINES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{k}\b", t):
            s.cuisine = v
            break

    for d in sorted(DISHES, key=len, reverse=True):
        if d in t:
            s.dish = d
            break
    if not s.dish:
        for k, v in sorted(DISH_ALIASES.items(), key=lambda kv: -len(kv[0])):
            if re.search(rf"\b{k}\b", t):
                s.dish = v
                break
    if s.dish in ("biryani",) and s.cuisine == "Biryani":
        s.dish = None  # just the cuisine

    m = re.search(r"\bfrom ([a-z0-9' ]+?)(,|\.|$| whatever| anything| please| and )", t)
    if m and len(m.group(1).split()) <= 5:
        s.restaurant_name = m.group(1).strip()
    if re.search(r"(whatever they recommend|recommend|best seller|bestseller|surprise me|"
                 r"your pick|anything good)", t):
        s.recommend = True
    if re.search(r"\b(light|halka|healthy)\b", t):
        s.light = True

    # Quantities
    # Quantities. Restaurant names ("Dosa House 41") and prices are not quantities.
    q = t.replace(f"from {s.restaurant_name}", " ") if s.restaurant_name else t
    m = re.search(r"\b(make it|make that|change it to|change that to)\s+(\d+|[a-z]+)\b", q)
    n = _num(m.group(2)) if m else None
    if not n:
        m = re.search(r"\b(\d+|[a-z]+)\s+(kar do|kardo|karo)\b", q)
        n = _num(m.group(1)) if m else None
    if n and 0 < n <= 20:
        s.edit_qty = n
    m = re.search(r"\bfor (\d+|two|three|four|five|six|do|teen|char)( people| persons| of us)?\b", q)
    if m:
        s.qty = _num(m.group(1))
    not_food = {"min", "mins", "minutes", "rs", "rupees", "people", "persons", "of", "am", "pm",
                "it", "you", "not", "the", "i", "we", "me", "that", "this", "na", "please", "ke",
                "tak", "se", "or", "and", "ka", "ki"}
    m = re.search(r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|twelve|dozen|"
                  r"ek|do|teen|char|paanch|dus)\s+([a-z]+)", q)
    if m and s.qty is None and s.edit_qty is None and m.group(2) not in not_food:
        n = _num(m.group(1))
        if n and 0 < n <= 20:
            s.qty = n

    m = re.search(r"\bswap (the |my )?([a-z ]+?) (for|with) ", t) or \
        re.search(r"\breplace (the |my )?([a-z ]+?) (with|by) ", t)
    if m:
        s.swap_target = m.group(2).strip()
    m = re.search(r"\b(remove|delete|drop|hata do|hatao)\s+(the |my )?([a-z ]+?)\s*$", t.strip() + " ")
    if m:
        s.remove_target = m.group(3).strip()
    s.clear_cart = bool(re.search(r"\b(clear|empty)\b.*\bcart\b|\bstart over\b", t))
    s.track = bool(re.search(r"\b(track|where is|status|kahan hai|kab aayega)\b", t))
    s.cancel_order = bool(re.search(r"\bcancel\b.*\border\b|\bcancel my\b|\border cancel\b", t))
    s.show_cart = bool(re.search(r"\b(show|view|what'?s in|see|review|preview)\b.*\bcart\b", t)
                       or re.search(r"\b(check ?out|checkout)\b", t))
    s.usual = bool(re.search(r"\b(usual|same as last time|last order|repeat)\b", t))
    s.want_order = bool(re.search(r"\b(order|get me|i want|want|send|bhejo|chahiye|mangao|"
                                  r"khana|hungry|bhook)\b", t))
    return s
