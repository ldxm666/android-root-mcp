"""Regression and feature tests for v2.2.0 hardening and enhancements."""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
from pathlib import Path

import pytest

from src import server
from src.automation import sanitize_ui_xml
from src.models import Selector, Workflow
from src.native_input import NativeInput, NativeInputError
from src.transport import CommandResult


# --------------------------------------------------------------------------- #
# 1. NativeInput: EOF tolerance, port-forward cleanup, auto-deploy
# --------------------------------------------------------------------------- #
def test_native_input_open_handles_eof_and_removes_forward(monkeypatch):
    adb_calls = []

    def fake_adb(self, args, timeout=8.0):
        adb_calls.append(args)
        if args[:2] == ["forward", "tcp:0"]:
            return 0, "49123\n"
        return 0, ""

    class EofSocket:
        def settimeout(self, _):
            pass

        def sendall(self, _):
            pass

        def recv(self, _):
            return b""

        def close(self):
            pass

    monkeypatch.setattr(NativeInput, "_adb", fake_adb)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: EofSocket())

    client = NativeInput("adb", "dev1")
    assert client.available() is False
    assert client._host_port is None
    assert client._sock is None
    assert client._dead is True
    assert ["forward", "--remove", "tcp:49123"] in adb_calls


def test_native_input_removes_forward_when_connect_fails(monkeypatch):
    adb_calls = []

    def fake_adb(self, args, timeout=8.0):
        adb_calls.append(args)
        if args[:2] == ["forward", "tcp:0"]:
            return 0, "49200\n"
        return 0, ""

    def fail_connect(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(NativeInput, "_adb", fake_adb)
    monkeypatch.setattr(socket, "create_connection", fail_connect)

    client = NativeInput("adb", "dev1")
    assert client._open() is False
    assert client._host_port is None
    assert ["forward", "--remove", "tcp:49200"] in adb_calls


def test_native_input_stale_forward_cleanup(monkeypatch):
    removed = []

    def fake_adb(self, args, timeout=8.0):
        if args == ["forward", "--list"]:
            return 0, (
                "dev1 tcp:41001 tcp:47810\n"
                "dev1 tcp:41002 tcp:47810\n"
                "dev1 tcp:9222 localabstract:chrome_devtools_remote\n"
                "other tcp:41003 tcp:47810\n"
            )
        if args[:2] == ["forward", "--remove"]:
            removed.append(args[2])
            return 0, ""
        return 0, ""

    monkeypatch.setattr(NativeInput, "_adb", fake_adb)
    client = NativeInput("adb", "dev1")
    assert client.stale_forwards() == ["tcp:41001", "tcp:41002"]
    assert client.cleanup_stale_forwards() == 2
    assert removed == ["tcp:41001", "tcp:41002"]


def test_native_input_bundled_jar_exists():
    jar = NativeInput._bundled_jar_path()
    assert jar is not None and jar.is_file() and jar.name == "pfdaemon.jar"


def test_native_input_start_daemon_quotes_su_command(monkeypatch):
    adb_calls = []

    def fake_adb(self, args, timeout=8.0):
        adb_calls.append(args)
        if args == ["forward", "--list"]:
            return 0, ""
        if len(args) == 2 and args[0] == "shell" and "ls " in args[1]:
            return 0, "/data/local/tmp/pfdaemon/pfdaemon.jar\n"
        return 0, ""

    monkeypatch.setattr(NativeInput, "_adb", fake_adb)
    monkeypatch.setattr(NativeInput, "_open", lambda self: True)
    client = NativeInput("adb", "dev1")
    assert client.start_daemon(auto_deploy=False) is True
    launch_calls = [a for a in adb_calls if len(a) == 2 and a[0] == "shell" and "com.pf.Daemon" in a[1]]
    assert len(launch_calls) == 1
    # Must be a single quoted `su -c '...'` shell argument so `&&` stays inside root!
    assert launch_calls[0][1].startswith("su -c '") and launch_calls[0][1].endswith("'")


# --------------------------------------------------------------------------- #
# 2. UIAutomator2 resilience & XML sanitization
# --------------------------------------------------------------------------- #
def test_click_coordinates_falls_back_to_adb_when_u2_crashes(controller, monkeypatch):
    shells = []
    monkeypatch.setattr(controller, "native_input", lambda: None)

    def broken_click(x, y):
        raise RuntimeError("UiAutomation disconnected")

    controller._u2_device.click = broken_click
    monkeypatch.setattr(controller, "require_shell", lambda cmd, **k: (shells.append(cmd) or ""))
    controller._click_coordinates(123, 456, "tap")
    assert shells == ["input tap 123 456"]
    assert controller._u2_device is None


def test_input_text_resets_u2_on_failure_and_never_restores_fastinput_ime(controller, monkeypatch):
    shells = []

    def fail_set_text(value, timeout=0):
        raise RuntimeError("setText failed")

    def fail_send_keys(text, clear=True):
        raise RuntimeError("IME crashed")

    controller._u2_device.set_text = fail_set_text
    controller._u2_device.send_keys = fail_send_keys

    def fake_shell(cmd, **k):
        shells.append(cmd)
        if "default_input_method" in cmd:
            return CommandResult([], 0, b"com.github.uiautomator/.FastInputIME\n")
        return CommandResult([], 0)

    monkeypatch.setattr(controller, "shell_result", fake_shell)
    res = controller.input_text_fast("你好", clear_first=True, return_ui_after=False)
    assert not res["success"]
    assert controller._u2_device is None
    assert not any(c.startswith("ime set") for c in shells)


def test_sanitize_ui_xml_strips_illegal_control_chars_and_noise(controller):
    dirty = (
        "UI hierchary dumped to: /data/local/tmp/ui.xml\n"
        '<?xml version="1.0" encoding="UTF-8"?><hierarchy rotation="0">'
        '<node text="微信\x00\x0b\x1f通知" content-desc="desc\x07ok" '
        'class="android.widget.TextView" package="com.tencent.mm" '
        'clickable="true" enabled="true" bounds="[10,10][200,100]"/>'
        "</hierarchy>\ntrailing noise"
    )
    cleaned = sanitize_ui_xml(dirty)
    assert cleaned.startswith("<?xml") and cleaned.endswith("</hierarchy>")
    assert "\x00" not in cleaned and "\x0b" not in cleaned and "\x07" not in cleaned

    controller._u2_device.xml = dirty
    snap = controller.ui_snapshot()
    assert snap["success"]
    assert snap["elements"][0]["text"] == "微信通知"
    assert snap["elements"][0]["desc"] == "descok"


def test_adb_hierarchy_fallback_survives_foreground_failure(controller, monkeypatch):
    controller._u2_device = None
    controller._u2_retry_at = 10**12
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><hierarchy rotation="1">'
        '<node text="OK" class="android.widget.Button" package="com.demo" '
        'clickable="true" enabled="true" bounds="[0,0][100,100]"/>'
        "</hierarchy>"
    )

    def fail_fg():
        raise RuntimeError("lockscreen")

    def fake_shell(cmd, **k):
        if "uiautomator dump" in cmd:
            return CommandResult([], 0, xml.encode("utf-8"))
        return CommandResult([], 0)

    monkeypatch.setattr(controller, "foreground", fail_fg)
    monkeypatch.setattr(controller, "shell_result", fake_shell)
    snap = controller.ui_snapshot()
    assert snap["success"] and snap["engine"] == "adb"
    assert snap["rotation"] == 1
    assert snap["current_package"] == ""


