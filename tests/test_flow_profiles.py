import itertools
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from app_config import (YUN_FLOW_DEFAULTS, YUN_FLOW_IDS, YUN_FLOW_PRESETS, action_for,
                        enabled_yun_flows, next_yun_flow, read_config_file, validate_config,
                        write_config_file, yun_target_slots)
from macro_engine import FlowTargets, MacroEngine
from keyboard_hook import InputEvents, KeyboardHook
from YanziHelper import YanziHelper


class FlowConfigurationTests(unittest.TestCase):
    def test_new_install_keeps_presets_and_starts_without_selection_bindings(self):
        template = Path(__file__).resolve().parents[1] / "config.example.ini"
        cfg = validate_config(read_config_file(template))
        self.assertEqual(enabled_yun_flows(cfg), ("manual",))
        for flow, slots in YUN_FLOW_PRESETS.items():
            self.assertEqual(yun_target_slots(cfg, flow), slots)
        self.assertEqual((cfg["target_low_key"], cfg["target_ally_key"]), ("", ""))
        self.assertEqual(action_for(cfg, "e", flow_id="manual")[0], (("f10", 0), ("f11", .04)))

    def test_every_nonempty_subset_rotates_in_fixed_order(self):
        for count in (1, 2, 3):
            for flows in itertools.combinations(YUN_FLOW_IDS, count):
                with self.subTest(flows=flows):
                    flags = {f"yun_{flow}_enabled": str(int(flow in flows)) for flow in YUN_FLOW_IDS}
                    cfg = validate_config({**flags, "target_low_key": "f5", "target_ally_key": "f6",
                                           "overlay_toggle": "wheel_up"})
                    enabled = enabled_yun_flows(cfg)
                    self.assertEqual(enabled, flows)
                    self.assertEqual(next_yun_flow(enabled, None), flows[0])
                    for current, expected in zip(flows, flows[1:] + flows[:1]):
                        self.assertEqual(next_yun_flow(enabled, current), expected)
                    self.assertEqual(YanziHelper.flow_switch_key(cfg), "" if count == 1 else "wheel_up")
        with self.assertRaisesRegex(ValueError, "至少启用一个"):
            validate_config({**YUN_FLOW_DEFAULTS, "yun_manual_enabled": "0"})
        self.assertEqual(next_yun_flow(("whack", "manual"), "hot"), "manual")

    def test_legacy_slots_and_unknown_settings_survive_migration_and_saving(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.ini"
            path.write_text("[SETTINGS]\ntarget_before=ally\ntarget_after=lowest\n"
                            "target_ally_key=f6\ntarget_low_key=f5\nsy_low=t\n"
                            "[OTHER]\nkeep=yes\n", encoding="utf-8")
            cfg = validate_config(read_config_file(path))
            self.assertEqual(enabled_yun_flows(cfg), ("hot", "manual"))
            self.assertEqual(yun_target_slots(cfg, "hot"), ("ally", "lowest"))
            self.assertEqual(yun_target_slots(cfg, "whack"), ("lowest", "lowest"))
            self.assertEqual([key for key, _ in action_for(cfg, "e", flow_id="hot")[0]],
                             ["f6", "f10", "f5", "f11"])
            self.assertEqual([key for key, _ in action_for(cfg, "t", flow_id="hot")[0]],
                             ["f5", "f10", "f11"])
            self.assertEqual([key for key, _ in action_for(cfg, "t", flow_id="manual")[0]], ["f10", "f11"])
            write_config_file(path, cfg, preserve=True)
            self.assertEqual(validate_config(read_config_file(path)), cfg)
            self.assertIn("keep = yes", path.read_text(encoding="utf-8"))

    def test_legacy_no_selection_and_old_timing_are_migrated_without_changes(self):
        without_selection = validate_config({"target_mode": "none"})
        self.assertEqual(enabled_yun_flows(without_selection), ("whack", "manual"))
        self.assertEqual(yun_target_slots(without_selection, "whack"), ("none", "none"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old-timing.ini"
            path.write_text("[SETTINGS]\ntarget_mode=lowest\nlow_timing=before_hx\ntarget_low_key=f5\n",
                            encoding="utf-8")
            timed = validate_config(read_config_file(path))
        self.assertEqual(yun_target_slots(timed, "whack"), ("none", "lowest"))

    def test_inactive_switch_binding_passes_physical_keys_and_wheel_through(self):
        app = YanziHelper.__new__(YanziHelper)
        app.macro_enabled = True
        app.profile_dialog_active = app.closing = False
        app.key_capture = SimpleNamespace(active=False)
        app.refresh_save_reminder = lambda: app.active_config
        for binding in ("z", "x1", "wheel_down"):
            for count in (1, 2):
                with self.subTest(binding=binding, count=count):
                    app.hook = KeyboardHook(InputEvents())
                    app.active_config = validate_config({**YUN_FLOW_DEFAULTS, "overlay_toggle": binding,
                                                         "target_low_key": "f5", "yun_whack_enabled": str(count - 1)})
                    app.refresh_hotkey_cache()
                    state = app.hook._state
                    if binding == "wheel_down":
                        suppressed, events = state.wheel(-120, 1)
                        expected = (("wheel_control", binding),)
                    else:
                        suppressed, events = state.transition(binding, True, mouse=binding == "x1")
                        expected = (("press", binding),)
                    self.assertEqual((suppressed, events), (True, expected) if count == 2 else (False, ()))


class ControlledDriver:
    def __init__(self):
        self.calls = []
        self.output = queue.Queue()
        self.block_key = ""
        self.resume = threading.Event()

    def key_press(self, key):
        self.calls.append((key, time.monotonic()))
        self.output.put(key)
        if key == self.block_key:
            self.block_key = ""
            if not self.resume.wait(2):
                raise AssertionError(f"key press kept blocked: {key}")


class FlowExecutionTests(unittest.TestCase):
    targets = FlowTargets({"whack": ("low", "low"), "hot": ("ally", ""), "manual": ("", "")}, .005)

    def setUp(self):
        self.driver = ControlledDriver()
        self.events = queue.Queue()
        self.engine = MacroEngine(self.driver, self.events)
        self.addCleanup(self.close)

    def close(self):
        self.driver.resume.set()
        self.assertTrue(self.engine.close())

    def expect(self, *keys):
        self.assertEqual(tuple(self.driver.output.get(timeout=1) for _ in keys), keys)

    def assert_idle(self):
        deadline = time.monotonic() + 1
        while not self.engine.idle and time.monotonic() < deadline:
            time.sleep(.002)
        self.assertTrue(self.engine.idle)
        self.assertTrue(self.driver.output.empty())
        self.assertTrue(self.events.empty())

    def test_pending_after_slot_uses_new_profile_without_replaying_the_skill(self):
        self.driver.block_key = "gcd"
        self.engine.set_flow("hot")
        self.engine.submit("e", (("gcd", 0), ("hx", .01)), flow_targets=self.targets)
        self.expect("ally", "gcd")
        self.engine.set_flow("whack")
        self.driver.resume.set()
        self.expect("low", "hx")
        self.assert_idle()

    def test_manual_switch_leaves_committed_selector_and_skips_the_later_slot(self):
        self.driver.block_key = "low"
        self.engine.set_flow("whack")
        self.engine.submit("e", (("gcd", 0), ("hx", .01)), flow_targets=self.targets)
        self.expect("low")
        self.engine.set_flow("manual")
        self.driver.resume.set()
        self.expect("gcd", "hx")
        self.assert_idle()

    def test_deferred_and_current_protected_round_keep_their_gcds_and_interval(self):
        self.driver.block_key = "gcd"
        self.engine.set_flow("whack")
        self.engine.submit("e", (("gcd", 0), ("hx", 0)), interval=.06, wait_for_hx=True,
                           flow_targets=self.targets)
        self.expect("low", "gcd")
        self.engine.submit("t", (("dedicated", 0), ("hx", 0)), wait_for_hx=True,
                           flow_targets=self.targets)
        self.engine.release("t")
        self.assertEqual(self.engine.current_triggers(), ("e", "t"))
        self.engine.set_flow("manual")
        self.driver.resume.set()
        self.expect("hx", "dedicated", "hx")
        self.assertGreaterEqual(self.driver.calls[3][1] - self.driver.calls[2][1], .05)
        self.assert_idle()

    def test_held_repeat_uses_the_new_flow_for_the_next_round(self):
        self.engine.set_flow("manual")
        self.engine.submit("e", (("gcd", 0), ("hx", 0)), repeat=True, interval=.08, wait_for_hx=True,
                           flow_targets=self.targets)
        self.expect("gcd", "hx")
        self.engine.set_flow("whack")
        self.expect("low", "gcd", "low", "hx")
        self.engine.release("e")
        self.assert_idle()

    def test_wanqing_can_keep_target_across_a_switch_during_protection(self):
        self.driver.block_key = "xl"
        self.engine.set_flow("hot")
        self.engine.submit("3", (("xl", 0), ("hx", 0)), wait_for_hx=True, interval=.03,
                           flow_targets=self.targets, skill_key="xl")
        self.expect("ally", "xl")
        kept = (("fx", 0), ("hx", 0))
        self.engine.submit("2", kept, wait_for_hx=True, flow_targets=self.targets,
                           keep_after="xl", skill_key="fx", kept_steps=kept)
        self.engine.set_flow("whack")
        self.driver.resume.set()
        self.expect("low", "hx", "fx", "hx")
        self.assert_idle()
