from __future__ import annotations

import json
from pathlib import Path


def test_bundled_df_items_json_contains_over_600_real_df1_items_with_required_fields():
    catalog_path = (
        Path(__file__).resolve().parent.parent
        / "df_tracker"
        / "data"
        / "df_items.json"
    )
    assert catalog_path.exists()

    payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    items = payload["items"]
    assert len(items) >= 600
    assert payload["item_count"] == len(items)

    names = {item["name"] for item in items}
    normalized_names = [item["normalized_name"] for item in items]
    assert len(normalized_names) == len(set(normalized_names))

    for item in items:
        assert isinstance(item["name"], str) and item["name"].strip()
        assert isinstance(item["normalized_name"], str) and item["normalized_name"].strip()
        assert isinstance(item["category"], str) and item["category"].strip()
        assert isinstance(item["scrap_value"], int) and item["scrap_value"] >= 0

    required_items = {
        "AA-12": 48450,
        "AK 47": 19250,
        "475 Magnum": 48450,
        "Antibiotics": 45,
        "Bandages": 140,
    }
    by_name = {item["name"]: item for item in items}
    for name, expected_scrap in required_items.items():
        assert name in by_name
        assert by_name[name]["scrap_value"] == expected_scrap

    assert "5.56mm Rifle Ammo" in names
    assert "12 Gauge Shells" in names
    assert "Canned Beans" in names
    assert "Wooden Planks" in names

    categories = {item["category"] for item in items}
    assert any(cat.startswith("weapon_") for cat in categories)
    assert any(cat.startswith("ammo") for cat in categories)
    assert "food" in categories
    assert "medical" in categories
    assert "misc" in categories


def test_item_catalog_resolves_exact_and_case_punctuation_variants():
    from df_tracker.data.item_catalog import ItemCatalog

    catalog = ItemCatalog()
    assert len(catalog) >= 600

    exact = catalog.match("AA-12")
    assert exact is not None
    assert exact.item.name == "AA-12"
    assert exact.item.scrap_value == 48450
    assert exact.match_type == "exact"
    assert exact.confidence == 1.0

    case_insensitive = catalog.match("  aa 12 ")
    assert case_insensitive is not None
    assert case_insensitive.item.name == "AA-12"
    assert case_insensitive.match_type == "exact"


def test_item_catalog_resolves_fuzzy_ocr_misspellings_and_rejects_gibberish():
    from df_tracker.data.item_catalog import ItemCatalog

    catalog = ItemCatalog()

    homoglyph_weapon = catalog.match("AA-l2")
    assert homoglyph_weapon is not None
    assert homoglyph_weapon.item.name == "AA-12"
    assert homoglyph_weapon.match_type == "fuzzy"
    assert 0.8 <= homoglyph_weapon.confidence < 1.0

    misspelled_ammo = catalog.match("5.56mm Rlfle Ammo")
    assert misspelled_ammo is not None
    assert misspelled_ammo.item.name == "5.56mm Rifle Ammo"
    assert misspelled_ammo.match_type == "fuzzy"

    typo_med = catalog.match("Antiboitics")
    assert typo_med is not None
    assert typo_med.item.name == "Antibiotics"

    assert catalog.match("") is None
    assert catalog.match("   ") is None
    assert catalog.match("zxqvblarg 9999") is None
    assert catalog.match("qwertyuiop asdfgh") is None
    assert catalog.match("!!!") is None


def test_item_catalog_persists_and_reloads_case_insensitive_learned_ocr_aliases(tmp_path):
    from df_tracker.data.database import Database
    from df_tracker.data.item_catalog import ItemCatalog

    db_path = tmp_path / "aliases.db"
    with Database(db_path) as db:
        catalog = ItemCatalog(db=db)
        assert catalog.match("Weird OCR Junk 42") is None

        catalog.learn_alias("  Weird   OCR Junk 42 ", "AA-12")
        resolved = catalog.match("weird ocr junk 42")
        assert resolved is not None
        assert resolved.item.name == "AA-12"
        assert resolved.match_type == "alias"
        assert resolved.confidence == 1.0

    with Database(db_path) as db_reloaded:
        reloaded = ItemCatalog(db=db_reloaded)
        resolved_after_reload = reloaded.match("WEIRD OCR JUNK 42")
        assert resolved_after_reload is not None
        assert resolved_after_reload.item.name == "AA-12"
        assert resolved_after_reload.match_type == "alias"


