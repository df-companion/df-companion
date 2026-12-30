import ast
from pathlib import Path

import pytest

from df_tracker.core.models import HudSource, LootKind
from df_tracker.core.ocr_parser import (
    parse_cash,
    parse_exp_boost,
    parse_inner_city_boost,
    parse_inner_city_xp,
    parse_loot_popup,
    parse_outpost_sidebar,
)


def test_parse_inner_city_xp_abbreviated_k_format():
    reading = parse_inner_city_xp("Lv. 179: 5,117K / 7,000K (73%)")

    assert reading is not None
    assert reading.level == 179
    assert reading.current_xp == 5_117_000
    assert reading.target_xp == 7_000_000
    assert reading.percent == 73.0
    assert reading.precision_step == 1_000
    assert reading.source == HudSource.INNER_CITY


def test_parse_inner_city_xp_full_integer_format():
    reading = parse_inner_city_xp("LEVEL 50: 120,000 / 250,000 (48%)")

    assert reading is not None
    assert reading.level == 50
    assert reading.current_xp == 120_000
    assert reading.target_xp == 250_000
    assert reading.percent == 48.0
    assert reading.precision_step == 1
    assert reading.source == HudSource.INNER_CITY


def test_parse_inner_city_xp_decimal_m_format():
    reading = parse_inner_city_xp("Lv. 325: 12.5M / 50.0M (25%)")

    assert reading is not None
    assert reading.level == 325
    assert reading.current_xp == 12_500_000
    assert reading.target_xp == 50_000_000
    assert reading.percent == 25.0
    assert reading.precision_step == 100_000
    assert reading.source == HudSource.INNER_CITY


def test_parse_inner_city_xp_decimal_b_and_no_dot_lv_formats():
    reading_b = parse_inner_city_xp("Lv. 400: 1.25B / 2.50B (50%)")
    assert reading_b is not None
    assert reading_b.level == 400
    assert reading_b.current_xp == 1_250_000_000
    assert reading_b.target_xp == 2_500_000_000
    assert reading_b.percent == 50.0
    assert reading_b.precision_step == 10_000_000

    reading_small = parse_inner_city_xp("Lv 12: 500 / 1,000 (50%)")
    assert reading_small is not None
    assert reading_small.level == 12
    assert reading_small.current_xp == 500
    assert reading_small.target_xp == 1_000
    assert reading_small.percent == 50.0
    assert reading_small.precision_step == 1


def test_parse_inner_city_xp_repairs_pipe_and_isolated_seven_slashes():
    pipe_reading = parse_inner_city_xp("Lv. 179: 5,117K | 7,000K (73%)")
    assert pipe_reading is not None
    assert pipe_reading.current_xp == 5_117_000
    assert pipe_reading.target_xp == 7_000_000
    assert pipe_reading.percent == 73.0

    seven_reading = parse_inner_city_xp("Lv. 179: 5,117K 7 7,000K (73%)")
    assert seven_reading is not None
    assert seven_reading.current_xp == 5_117_000
    assert seven_reading.target_xp == 7_000_000

    glued_seven_reading = parse_inner_city_xp("Lv. 325: 12.5M7 50.0M (25%)")
    assert glued_seven_reading is not None
    assert glued_seven_reading.current_xp == 12_500_000
    assert glued_seven_reading.target_xp == 50_000_000


def test_parse_inner_city_xp_repairs_dot_grouped_thousands():
    reading_k = parse_inner_city_xp("Lv. 179: 4.568K / 7.000K (65%)")
    assert reading_k is not None
    assert reading_k.current_xp == 4_568_000
    assert reading_k.target_xp == 7_000_000
    assert reading_k.percent == 65.0
    assert reading_k.precision_step == 1_000

    reading_full = parse_inner_city_xp("LEVEL 50: 120.000 / 250.000 (48%)")
    assert reading_full is not None
    assert reading_full.current_xp == 120_000
    assert reading_full.target_xp == 250_000
    assert reading_full.precision_step == 1


