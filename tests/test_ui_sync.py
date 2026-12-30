"""Fresh samples, pinned reads and single-action observation. No live device."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import server, ui_semantics
from src.advanced_controller import AdvancedAndroidController, DeviceError
from src.automation import AutomationError
from src.models import Condition, Selector
from src.transport import CommandResult


@pytest.fixture(autouse=True)
def no_input_daemon(controller, monkeypatch):
    monkeypatch.setattr(controller, "native_input", lambda: None)
    monkeypatch.setattr("uiautomator2.connect", Mock(side_effect=RuntimeError("offline fixture")))
    monkeypatch.setattr(controller, "adb_result", Mock(side_effect=AssertionError("unexpected device IO")))


def record_reads(controller, monkeypatch):
    device = controller._u2_device
    read = Mock(wraps=device.dump_hierarchy)
    monkeypatch.setattr(device, "dump_hierarchy", read)
    return read


def test_foreground_and_tree_overlap(controller, monkeypatch):
    started = threading.Event()
    released = threading.Event()
    device = controller._u2_device

    def foreground():
        started.set()
        assert released.wait(2)
        return device.app_current()

    def read(compressed):
        assert started.wait(2)
        released.set()
        return device.xml

    monkeypatch.setattr(controller, "foreground", foreground)
    monkeypatch.setattr(device, "dump_hierarchy", read)
    monkeypatch.setattr(controller, "shell_result", Mock(side_effect=AssertionError("unexpected fallback")))
    assert controller.ui_snapshot()["current_package"] == "com.example.app"


def test_existing_session_reads_foreground_with_bounded_timeout(controller, monkeypatch):
    shell = Mock(return_value=SimpleNamespace(exit_code=0, output="topResumedActivity=ActivityRecord{abc u0 demo.pkg/.Main t9}"))
    monkeypatch.setattr(controller._u2_device, "shell", shell, raising=False)
    monkeypatch.setattr(controller, "shell_result", Mock(side_effect=AssertionError("should not spawn")))
    assert AdvancedAndroidController.foreground(controller) == {"package": "demo.pkg", "activity": "demo.pkg.Main"}
    assert 0 < shell.call_args.kwargs["timeout"] <= 5


def test_session_failure_keeps_foreground_fallback(controller, monkeypatch):
    monkeypatch.setattr(controller._u2_device, "shell", Mock(side_effect=TimeoutError), raising=False)
    monkeypatch.setattr(controller, "shell_result", Mock(return_value=CommandResult([], 0, b"mCurrentFocus={abc u0 demo.pkg/.Other}")))
    assert AdvancedAndroidController.foreground(controller)["activity"] == "demo.pkg.Other"


def test_every_live_read_checks_device_but_reuses_unchanged_parse(controller, monkeypatch):
    read = record_reads(controller, monkeypatch)
    describe = Mock(wraps=ui_semantics.describe_control)
    monkeypatch.setattr(ui_semantics, "describe_control", describe)
    first = controller.ui_describe()
    second = controller.ui_describe()
    assert first["controls"] == second["controls"]
    assert describe.call_count == first["total_elements"]
    assert read.call_count == 2
    controller._u2_device.xml = controller._u2_device.xml.replace("搜索", "new")
    assert controller.ui_query(text_contains="new")["count"] == 1
    assert read.call_count == 3


def test_pinned_reads_do_not_repoint_live_actions(controller, monkeypatch):
    read = record_reads(controller, monkeypatch)
    old = controller.ui_snapshot()["snapshot_id"]
    controller._u2_device.xml = controller._u2_device.xml.replace("搜索", "new")
    current = controller.ui_snapshot()["snapshot_id"]
    result = controller.ui_query(snapshot_id=old, text_contains="搜索")
    assert result["count"] == 1 and result["reused_snapshot"]
    assert result["elements"][0]["label_source"] == "text"
    assert controller.ui_describe(snapshot_id=old)["reused_snapshot"]
    assert read.call_count == 2
    assert controller._current_snapshot["snapshot_id"] == current
    with pytest.raises(AutomationError) as error:
        controller.act("tap", Selector(index=1, snapshot_id=old))
    assert error.value.code == "STALE_SNAPSHOT"
    assert not controller._u2_device.clicks


def test_pinned_read_expiry_and_delta_resync(controller):
    old = controller.ui_snapshot()["snapshot_id"]
    for i in range(8):
        controller._u2_device.xml = controller._u2_device.xml.replace("搜索", f"{i}搜索")
        controller.ui_snapshot()
    with pytest.raises(AutomationError) as error:
        controller.ui_describe(snapshot_id=old)
    assert error.value.code == "STALE_SNAPSHOT"
    result = controller.ui_snapshot(since_snapshot_id=old, delta_only=True, sync_ms=500)
    assert not result["diff"]["available"]
    assert result["elements"] and result["summary"]


def test_filters_precede_limit_and_coverage_is_global(controller):
    result = controller.ui_describe(role="button", max_controls=1)
    assert result["controls"][0]["index"] == 2
    assert result["omitted"] == 2
    assert result["coverage"]["total"] == 5
    assert controller.ui_describe(region="floating", max_controls=1)["controls"][0]["index"] == 4


def test_changed_during_long_poll_only_returns_delta(controller, monkeypatch):
    device = controller._u2_device
    sid = controller.ui_snapshot()["snapshot_id"]
    read = record_reads(controller, monkeypatch)
    read.side_effect = [device.xml, device.xml.replace("搜索", "changed")]
    result = controller.ui_snapshot(since_snapshot_id=sid, sync_ms=1000, delta_only=True)
    assert "elements" not in result and "summary" not in result and "xml" not in result
    assert result["sync"]["status"] == "changed" and result["sync"]["samples"] == 2
    assert len(result["diff"]["changed"]) == 1
    assert result["diff"]["changed"][0]["after"]["text"] == "changed"


def test_identical_delta_is_small_and_wait_is_bounded(controller, monkeypatch):
    sid = controller.ui_snapshot()["snapshot_id"]
    read = record_reads(controller, monkeypatch)
    result = controller.ui_snapshot(since_snapshot_id=sid, sync_ms=60, delta_only=True)
    assert result["diff"]["unchanged"] and "summary" not in result
    assert result["sync"]["status"] == "timeout"
    assert 1 <= read.call_count <= 5


def test_act_uses_actual_target_frame_then_polls_without_retapping(controller, monkeypatch):
    device = controller._u2_device
    controller.ui_snapshot()
    old = device.xml.replace("搜索", "before")
    new = device.xml.replace("搜索", "after")
    read = record_reads(controller, monkeypatch)
    read.side_effect = [old, old, new]
    result = controller.act("tap", Selector(label_contains="before"), sync_ms=1000, return_controls=2)
    assert device.clicks == [(410, 70)] and read.call_count == 3
    assert result["sync"]["status"] == "changed"
    assert result["post_ui"]["snapshot_id"] == result["snapshot_id"]
    assert result["post_ui"]["controls"][0]["label"] == "after"
    assert len(result["post_ui"]["controls"]) == 2
    assert "before" in str(result["effect_detail"]["evidence"])


@pytest.mark.parametrize("action", ["read", "check"])
def test_observed_non_mutations_use_one_fresh_sample(controller, monkeypatch, action):
    read = record_reads(controller, monkeypatch)
    result = controller.act(action, Selector(resource_id="toggle"))
    assert result["success"] and result["snapshot_id"]
    assert read.call_count == 1 and not controller._u2_device.clicks


@pytest.mark.parametrize("action", ["read", "check", "uncheck"])
def test_coordinate_only_state_actions_never_tap(controller, action):
    with pytest.raises(ValueError, match="selector"):
        controller.act(action, x=1, y=2, observe=False)
    assert not controller._u2_device.clicks


def test_unavailable_frame_cannot_prove_gone_or_enable_a_stale_tap(controller, monkeypatch):
    controller.ui_snapshot()
    controller._u2_device.xml = '<hierarchy rotation="0" />'
    monkeypatch.setattr(controller, "shell_result", Mock(return_value=CommandResult([], 1)))
    result = controller.wait_condition(Condition(kind="gone", selector=Selector(text="搜索")), timeout=0)
    assert not result["success"]
    assert not controller.tap_target(index=1)["success"]


def test_observation_failure_preserves_action_ack(controller, monkeypatch):
    read = record_reads(controller, monkeypatch)
    read.side_effect = [controller._u2_device.xml, RuntimeError("disconnected")]
    device = controller._u2_device
    monkeypatch.setattr(controller, "shell_result", Mock(return_value=CommandResult([], 1)))
    result = controller.act("tap", Selector(resource_id="query"))
    assert result["action_success"] and not result["success"]
    assert result["code"] == "OBSERVATION_FAILED" and len(device.clicks) == 1


def test_mcp_read_and_snapshot_validation(controller, monkeypatch):
    for method in ("act", "ui_snapshot", "ui_query"):
        monkeypatch.setattr(server.controller, method, getattr(controller, method))

    async def check():
        call = server.mcp.call_tool
        _, result = await call("act", {
            "action": "read", "selector": {"resource_id": "query"}, "return_controls": 2,
        })
        sid = result["snapshot_id"]
        _, snapshot = await call("ui_snapshot", {"since_snapshot_id": sid, "delta_only": True})
        assert "summary" not in snapshot and snapshot["diff"]["unchanged"]
        _, query = await call("ui_query", {"snapshot_id": sid})
        assert query["reused_snapshot"]
        _, invalid = await call("ui_snapshot", {"delta_only": True})
        assert not invalid["success"] and "since_snapshot_id" in invalid["error"]

    asyncio.run(check())
    assert not controller._u2_device.clicks


def test_semantic_guard_catches_manual_navigation_with_identical_xml(controller):
    sid = controller.ui_snapshot()["snapshot_id"]
    controller.foreground = lambda: {"package": "com.example.app", "activity": "com.example.app.Other"}
    with pytest.raises(AutomationError) as error:
        controller.act("tap", Selector(resource_id="query", snapshot_id=sid), observe=False)
    assert error.value.code == "STALE_SNAPSHOT" and not controller._u2_device.clicks


def test_unstable_sample_interrupts_stability(controller, monkeypatch):
    same = {"snapshot_id": "a"}
    read = Mock(side_effect=[same, AutomationError("offline"), same, same])
    monkeypatch.setattr(controller, "_capture_ui", read)
    result = controller.wait_condition(Condition(kind="stable"), timeout=1, poll_interval=0.05)
    assert result["success"] and result["attempts"] == 4


@pytest.mark.parametrize("rotation", [1, 3])
def test_adb_first_landscape_uses_override_and_pinned_geometry(controller, monkeypatch, rotation):
    xml = controller._u2_device.xml
    controller._u2_device = None
    controller._u2_retry_at = 10**12
    reads = Mock(side_effect=[(xml.replace('rotation="0"', f'rotation="{rotation}"'), "adb", {}),
                              (xml, "adb", {})])
    monkeypatch.setattr(controller, "_read_hierarchy", reads)
    wm = Mock(return_value=CommandResult([], 0, b"Physical size: 1440x3200\nOverride size: 1080x2280"))
    monkeypatch.setattr(controller, "shell_result", wm)
    first = controller.ui_describe()
    assert first["screen_size"] == [2280, 1080]
    assert controller.ui_describe()["screen_size"] == [1080, 2280]
    assert controller.ui_describe(snapshot_id=first["snapshot_id"])["screen_size"] == [2280, 1080]


def test_swipe_waits_for_delayed_frame_without_resending_input(controller, monkeypatch):
    device = controller._u2_device
    swipe = Mock(return_value=True)
    monkeypatch.setattr(device, "swipe", swipe, raising=False)
    read = record_reads(controller, monkeypatch)
    read.side_effect = [device.xml, device.xml, device.xml.replace("搜索", "新内容")]
    result = controller.swipe_screen(scroll_to_text="新内容", max_scrolls=1, return_ui_after=True)
    assert result["found"] and result["scrolls_performed"] == 1
    assert result["post_ui"]["snapshot_id"] == result["snapshot_id"]
    assert swipe.call_count == 1 and read.call_count == 3


def test_disabled_scroll_target_never_gets_tapped(controller):
    result = controller.swipe_screen(scroll_to_text="关闭", tap_when_found=True)
    assert not result["success"] and result["code"] == "ELEMENT_DISABLED"
    assert not controller._u2_device.clicks


def test_structure_containers_are_not_promoted_to_buttons(controller):
    frame = controller.ui_describe(include_containers=True)
    root = next(c for c in frame["controls"] if c["index"] == 0)
    assert root["role"] == "container" and not root["actions"]
    assert root["interactive_source"] == root["label"] == root["label_source"] == ""
    assert frame["coverage"]["total"] == 5


def test_focus_change_has_a_meaningful_outcome(controller, monkeypatch):
    device = controller._u2_device
    read = record_reads(controller, monkeypatch)
    read.side_effect = [device.xml, device.xml.replace('focused="true"', 'focused="false"')]
    result = controller.act("tap", Selector(resource_id="ok"))
    assert result["sync"]["samples"] == 1 and result["sync"]["status"] == "changed"
    assert result["effect_detail"]["kind"] == "state_changed"
    assert "focused" in result["effect"]


def test_slow_foreground_fallback_does_not_restart_budget(controller, monkeypatch):
    now = 10.0

    def unavailable(*args, **kwargs):
        nonlocal now
        now += 4.0
        return CommandResult([], 1, timed_out=True)

    shell = Mock(side_effect=unavailable)
    monkeypatch.setattr(controller, "shell_result", shell)
    monkeypatch.setattr("src.advanced_controller.time.monotonic", lambda: now)
    with pytest.raises(DeviceError):
        AdvancedAndroidController.foreground(controller)
    assert shell.call_count == 1


def test_unknown_swipe_result_does_not_submit_again(controller, monkeypatch):
    device = controller._u2_device
    monkeypatch.setattr(device, "swipe", Mock(side_effect=TimeoutError("late ack")), raising=False)
    result = controller.swipe_screen()
    assert not result["success"] and result["code"] == "GESTURE_STATUS_UNKNOWN"
    assert controller._ui_dirty and controller._u2_device is None


def test_failed_control_projection_does_not_lose_action_result(controller, monkeypatch):
    monkeypatch.setattr(controller, "_describe_snapshot", Mock(side_effect=AutomationError("no semantics")))
    result = controller.act("tap", Selector(resource_id="query"), sync_ms=0, return_controls=1)
    assert result["success"] and result["snapshot_id"] and len(controller._u2_device.clicks) == 1
    assert not result["post_ui"]["success"]


def test_checked_actions_require_a_checkable_control(controller):
    with pytest.raises(AutomationError) as error:
        controller.act("uncheck", Selector(resource_id="ok"), sync_ms=0)
    assert error.value.code == "NOT_CHECKABLE"
    assert not controller._u2_device.clicks


def test_pinned_snapshot_cannot_cross_device_selection(controller, monkeypatch):
    old = controller.ui_snapshot()["snapshot_id"]
    monkeypatch.setattr(controller, "list_devices", lambda: {"devices": [{"state": "device", "serial": "other"}]})
    controller.select_device("other")
    with pytest.raises(AutomationError) as error:
        controller.ui_query(snapshot_id=old)
    assert error.value.code == "STALE_SNAPSHOT"
    assert not controller._last_elements and not controller._current_snapshot