def test_valuation_engine_computes_per_item_badges_and_session_totals():
    from df_tracker.core.models import ValuationAction
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.item_catalog import ItemCatalog

    prices = {
        "AA-12": 75_000,
        "AK 47": 15_000,
        "5.56mm Rifle Ammo": 15,
    }
    catalog = ItemCatalog()
    engine = ValuationEngine(catalog=catalog, price_lookup=prices.get)

    cash_entry = engine.add_raw_loot("You found $2,500", timestamp=100.0)
    assert cash_entry is not None
    assert cash_entry.kind == "cash"
    assert cash_entry.cash_value == 2_500
    assert cash_entry.best_action == ValuationAction.CASH

    aa12_entry = engine.add_raw_loot("Found: AA-l2", timestamp=105.0)
    assert aa12_entry is not None
    assert aa12_entry.item_name == "AA-12"
    assert aa12_entry.scrap_value == 48_450
    assert aa12_entry.market_value == 75_000
    assert aa12_entry.best_value == 75_000
    assert aa12_entry.best_action == ValuationAction.SELL

    ak47_entry = engine.add_raw_loot("Found: AK 47", timestamp=110.0)
    assert ak47_entry is not None
    assert ak47_entry.item_name == "AK 47"
    assert ak47_entry.scrap_value == 19_250
    assert ak47_entry.market_value == 15_000
    assert ak47_entry.best_value == 19_250
    assert ak47_entry.best_action == ValuationAction.SCRAP

    ammo_entry = engine.add_raw_loot("Found: 100x 5.56mm Rlfle Ammo", timestamp=115.0)
    assert ammo_entry is not None
    assert ammo_entry.item_name == "5.56mm Rifle Ammo"
    assert ammo_entry.quantity == 100
    assert ammo_entry.scrap_value == 200
    assert ammo_entry.market_value == 1_500
    assert ammo_entry.best_value == 1_500
    assert ammo_entry.best_action == ValuationAction.SELL

    unknown_entry = engine.add_raw_loot("Found: Zxqvblarg Widget", timestamp=120.0)
    assert unknown_entry is not None
    assert unknown_entry.item_name == "Zxqvblarg Widget"
    assert unknown_entry.scrap_value == 0
    assert unknown_entry.market_value == 0
    assert unknown_entry.best_value == 0
    assert unknown_entry.best_action == ValuationAction.UNKNOWN

    summary = engine.summary()
    assert summary.cash_total == 2_500
    assert summary.scrap_total == 48_450 + 19_250 + 200
    assert summary.market_sell_total == 75_000 + 15_000 + 1_500
    assert summary.best_loot_total == 75_000 + 19_250 + 1_500
    assert summary.best_combined_total == 2_500 + 75_000 + 19_250 + 1_500
    assert summary.item_count == 4
    assert summary.unknown_count == 1


def test_valuation_engine_offline_scrap_stands_when_market_price_missing():
    from df_tracker.core.models import ValuationAction
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.item_catalog import ItemCatalog

    engine = ValuationEngine(catalog=ItemCatalog(), price_lookup=lambda _name: None)
    entry = engine.add_raw_loot("Found: AA-12", timestamp=200.0)
    assert entry is not None
    assert entry.scrap_value == 48_450
    assert entry.market_value == 0
    assert entry.market_unit_price is None
    assert entry.best_value == 48_450
    assert entry.best_action == ValuationAction.SCRAP

    summary = engine.summary()
    assert summary.scrap_total == 48_450
    assert summary.market_sell_total == 0
    assert summary.best_combined_total == 48_450


def test_valuation_engine_recalculates_after_item_correction_and_alias_save(tmp_path):
    from df_tracker.core.models import SessionRecord, ValuationAction
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.database import Database
    from df_tracker.data.item_catalog import ItemCatalog

    prices = {"AA-12": 75_000}
    db_path = tmp_path / "valuation.db"
    with Database(db_path) as db:
        session = db.create_session(SessionRecord(started_at=1_000.0))
        assert session.id is not None

        catalog = ItemCatalog(db=db)
        engine = ValuationEngine(
            catalog=catalog,
            price_lookup=prices.get,
            db=db,
            session_id=session.id,
        )

        first = engine.add_raw_loot("Found: G@rbage-12", timestamp=1_010.0)
        second = engine.add_raw_loot("Found: G@rbage-12", timestamp=1_020.0)
        third = engine.add_raw_loot("Found: Blurry Med", timestamp=1_030.0)
        assert first is not None and second is not None and third is not None
        assert first.best_action == ValuationAction.UNKNOWN
        assert engine.summary().scrap_total == 0
        assert engine.summary().unknown_count == 3

        corrected = engine.correct_entry(0, "AA-12", learn_alias=True)
        assert corrected.item_name == "AA-12"
        assert corrected.corrected is True
        assert corrected.scrap_value == 48_450
        assert corrected.market_value == 75_000
        assert corrected.best_action == ValuationAction.SELL

        after_correction = engine.summary()
        assert after_correction.scrap_total == 96_900
        assert after_correction.market_sell_total == 150_000
        assert after_correction.best_combined_total == 150_000
        assert after_correction.unknown_count == 1

        after_alias = engine.learn_alias_and_recalculate("Blurry Med", "Bandages")
        assert after_alias.scrap_total == 96_900 + 140
        assert after_alias.market_sell_total == 150_000
        assert after_alias.best_combined_total == 150_000 + 140
        assert after_alias.unknown_count == 0

        persisted_events = db.list_loot_events(session.id)
        assert len(persisted_events) == 3
        assert persisted_events[0].item_name == "AA-12"
        assert persisted_events[0].corrected is True
        assert persisted_events[1].item_name == "AA-12"
        assert persisted_events[2].item_name == "Bandages"
        assert persisted_events[2].best_action == "SCRAP"