def test_parse_inner_city_xp_rejects_percent_mismatch_and_garbled_frames():
    assert parse_inner_city_xp("Lv. 179: 5,117 / 7,000K (73%)") is None
    assert parse_inner_city_xp("Lv. 325: 12.5 / 50.0M (25%)") is None
    assert parse_inner_city_xp("Lv. 179: 5,800K / 7,000K (73%)") is None
    assert parse_inner_city_xp("Lv. 1: 0 / 0 (0%)") is None
    assert parse_inner_city_xp("Lv. 179: 9,000K / 7,000K (28%)") is None
    assert parse_inner_city_xp("") is None
    assert parse_inner_city_xp("not an xp line") is None


def test_parse_inner_city_xp_allows_percent_within_three_point_tolerance():
    reading = parse_inner_city_xp("Lv. 179: 5,117K / 7,000K (76%)")
    assert reading is not None
    assert reading.current_xp == 5_117_000

    rejected = parse_inner_city_xp("Lv. 179: 5,117K / 7,000K (77%)")
    assert rejected is None


def test_parse_cash_standard_and_labeled_formats():
    assert parse_cash("$12,345").amount == 12_345
    assert parse_cash("Cash: $0").amount == 0
    assert parse_cash("$0").amount == 0
    assert parse_cash("Cash: $1,234,567").amount == 1_234_567
    assert parse_cash("$12.345").amount == 12_345


def test_parse_cash_repairs_dollar_misreads():
    assert parse_cash("S12,345").amount == 12_345
    assert parse_cash("Cash: S12,345").amount == 12_345
    assert parse_cash("Cash: 512,345").amount == 12_345
    assert parse_cash("Cash: 5 12,345").amount == 12_345
    assert parse_cash("Money: 512,345").amount == 12_345
    assert parse_cash("Cash: $512,345").amount == 512_345
    assert parse_cash("Cash: 12,345").amount == 12_345


def test_parse_cash_rejects_bare_numbers_negatives_and_garbled_tokens():
    assert parse_cash("512,345") is None
    assert parse_cash("12,345") is None
    assert parse_cash("179") is None
    assert parse_cash("-$500") is None
    assert parse_cash("$-500") is None
    assert parse_cash("Cash: -$100") is None
    assert parse_cash("Cash: -500") is None
    assert parse_cash("$12a34") is None
    assert parse_cash("$12,34") is None
    assert parse_cash("Cash: abc") is None
    assert parse_cash("FPS120") is None
    assert parse_cash("Sector 12") is None
    assert parse_cash("") is None
    assert parse_cash("Lv. 179: 5,117K / 7,000K (73%)") is None


def test_parse_outpost_sidebar_full_panel_with_boost_and_attack():
    sidebar_text = (
        "Athlete Level 179\n"
        "Health: 100 / 100\n"
        "5,117,625 / 7,000,000\n"
        "Cash: $0\n"
        "+50% Exp Boost\n"
        "OUTPOST IS UNDER ATTACK!\n"
    )
    reading = parse_outpost_sidebar(sidebar_text)

    assert reading is not None
    assert reading.level == 179
    assert reading.current_xp == 5_117_625
    assert reading.target_xp == 7_000_000
    assert reading.percent == 73.11
    assert reading.cash == 0
    assert reading.exp_boost_percent == 50
    assert reading.boost_multiplier == 1.5
    assert reading.outpost_under_attack is True

    xp = reading.to_xp_reading()
    assert xp is not None
    assert xp.level == 179
    assert xp.current_xp == 5_117_625
    assert xp.target_xp == 7_000_000
    assert xp.precision_step == 1
    assert xp.source == HudSource.OUTPOST_SIDEBAR


def test_parse_outpost_sidebar_without_boost_or_attack_and_with_ocr_glitches():
    sidebar_text = (
        "Soldier Level 50\n"
        "120.000 | 250.000\n"
        "Cash: S45,210\n"
    )
    reading = parse_outpost_sidebar(sidebar_text)

    assert reading is not None
    assert reading.level == 50
    assert reading.current_xp == 120_000
    assert reading.target_xp == 250_000
    assert reading.percent == 48.0
    assert reading.cash == 45_210
    assert reading.exp_boost_percent == 0
    assert reading.boost_multiplier == 1.0
    assert reading.outpost_under_attack is False


