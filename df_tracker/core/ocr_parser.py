from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Optional

from df_tracker.core.models import (
    CashReading,
    ExpBoostReading,
    HudSource,
    LootKind,
    LootReading,
    OutpostSidebarReading,
    XpReading,
)

_UNIT_MULTIPLIERS: dict[str, int] = {
    "": 1,
    "K": 1_000,
    "M": 1_000_000,
    "B": 1_000_000_000,
}

_GROUPED_THOUSANDS_RE = re.compile(r"^[1-9]\d{0,2}(?:[,\.:]\d{3})+$")
_COMMA_GROUPED_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_PLAIN_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")

# DF1 bitmap font frequently renders '/' as '|' or an isolated '7' after K/M/B,
# while condensed 'LVL' can be read as '|VL', '[VL', 'IVL', '1VL', or 'L.V.L'.
_PIPE_SLASH_RE = re.compile(r"\|(?![Vv]\.?[Ll1Ii])")
_ISOLATED_SEVEN_SLASH_RE = re.compile(r"(?<=[KMBkmb])\s*7\s+(?=\d)")

_XP_NUM_PATTERN = r"[0-9]+(?:[,\.:]\s?\d{3})*(?:\.\d+)?\s*[KMBkmb]?"
_INNER_CITY_XP_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:LEVEL|Lv\.?|[LI1\[|]\.?V\.?[LI1]\.?)\s*(\d+)"
    r"(?:\s*[:;.\-]\s*|\s+)"
    rf"({_XP_NUM_PATTERN})\s*(?:/|\\|\s+:\s+)\s*"
    rf"({_XP_NUM_PATTERN})\s*"
    r"[\(\[\{]\s*(\d+(?:\.\d+)?)\s*%+\s*[\)\]\}]",
    re.IGNORECASE,
)

_PERCENT_TOLERANCE = 3.0

_INT_PLAIN_RE = re.compile(r"^(?:0|[1-9]\d*)$")
_INT_COMMA_RE = re.compile(r"^[1-9]\d{0,2}(?:,\d{3})+$")
_INT_DOT_RE = re.compile(r"^[1-9]\d{0,2}(?:\.\d{3})+$")

_CASH_LABELED_RE = re.compile(
    r"\b(?:cash|money)\s*(?:(?P<sep>:|-(?=\s))\s*([^\r\n]+)|\s+(?=[$\-0-9]|(?-i:S)\s*\d)([^\r\n]+))",
    re.IGNORECASE,
)
_CASH_SYMBOL_TOKEN_RE = re.compile(
    r"(?P<prefix>^|[\s:(])(?P<minus>-)?(?P<sym>\$|S)(?P<space>\s*)(?P<rest>[^\s\r\n]+)"
)


def _parse_integer_amount(token: str) -> Optional[int]:
    cleaned = token.strip()
    if not cleaned:
        return None
    if len(cleaned) > 64:
        return None
    if _INT_PLAIN_RE.match(cleaned):
        return int(cleaned)
    if _INT_COMMA_RE.match(cleaned):
        return int(cleaned.replace(",", ""))
    if _INT_DOT_RE.match(cleaned):
        return int(cleaned.replace(".", ""))
    return None


def _strip_trailing_sentence_punct(token: str) -> str:
    return token.rstrip(".,;:!?)")