def test_item_catalog_aliases_bullets_ammo_swap_and_edge_cases(tmp_path):
    import pytest
    from df_tracker.core.models import CatalogItem
    from df_tracker.data.database import Database
    from df_tracker.data.item_catalog import ItemCatalog

    items = [
        CatalogItem(name="5.56mm Rifle Ammo", normalized_name="556mmrifleammo", category="ammo_rifle", scrap_value=2),
        CatalogItem(name="5.56mm Rifle Ammo Dup", normalized_name="556mmrifleammo", category="ammo_rifle", scrap_value=9),
        CatalogItem(name="9mm Handgun Bullets", normalized_name="9mmhandgunbullets", category="ammo_handgun", scrap_value=1),
        CatalogItem(name="Axe", normalized_name="axe", category="weapon_melee", scrap_value=10),
        CatalogItem(name="Al01", normalized_name="al01", category="misc", scrap_value=1),
        CatalogItem(name="A1O1", normalized_name="a1o1", category="misc", scrap_value=2),
    ]
    with Database(tmp_path / "cat_edge.db") as db:
        catalog = ItemCatalog(items=items, db=db)
        assert len(catalog) == 5
        assert catalog.get_item("") is None

        bullets_match = catalog.match("5.56mm Rifle Bullets")
        assert bullets_match is not None
        assert bullets_match.item.name == "5.56mm Rifle Ammo"

        ammo_match = catalog.match("9mm Handgun Ammo")
        assert ammo_match is not None
        assert ammo_match.item.name == "9mm Handgun Bullets"

        homoglyph_match = catalog.match("A101")
        assert homoglyph_match is not None
        assert homoglyph_match.match_type == "fuzzy"

        assert catalog.match("ax") is None
        assert catalog.match("azzz") is None

        with pytest.raises(ValueError):
            catalog.learn_alias("   ", "Axe")
        with pytest.raises(ValueError):
            catalog.learn_alias("bad", "   ")

        catalog.learn_alias("Ghost Item", "Custom Unknown Item")
        assert catalog.list_aliases()["ghost item"] == "Custom Unknown Item"
        unknown_alias_match = catalog.match("Ghost Item")
        assert unknown_alias_match is not None
        assert unknown_alias_match.item.category == "unknown"
        assert catalog.remove_alias("Ghost Item") is True
        assert catalog.remove_alias("Ghost Item") is False


def test_valuation_resolves_comma_qty_ammo_and_seasonal_items():
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.item_catalog import ItemCatalog

    catalog = ItemCatalog()
    engine = ValuationEngine(
        catalog=catalog,
        price_lookup=lambda name: {".55 Handgun Ammo": 9, "Christmas Stocking": 45000}.get(name),
    )

    ammo = engine.add_raw_loot("ITEM FOUND\n55 HANDGUN BULLETS [1,559]\nYES [E]")
    assert ammo is not None
    assert ammo.item_name == ".55 Handgun Ammo"
    assert ammo.quantity == 1559
    assert ammo.scrap_value > 0
    assert ammo.market_value == 1559 * 9

    stocking = engine.add_raw_loot("ITEM FOUND\nCHRISTMAS STOCKING\nYES [E]")
    assert stocking is not None
    assert stocking.item_name == "Christmas Stocking"
    assert stocking.market_value == 45000


def test_evaluate_loot_verdict_and_discarded_item_excluded_from_totals():
    from df_tracker.core.models import ValuationAction
    from df_tracker.core.valuation import ValuationEngine, evaluate_loot_verdict
    from df_tracker.data.item_catalog import ItemCatalog

    assert evaluate_loot_verdict(14_000, ValuationAction.SELL, 10_000) == (
        "TAKE (SELL $14.0K)",
        "take",
    )
    assert evaluate_loot_verdict(2_000, ValuationAction.SELL, 10_000) == (
        "SKIP (< $10K)",
        "skip",
    )
    assert evaluate_loot_verdict(50_000, ValuationAction.SELL, 10_000, discarded=True) == (
        "DISCARDED",
        "discarded",
    )
    assert evaluate_loot_verdict(500, ValuationAction.CASH, 10_000)[1] == "take"

    engine = ValuationEngine(
        catalog=ItemCatalog(),
        price_lookup=lambda name: {"AA-12": 75_000}.get(name),
    )
    engine.add_raw_loot("ITEM FOUND\nAA-12\nYES [E]")
    assert engine.summary().best_loot_total == 75_000
    updated = engine.mark_entry_discarded(0, True)
    assert updated is not None and updated.discarded is True
    assert len(engine.entries_view) == 1
    assert engine.summary().best_loot_total == 0
    assert engine.summary().best_combined_total == 0


