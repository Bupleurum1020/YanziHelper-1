"""A separate, exclusive guardian owns the DD device for one application session.

The guardian watches a real Windows process handle (including creation time),
so a crashed GUI is cleaned up too. It never loads an input DLL or sends keys.
"""
from __future__ import annotations

# YH-ORIGIN: Yukki / ssyb | LIFE-01 | publication trace; see NOTICE.md.
import _winapi
import ctypes
from ctypes import wintypes as w
import json
import msvcrt
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

from dd_device import (DDDeviceController, DeviceError, EnableRestartRequired, InstallationRestartRequired,
                       RestartRequired, _signature)

MUTEX = r"Global\YanziHelper.DDHID63340.Lifecycle.v1"
APP_MUTEX = r"Global\YanziHelper.Application.v1"
INSTALL_APPROVAL_ENV = "YANZI_DD_INSTALL_APPROVAL"
TERMINAL_ERROR_TYPES = {"restart_required": RestartRequired, "enable_restart_required": EnableRestartRequired,
                        "install_restart_required": InstallationRestartRequired}


class StopRequestError(DeviceError):
    """The parent could not notify its guardian; device shutdown is unverified."""


def write_state(path, **state):
    data = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), **state}
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(3):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == 2:
                raise
            # A Windows reader can briefly deny replacement of the old file.
            time.sleep(.01)


def _read_state_text(path):
    # Share deletion so the other process can replace the file atomically.
    share_read_write_delete = 0x7
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, share_read_write_delete,
                                0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
        return stream.read()


def read_state(path):
    try:
        state = json.loads(_read_state_text(path))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DeviceError(f"读取 DD 监护状态失败，当前无法确认驱动状态：{path}（{exc}）") from exc
    if not isinstance(state, dict):
        raise DeviceError(f"DD 监护状态格式无效，当前无法确认驱动状态：{path}（应为 JSON 对象）")
    return state