def parse_cash(text: str) -> Optional[CashReading]:
    if not text or not text.strip():
        return None

    labeled = _CASH_LABELED_RE.search(text)
    if labeled:
        remainder = (labeled.group(2) or labeled.group(3) or "").strip()
        if not remainder or remainder.startswith("-"):
            return None

        tokens = remainder.split()
        first = _strip_trailing_sentence_punct(tokens[0])
        if first in ("$", "S", "5") and len(tokens) >= 2:
            num_token = _strip_trailing_sentence_punct(tokens[1])
            if num_token.startswith("-"):
                return None
            amount = _parse_integer_amount(num_token)
            if amount is not None:
                return CashReading(amount=amount, raw_text=text)
            return None

        if first.startswith(("$", "S")):
            num_token = first[1:]
            if num_token.startswith("-"):
                return None
            amount = _parse_integer_amount(num_token)
            if amount is not None:
                return CashReading(amount=amount, raw_text=text)
            return None

        # DF1 HUD always prints '$' after 'Cash:'; a leading '5' before more digits is a misread '$'.
        if first.startswith("5") and len(first) > 1:
            repaired_amount = _parse_integer_amount(first[1:])
            if repaired_amount is not None:
                return CashReading(amount=repaired_amount, raw_text=text)

        amount = _parse_integer_amount(first)
        if amount is not None:
            return CashReading(amount=amount, raw_text=text)
        return None

    for match in _CASH_SYMBOL_TOKEN_RE.finditer(text):
        sym = match.group("sym")
        space = match.group("space")
        rest = _strip_trailing_sentence_punct(match.group("rest"))
        if sym == "S" and space:
            continue
        if match.group("minus"):
            if sym == "$" or _parse_integer_amount(rest) is not None:
                return None
            continue
        if rest.startswith("-"):
            if sym == "$" or _parse_integer_amount(rest[1:]) is not None:
                return None
            continue
        amount = _parse_integer_amount(rest)
        if amount is not None:
            return CashReading(amount=amount, raw_text=text)
        if sym == "$":
            return None

    return None


def _repair_xp_slashes(text: str) -> str:
    repaired = _PIPE_SLASH_RE.sub("/", text)
    repaired = _ISOLATED_SEVEN_SLASH_RE.sub(" / ", repaired)
    return repaired


