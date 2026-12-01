import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, call, patch

from dd_device import (DDDeviceController, DeviceError, DN_HAS_PROBLEM, DN_NEED_RESTART, DN_STARTED,
                       DN_QUERY_REMOVE_PENDING, DN_QUERY_REMOVE_ACTIVE, DN_WILL_BE_REMOVED,
                       EnableRestartRequired, RestartRequired, WindowsDDDevice, HARDWARE_ID, HID_CLASS)


def snapshot(state, started, problem=0, configured_disabled=False):
    return {"service_state": state, "devices": [
        {"instance": "DD-test", "started": started, "problem": problem,
         "configured_disabled": configured_disabled}]}


class DeviceControllerTests(unittest.TestCase):
    def setUp(self):
        self.backend = MagicMock()
        self.backend.devices.return_value = ["DD-test"]
        self.controller = DDDeviceController(self.backend, timeout=0)

    def test_missing_device_does_not_claim_start_or_install_anything(self):
        self.backend.snapshot.return_value = {"service_state": 1, "devices": []}
        with self.assertRaisesRegex(DeviceError, "未找到"):
            self.controller.start()
        self.backend.enable.assert_not_called()

    def test_enable_requires_running_driver_and_started_device(self):
        self.backend.snapshot.side_effect = [snapshot(1, False, 22, True), snapshot(4, True)]
        self.controller.start()
        self.backend.enable.assert_called_once_with("DD-test")
        self.backend.snapshot.side_effect = None
        for state in [snapshot(1, True), snapshot(4, False), snapshot(4, True, 14)]:
            self.backend.snapshot.return_value = state
            with self.assertRaises(DeviceError):
                self.controller.start()

    def test_already_ready_and_normally_disabled_start_paths_do_not_recover_running_nodes(self):
        self.backend.snapshot.return_value = snapshot(4, True)
        self.assertEqual(self.controller.start(), snapshot(4, True))
        self.backend.enable.assert_not_called()

        self.backend.snapshot.side_effect = [snapshot(1, False, 22, True), snapshot(4, True)]
        self.assertEqual(self.controller.start(), snapshot(4, True))
        self.backend.enable.assert_called_once_with("DD-test")

    def test_fully_disabled_node_uses_normal_start_alongside_a_running_node(self):
        partial = snapshot(4, False, 22, True)
        other = dict(instance="DD-ready", started=True, problem=0, configured_disabled=False)
        partial["devices"].append(other)
        ready = snapshot(4, True)
        ready["devices"].append(other)
        self.backend.snapshot.side_effect = [partial, ready]
        self.assertEqual(self.controller.start(), ready)
        self.backend.enable.assert_called_once_with("DD-test")

    def test_second_launch_reuses_original_running_instance_with_persistent_disable_mark(self):
        pending = snapshot(4, True, configured_disabled=True)
        pending["service"] = "ddhid63340"
        first = pending["devices"][0]
        first.update(instance=r"ROOT\HIDCLASS\0000", devnode_status=25165835, config_flags=1)
        self.backend.snapshot.return_value = pending
        self.assertEqual(self.controller.start(), pending)
        self.assertEqual(self.backend.mock_calls, [call.snapshot(), call.snapshot()])

    def test_reordered_healthy_nodes_are_reused_only_with_their_original_disable_marks(self):
        pending = snapshot(4, True, configured_disabled=True)
        first = pending["devices"][0]
        second = dict(first, instance="DD-ready", configured_disabled=False)
        pending["devices"].append(second)
        confirmed = {"service_state": 4, "devices": [second, dict(first, instance=first["instance"].upper())]}
        self.backend.snapshot.side_effect = [pending, confirmed]
        self.assertIs(self.controller.start(), confirmed)
        self.assertEqual(self.backend.mock_calls, [call.snapshot(), call.snapshot()])
        changed = {"service_state": 4, "devices": [dict(first, configured_disabled=False),
                                                   dict(second, configured_disabled=True)]}
        self.backend.reset_mock()
        self.backend.snapshot.side_effect = [pending, changed]
        with self.assertRaisesRegex(DeviceError, "复核时 DD 设备状态发生变化"):
            self.controller.start()
        self.assertEqual(self.backend.mock_calls, [call.snapshot(), call.snapshot()])

    def test_preflight_blocks_unhealthy_mixed_and_transitional_disable_states(self):
        for service, started, problem, flags, expected_error in (
                (2, True, 0, DN_STARTED, RestartRequired), (3, True, 0, DN_STARTED, RestartRequired),
                (4, False, 22, 0, RestartRequired), (4, True, 0, DN_STARTED | DN_HAS_PROBLEM, RestartRequired),
                (4, True, 0, DN_STARTED | DN_QUERY_REMOVE_PENDING, RestartRequired),
                (4, True, 0, DN_STARTED | DN_QUERY_REMOVE_ACTIVE, RestartRequired),
                (4, True, 0, DN_STARTED | DN_WILL_BE_REMOVED, RestartRequired),
                (4, True, 0, DN_STARTED | DN_NEED_RESTART, EnableRestartRequired),
                (4, True, 14, DN_STARTED, EnableRestartRequired)):
            with self.subTest(service=service, started=started, problem=problem, flags=flags):
                pending = snapshot(service, True, configured_disabled=True)
                pending["devices"].append(dict(instance="DD-another", started=started, problem=problem,
                                                configured_disabled=False, devnode_status=flags))
                self.backend.snapshot.return_value = pending
                with self.assertRaises(expected_error) as raised:
                    self.controller.preflight()
                self.assertEqual(raised.exception.snapshot, pending)
                self.backend.enable.assert_not_called()

    def test_read_only_recheck_rejects_state_identity_and_disable_mark_changes(self):
        pending = snapshot(4, True, configured_disabled=True)
        replacement = snapshot(4, True, configured_disabled=True)
        replacement["devices"][0]["instance"] = "DD-replacement"
        faulty = snapshot(4, True, configured_disabled=True)
        faulty["devices"][0]["devnode_status"] = DN_STARTED | DN_HAS_PROBLEM
        being_removed = snapshot(4, True, configured_disabled=True)
        being_removed["devices"][0]["devnode_status"] = DN_STARTED | DN_WILL_BE_REMOVED
        for observed in (snapshot(4, True), snapshot(1, True, configured_disabled=True),
                         snapshot(4, False, 22, True), snapshot(4, True, 10, True),
                         faulty, being_removed, replacement, {"service_state": 4, "devices": []}):
            with self.subTest(observed=observed):
                self.backend.reset_mock()
                self.backend.snapshot.side_effect = [pending, observed]
                with self.assertRaisesRegex(DeviceError, "复核时 DD 设备状态发生变化"):
                    self.controller.start()
                self.assertEqual(self.backend.mock_calls, [call.snapshot(), call.snapshot()])

    def test_read_only_recheck_errors_and_restart_problem_are_preserved(self):
        need_restart = snapshot(4, True, configured_disabled=True)
        need_restart["devices"][0]["devnode_status"] = DN_STARTED | DN_NEED_RESTART
        for observed in (snapshot(4, True, 14), need_restart):
            with self.subTest(observed=observed):
                self.backend.reset_mock()
                self.backend.snapshot.side_effect = [snapshot(4, True, configured_disabled=True), observed]
                with self.assertRaises(EnableRestartRequired) as raised:
                    self.controller.start()
                self.assertEqual(raised.exception.snapshot, observed)
                self.assertEqual(self.backend.mock_calls, [call.snapshot(), call.snapshot()])

        self.backend.reset_mock()
        self.backend.snapshot.side_effect = [snapshot(4, True, configured_disabled=True), DeviceError("身份不匹配")]
        with self.assertRaisesRegex(DeviceError, "身份不匹配"):
            self.controller.start()
        self.assertEqual(self.backend.mock_calls, [call.snapshot(), call.snapshot()])

    def test_normal_enable_fallback_checks_identity_and_reports_windows_restart_request(self):
        native = WindowsDDDevice.__new__(WindowsDDDevice)
        native.cm = MagicMock()
        instance = r"ROOT\HIDCLASS\0000"
        native.cm.CM_Enable_DevNode.return_value = 0
        with patch.object(native, "validate") as validate, patch("dd_device.subprocess.run") as run, \
                patch.object(native, "_node", return_value=123), \
                patch.object(native, "device_status", return_value={"configured_disabled": True}):
            validate.side_effect = DeviceError("身份不匹配")
            with self.assertRaisesRegex(DeviceError, "身份不匹配"):
                native.enable(instance)
            run.assert_not_called()
            validate.side_effect = None
            run.return_value.returncode = 3010
            with self.assertRaisesRegex(EnableRestartRequired, "3010"):
                native.enable(instance)
            self.assertEqual(validate.call_args_list, [call(instance), call(instance)])
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0],
                             [str(Path(os.environ["SystemRoot"]) / "System32" / "pnputil.exe"),
                              "/enable-device", instance])
            self.assertEqual(native.cm.CM_Enable_DevNode.call_args_list, [call(123, 0), call(123, 0)])

    def test_stop_checks_kernel_driver_not_just_device_disable_return(self):
        self.backend.snapshot.return_value = snapshot(4, False, 22)
        with self.assertRaisesRegex(DeviceError, "内核驱动尚未停止"):
            self.controller.stop()
        self.backend.snapshot.return_value = snapshot(1, False, 22)
        self.assertEqual(self.controller.stop(), snapshot(1, False, 22))

    def test_stopped_service_but_enabled_device_is_not_success(self):
        self.backend.snapshot.return_value = snapshot(1, False)
        with self.assertRaises(DeviceError):
            self.controller.stop()

    def test_reboot_required_never_reports_running_service_as_stopped(self):
        self.backend.snapshot.side_effect = [snapshot(4, True), snapshot(4, True, configured_disabled=True)]
        with self.assertRaises(RestartRequired):
            self.controller.stop()
        self.backend.disable.assert_called_once_with("DD-test")

    def test_already_marked_device_only_gets_read_only_verification(self):
        self.backend.snapshot.return_value = snapshot(4, True, configured_disabled=True)
        with self.assertRaises(RestartRequired):
            self.controller.stop()
        self.backend.disable.assert_not_called()

    def test_device_snapshot_keeps_original_status_bits_and_config_flags(self):
        native = WindowsDDDevice.__new__(WindowsDDDevice)
        native.cm = MagicMock()

        def status(out_status, out_problem, node, flags):
            out_status._obj.value = 25165835
            out_problem._obj.value = 0
            return 0

        native.cm.CM_Get_DevNode_Status.side_effect = status
        with patch.object(native, "_node", return_value=123), patch("dd_device.winreg.OpenKey"), \
                patch("dd_device.winreg.QueryValueEx", return_value=(1, 4)) as query_flags:
            observed = native.device_status(r"ROOT\HIDCLASS\0000")
        self.assertTrue(observed["started"])
        self.assertTrue(observed["configured_disabled"])
        self.assertEqual(observed["problem"], 0)
        self.assertEqual(observed["devnode_status"], 25165835)
        self.assertEqual(observed["config_flags"], 1)
        query_flags.assert_called_once()
        native.cm.CM_Get_DevNode_Status.assert_called_once()

    def test_device_veto_never_falls_back_to_another_pnp_operation(self):
        native = WindowsDDDevice.__new__(WindowsDDDevice)
        native.cm = MagicMock()
        native.cm.CM_Disable_DevNode.return_value = 0x28
        with patch.object(native, "_node", return_value=123), patch.object(native, "_pnp_change") as pnp:
            with self.assertRaisesRegex(DeviceError, "0x00000028"):
                native.disable("DD-test")
        pnp.assert_not_called()
        native.cm.CM_Disable_DevNode.assert_called_once_with(123, 0xC)

    def test_stop_attempts_every_matching_device_and_preserves_errors(self):
        devices = [{"instance": instance, "started": True, "problem": 0} for instance in ("DD-1", "DD-2")]
        self.backend.snapshot.return_value = {"service_state": 4, "devices": devices}
        self.backend.disable.side_effect = [DeviceError("vetoed"), None]
        with self.assertRaisesRegex(DeviceError, "vetoed"):
            self.controller.stop()
        self.assertEqual(self.backend.disable.call_count, 2)

    def test_disable_uses_persistent_flag_and_validates_before_mutation(self):
        native = WindowsDDDevice.__new__(WindowsDDDevice)
        native.cm = MagicMock()
        native.cm.CM_Disable_DevNode.return_value = 0
        with patch.object(native, "_node", return_value=123):
            native.disable("DD-test")
        native.cm.CM_Disable_DevNode.assert_called_once_with(123, 0xC)
        native.cm.reset_mock()
        with patch.object(native, "_node", side_effect=DeviceError("mismatch")):
            with self.assertRaises(DeviceError):
                native.disable("physical-keyboard")
        native.cm.CM_Disable_DevNode.assert_not_called()

    def test_identity_must_match_service_hardware_and_hid_class(self):
        native = WindowsDDDevice.__new__(WindowsDDDevice)
        for values in [("ddhid63340", [HARDWARE_ID], HID_CLASS),
                       ("kbdhid", [HARDWARE_ID], HID_CLASS),
                       ("ddhid63340", ["physical"], HID_CLASS),
                       ("ddhid63340", [HARDWARE_ID], "wrong-class")]:
            with patch("dd_device.winreg.OpenKey"), patch("dd_device.winreg.QueryValueEx",
                    side_effect=[(v, 0) for v in values]):
                if values[0] == "ddhid63340" and values[1] == [HARDWARE_ID] and values[2] == HID_CLASS:
                    native.validate("test")
                else:
                    with self.assertRaises(DeviceError):
                        native.validate("test")