def test_get_device_status_survives_dead_cached_u2(controller, monkeypatch):
    class DeadU2:
        @property
        def info(self):
            raise RuntimeError("socket closed")

    controller._u2_device = DeadU2()
    monkeypatch.setattr(controller, "native_input", lambda: None)
    monkeypatch.setattr(
        controller,
        "shell_batch",
        lambda cmds, **k: {
            "success": True,
            "results": [
                {"label": "model", "output": "2210132C", "success": True},
                {"label": "android", "output": "16", "success": True},
                {"label": "sdk", "output": "36", "success": True},
                {"label": "screen", "output": "Physical size: 1440x3200\nOverride size: 1080x2400", "success": True},
            ],
        },
    )
    monkeypatch.setattr(controller, "shell_result", lambda *a, **k: CommandResult([], 0, b"uid=0(root)"))
    status = controller.get_device_status()
    assert status["success"]
    assert status["u2_connected"] is False
    assert status["display_size"] == [1080, 2400]
    assert status["root_available"] is True


# --------------------------------------------------------------------------- #
# 3. v2 act() and learn() fixes + swipe_screen enhancements
# --------------------------------------------------------------------------- #
def test_act_scroll_works_without_selector_via_mcp_tool(monkeypatch):
    called = []
    monkeypatch.setattr(
        server.controller,
        "act",
        lambda **kwargs: (called.append(kwargs) or {"success": True, "effect": "scrolled"}),
    )
    _, structured = asyncio.run(server.mcp.call_tool("act", {"action": "scroll", "direction": "up"}))
    assert structured["success"]
    assert called[0]["action"] == "scroll" and called[0]["direction"] == "up"