def _parse_xp_token(token: str) -> Optional[tuple[int, int]]:
    cleaned = token.strip().replace(" ", "")
    if not cleaned:
        return None

    suffix = ""
    if cleaned[-1].upper() in ("K", "M", "B"):
        suffix = cleaned[-1].upper()
        num_part = cleaned[:-1]
    else:
        num_part = cleaned

    if not num_part:
        return None

    multiplier = _UNIT_MULTIPLIERS[suffix]

    if _GROUPED_THOUSANDS_RE.match(num_part):
        cleaned_num = re.sub(r"[,\.:]", "", num_part)
    elif "," in num_part:
        if not _COMMA_GROUPED_RE.match(num_part):
            return None
        cleaned_num = num_part.replace(",", "")
    elif _PLAIN_NUM_RE.match(num_part):
        cleaned_num = num_part
    else:
        return None

    if len(cleaned_num) > 64:
        return None
    try:
        dec = Decimal(cleaned_num)
    except InvalidOperation:
        return None

    if dec < 0:
        return None

    if "." in cleaned_num:
        if multiplier == 1:
            return None
        frac_digits = len(cleaned_num.split(".", 1)[1])
        precision_step = max(1, multiplier // (10**frac_digits))
    else:
        precision_step = multiplier

    value = int((dec * Decimal(multiplier)).to_integral_value())
    return value, precision_step


_SIDEBAR_LEVEL_RE = re.compile(r"\b(?:Level|Lvl\.?|Lv\.?)\s*:?\s*(\d+)\b", re.IGNORECASE)
_SIDEBAR_NON_XP_LINE_RE = re.compile(
    r"\b(?:health|hp|armou?r|hunger|nourishment|energy|stamina|ammo)\b",
    re.IGNORECASE,
)
_SIDEBAR_XP_PAIR_RE = re.compile(
    r"(?:^|[\s:])([0-9][0-9,\.]*)\s*/\s*([0-9][0-9,\.]*)(?:\s|$|\()"
)
# Small HUD fonts frequently confuse 'o' and '0' inside "Boost".
_EXP_BOOST_RE = re.compile(
    r"(?<![\-\d])\+?\s*(\d+)\s*%\s*(?:exp|xp)\s*b[o0]{2}st\b",
    re.IGNORECASE,
)
_SIDEBAR_EXP_BOOST_RE = _EXP_BOOST_RE
_SIDEBAR_OUTPOST_ATTACK_RE = re.compile(
    r"\boutpost\s+(?:is\s+)?under\s+attack!?",
    re.IGNORECASE,
)


def parse_exp_boost(text: str) -> Optional[ExpBoostReading]:
    if not text or not text.strip():
        return None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _EXP_BOOST_RE.search(line)
        if match:
            percent = int(match.group(1))
            multiplier = round(1.0 + (percent / 100.0), 4)
            return ExpBoostReading(
                exp_boost_percent=percent,
                boost_multiplier=multiplier,
                raw_text=text,
            )

    return None


def parse_inner_city_boost(text: str) -> Optional[ExpBoostReading]:
    return parse_exp_boost(text)


def parse_outpost_sidebar(text: str) -> Optional[OutpostSidebarReading]:
    if not text or not text.strip():
        return None

    level: Optional[int] = None
    current_xp: Optional[int] = None
    target_xp: Optional[int] = None
    cash: Optional[int] = None
    exp_boost_percent = 0
    outpost_under_attack = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if _SIDEBAR_OUTPOST_ATTACK_RE.search(line):
            outpost_under_attack = True

        boost_match = _SIDEBAR_EXP_BOOST_RE.search(line)
        if boost_match:
            exp_boost_percent = int(boost_match.group(1))

        if level is None:
            level_match = _SIDEBAR_LEVEL_RE.search(line)
            if level_match and len(level_match.group(1)) <= 6:
                level = int(level_match.group(1))

        if cash is None:
            cash_reading = parse_cash(line)
            if cash_reading is not None:
                cash = cash_reading.amount

        if current_xp is None and not _SIDEBAR_NON_XP_LINE_RE.search(line):
            repaired_line = line.replace("|", "/")
            xp_match = _SIDEBAR_XP_PAIR_RE.search(repaired_line)
            if xp_match:
                cur_val = _parse_integer_amount(xp_match.group(1))
                tgt_val = _parse_integer_amount(xp_match.group(2))
                if (
                    cur_val is not None
                    and tgt_val is not None
                    and tgt_val > 0
                ):
                    current_xp = cur_val
                    target_xp = tgt_val

    has_any = any(
        (
            level is not None,
            current_xp is not None and target_xp is not None,
            cash is not None,
            exp_boost_percent > 0,
            outpost_under_attack,
        )
    )
    if not has_any:
        return None

    percent: Optional[float] = None
    if current_xp is not None and target_xp is not None and target_xp > 0:
        try:
            percent = round((current_xp / target_xp) * 100.0, 2)
        except OverflowError:
            current_xp = None
            target_xp = None
            percent = None

    boost_multiplier = round(1.0 + (exp_boost_percent / 100.0), 4)

    return OutpostSidebarReading(
        level=level,
        current_xp=current_xp,
        target_xp=target_xp,
        percent=percent,
        cash=cash,
        exp_boost_percent=exp_boost_percent,
        boost_multiplier=boost_multiplier,
        outpost_under_attack=outpost_under_attack,
        raw_text=text,
    )


def parse_inner_city_xp(text: str) -> Optional[XpReading]:
    if not text or not text.strip():
        return None

    repaired = _repair_xp_slashes(text)
    match = _INNER_CITY_XP_RE.search(repaired)
    if not match:
        return None

    if len(match.group(1)) > 6:
        return None
    level = int(match.group(1))
    current_parsed = _parse_xp_token(match.group(2))
    target_parsed = _parse_xp_token(match.group(3))
    if current_parsed is None or target_parsed is None:
        return None

    current_xp, current_step = current_parsed
    target_xp, _ = target_parsed
    percent = float(match.group(4))

    # XP keeps accumulating past the target until the player levels up, e.g. '21,521K / 7,000K (307%)'.
    if target_xp <= 0:
        return None

    try:
        computed_percent = (current_xp / target_xp) * 100.0
    except OverflowError:
        return None
    if abs(computed_percent - percent) > _PERCENT_TOLERANCE:
        return None

    return XpReading(
        level=level,
        current_xp=current_xp,
        target_xp=target_xp,
        percent=percent,
        precision_step=current_step,
        source=HudSource.INNER_CITY,
        raw_text=text,
    )


_LOOT_CHROME_RE = re.compile(
    r"^(?:"
    r"click\s+to\s+take|"
    r"press\s+\w+\s+to\s+(?:loot|take)|"
    r"take|drop|close|discard|searching\.{0,3}|"
    r"w[il1]{2}l\s+you\s+take\b.*|"
    r"yes\s*[\[\(]?[eE1][\]\)]?(?:\s+no\s*[\[\(]?[tT1][\]\)]?)?|"
    r"no\s*[\[\(]?[tT1][\]\)]?|"
    r"[\[\(]?[1Iil][\]\)]?\s*(?:on|no)?|"
    r"\d+(?:\s+\d+)?\s*inventory\s+slots?\s*free\b.*|"
    r"item\s*found|"
    r"[a-zA-Z]"
    r")$",
    re.IGNORECASE,
)
_LOOT_NOTHING_RE = re.compile(
    r"\b(?:nothing\s+found|found\s+nothing|empty|no\s+items?\s+found|search\s+failed)\b",
    re.IGNORECASE,
)
_LOOT_SEARCHING_RE = re.compile(
    r"\b[sb]ea[ra](?:ch|o|a)h?(?:ing|ind|inc|img|ng|n6|in6|[\s\d]+)[a-z0-9%]*\b|"
    r"\bsearch(?:ing|ng|n6)\b",
    re.IGNORECASE,
)
_LOOT_MODAL_ANCHOR_RE = re.compile(
    r"(?:"
    r"\b(?:item|you|cash|loot)\s*found\b|"
    r"\bw[il1]{2}l\s+you\s+take\b|"
    r"\byes\s*[\[\(]?[eE1][\]\)]?|"
    r"\binventory\s+slots?\b|"
    r"\bcash\s*:\s*[\$S]\s*\d"
    r")",
    re.IGNORECASE,
)
_LOOT_COLOR_TAG_RE = re.compile(
    r"^[\(\[]\s*(?:grey|gray|black|white|red|blue|green|brown|orange|purple|yellow|silver|gold)\s*[\)\]]\s*",
    re.IGNORECASE,
)
_LOOT_CRAFT_PREFIX_RE = re.compile(
    r"^(?:\+[1-3]\s*|\d+\s*/\s*\d+(?:\s*/\s*\d+)?\s*)?(?:master\s*craft(?:ed|eo|e0)|god\s*craft(?:ed|eo|e0))\s*|"
    r"^(?:\+[1-3]\s*|\d+\s*/\s*\d+(?:\s*/\s*\d+)?\s*)",
    re.IGNORECASE,
)
_LOOT_GODCRAFT_RE = re.compile(r"god\s*craft(?:ed|eo|e0)", re.IGNORECASE)
_LOOT_MASTERCRAFT_RE = re.compile(r"master\s*craft(?:ed|eo|e0)", re.IGNORECASE)
_LOOT_WEAPON_STATS_RE = re.compile(
    r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])"
)
_LOOT_ARMOUR_STATS_RE = re.compile(
    r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])"
)
_LOOT_BACKPACK_SLOTS_RE = re.compile(r"(?<![\d])\+([1-3])\b")