def test_parse_outpost_sidebar_rejects_empty_and_unrelated_text():
    assert parse_outpost_sidebar("") is None
    assert parse_outpost_sidebar("   \n  ") is None
    assert parse_outpost_sidebar("Welcome to Fairview\nPress Enter to chat") is None


def test_parse_loot_popup_cash_finds():
    r1 = parse_loot_popup("You found $450")
    assert r1 is not None
    assert r1.kind == LootKind.CASH
    assert r1.cash_amount == 450
    assert r1.item_name is None

    r2 = parse_loot_popup("$1,250 Cash")
    assert r2 is not None
    assert r2.kind == LootKind.CASH
    assert r2.cash_amount == 1_250

    r3 = parse_loot_popup("You found $1,250!")
    assert r3 is not None
    assert r3.kind == LootKind.CASH
    assert r3.cash_amount == 1_250

    r4 = parse_loot_popup("You found S450")
    assert r4 is not None
    assert r4.kind == LootKind.CASH
    assert r4.cash_amount == 450

    r5 = parse_loot_popup("Found: $750")
    assert r5 is not None
    assert r5.kind == LootKind.CASH
    assert r5.cash_amount == 750

    r6 = parse_loot_popup("You found 600 Cash")
    assert r6 is not None
    assert r6.kind == LootKind.CASH
    assert r6.cash_amount == 600


def test_parse_loot_popup_item_finds_with_and_without_quantities():
    r1 = parse_loot_popup("You found 45 x 5.56mm Rifle Ammo")
    assert r1 is not None
    assert r1.kind == LootKind.ITEM
    assert r1.item_name == "5.56mm Rifle Ammo"
    assert r1.quantity == 45
    assert r1.cash_amount == 0

    r2 = parse_loot_popup("Found: AA-12")
    assert r2 is not None
    assert r2.kind == LootKind.ITEM
    assert r2.item_name == "AA-12"
    assert r2.quantity == 1

    r3 = parse_loot_popup("Gasoline (500 ml)")
    assert r3 is not None
    assert r3.kind == LootKind.ITEM
    assert r3.item_name == "Gasoline (500 ml)"
    assert r3.quantity == 1

    r4 = parse_loot_popup("You found 12x 12 Gauge Shells")
    assert r4 is not None
    assert r4.kind == LootKind.ITEM
    assert r4.item_name == "12 Gauge Shells"
    assert r4.quantity == 12

    r5 = parse_loot_popup("You found an AA-12")
    assert r5 is not None
    assert r5.kind == LootKind.ITEM
    assert r5.item_name == "AA-12"
    assert r5.quantity == 1

    r6 = parse_loot_popup("Bandages x 3")
    assert r6 is not None
    assert r6.kind == LootKind.ITEM
    assert r6.item_name == "Bandages"
    assert r6.quantity == 3

    r7 = parse_loot_popup("You found\n45 x 5.56mm Rifle Ammo\nClick to take")
    assert r7 is not None
    assert r7.kind == LootKind.ITEM
    assert r7.item_name == "5.56mm Rifle Ammo"
    assert r7.quantity == 45

    r8 = parse_loot_popup("You found 12 Gauge Shells")
    assert r8 is not None
    assert r8.kind == LootKind.ITEM
    assert r8.item_name == "12 Gauge Shells"
    assert r8.quantity == 1


def test_parse_loot_popup_rejects_empty_nothing_and_non_loot_lines():
    assert parse_loot_popup("") is None
    assert parse_loot_popup("   ") is None
    assert parse_loot_popup("Nothing found") is None
    assert parse_loot_popup("You found nothing!") is None
    assert parse_loot_popup("Empty") is None
    assert parse_loot_popup("12345") is None
    assert parse_loot_popup("---") is None
    assert parse_loot_popup("Lv. 179: 5,117K / 7,000K (73%)") is None
    assert parse_loot_popup("OUTPOST IS UNDER ATTACK!") is None
    assert parse_loot_popup("You found -$50") is None


