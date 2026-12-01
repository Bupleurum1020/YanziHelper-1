import unittest
from unittest.mock import MagicMock, patch

from dd_device import DDDeviceController, DeviceError, RestartRequired, WindowsDDDevice, HARDWARE_ID, HID_CLASS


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

    def test_start_rechecks_live_status_and_does_not_enable_running_or_pending_nodes(self):
        self.backend.snapshot.return_value = snapshot(4, True)
        self.assertEqual(self.controller.start(), snapshot(4, True))
        self.backend.enable.assert_not_called()

        self.backend.snapshot.return_value = snapshot(4, True, configured_disabled=True)
        with self.assertRaises(RestartRequired):
            self.controller.start()
        self.backend.enable.assert_not_called()

        self.backend.snapshot.side_effect = [snapshot(1, False, 22, True), snapshot(4, True)]
        self.assertEqual(self.controller.start(), snapshot(4, True))
        self.backend.enable.assert_called_once_with("DD-test")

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
