from __future__ import annotations

from difflib import SequenceMatcher
import json
from pathlib import Path
import re
from typing import Iterable, Optional, Protocol, Union

from df_tracker.core.models import CatalogItem, CatalogMatch, OcrAliasRecord

DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / "df_items.json"

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_WHITESPACE_RE = re.compile(r"\s+")

# DF1 bitmap font commonly confuses l/I/1, O/0, S/5, B/8, and rn/m in loot popups.
_OCR_HOMOGLYPH_TABLE = str.maketrans(
    {"l": "1", "i": "1", "o": "0", "s": "5", "b": "8"}
)
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
_DIGIT_GROUP_RE = re.compile(r"\d+")
_CLOTHING_COLOR_PREFIXES: tuple[str, ...] = (
    "black",
    "white",
    "red",
    "blue",
    "green",
    "yellow",
    "brown",
    "grey",
    "gray",
    "tan",
    "khaki",
    "camo",
    "purple",
    "pink",
    "orange",
    "olive",
    "navy",
    "dark",
    "light",
    "gold",
    "silver",
    "bloody",
    "dirty",
    "torn",
)
_CLOTHING_COLOR_PREFIXES_SORTED: tuple[str, ...] = tuple(
    sorted(_CLOTHING_COLOR_PREFIXES, key=len, reverse=True)
)


class AliasStore(Protocol):
    def upsert_ocr_alias(
        self, raw_text: str, canonical_name: str, timestamp: Optional[float] = None
    ) -> OcrAliasRecord: ...

    def list_ocr_aliases(self) -> list[OcrAliasRecord]: ...

    def delete_ocr_alias(self, raw_text: str) -> bool: ...


def normalize_alias_key(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text.strip()).casefold()


def normalize_item_key(text: str) -> str:
    return _NON_ALNUM_RE.sub("", text.strip().lower())


def _ocr_fold(normalized_key: str) -> str:
    return normalized_key.replace("rn", "m").translate(_OCR_HOMOGLYPH_TABLE)


def _extract_years(norm_key: str) -> tuple[str, ...]:
    return tuple(_YEAR_RE.findall(norm_key))


def _extract_numeric_signature(norm_key: str) -> tuple[str, ...]:
    # Undo OCR letter/digit confusions (0->o, 1->i) strictly when bounded by letters
    # on both sides so "CHRISTMASST0CKING2024" keeps ("2024",) while "AA-12" / "10 Gauge" stay intact.
    cleaned = re.sub(r"(?<=[a-z])0(?=[a-z])", "o", norm_key)
    cleaned = re.sub(r"(?<=[a-z])1(?=[a-z])", "i", cleaned)
    return tuple(_DIGIT_GROUP_RE.findall(cleaned))