def test_parse_cash_handles_trailing_cash_label_and_uncolon_prefix():
    assert parse_cash("$1,250 Cash").amount == 1_250
    assert parse_cash("$1,250 Cash found").amount == 1_250
    assert parse_cash("Cash 512,345").amount == 12_345


def test_parse_cash_handles_preceding_s_words_and_labeled_five_thousands():
    assert parse_cash("Soldier $12,345").amount == 12_345
    assert parse_cash("Sold for S12,345").amount == 12_345
    assert parse_cash("S-Rank $450").amount == 450
    assert parse_cash("Cash: 5,000").amount == 5_000
    assert parse_cash("Cash: 50,000").amount == 50_000
    assert parse_cash("Cash: 500,000").amount == 500_000
    assert parse_cash("Cash: 500").amount == 500
    assert parse_cash("Cash: 50").amount == 0
    assert parse_cash("$1,250 Cash stolen").amount == 1_250
    assert parse_cash("$1,250 Cash Saved").amount == 1_250
    assert parse_cash("$0,000") is None
    assert parse_cash("$00") is None
    assert parse_cash("Cash -500") is None
    assert parse_cash("Cash -$500") is None
    assert parse_cash("Cash -S500") is None
    assert parse_cash("-S500") is None
    assert parse_cash("S-500") is None
    assert parse_cash("Cash: 512,34") is None


def test_parse_inner_city_xp_latest_lvl_mixed_exact_and_k_format():
    reading = parse_inner_city_xp("LVL 180: 509,739 / 7,000K (7%)")

    assert reading is not None
    assert reading.level == 180
    assert reading.current_xp == 509_739
    assert reading.target_xp == 7_000_000
    assert reading.percent == 7.0
    assert reading.precision_step == 1
    assert reading.source == HudSource.INNER_CITY


def test_parse_inner_city_xp_repairs_condensed_font_lvl_bracket_and_separator_glitches():
    r1 = parse_inner_city_xp("[VL 180: 509.739 / 7.000K [7%)")
    assert r1 is not None
    assert r1.level == 180
    assert r1.current_xp == 509_739
    assert r1.target_xp == 7_000_000
    assert r1.percent == 7.0
    assert r1.precision_step == 1

    r2 = parse_inner_city_xp("IVL 180: 509,739 / 7:000K (7%)")
    assert r2 is not None
    assert r2.level == 180
    assert r2.current_xp == 509_739
    assert r2.target_xp == 7_000_000
    assert r2.percent == 7.0
    assert r2.precision_step == 1

    r3 = parse_inner_city_xp("1VL 180. 509,739 / 7,000K (7%)")
    assert r3 is not None
    assert r3.level == 180
    assert r3.current_xp == 509_739
    assert r3.target_xp == 7_000_000
    assert r3.percent == 7.0
    assert r3.precision_step == 1

    r4 = parse_inner_city_xp("L.V.L 180: 509. 739 / 7. 000K (7%]")
    assert r4 is not None
    assert r4.level == 180
    assert r4.current_xp == 509_739
    assert r4.target_xp == 7_000_000
    assert r4.percent == 7.0
    assert r4.precision_step == 1

    r5 = parse_inner_city_xp("|VL 180: 509,739 | 7,000K [7%]")
    assert r5 is not None
    assert r5.level == 180
    assert r5.current_xp == 509_739
    assert r5.target_xp == 7_000_000
    assert r5.percent == 7.0
    assert r5.precision_step == 1


def test_parse_inner_city_xp_lvl_rejects_dropped_suffix_and_percent_mismatch():
    assert parse_inner_city_xp("LVL 180: 509,739 / 7,000 (7%)") is None
    assert parse_inner_city_xp("LVL 180: 5,117 / 7,000K (73%)") is None
    assert parse_inner_city_xp("LVL 180: 509,739 / 7,000K (11%)") is None
    assert parse_inner_city_xp("[VL 180: 509.739 / 7.000K [15%)") is None


