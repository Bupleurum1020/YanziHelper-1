"""Manage only the installed ddhid63340 virtual device, never physical HID devices."""
from __future__ import annotations

# YH-ORIGIN: Yukki / ssyb | DEV-01 | publication trace; see NOTICE.md.
import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
import subprocess
import time
import winreg

from pydd import DDError

SERVICE = "ddhid63340"
HARDWARE_ID = r"ddhid63340\HID_DEVICE"
HID_CLASS = "{745a17a0-74d3-11d0-b6fe-00a0c90f57da}"
SERVICE_STOPPED, SERVICE_RUNNING = 1, 4
DN_STARTED, DN_NEED_RESTART, DN_HAS_PROBLEM = 0x8, 0x100, 0x400
DN_QUERY_REMOVE_PENDING, DN_QUERY_REMOVE_ACTIVE, DN_WILL_BE_REMOVED = 0x10000, 0x20000, 0x40000
CM_PROB_NEED_RESTART, CM_PROB_DISABLED = 14, 22
# cfgmgr32.h reserves 0x1 and 0x2 for disabling without asking the driver.
CM_DISABLE_UI_NOT_OK, CM_DISABLE_PERSIST = 0x4, 0x8


class DeviceError(DDError):
    pass


class RestartRequired(DeviceError):
    """Windows requires a restart to complete a device state change."""

    def __init__(self, message="", *, snapshot=None):
        super().__init__(message)
        self.snapshot = snapshot


class EnableRestartRequired(RestartRequired):
    """Windows explicitly requires a restart before the device can be used."""


class InstallationRestartRequired(DeviceError):
    """The vendor installer requested a restart before device use."""


class _ServiceStatus(ctypes.Structure):
    _fields_ = [(name, w.DWORD) for name in (
        "type", "state", "accepted", "win32_exit", "service_exit", "checkpoint", "wait_hint")]