def _levenshtein_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, start=1):
        curr = [i]
        for j, ch_b in enumerate(b, start=1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


class ItemCatalog:
    def __init__(
        self,
        items: Optional[Iterable[CatalogItem]] = None,
        catalog_path: Optional[Union[Path, str]] = None,
        db: Optional[AliasStore] = None,
        fuzzy_threshold: float = 0.80,
    ) -> None:
        self._db = db
        self._fuzzy_threshold = float(fuzzy_threshold)
        self._items: list[CatalogItem] = []
        self._by_normalized: dict[str, CatalogItem] = {}
        self._by_ocr_folded: dict[str, list[CatalogItem]] = {}
        self._aliases: dict[str, str] = {}
        self._session_match_cache: dict[str, CatalogMatch] = {}

        loaded_items = (
            list(items)
            if items is not None
            else self._load_items_from_json(
                Path(catalog_path) if catalog_path is not None else DEFAULT_CATALOG_PATH
            )
        )
        for item in loaded_items:
            self._index_item(item)

        if self._db is not None:
            self.reload_aliases()

    @staticmethod
    def _load_items_from_json(path: Path) -> list[CatalogItem]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw_items = payload.get("items", payload) if isinstance(payload, dict) else payload
        result: list[CatalogItem] = []
        for entry in raw_items:
            name = str(entry["name"]).strip()
            norm = str(entry.get("normalized_name") or normalize_item_key(name))
            result.append(
                CatalogItem(
                    name=name,
                    normalized_name=norm,
                    category=str(entry.get("category") or "misc"),
                    scrap_value=int(entry.get("scrap_value") or 0),
                    enhance_price=(
                        int(entry["enhance_price"])
                        if entry.get("enhance_price") is not None
                        else None
                    ),
                    non_transferable=bool(entry.get("non_transferable", False)),
                    page=str(entry.get("page") or ""),
                )
            )
        return result

    def _index_item(self, item: CatalogItem) -> None:
        norm = item.normalized_name or normalize_item_key(item.name)
        if not norm or norm in self._by_normalized:
            return
        indexed = (
            item
            if item.normalized_name == norm
            else CatalogItem(
                name=item.name,
                normalized_name=norm,
                category=item.category,
                scrap_value=item.scrap_value,
                enhance_price=item.enhance_price,
                non_transferable=item.non_transferable,
                page=item.page,
            )
        )
        self._items.append(indexed)
        self._by_normalized[norm] = indexed
        folded = _ocr_fold(norm)
        self._by_ocr_folded.setdefault(folded, []).append(indexed)

    def __len__(self) -> int:
        return len(self._items)

    def all_items(self) -> list[CatalogItem]:
        return list(self._items)

    def get_item(self, name: str) -> Optional[CatalogItem]:
        norm = normalize_item_key(name)
        if not norm:
            return None
        item = self._by_normalized.get(norm)
        if item is not None:
            return item
        if norm.endswith("bullets"):
            return self._by_normalized.get(norm[:-7] + "ammo")
        if norm.endswith("ammo"):
            return self._by_normalized.get(norm[:-4] + "bullets")
        return None

    def register_market_names(self, names: Iterable[str]) -> int:
        preferred: dict[str, str] = {}
        for raw_name in names:
            clean = str(raw_name or "").strip()
            if not clean:
                continue
            norm = normalize_item_key(clean)
            if not norm or norm in self._by_normalized:
                continue
            prev = preferred.get(norm)
            if prev is None or (prev.isupper() and not clean.isupper()):
                preferred[norm] = clean
        added = 0
        for norm, display_name in preferred.items():
            self._index_item(
                CatalogItem(
                    name=display_name,
                    normalized_name=norm,
                    category="market",
                    scrap_value=0,
                )
            )
            added += 1
        if added > 0:
            self._session_match_cache.clear()
        return added

    def reload_aliases(self) -> None:
        new_aliases: dict[str, str] = {}
        if self._db is not None:
            for record in self._db.list_ocr_aliases():
                alias_key = normalize_alias_key(record.raw_text)
                if alias_key:
                    new_aliases[alias_key] = record.canonical_name
        self._aliases = new_aliases
        self._session_match_cache.clear()

    def learn_alias(
        self, raw_text: str, canonical_name: str, timestamp: Optional[float] = None
    ) -> str:
        alias_key = normalize_alias_key(raw_text)
        if not alias_key:
            raise ValueError("Alias raw_text must not be empty")
        cleaned_target = canonical_name.strip()
        if not cleaned_target:
            raise ValueError("Alias canonical_name must not be empty")

        catalog_item = self.get_item(cleaned_target)
        resolved_name = catalog_item.name if catalog_item is not None else cleaned_target
        self._aliases[alias_key] = resolved_name
        self._session_match_cache.clear()
        if self._db is not None:
            self._db.upsert_ocr_alias(alias_key, resolved_name, timestamp=timestamp)
        return resolved_name

    def remove_alias(self, raw_text: str) -> bool:
        alias_key = normalize_alias_key(raw_text)
        removed = self._aliases.pop(alias_key, None) is not None
        self._session_match_cache.clear()
        if self._db is not None:
            removed = self._db.delete_ocr_alias(alias_key) or removed
        return removed

    def list_aliases(self) -> dict[str, str]:
        return dict(self._aliases)

    def match(self, raw_text: str) -> Optional[CatalogMatch]:
        if not raw_text or not raw_text.strip():
            return None

        alias_key = normalize_alias_key(raw_text)
        target_name = self._aliases.get(alias_key)
        if target_name is not None:
            target_item = self.get_item(target_name)
            if target_item is None:
                target_item = CatalogItem(
                    name=target_name,
                    normalized_name=normalize_item_key(target_name),
                    category="unknown",
                    scrap_value=0,
                )
            return CatalogMatch(
                item=target_item,
                match_type="alias",
                confidence=1.0,
                query=raw_text,
            )

        norm_key = normalize_item_key(raw_text)
        if not norm_key or not any(ch.isalpha() for ch in norm_key):
            return None

        exact_item = self._by_normalized.get(norm_key)
        if exact_item is None:
            # In-game popups & DFProfiler say "Rifle/Handgun Bullets" while wiki catalog uses "Ammo".
            if norm_key.endswith("bullets"):
                exact_item = self._by_normalized.get(norm_key[:-7] + "ammo")
            elif norm_key.endswith("ammo"):
                exact_item = self._by_normalized.get(norm_key[:-4] + "bullets")
        if exact_item is not None:
            return CatalogMatch(
                item=exact_item,
                match_type="exact",
                confidence=1.0,
                query=raw_text,
            )

        clothing_item = self._match_clothing_color_variant(raw_text, norm_key)
        if clothing_item is not None:
            return CatalogMatch(
                item=clothing_item,
                match_type="exact",
                confidence=1.0,
                query=raw_text,
            )

        cached = self._session_match_cache.get(norm_key)
        if cached is not None:
            return CatalogMatch(
                item=cached.item,
                match_type=cached.match_type,
                confidence=cached.confidence,
                query=raw_text,
            )

        query_years = _extract_years(norm_key)
        query_digits = _extract_numeric_signature(norm_key)
        folded_key = _ocr_fold(norm_key)
        folded_candidates = self._by_ocr_folded.get(folded_key)
        if folded_candidates:
            best_item: Optional[CatalogItem] = None
            best_raw_ratio = 0.0
            for candidate in folded_candidates:
                if query_years and _extract_years(candidate.normalized_name) != query_years:
                    continue
                raw_ratio = SequenceMatcher(
                    None, norm_key, candidate.normalized_name
                ).ratio()
                if raw_ratio > best_raw_ratio:
                    best_raw_ratio = raw_ratio
                    best_item = candidate
            if best_item is not None and best_raw_ratio >= 0.65:
                confidence = round(min(0.97, 0.80 + 0.17 * best_raw_ratio), 4)
                result = CatalogMatch(
                    item=best_item,
                    match_type="fuzzy",
                    confidence=confidence,
                    query=raw_text,
                )
                if confidence >= 0.88:
                    self._session_match_cache[norm_key] = result
                return result

        if len(norm_key) < 3:
            return None

        best_fuzzy: Optional[CatalogItem] = None
        best_score = 0.0
        query_len = len(norm_key)

        for candidate in self._items:
            cand_norm = candidate.normalized_name
            cand_len = len(cand_norm)
            shorter = min(query_len, cand_len)
            longer = max(query_len, cand_len)
            if shorter / longer < 0.65:
                continue

            # Year & model-number guards prevent collapsing e.g. 2024 stockings into 2025 or generic.
            cand_years = _extract_years(cand_norm)
            if query_years != cand_years:
                continue
            cand_digits = _extract_numeric_signature(cand_norm)
            if query_digits and cand_digits and query_digits != cand_digits:
                continue

            raw_ratio = SequenceMatcher(None, norm_key, cand_norm).ratio()
            cand_folded = _ocr_fold(cand_norm)
            folded_ratio = SequenceMatcher(None, folded_key, cand_folded).ratio()
            if raw_ratio < 0.70 and folded_ratio < 0.85:
                continue
            score = max(raw_ratio, folded_ratio * 0.97)

            if shorter <= 5:
                if score < 0.82 or _levenshtein_distance(norm_key, cand_norm) > 1:
                    continue
            elif score < self._fuzzy_threshold:
                continue

            if score > best_score:
                best_score = score
                best_fuzzy = candidate

        if best_fuzzy is not None:
            result = CatalogMatch(
                item=best_fuzzy,
                match_type="fuzzy",
                confidence=round(min(0.99, best_score), 4),
                query=raw_text,
            )
            if result.confidence >= 0.88:
                self._session_match_cache[norm_key] = result
            return result

        return None

    def _match_clothing_color_variant(
        self, raw_text: str, norm_key: str
    ) -> Optional[CatalogItem]:
        tokens = _WHITESPACE_RE.sub(" ", raw_text.strip().lower()).split(" ")
        for strip_count in (1, 2):
            if len(tokens) > strip_count and all(
                tok in _CLOTHING_COLOR_PREFIXES for tok in tokens[:strip_count]
            ):
                rem_key = normalize_item_key(" ".join(tokens[strip_count:]))
                if len(rem_key) >= 4:
                    cand = self._by_normalized.get(rem_key)
                    if cand is not None and cand.category.startswith("clothing_"):
                        return cand

        rem = norm_key
        for _ in range(2):
            matched_prefix = ""
            for prefix in _CLOTHING_COLOR_PREFIXES_SORTED:
                if rem.startswith(prefix) and len(rem) - len(prefix) >= 4:
                    matched_prefix = prefix
                    break
            if not matched_prefix:
                break
            rem = rem[len(matched_prefix) :]
            cand = self._by_normalized.get(rem)
            if cand is not None and cand.category.startswith("clothing_"):
                return cand
        return None