def test_parse_inner_city_boost_and_exp_boost_formats():
    inner = parse_inner_city_boost("+312% EXP BOOST")
    assert inner is not None
    assert inner.exp_boost_percent == 312
    assert inner.boost_multiplier == 4.12

    outpost = parse_exp_boost("+50% Exp Boost")
    assert outpost is not None
    assert outpost.exp_boost_percent == 50
    assert outpost.boost_multiplier == 1.5

    multiline = parse_inner_city_boost(
        "+50% DAMAGE BOOST\n+312% EXP BOOST\n+35% SPEED BOOST"
    )
    assert multiline is not None
    assert multiline.exp_boost_percent == 312
    assert multiline.boost_multiplier == 4.12

    glitch = parse_inner_city_boost("+312% XP B00ST")
    assert glitch is not None
    assert glitch.exp_boost_percent == 312
    assert glitch.boost_multiplier == 4.12


def test_parse_inner_city_boost_rejects_non_exp_boosts_and_invalid_text():
    assert parse_inner_city_boost("+50% DAMAGE BOOST") is None
    assert parse_inner_city_boost("+35% SPEED BOOST") is None
    assert parse_inner_city_boost("-50% EXP BOOST") is None
    assert parse_inner_city_boost("") is None
    assert parse_inner_city_boost("LVL 180: 509,739 / 7,000K (7%)") is None


def test_core_and_data_packages_have_no_qt_or_win32_imports():
    root_dir = Path(__file__).resolve().parent.parent / "df_tracker"
    py_files = list((root_dir / "core").rglob("*.py")) + list(
        (root_dir / "data").rglob("*.py")
    )
    assert py_files

    forbidden_roots = {
        "PySide6",
        "PyQt5",
        "PyQt6",
        "win32api",
        "win32con",
        "win32gui",
        "win32process",
        "pywintypes",
        "ctypes",
    }

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    assert root not in forbidden_roots
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                assert root not in forbidden_roots


def test_core_package_has_no_qt_or_win32_imports():
    core_dir = Path(__file__).resolve().parent.parent / "df_tracker" / "core"
    py_files = list(core_dir.rglob("*.py"))
    assert py_files

    forbidden_roots = {
        "PySide6",
        "PyQt5",
        "PyQt6",
        "win32api",
        "win32con",
        "win32gui",
        "win32process",
        "pywintypes",
        "ctypes",
    }

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    assert root not in forbidden_roots
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                assert root not in forbidden_roots







@pytest.mark.parametrize("label", ["Level: 179", "Level 179", "Athlete Level : 179", "Lv. 179"])
def test_outpost_sidebar_level_accepts_optional_colon(label: str) -> None:
    from df_tracker.core.ocr_parser import parse_outpost_sidebar

    reading = parse_outpost_sidebar(f"{label}\n5,117,625 / 7,000,000\nCash: $1,000")

    assert reading is not None
    assert (reading.level, reading.current_xp, reading.cash) == (179, 5_117_625, 1_000)


def test_xp_banked_past_the_next_level_is_read_from_hud_and_sidebar() -> None:
    from df_tracker.core.ocr_parser import parse_inner_city_xp, parse_outpost_sidebar

    hud = parse_inner_city_xp("LVL 184: 21,521K / 7,000K [307%] ENERGY: 83%")
    assert hud is not None
    assert (hud.level, hud.current_xp, hud.percent) == (184, 21_521_000, 307.0)
    assert parse_inner_city_xp("LVL 184: 21,521K / 7,000K (207%)") is None

    sidebar = parse_outpost_sidebar("Level 184\n21,521,300 / 7,000,000")
    assert sidebar is not None
    assert (sidebar.current_xp, sidebar.target_xp) == (21_521_300, 7_000_000)


def test_parse_loot_popup_supports_comma_quantities_and_cash_found_header() -> None:
    ammo = parse_loot_popup("ITEM FOUND\n55 HANDGUN BULLETS [1,559]\nYES [E]")
    assert ammo is not None
    assert ammo.kind == LootKind.ITEM
    assert ammo.item_name == "55 HANDGUN BULLETS"
    assert ammo.quantity == 1559

    cash = parse_loot_popup("CASH FOUND\n$2,148\nWill you take it?\nYES [E]")
    assert cash is not None
    assert cash.kind == LootKind.CASH
    assert cash.cash_amount == 2148