def test_act_set_text_and_clear_with_xy_taps_first(controller, monkeypatch):
    tapped = []
    monkeypatch.setattr(controller, "native_input", lambda: None)
    orig_click = controller._click_coordinates

    def spy_click(x, y, action="tap", duration_ms=600):
        tapped.append((x, y, action))
        return orig_click(x, y, action, duration_ms)

    monkeypatch.setattr(controller, "_click_coordinates", spy_click)

    res = controller.act(action="set_text", x=100, y=200, value="hello", observe=False)
    assert res["success"]
    assert tapped == [(100, 200, "tap")]
    assert controller._u2_device.value == "hello"

    res_clear = controller.act(action="clear", x=100, y=200, value="should_be_ignored", observe=False)
    assert res_clear["success"]
    assert controller._u2_device.value == ""


def test_act_scroll_with_selector_stays_inside_container(controller, monkeypatch):
    swipes = []
    monkeypatch.setattr(controller, "native_input", lambda: None)
    monkeypatch.setattr(
        controller,
        "swipe_screen",
        lambda direction, **kw: (swipes.append((direction, kw)) or {"success": True}),
    )
    res = controller.act(action="scroll", selector=Selector(resource_id="ok"), direction="up", observe=False)
    assert res["success"]
    direction, kw = swipes[0]
    assert direction == "up"
    # bounds of ok are [30, 150, 300, 250] -> center (165, 200)
    assert 30 <= kw["x1"] <= 300 and 150 <= kw["y1"] <= 250
    assert 30 <= kw["x2"] <= 300 and 150 <= kw["y2"] <= 250
    assert kw["y1"] > kw["y2"]


def test_learn_skips_already_learned_controls(controller, monkeypatch):
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><hierarchy rotation="0">'
        '<node text="" class="android.widget.FrameLayout" package="com.demo" bounds="[0,0][1080,2400]" enabled="true">'
        '<node text="" resource-id="com.demo:id/mystery_a" class="android.widget.ImageView" package="com.demo" clickable="true" enabled="true" bounds="[100,500][220,620]"/>'
        '<node text="" resource-id="com.demo:id/mystery_b" class="android.widget.ImageView" package="com.demo" clickable="true" enabled="true" bounds="[400,500][520,620]"/>'
        "</node></hierarchy>"
    )
    controller._u2_device.xml = xml
    monkeypatch.setattr(controller, "native_input", lambda: None)
    # Pre-seed mystery_a with high confidence (>= 0.7) in control memory.
    # Because resource-id="com.demo:id/mystery_a" yields humanized label "mystery a",
    # ui_semantics promotes the clickable ImageView to role="button".
    mem = controller._control_memory()
    for _ in range(4):
        mem.record(
            "com.example.app",
            "com.example.app.MainActivity",
            {"semantic_key": "com.demo|button|mystery_a", "role": "button", "bounds": [100, 500, 220, 620]},
            {"kind": "no_visual_change", "summary": "no visible change"},
            screen_size=(1080, 2400),
        )
    res = controller.learn(budget=1, settle_ms=0, allow_restore=False)
    assert res["success"]
    assert len(res["rounds"]) == 1
    # Must skip mystery_a (confidence 0.8 >= 0.7) and probe mystery_b!
    assert res["rounds"][0]["semantic_key"] == "com.demo|button|mystery_b"