def _signature(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, list(args)
    return fn


class WindowsDDDevice:
    def __init__(self):
        self.cm = ctypes.WinDLL("cfgmgr32", use_last_error=True)
        self.scm = ctypes.WinDLL("advapi32", use_last_error=True)
        _signature(self.cm, "CM_Locate_DevNodeW", w.ULONG, ctypes.POINTER(w.DWORD), w.LPWSTR, w.ULONG)
        _signature(self.cm, "CM_Get_DevNode_Status", w.ULONG,
                   ctypes.POINTER(w.ULONG), ctypes.POINTER(w.ULONG), w.DWORD, w.ULONG)
        _signature(self.cm, "CM_Enable_DevNode", w.ULONG, w.DWORD, w.ULONG)
        _signature(self.cm, "CM_Disable_DevNode", w.ULONG, w.DWORD, w.ULONG)
        _signature(self.scm, "OpenSCManagerW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, w.DWORD)
        _signature(self.scm, "OpenServiceW", w.HANDLE, w.HANDLE, w.LPCWSTR, w.DWORD)
        _signature(self.scm, "QueryServiceStatus", w.BOOL, w.HANDLE, ctypes.POINTER(_ServiceStatus))
        _signature(self.scm, "CloseServiceHandle", w.BOOL, w.HANDLE)

    def validate(self, instance):
        # Yukki / ssyb [DEV-02]: verify DD identity before changing device state.
        # Instance numbers differ between computers. Verify the service, class,
        # and exact hardware ID before each mutation, not just a display name.
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            "SYSTEM\\CurrentControlSet\\Enum\\" + instance) as key:
            service = winreg.QueryValueEx(key, "Service")[0]
            hardware = winreg.QueryValueEx(key, "HardwareID")[0]
            device_class = winreg.QueryValueEx(key, "ClassGUID")[0]
        if (service.lower() != SERVICE or device_class.lower() != HID_CLASS
                or HARDWARE_ID.lower() not in [value.lower() for value in hardware]):
            raise DeviceError(f"设备身份不匹配，未操作：{instance}")

    def devices(self):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                rf"SYSTEM\CurrentControlSet\Services\{SERVICE}\Enum") as key:
                count = winreg.QueryValueEx(key, "Count")[0]
                instances = [winreg.QueryValueEx(key, str(i))[0] for i in range(count)]
        except FileNotFoundError:
            return []
        for instance in instances:
            self.validate(instance)
        return instances

    def _node(self, instance):
        self.validate(instance)
        node = w.DWORD()
        self._check(self.cm.CM_Locate_DevNodeW(ctypes.byref(node), instance, 0), "查找设备")
        return node.value

    @staticmethod
    def _check(result, action):
        if result:
            detail = "，请以管理员身份运行" if result == 0x33 else ""
            raise DeviceError(f"{action}失败（CONFIGRET=0x{result:08X}）{detail}")

    def device_status(self, instance):
        status, problem = w.ULONG(), w.ULONG()
        self._check(self.cm.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem),
                                               self._node(instance), 0), "读取设备状态")
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            "SYSTEM\\CurrentControlSet\\Enum\\" + instance) as key:
            try:
                flags = winreg.QueryValueEx(key, "ConfigFlags")[0]
            except FileNotFoundError:
                flags = 0
        return {"instance": instance, "started": bool(status.value & DN_STARTED),
                "problem": problem.value, "configured_disabled": bool(flags & 1),
                "devnode_status": status.value, "config_flags": flags}

    def service_state(self):
        manager = self.scm.OpenSCManagerW(None, None, 1)  # SC_MANAGER_CONNECT
        if not manager:
            raise ctypes.WinError(ctypes.get_last_error())
        service = None
        try:
            service = self.scm.OpenServiceW(manager, SERVICE, 4)  # SERVICE_QUERY_STATUS
            if not service:
                if ctypes.get_last_error() == 1060:
                    return SERVICE_STOPPED
                raise ctypes.WinError(ctypes.get_last_error())
            status = _ServiceStatus()
            if not self.scm.QueryServiceStatus(service, ctypes.byref(status)):
                raise ctypes.WinError(ctypes.get_last_error())
            return status.state
        finally:
            if service:
                self.scm.CloseServiceHandle(service)
            self.scm.CloseServiceHandle(manager)

    def snapshot(self):
        return {"service": SERVICE, "service_state": self.service_state(),
                "devices": [self.device_status(instance) for instance in self.devices()]}

    def enable(self, instance):
        self._check(self.cm.CM_Enable_DevNode(self._node(instance), 0), "启用 DD 设备")
        if self.device_status(instance)["configured_disabled"]:
            self._pnp_change("/enable-device", instance)

    def _pnp_change(self, action, instance):
        self.validate(instance)
        utility = Path(os.environ["SystemRoot"]) / "System32" / "pnputil.exe"
        command = [str(utility), action, instance]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=20,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as exc:
            raise DeviceError(f"DD 设备设置超时（PnPUtil，{instance}），尚未确认设备状态。") from exc
        if result.returncode == 3010:
            raise EnableRestartRequired(f"Windows 已保存 {instance} 的 DD 启用设置，需要重启才能完成（PnPUtil=3010）。")
        if result.returncode:
            detail = result.stdout.decode("mbcs", errors="replace").strip()
            raise DeviceError(f"DD 设备设置失败（PnPUtil={result.returncode}）：{detail}")

    def disable(self, instance):
        result = self.cm.CM_Disable_DevNode(
            self._node(instance), CM_DISABLE_UI_NOT_OK | CM_DISABLE_PERSIST)
        self._check(result, f"正常停用 DD 设备 {instance}")