class ProcessHandles:
    def __init__(self):
        self.dll = ctypes.WinDLL("kernel32", use_last_error=True)
        _signature(self.dll, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        _signature(self.dll, "GetProcessTimes", w.BOOL, w.HANDLE,
                   *([ctypes.POINTER(w.FILETIME)] * 4))
        _signature(self.dll, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
        _signature(self.dll, "CreateMutexW", w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
        _signature(self.dll, "ReleaseMutex", w.BOOL, w.HANDLE)
        _signature(self.dll, "CloseHandle", w.BOOL, w.HANDLE)

    def open_process(self, pid):
        handle = self.dll.OpenProcess(0x100000 | 0x1000, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def birth(self, handle):
        times = [w.FILETIME() for _ in range(4)]
        if not self.dll.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def alive(self, handle):
        result = self.dll.WaitForSingleObject(handle, 0)
        if result == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 258

    def acquire(self, name=MUTEX):
        handle = self.dll.CreateMutexW(None, False, name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if self.dll.WaitForSingleObject(handle, 0) not in (0, 0x80):
            self.close(handle)
            if name == APP_MUTEX:
                raise DeviceError("妍姿助手已打开，请先关闭现有窗口。")
            raise DeviceError("另一个助手正在使用或清理 DD 驱动，请稍后重试。")
        return handle

    def close(self, handle):
        if handle:
            self.dll.CloseHandle(handle)

    def release(self, handle):
        self.dll.ReleaseMutex(handle)
        self.close(handle)


def run_guardian(parent_pid, parent_birth, folder, report_path, driver_folder=None):
    """Internal executable mode. No Tk, no global hook, no input DLL."""
    # Yukki / ssyb [LIFE-02]: bind cleanup to process identity, including birth time.
    state_path = folder / "state.json"
    handles = ProcessHandles()
    parent = mutex = None
    controller = None
    owns_device = False

    def report(phase, *, persist=True, **details):
        # A refused second instance must not overwrite the active one's report.
        paths = (report_path, state_path) if mutex and persist else (state_path,)
        report_errors = {}
        state_written = False
        for path in paths:
            try:
                write_state(path, phase=phase, guardian_pid=os.getpid(),
                            **details, **({"report_errors": report_errors} if report_errors else {}))
            except OSError as exc:
                # Neither a missing IPC directory nor a failed diagnostic write
                # may prevent the guardian from disabling an owned device.
                report_errors[str(path)] = str(exc)
            else:
                if path == state_path:
                    state_written = True
        return state_written

    def stop(startup_error=None):
        nonlocal owns_device
        owns_device = False
        context = {"startup_error": str(startup_error)} if startup_error else {}
        if isinstance(startup_error, EnableRestartRequired):
            context["startup_phase"] = "enable_restart_required"
        report("stopping", **context)
        try:
            snapshot = controller.stop()
        except Exception as exc:
            phase = "restart_required" if isinstance(exc, RestartRequired) else "failed"
            details = {"error": str(exc), "cleanup_ok": False, **context}
            try:
                details["snapshot"] = controller.backend.snapshot()
            except Exception as snapshot_exc:
                details["snapshot_error"] = str(snapshot_exc)
            report(phase, **details)
            return False
        if startup_error:
            report("failed", error=str(startup_error), cleanup_ok=True, snapshot=snapshot, **context)
        else:
            report("stopped", snapshot=snapshot)
        return True

    def cancelled():
        return (folder / "stop").exists() or not handles.alive(parent)

    def finish_cancel():
        if owns_device:
            return 0 if stop() else 1
        report("cancelled", persist=False)
        return 0

    def confirm_install():
        approval = os.environ.get(INSTALL_APPROVAL_ENV)
        if not approval:
            raise DeviceError("DD 驱动安装确认通道未初始化。")
        if not report("confirm_install", persist=False):
            raise DeviceError("无法请求 DD 驱动安装确认。")
        while not cancelled():
            try:
                supplied = (folder / "install").read_text(encoding="ascii")
            except (FileNotFoundError, UnicodeError):
                supplied = ""
            if secrets.compare_digest(supplied, approval):
                return True
            time.sleep(.1)
        return False

    def before_install():
        nonlocal owns_device
        if cancelled():
            return False
        if not report("installing", persist=False):
            raise DeviceError("无法报告 DD 驱动安装状态。")
        owns_device = True
        return True

    try:
        parent = handles.open_process(parent_pid)
        if handles.birth(parent) != parent_birth or not handles.alive(parent):
            raise DeviceError("助手进程已退出，未启用 DD 驱动。")
        mutex = handles.acquire()
        controller = DDDeviceController()
        if cancelled():
            return finish_cancel()
        if driver_folder is not None:
            from dd_install import ensure_dd_driver
            try:
                installed = ensure_dd_driver(driver_folder, confirm_install, locked_handles=handles,
                                             before_install=before_install)
            except InstallationRestartRequired as exc:
                report("install_restart_required", error=str(exc))
                return 1
            if not installed:
                return finish_cancel()
        if not report("starting", persist=False):
            raise DeviceError("无法报告 DD 驱动启动状态。")
        snapshot = controller.preflight()
        if cancelled():
            return finish_cancel()
        # A failed read-only recheck must not disable a device this session never took over.
        reuse_running = controller.can_resume_running(snapshot)
        if not reuse_running:
            owns_device = True
        snapshot = controller.start(snapshot)
        owns_device = True
        if not report("ready", snapshot=snapshot, reused_running_device=reuse_running):
            raise DeviceError("无法向助手报告 DD 启动状态，监护进程将停用设备。")
        while not cancelled():
            time.sleep(.1)
        return 0 if stop() else 1
    except Exception as exc:
        error = str(exc)
        if owns_device:
            # Keep the terminal cleanup result (especially restart_required)
            # instead of replacing it with the original startup failure.
            stop(startup_error=exc)
        else:
            phase = "restart_required" if isinstance(exc, RestartRequired) else "failed"
            if isinstance(exc, EnableRestartRequired):
                phase = "enable_restart_required"
            details = {"snapshot": exc.snapshot} if isinstance(exc, RestartRequired) and exc.snapshot is not None else {}
            report(phase, error=error, cleanup_ok=phase == "failed", **details)
        return 1
    finally:
        if mutex:
            handles.release(mutex)
        handles.close(parent)
        # The parent usually removes IPC files. On a crash, retain the report
        # beside the EXE and remove only known files in this session directory.
        if parent and not _parent_exists(parent_pid, parent_birth):
            cleanup_session(folder)


def _parent_exists(pid, birth):
    handles = ProcessHandles()
    handle = None
    try:
        handle = handles.open_process(pid)
        return handles.birth(handle) == birth and handles.alive(handle)
    except OSError:
        return False
    finally:
        handles.close(handle)


def cleanup_session(folder):
    for name in ("state.json", "state.tmp", "stop", "install"):
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


class DDDriverSession:
    def __init__(self, entry_path, report_path, driver_folder=None):
        self.entry_path, self.report_path = Path(entry_path), Path(report_path)
        self.driver_folder = driver_folder
        self.process = None
        self.folder = None
        self.finished = False
        self.error = ""
        self.error_type = DeviceError
        self.stop_requested = False
        self.install_requested = False
        self._install_approval = None
        self.start_deadline = 0.0
        self.start_timeout = 45
        self._state_read_unavailable_since = None

    def begin(self, timeout=45):
        """Spawn once. The GUI polls startup without waiting on native device calls."""
        if self.process is not None or self.finished:
            raise DeviceError("DD 监护会话已经使用。")
        self.folder = Path(tempfile.mkdtemp(prefix="yanzi-dd-"))
        try:
            handles = ProcessHandles()
            parent = handles.open_process(os.getpid())
            try:
                birth = handles.birth(parent)
            finally:
                handles.close(parent)
            command = [sys.executable]
            if not getattr(sys, "frozen", False):
                command += [str(self.entry_path)]
            command += ["--dd-guardian", str(os.getpid()), str(birth), str(self.folder), str(self.report_path)]
            if self.driver_folder is not None:
                command.append(str(self.driver_folder))
            env = os.environ.copy()
            if self.driver_folder is not None:
                self._install_approval = secrets.token_hex(32)
                env[INSTALL_APPROVAL_ENV] = self._install_approval
            # An independent extraction survives a crashed one-file parent.
            env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            self.process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            cleanup_session(self.folder)
            raise
        self.start_timeout = timeout
        self.start_deadline = time.monotonic() + timeout

    def poll_startup(self):
        if self.process is None:
            raise DeviceError("尚未启动 DD 监护进程。")
        exited = self.process.poll() is not None
        try:
            state = read_state(self.folder / "state.json")
        except DeviceError as exc:
            cause = exc.__cause__
            if not exited and getattr(cause, "winerror", None) in (5, 32):
                now = time.monotonic()
                if self._state_read_unavailable_since is None:
                    self._state_read_unavailable_since = now
                # The writer can temporarily own the name during replacement.
                # Continue normal polling, but surface a persistent access failure.
                if now < self.start_deadline and now - self._state_read_unavailable_since < .15:
                    return {}
            raise
        self._state_read_unavailable_since = None
        phase = state.get("phase")
        if exited:
            self.finished = True
            cleanup_session(self.folder)
            if phase == "cancelled":
                return state
            self.error = state.get("error") or "DD 监护进程未能启动。"
            self.error_type = TERMINAL_ERROR_TYPES.get(str(phase), DeviceError)
            # Startup and subsequent cleanup can fail for different reasons.
            # Keep the cleanup outcome for close(), and show both to the caller.
            message = state.get("startup_error") or self.error
            if message != self.error:
                message += f"\n退出清理：{self.error}"
            startup_type = TERMINAL_ERROR_TYPES.get(state.get("startup_phase"), self.error_type)
            if issubclass(startup_type, RestartRequired):
                raise startup_type(message, snapshot=state.get("snapshot"))
            raise startup_type(message)
        if phase in ("confirm_install", "installing"):
            self.start_deadline = time.monotonic() + self.start_timeout
        elif phase not in ("ready", "stopping") and time.monotonic() >= self.start_deadline:
            # Do not kill a guardian while it may own an enabled device.
            self.request_stop()
            raise DeviceError("等待 DD 设备启动超时，监护进程将继续完成清理。")
        return state

    def approve_install(self):
        if self._install_approval is None or self.stop_requested:
            raise DeviceError("DD 驱动安装确认已失效。")
        (self.folder / "install").write_text(self._install_approval, encoding="ascii")
        self.install_requested = True

    def start(self, timeout=45):
        """Blocking startup for the explicit lifecycle check."""
        self.begin(timeout)
        while True:
            state = self.poll_startup()
            if state.get("phase") == "ready":
                return state
            if state.get("phase") in ("cancelled", "confirm_install"):
                self.request_stop()
                raise DeviceError("DD 驱动启动已取消。")
            time.sleep(.05)

    def request_stop(self):
        if self.process is not None and not self.stop_requested and self.process.poll() is None:
            try:
                (self.folder / "stop").touch()
            except OSError as exc:
                raise StopRequestError(
                    f"无法发送 DD 停用请求，当前尚未确认驱动停止：{exc}。"
                    "助手进程退出后，独立监护将继续尝试清理。"
                ) from exc
            self.stop_requested = True

    def close(self):
        """Nonblocking: False while cleaning, True when no DD cleanup remains."""
        if self.finished:
            if self.error:
                raise self.error_type(self.error)
            return True
        if self.process is None:
            self.finished = True
            return True
        self.request_stop()
        if self.process.poll() is None:
            return False
        state = read_state(self.folder / "state.json")
        self.finished = True
        phase = state.get("phase")
        verified = ((self.process.returncode == 0 and phase in ("stopped", "cancelled"))
                    or (phase == "failed" and state.get("cleanup_ok") is True))
        if not verified:
            self.error = state.get("error") or "未能确认 DD 驱动已经停止，请查看 dd-driver-status.json。"
            self.error_type = TERMINAL_ERROR_TYPES.get(str(phase), DeviceError)
        cleanup_session(self.folder)
        if self.error:
            raise self.error_type(self.error)
        return True

    def check_alive(self):
        if self.process is not None and self.process.poll() is not None:
            state = read_state(self.folder / "state.json")
            raise DeviceError(state.get("error") or "DD 监护进程意外退出，请退出助手后重新打开。")


def ensure_administrator():
    """Relaunch normal app entry via UAC; automated driver-free self-tests skip it."""
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    _signature(shell, "IsUserAnAdmin", w.BOOL)
    if shell.IsUserAnAdmin():
        return True
    _signature(shell, "ShellExecuteW", ctypes.c_ssize_t,
               w.HWND, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_int)
    args = sys.argv[1:] if getattr(sys, "frozen", False) else [str(Path(sys.argv[0]).resolve()), *sys.argv[1:]]
    # The elevated process must not reuse a one-file extraction that disappears
    # as soon as this unelevated launcher returns.
    old_reset = os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        result = shell.ShellExecuteW(None, "runas", sys.executable, subprocess.list2cmdline(args), None, 1)
    finally:
        if old_reset is None:
            os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
        else:
            os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = old_reset
    if result <= 32:
        raise DeviceError("需要管理员权限才能启停 DD 虚拟设备；授权未完成，助手未启动。")
    return False