def mastercraft_scrap_multiplier(raw_text: str, category: str = "") -> float:
    """Return DF1 Yard scrap value multiplier (1.0, 2.0, 2.5, or 3.0) for MC/GC items.

    Per the Dead Frontier Wiki (The Yard / Item Scrapping & Dismantling):
      - Weapons (3 stats, max 8/8/8 = 24): 1-12 -> 2.0x, 13-23 -> 2.5x, 24 -> 3.0x
      - Armour (2 stats, max 24/24 = 48): 1-24 -> 2.0x, 25-47 -> 2.5x, 48 -> 3.0x
      - Backpacks (+1/+2/+3 slots): +1 -> 2.0x, +2 -> 2.5x, +3 -> 3.0x
    """
    if not raw_text:
        return 1.0

    if _LOOT_GODCRAFT_RE.search(raw_text):
        return 3.0

    has_craft_keyword = bool(_LOOT_MASTERCRAFT_RE.search(raw_text))

    if not category or category.startswith("weapon_"):
        for match in _LOOT_WEAPON_STATS_RE.finditer(raw_text):
            a, b, c = int(match.group(1)), int(match.group(2)), int(match.group(3))
            if 0 <= a <= 8 and 0 <= b <= 8 and 0 <= c <= 8:
                total = a + b + c
                if total >= 24:
                    return 3.0
                if total >= 13:
                    return 2.5
                if total >= 1:
                    return 2.0

    if category == "armour" or has_craft_keyword:
        for match in _LOOT_ARMOUR_STATS_RE.finditer(raw_text):
            a, b = int(match.group(1)), int(match.group(2))
            if 0 <= a <= 24 and 0 <= b <= 24:
                total = a + b
                if total >= 48:
                    return 3.0
                if total >= 25:
                    return 2.5
                if total >= 1:
                    return 2.0

    if category == "backpack" or has_craft_keyword:
        slot_match = _LOOT_BACKPACK_SLOTS_RE.search(raw_text)
        if slot_match:
            slots = int(slot_match.group(1))
            if slots >= 3:
                return 3.0
            if slots == 2:
                return 2.5
            if slots == 1:
                return 2.0

    if has_craft_keyword:
        return 2.0

    return 1.0