def test_swipe_scroll_to_text_matches_desc_and_taps(controller, monkeypatch):
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><hierarchy rotation="0">'
        '<node text="" content-desc="开发者选项" resource-id="com.demo:id/dev" '
        'class="android.widget.LinearLayout" package="com.demo" clickable="true" '
        'enabled="true" bounds="[40,800][900,920]"/>'
        "</hierarchy>"
    )
    controller._u2_device.xml = xml
    monkeypatch.setattr(controller, "native_input", lambda: None)
    res = controller.swipe_screen(scroll_to_text="开发者", tap_when_found=True)
    assert res["success"] and res["found"] is True and res["tapped"] is True
    assert controller._u2_device.clicks == [(470, 860)]


def test_workflow_swipe_accepts_scroll_to_text(controller, monkeypatch):
    monkeypatch.setattr(controller, "native_input", lambda: None)
    wf = Workflow(
        steps=[{"action": "swipe", "direction": "up", "scroll_to_text": "确定", "max_scrolls": 2, "tap_when_found": True}],
        return_ui=False,
    )
    res = controller.run_workflow(wf)
    assert res["success"]
    assert len(controller._u2_device.clicks) == 1


# --------------------------------------------------------------------------- #
# 4. Reverse engineering & data ops upgrades
# --------------------------------------------------------------------------- #
def test_logcat_since_does_not_conflict_with_t_and_finds_subprocesses(controller, monkeypatch):
    seen_cmds = []

    def fake_shell(cmd, **k):
        seen_cmds.append(cmd)
        if cmd.startswith("logcat"):
            return CommandResult(
                [],
                0,
                b"12-04 15:00:01.000  1001  1001 I MainTag: main msg\n"
                b"12-04 15:00:02.000  1002  1002 I SubTag: remote proc msg\n"
                b"12-04 15:00:03.000  9999  9999 I Other: ignored\n",
            )
        if cmd.startswith("pidof"):
            return CommandResult([], 0, b"1001\n")
        if "ps -A" in cmd:
            return CommandResult(
                [],
                0,
                b"PID NAME\n1001 com.example.app\n1002 com.example.app:remote\n9999 com.other\n",
            )
        return CommandResult([], 0)

    monkeypatch.setattr(controller, "shell_result", fake_shell)
    res = controller.read_smart_logcat(package="com.example.app", since="12-04 15:00:00.000", lines=50)
    assert res["success"]
    assert " -T " in seen_cmds[0] and " -t " not in seen_cmds[0]
    assert set(res["resolved_pids"]) == {"1001", "1002"}
    assert "main msg" in res["logs"] and "remote proc msg" in res["logs"]
    assert "ignored" not in res["logs"]


def test_inspect_lsposed_reads_modules_and_scopes(controller, tmp_path, monkeypatch):
    db_path = tmp_path / "modules_config.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE modules (module_pkg_name text PRIMARY KEY, apk_path text)")
        db.execute("CREATE TABLE modules_state (module_pkg_name text, user_id integer, enabled integer)")
        db.execute("CREATE TABLE scope (module_pkg_name text, app_pkg_name text, user_id integer)")
        db.execute("INSERT INTO modules VALUES ('com.example.xposedmod', '/data/app/c/base.apk')")
        db.execute("INSERT INTO modules_state VALUES ('com.example.xposedmod', 0, 1)")
        db.execute("INSERT INTO scope VALUES ('com.example.xposedmod', 'com.example.targetapp', 0)")

    def fake_sqlite(database, sql="", **k):
        with sqlite3.connect(db_path) as db:
            cur = db.execute(sql)
            return {"success": True, "rows": [list(r) for r in cur.fetchall()]}

    def fake_shell(cmd, **k):
        if "LOG_FILE=" in cmd:
            return CommandResult([], 0, b"LOG_FILE=/data/adb/lspd/log/modules_1.log\n[LSPosed] hook ok\n")
        return CommandResult([], 0, b"")

    monkeypatch.setattr(controller, "sqlite", fake_sqlite)
    monkeypatch.setattr(controller, "shell_result", fake_shell)
    res = controller.inspect_lsposed_and_ksu(keyword="targetapp", include_modules=True)
    assert res["success"] and res["lspd_available"]
    assert res["lsposed_module_count"] == 1
    assert res["lsposed_modules"][0]["package"] == "com.example.xposedmod"
    assert res["lsposed_modules"][0]["enabled"] is True
    assert res["lsposed_modules"][0]["scope"] == ["com.example.targetapp"]


