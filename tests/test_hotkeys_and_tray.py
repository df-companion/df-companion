from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_parse_hotkey_string_maps_modifiers_and_virtual_keys() -> None:
    from df_tracker.ui.hotkeys import (
        MOD_ALT,
        MOD_CONTROL,
        MOD_NOREPEAT,
        MOD_SHIFT,
        parse_hotkey_string,
    )

    mods, vk = parse_hotkey_string("Alt+Shift+O")
    assert mods == (MOD_ALT | MOD_SHIFT | MOD_NOREPEAT)
    assert vk == ord("O")

    mods_f, vk_f = parse_hotkey_string("Shift+F")
    assert mods_f == (MOD_SHIFT | MOD_NOREPEAT)
    assert vk_f == ord("F")

    mods_ctrl, vk_f8 = parse_hotkey_string("Ctrl+Alt+F8")
    assert mods_ctrl == (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT)
    assert vk_f8 == 0x77

    with pytest.raises(ValueError):
        parse_hotkey_string("")

    with pytest.raises(ValueError):
        parse_hotkey_string("Alt+Shift")


def test_hotkey_manager_registers_dispatches_rebinds_and_handles_unavailable_hotkeys(
    qapp: QApplication,
) -> None:
    from df_tracker.ui.hotkeys import DEFAULT_HOTKEYS, GlobalHotkeyManager

    class FakeHotkeyBackend:
        def __init__(self, fail_vks: set[int] | None = None) -> None:
            self.fail_vks = fail_vks or set()
            self.registered: dict[int, tuple[int, int]] = {}
            self.unregistered: list[int] = []

        def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
            if vk in self.fail_vks:
                return False
            self.registered[hotkey_id] = (modifiers, vk)
            return True

        def unregister_hotkey(self, hotkey_id: int) -> bool:
            self.unregistered.append(hotkey_id)
            return self.registered.pop(hotkey_id, None) is not None

    backend = FakeHotkeyBackend(fail_vks={ord("L")})
    manager = GlobalHotkeyManager(backend=backend, install_native_filter=False)
    triggered: list[str] = []
    manager.hotkey_triggered.connect(triggered.append)

    results = manager.register_bindings(DEFAULT_HOTKEYS)
    assert results["toggle_overlay"] is True
    assert results["toggle_dashboard"] is True
    assert results["toggle_pause"] is True
    assert results["manual_loot"] is True
    assert results["toggle_lock"] is False
    assert "toggle_lock" in manager.failed_actions

    overlay_id = manager.hotkey_id_for_action("toggle_overlay")
    assert overlay_id is not None
    assert manager.dispatch_hotkey_id(overlay_id) is True
    assert triggered == ["toggle_overlay"]
    assert manager.dispatch_hotkey_id(99999) is False

    backend.fail_vks.clear()
    updated = dict(DEFAULT_HOTKEYS)
    updated["toggle_lock"] = "Alt+Shift+K"
    rebound = manager.register_bindings(updated)
    assert rebound["toggle_lock"] is True
    assert manager.failed_actions == []

    lock_id = manager.hotkey_id_for_action("toggle_lock")
    assert lock_id is not None
    assert manager.dispatch_hotkey_id(lock_id) is True
    assert triggered == ["toggle_overlay", "toggle_lock"]

    manager.unregister_all()
    assert backend.registered == {}


def test_audio_alert_player_emits_chime_and_respects_mute() -> None:
    from df_tracker.ui.hotkeys import AlertAudioPlayer

    played: list[tuple[int, int]] = []
    player = AlertAudioPlayer(
        beep_fn=lambda freq, dur: played.append((freq, dur)),
        async_playback=False,
    )

    assert player.play_alert("5m") is True
    assert player.play_alert("1m") is True
    assert player.play_alert("expired") is True
    assert len(played) >= 4

    count_before_mute = len(played)
    player.set_muted(True)
    assert player.is_muted is True
    assert player.play_alert("expired") is False
    assert len(played) == count_before_mute


def test_tray_controller_creates_icon_emits_quick_actions_and_updates_dynamic_labels(
    qapp: QApplication,
) -> None:
    from df_tracker.ui.tray import TrayController, create_app_icon

    icon = create_app_icon()
    assert not icon.isNull()

    tray = TrayController()
    try:
        events: list[str] = []
        tray.toggle_dashboard_requested.connect(lambda: events.append("dashboard"))
        tray.toggle_overlay_requested.connect(lambda: events.append("overlay"))
        tray.toggle_pause_requested.connect(lambda: events.append("pause"))
        tray.toggle_lock_requested.connect(lambda: events.append("lock"))
        tray.manual_loot_requested.connect(lambda: events.append("loot"))
        tray.quit_requested.connect(lambda: events.append("quit"))

        tray.dashboard_action.trigger()
        tray.overlay_action.trigger()
        tray.pause_action.trigger()
        tray.lock_action.trigger()
        tray.manual_loot_action.trigger()
        tray.quit_action.trigger()

        assert events == ["dashboard", "overlay", "pause", "lock", "loot", "quit"]

        tray.set_paused_state(True)
        assert "Resume" in tray.pause_action.text()
        tray.set_paused_state(False)
        assert "Pause" in tray.pause_action.text()

        tray.set_locked_state(True)
        assert "Unlock" in tray.lock_action.text()
        tray.set_locked_state(False)
        assert "Lock" in tray.lock_action.text()

        tray.show_notification("DF Tracker", "Timer expired")
    finally:
        tray.hide()
        tray.deleteLater()
        qapp.processEvents()