def is_mastercrafted_loot(raw_text: str) -> bool:
    """Return True if raw loot OCR text indicates a Mastercrafted or Godcrafted item."""
    return mastercraft_scrap_multiplier(raw_text) > 1.0


def has_loot_modal_anchor(text: str) -> bool:
    """Return True if OCR text contains a genuine DF1 loot modal marker."""
    return bool(text and _LOOT_MODAL_ANCHOR_RE.search(text))
_LOOT_NOISE_RE = re.compile(
    r"(?:https?://|www\.|\.com\b|launch\s+standalone|continue\s+settings\s+stats)",
    re.IGNORECASE,
)
_LOOT_PREFIX_RE = re.compile(
    r"^(?:you\s+found|item\s*found|loot\s+found|found)\s*[:\-]?\s*",
    re.IGNORECASE,
)
_LOOT_ARTICLE_RE = re.compile(r"^(?:an?)\s+", re.IGNORECASE)
_LOOT_CASH_SYM_RE = re.compile(
    r"^(?:(?:\$\s*)|S)([0-9][0-9,\.]*)(?:\s+cash)?$",
    re.IGNORECASE,
)
_LOOT_CASH_TRAILING_RE = re.compile(
    r"^([0-9][0-9,\.]*)\s+cash$",
    re.IGNORECASE,
)
_LOOT_LEADING_QTY_RE = re.compile(r"^(\d+)\s*[x×]\s+(.+)$", re.IGNORECASE)
_LOOT_TRAILING_QTY_RE = re.compile(r"^(.+?)\s+[x×]\s*(\d+)$", re.IGNORECASE)
# Modern DF1 modal prints item quantity in parentheses or OCR-confused brackets: "12.7MM RIFLE BULLETS (397]".
_LOOT_PAREN_QTY_RE = re.compile(r"^(.+?)\s*[\(\[\{]\s*(\d+(?:,\d{3})*)\s*[\)\]\}]$")
_LOOT_NEGATIVE_CASH_RE = re.compile(r"(?:-\s*\$|\$\s*-)")


_LOOT_ITEM_FOUND_LINE_RE = re.compile(r"^(?:item|cash)\s*found\s*[:\-]?$", re.IGNORECASE)
_LOOT_MODAL_FOOTER_RE = re.compile(
    r"^(?:w[il1]{2}l\s*you\s*take|yes\s*[\[\(]?[eE1]|no\s*[\[\(]?[tT1]|\[\)\s*on\b|\[\d\]\s*on\b|\d+(?:\s+\d+)?\s*inventory\s+slots?\b)",
    re.IGNORECASE,
)