def test_inspect_app_data_read_prefs_reads_all_when_target_empty(controller, monkeypatch):
    monkeypatch.setattr(
        controller,
        "shell_result",
        lambda cmd, **k: CommandResult([], 0, b"ce:main.xml\nde:boot.xml\n"),
    )

    def fake_prefs(pkg, file, storage="ce", **k):
        if file == "main.xml" and storage == "ce":
            return {"success": True, "values": {"vip_enabled": {"type": "boolean", "value": True}, "other": {"type": "string", "value": "x"}}}
        if file == "boot.xml" and storage == "de":
            return {"success": True, "values": {"vip_mode": {"type": "int", "value": 2}}}
        raise RuntimeError("not found")

    monkeypatch.setattr(controller, "preferences", fake_prefs)
    res = controller.inspect_app_data("com.example.app", mode="read_prefs", target_file="", pref_key="vip")
    assert res["success"]
    assert res["file_count"] == 2
    assert set(res["files"].keys()) == {"main.xml", "de:boot.xml"}
    assert "vip_enabled" in res["files"]["main.xml"] and "other" not in res["files"]["main.xml"]


def test_app_action_info_returns_structured_summary(controller, monkeypatch):
    def fake_batch(cmds, **k):
        return {
            "success": True,
            "results": [
                {
                    "label": "package",
                    "output": (
                        "Package [com.example.app] (abc):\n"
                        "  userId=10321\n"
                        "  versionCode=42 minSdk=26 targetSdk=35\n"
                        "  versionName=2.4.1\n"
                        "  pkgFlags=[ HAS_CODE ALLOW_CLEAR_USER_DATA DEBUGGABLE ]\n"
                        "  firstInstallTime=2026-01-01 10:00:00\n"
                        "  lastUpdateTime=2026-02-01 12:00:00\n"
                        "  com.example.app/.MainActivity\n"
                    ),
                },
                {"label": "paths", "output": "package:/data/app/com.example.app/base.apk\n"},
                {"label": "pids", "output": "12345 12399\n"},
            ],
        }

    monkeypatch.setattr(controller, "shell_batch", fake_batch)
    res = controller.app_action("info", package="com.example.app")
    assert res["success"]
    s = res["summary"]
    assert s["installed"] is True
    assert s["version_name"] == "2.4.1"
    assert s["version_code"] == 42
    assert s["uid"] == 10321
    assert s["pids"] == [12345, 12399]
    assert s["debuggable"] is True
    assert s["apk_paths"] == ["/data/app/com.example.app/base.apk"]
    assert ".MainActivity" in s["components"]


def test_perform_gesture_path_uses_native_input_without_u2(controller, monkeypatch):
    controller._u2_device = None
    controller._u2_retry_at = 10**12
    calls = []

    class FakeNative:
        def available(self):
            return True

        def gesture(self, points, duration_ms):
            calls.append((points, duration_ms))
            return {"ok": True, "route": "devnode"}

    monkeypatch.setattr(controller, "native_input", lambda: FakeNative())
    res = controller.gesture("path", points=[[100, 100], [300, 300], [500, 200]], duration=0.4)
    assert res["success"] and res["route"] == "devnode"
    assert calls == [([(100, 100), (300, 300), (500, 200)], 400)]