class DDDeviceController:
    def __init__(self, backend=None, *, timeout=8):
        self.backend = backend if backend is not None else WindowsDDDevice()
        self.timeout = timeout

    def _wait_until_ready(self):
        deadline = time.monotonic() + self.timeout
        while True:
            snapshot = self.backend.snapshot()
            devices = snapshot["devices"]
            self._check_restart_problem(snapshot)
            if snapshot["service_state"] == SERVICE_RUNNING and devices and all(self._ready(d) for d in devices):
                return snapshot
            if time.monotonic() >= deadline:
                raise DeviceError(f"DD 设备尚未启动；当前状态：{snapshot}。可能需要重启系统。")
            time.sleep(.1)

    @staticmethod
    def _disabled(device):
        return not device["started"] and device["problem"] == CM_PROB_DISABLED

    @staticmethod
    def _healthy(device):
        unavailable = (DN_NEED_RESTART | DN_HAS_PROBLEM | DN_QUERY_REMOVE_PENDING
                       | DN_QUERY_REMOVE_ACTIVE | DN_WILL_BE_REMOVED)
        return device["started"] and not device["problem"] and not (device.get("devnode_status", 0) & unavailable)

    @classmethod
    def _ready(cls, device):
        return cls._healthy(device) and not device.get("configured_disabled", False)

    @classmethod
    def can_resume_running(cls, snapshot):
        devices = snapshot["devices"]
        return (snapshot["service_state"] == SERVICE_RUNNING
                and any(d.get("configured_disabled", False) for d in devices)
                and all(cls._healthy(d) for d in devices))

    @staticmethod
    def _check_restart_problem(snapshot):
        if any(d["problem"] == CM_PROB_NEED_RESTART for d in snapshot["devices"]):
            raise EnableRestartRequired("Windows 设备问题代码 14，重启后才能启用 DD。", snapshot=snapshot)
        if any(d.get("devnode_status", 0) & DN_NEED_RESTART for d in snapshot["devices"]):
            raise EnableRestartRequired("Windows 设备状态要求重新启动，重启后才能启用 DD。", snapshot=snapshot)

    @staticmethod
    def _instance_disable_marks(snapshot):
        return {(d["instance"].casefold(), d.get("configured_disabled", False)) for d in snapshot["devices"]}

    def preflight(self):
        snapshot = self.backend.snapshot()
        if not snapshot["devices"]:
            raise DeviceError("未找到 ddhid63340 虚拟设备，请先安装匹配的 DD HID 63340 驱动。")
        self._check_restart_problem(snapshot)
        devices = snapshot["devices"]
        marked = [d for d in devices if d.get("configured_disabled", False)]
        pending_disable = len(marked) == len(devices) or any(d["started"] for d in marked)
        if snapshot["service_state"] != SERVICE_STOPPED and pending_disable and not self.can_resume_running(snapshot):
            raise RestartRequired("Windows 仍显示 DD 停用待完成。请重启电脑后重新启用助手。",
                                  snapshot=snapshot)
        return snapshot

    def start(self, snapshot=None):
        snapshot = self.preflight() if snapshot is None else snapshot
        if self.can_resume_running(snapshot):
            # The configuration applies to a later boot. This session can use a
            # verified running node without asking PnP to enable it again.
            current = self.backend.snapshot()
            self._check_restart_problem(current)
            if (not self.can_resume_running(current)
                    or self._instance_disable_marks(current) != self._instance_disable_marks(snapshot)):
                raise DeviceError(f"复核时 DD 设备状态发生变化，未复用本次运行的设备。当前状态：{current}")
            return current
        for device in snapshot["devices"]:
            if snapshot["service_state"] != SERVICE_RUNNING or not self._ready(device):
                self.backend.enable(device["instance"])
        return self._wait_until_ready()

    def stop(self):
        errors = []
        for device in self.backend.snapshot()["devices"]:
            if self._disabled(device) or device.get("configured_disabled", False):
                continue
            try:
                self.backend.disable(device["instance"])
            except (OSError, DeviceError) as exc:
                errors.append(str(exc))
        deadline = time.monotonic() + self.timeout
        while True:
            snapshot = self.backend.snapshot()
            devices = snapshot["devices"]
            if snapshot["service_state"] == SERVICE_STOPPED and all(self._disabled(d) for d in devices):
                return snapshot
            if errors or time.monotonic() >= deadline:
                if devices and all(d.get("configured_disabled", False) for d in devices):
                    if self.can_resume_running(snapshot):
                        raise RestartRequired("DD 仍在运行，设备已保留禁用标记。再次使用妍姿助手可以直接打开；"
                                              "如需让驱动完全停止，请重启电脑后复核。")
                    raise RestartRequired("DD 设备已标记为禁用，Windows 尚未确认驱动停止。请重启电脑完成停用并复核。")
                if errors:
                    raise DeviceError("Windows 未完成 DD 设备停用：" + "；".join(errors))
                raise DeviceError(f"DD 内核驱动尚未停止；当前状态：{snapshot}。请重启电脑后复核。")
            time.sleep(.1)