def parse_loot_popup(text: str) -> Optional[LootReading]:
    if not text or not text.strip():
        return None

    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not raw_lines:
        return None

    full_text = " ".join(raw_lines)
    if (
        _LOOT_NOTHING_RE.search(full_text)
        or _LOOT_SEARCHING_RE.search(full_text)
        or _LOOT_NOISE_RE.search(full_text)
        or _SIDEBAR_OUTPOST_ATTACK_RE.search(full_text)
        or _LOOT_NEGATIVE_CASH_RE.search(full_text)
        or parse_inner_city_xp(full_text) is not None
    ):
        return None

    # Modern DF1 modals place the item name & qty on the line right after "ITEM FOUND".
    # Taking only that line prevents OCR garbage on YES/NO buttons (e.g. "[) ON") from corrupting it.
    had_prefix = bool(_LOOT_PREFIX_RE.match(full_text))
    modal_item_line: Optional[str] = None
    for idx, line in enumerate(raw_lines):
        if _LOOT_ITEM_FOUND_LINE_RE.match(line):
            had_prefix = True
            for next_line in raw_lines[idx + 1 :]:
                if _LOOT_MODAL_FOOTER_RE.match(next_line) or _LOOT_CHROME_RE.match(next_line):
                    break
                modal_item_line = next_line
                break
            break

    if modal_item_line is not None:
        cleaned = re.sub(r"\s+", " ", modal_item_line).strip()
    else:
        lines = [
            line
            for line in raw_lines
            if not _LOOT_CHROME_RE.match(line) and not _LOOT_MODAL_FOOTER_RE.match(line)
        ]
        if not lines:
            return None
        cleaned = re.sub(r"\s+", " ", " ".join(lines)).strip()

    prefix_match = _LOOT_PREFIX_RE.match(cleaned)
    if prefix_match:
        had_prefix = True
    body = cleaned[prefix_match.end() :].strip() if prefix_match else cleaned
    body = body.rstrip("!.").strip()

    if not body:
        return None

    if body.lower().startswith("cash"):
        cash_reading = parse_cash(body)
        if cash_reading is not None and cash_reading.amount > 0:
            return LootReading(
                kind=LootKind.CASH,
                item_name=None,
                quantity=1,
                cash_amount=cash_reading.amount,
                raw_text=text,
            )
        return None

    cash_sym_match = _LOOT_CASH_SYM_RE.match(body)
    if cash_sym_match:
        amount = _parse_integer_amount(cash_sym_match.group(1))
        if amount is not None and amount > 0:
            return LootReading(
                kind=LootKind.CASH,
                item_name=None,
                quantity=1,
                cash_amount=amount,
                raw_text=text,
            )
        return None

    cash_trailing_match = _LOOT_CASH_TRAILING_RE.match(body)
    if cash_trailing_match:
        amount = _parse_integer_amount(cash_trailing_match.group(1))
        if amount is not None and amount > 0:
            return LootReading(
                kind=LootKind.CASH,
                item_name=None,
                quantity=1,
                cash_amount=amount,
                raw_text=text,
            )
        return None

    if "$" in body:
        return None

    if not had_prefix and (len(body) > 80 or len(body.split()) > 10):
        return None

    if had_prefix:
        body = _LOOT_ARTICLE_RE.sub("", body).strip()

    quantity = 1
    item_name = body

    leading_qty = _LOOT_LEADING_QTY_RE.match(body)
    if leading_qty and len(leading_qty.group(1)) <= 12:
        quantity = int(leading_qty.group(1))
        item_name = leading_qty.group(2).strip()
    else:
        trailing_qty = _LOOT_TRAILING_QTY_RE.match(body)
        if trailing_qty and len(trailing_qty.group(2)) <= 12:
            item_name = trailing_qty.group(1).strip()
            quantity = int(trailing_qty.group(2))
        else:
            paren_qty = _LOOT_PAREN_QTY_RE.match(body)
            if paren_qty and len(paren_qty.group(2).replace(",", "")) <= 12:
                item_name = paren_qty.group(1).strip()
                quantity = int(paren_qty.group(2).replace(",", ""))

    if quantity <= 0:
        return None

    for _ in range(3):
        stripped = _LOOT_COLOR_TAG_RE.sub("", item_name).strip()
        stripped = _LOOT_CRAFT_PREFIX_RE.sub("", stripped).strip()
        if stripped == item_name:
            break
        item_name = stripped

    alnum_count = sum(1 for ch in item_name if ch.isalnum())
    has_letter = any(ch.isalpha() for ch in item_name)
    if alnum_count < 2 or not has_letter:
        return None

    return LootReading(
        kind=LootKind.ITEM,
        item_name=item_name,
        quantity=quantity,
        cash_amount=0,
        raw_text=text,
    )

