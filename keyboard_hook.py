"""Windows physical input hooks. All application work runs outside the hooks."""

from __future__ import annotations

# YH-ORIGIN: Yukki / ssyb | KEY-01 | publication trace; see NOTICE.md.
import ctypes
import os
import queue
import threading
from collections import OrderedDict
from ctypes import wintypes
from dataclasses import dataclass
from time import monotonic


WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
LLMHF_INJECTED = 0x01
LLMHF_LOWER_IL_INJECTED = 0x02
WHEEL_DELTA = 120
WHEEL_KEYS = frozenset(("wheel_up", "wheel_down"))
MOUSE_BUTTONS = {1: "x1", 2: "x2"}
XBUTTON_VKS = {"x1": 0x05, "x2": 0x06}
WHEEL_CONTROL_PAUSE = 0.15
LLKHF_ALTDOWN = 0x20
MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, left/right Win
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02
MAPVK_VK_TO_VSC_EX = 4
ERROR_INVALID_HOOK_HANDLE = 1404

VK_CODES = {chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)}
VK_CODES.update({str(i): ord(str(i)) for i in range(10)})
VK_CODES.update({f"f{i}": 0x70 + i - 1 for i in range(1, 13)})
VK_CODES.update({f"num{i}": 0x60 + i for i in range(10)})
VK_CODES.update({"tab": 0x09, "space": 0x20})
VK_TO_KEY = {vk: key for key, vk in VK_CODES.items()}
# NumLock/Shift can make a held numpad key appear under a navigation VK.
NUMPAD_NAVIGATION_ALIASES = {
    "num0": 0x2D, "num1": 0x23, "num2": 0x28, "num3": 0x22,
    "num4": 0x25, "num5": 0x0C, "num6": 0x27, "num7": 0x24,
    "num8": 0x26, "num9": 0x21,
}


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


@dataclass(frozen=True)
class WheelPulse:
    key: str
    when: float
    notches: int


class InputEvents(queue.Queue):
    """Keep the first and latest undelivered skill notches in event order."""

    _FIRST = object()
    _LATEST = object()
    _INPUT = frozenset(("press", "release", "capture", "wheel", "wheel_control"))

    def __init__(self):
        super().__init__()

    def _init(self, maxsize):
        self.queue = OrderedDict()

    def _put(self, event):
        self.queue[object()] = event

    def _get(self):
        slot, (event, value) = self.queue.popitem(last=False)
        if slot is self._FIRST and self._LATEST in self.queue:
            event = "wheel_first"
        return event, value

    def put(self, item, block=True, timeout=None):
        if item[0] not in ("wheel", "wheel_control"):
            return super().put(item, block, timeout)
        with self.not_full:
            before = len(self.queue)
            if item[0] == "wheel_control":
                slot = item
                self.queue[slot] = item
                self.queue.move_to_end(slot)
            elif self._FIRST not in self.queue and self._LATEST not in self.queue:
                self.queue[self._FIRST] = item
                if item[1].notches > 1:
                    self.queue[self._LATEST] = item
            else:
                self.queue[self._LATEST] = item
                self.queue.move_to_end(self._LATEST)
            self.unfinished_tasks += len(self.queue) - before
            self.not_empty.notify()

    def discard_input(self, *, wheel_only=False):
        kinds = {"wheel", "wheel_control"} if wheel_only else self._INPUT
        with self.mutex:
            slots = [slot for slot, (kind, _) in self.queue.items() if kind in kinds]
            for slot in slots:
                del self.queue[slot]
            self.unfinished_tasks -= len(slots)
            if not self.unfinished_tasks:
                self.all_tasks_done.notify_all()

    def has_pending_press(self, keys):
        with self.mutex:
            return any(kind == "press" and key in keys for kind, key in self.queue.values())


def _normalize(key: str) -> str:
    return (key or "").strip().lower()


@dataclass(frozen=True)
class _HeldKey:
    key: str
    suppressed: bool
    watched: bool


class HookState:
    """Pure physical-key state machine, called under KeyboardHook's state lock.

    A key's first physical down determines the handling of its entire hold.
    Reconfiguration cannot leak a suppressed release, or turn an existing
    disabled hold into a new macro press. Injected events never alter holds.
    """

    def __init__(self) -> None:
        self.toggle = ""
        self.suppressed: frozenset[str] = frozenset()
        self.watched: frozenset[str] = frozenset()
        self.enabled = False
        self.held: dict[str | tuple[int, bool], _HeldKey] = {}
        self.capture_mouse = False
        self.capture_sent = False
        self.wheel_controls: frozenset[str] = frozenset()
        self.wheel_remainder = 0
        self.wheel_control_times: dict[str, float] = {}
        self.captured_wheel_times: dict[str, float] = {}

    def configure(
        self, toggle: str, suppressed: set[str], watched: set[str], enabled: bool,
        *, capture_mouse: bool = False, wheel_controls=(),
    ) -> None:
        toggle = _normalize(toggle)
        suppressed = frozenset(_normalize(key) for key in suppressed if _normalize(key))
        watched = frozenset(_normalize(key) for key in watched if _normalize(key))
        controls = frozenset(_normalize(key) for key in wheel_controls) | ({toggle} & WHEEL_KEYS)
        if (toggle, suppressed, watched, enabled, capture_mouse, controls) != (
                self.toggle, self.suppressed, self.watched, self.enabled, self.capture_mouse, self.wheel_controls):
            self.wheel_remainder = 0
        if capture_mouse != self.capture_mouse:
            self.capture_sent = False
        if controls != self.wheel_controls or capture_mouse:
            self.wheel_control_times.clear()
        self.toggle, self.suppressed, self.watched = toggle, suppressed, watched
        self.enabled, self.capture_mouse, self.wheel_controls = enabled, capture_mouse, controls

    def seed_held(self, key: str, physical_key: tuple[int, bool] | None = None) -> None:
        """Pass through a hold that began before the hook was installed."""
        key = _normalize(key)
        self.held.setdefault(physical_key if physical_key is not None else key,
                             _HeldKey(key, False, False))

    def transition(
        self, key: str, down: bool, injected: bool = False,
        *, physical_key: tuple[int, bool] | None = None, modified: bool = False, mouse: bool = False,
    ) -> tuple[bool, tuple[tuple[str, str], ...]]:
        # Yukki / ssyb [KEY-02]: a physical hold keeps its first-down decision.
        key = _normalize(key)
        if injected or (not key and physical_key is None):
            return False, ()
        identity = physical_key if physical_key is not None else key
        if down:
            held = self.held.get(identity)
            if held is not None:
                return held.suppressed, ()
            if modified:
                self.seed_held(key, physical_key)
                return False, ()
            if mouse and self.capture_mouse:
                self.held[identity] = _HeldKey(key, True, False)
                return True, self._capture(key)
            toggle = bool(self.toggle) and key == self.toggle
            suppressed = toggle or (self.enabled and key in self.suppressed)
            watched = toggle or (self.enabled and (key in self.suppressed or key in self.watched))
            # VK can change mid-hold (e.g. Num8 becomes Up after pressing Shift).
            # Retain even unsupported keys so a repeat cannot become a new press.
            self.held[identity] = _HeldKey(key, suppressed, watched)
            return suppressed, (("press", key),) if watched else ()
        held = self.held.pop(identity, None)
        if held is None:
            # The hook may have started while this key was already held.
            return False, ()
        return held.suppressed, (("release", held.key),) if held.watched else ()

    def _capture(self, key):
        if self.capture_sent:
            return ()
        self.capture_sent = True
        return (("capture", key),)

    def wheel(self, delta: int, when: float, *, modified: bool = False):
        if not delta:
            return False, ()
        key = "wheel_up" if delta > 0 else "wheel_down"
        toggle = key == self.toggle
        suppress = self.capture_mouse or toggle or (self.enabled and key in self.suppressed)
        watched = suppress or (self.enabled and key in self.watched)
        if modified or not watched:
            self.wheel_remainder = 0
            return False, ()
        if not self.capture_mouse and key in self.captured_wheel_times:
            elapsed = when - self.captured_wheel_times[key]
            if elapsed < WHEEL_CONTROL_PAUSE:
                self.captured_wheel_times[key] = when
                return suppress, ()
            del self.captured_wheel_times[key]
        self.wheel_remainder += delta
        notches, remainder = divmod(abs(self.wheel_remainder), WHEEL_DELTA)
        self.wheel_remainder = remainder if self.wheel_remainder >= 0 else -remainder
        if not notches:
            return suppress, ()
        if self.capture_mouse:
            # Continuing the recording gesture must never fire the newly bound toggle.
            self.captured_wheel_times[key] = when
            return True, self._capture(key)
        if key in self.wheel_controls:
            last = self.wheel_control_times.get(key)
            same_burst = last is not None and when - last < WHEEL_CONTROL_PAUSE
            self.wheel_control_times[key] = when
            return suppress, () if same_burst else (("wheel_control", key),)
        return suppress, (("wheel", WheelPulse(key, when, notches)),)


class _Win32Backend:
    """Declare every WinAPI signature, including pointer-sized hook handles."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("键鼠钩子仅支持 Windows")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )
        self.user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int, self.callback_type, wintypes.HINSTANCE, wintypes.DWORD
        ]
        self.user32.SetWindowsHookExW.restype = wintypes.HHOOK
        self.user32.CallNextHookEx.argtypes = [
            wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        ]
        self.user32.CallNextHookEx.restype = ctypes.c_ssize_t
        self.user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        self.user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        self.user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        self.user32.GetMessageW.restype = wintypes.BOOL
        self.user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND,
            wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        self.user32.PeekMessageW.restype = wintypes.BOOL
        self.user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        self.user32.TranslateMessage.restype = wintypes.BOOL
        self.user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        self.user32.DispatchMessageW.restype = ctypes.c_ssize_t
        self.user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        self.user32.PostThreadMessageW.restype = wintypes.BOOL
        self.user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self.user32.GetAsyncKeyState.restype = wintypes.SHORT
        self.user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        self.user32.MapVirtualKeyW.restype = wintypes.UINT
        self.kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self.kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self.kernel32.GetCurrentThreadId.argtypes = []
        self.kernel32.GetCurrentThreadId.restype = wintypes.DWORD


class KeyboardHook:
    def __init__(self, events: InputEvents) -> None:
        self.events = events
        self._state = HookState()
        self._state_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._backend: _Win32Backend | None = None
        self._handle = None
        self._callback_ref = None
        self._mouse_handle = None
        self._mouse_callback_ref = None
        self._startup_error: OSError | None = None
        self._cleanup_ok = True
        self._cleanup_error = ""

    @property
    def cleanup_error(self) -> str:
        """Most recent incomplete shutdown reason, cleared after recovery."""
        return self._cleanup_error

    def configure(
        self, toggle: str, suppressed: set[str], watched: set[str], enabled: bool,
        *, capture_mouse: bool = False, wheel_controls=(), clear_inputs=False, clear_wheel=False,
    ) -> None:
        with self._state_lock:
            self._state.configure(toggle, suppressed, watched, enabled,
                                  capture_mouse=capture_mouse, wheel_controls=wheel_controls)
            if clear_inputs or clear_wheel:
                self._state.wheel_remainder = 0
                self.events.discard_input(wheel_only=not clear_inputs)

    def rearm_mouse_capture(self):
        with self._state_lock:
            self._state.capture_sent = False

    def _emit(self, event: tuple[str, str | WheelPulse]) -> None:
        # InputEvents coalesces wheel traffic without waiting for capacity.
        try:
            self.events.put_nowait(event)
        except queue.Full:
            pass

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if (self._handle is not None or self._mouse_handle is not None) and not self._remove_hooks():
                raise OSError(self._cleanup_error)
            self._backend = _Win32Backend()
            self._stop.clear()
            self._ready.clear()
            self._startup_error = None
            self._cleanup_ok = True
            self._cleanup_error = ""
            self._thread_id = None
            with self._state_lock:
                self._state.held.clear()
                self._state.wheel_remainder = 0
                self._state.wheel_control_times.clear()
                self._state.captured_wheel_times.clear()
            self._thread = threading.Thread(
                target=self._run, name="keyboard-hook", daemon=True
            )
            self._thread.start()
            if not self._ready.wait(2.0):
                self._stop.set()
                self._wake()
                raise OSError("键鼠钩子启动超时")
            if self._startup_error is not None:
                self._thread.join(0.5)
                raise self._startup_error

    def _wake(self) -> bool:
        if self._backend is None or self._thread_id is None:
            return False
        return bool(self._backend.user32.PostThreadMessageW(
            self._thread_id, WM_QUIT, 0, 0
        ))

    def close(self, timeout: float = 2.0) -> bool:
        """Wake the blocking message loop and wait until its hook is removed."""
        with self._lifecycle_lock:
            self._stop.set()
            thread = self._thread
            if thread is None:
                return True
            if thread.is_alive():
                self._wake()
                if thread is threading.current_thread():
                    return False
                thread.join(timeout=max(0.0, timeout))
            if thread.is_alive():
                self._report_cleanup_error("键鼠监听线程尚未退出，正在重试关闭")
                return False
            # An earlier native unhook failure must be retryable. Only retry
            # after joining, so no callback can still be executing on the worker.
            if self._handle is not None or self._mouse_handle is not None:
                return self._remove_hooks()
            self._cleanup_error = ""
            return self._cleanup_ok

    def _report_cleanup_error(self, message: str) -> None:
        if self._cleanup_error != message:
            self._emit(("error", message))
        self._cleanup_error = message

    def _remove_hooks(self) -> bool:
        failures = []
        for handle, callback, name in (("_mouse_handle", "_mouse_callback_ref", "鼠标"),
                                       ("_handle", "_callback_ref", "键盘")):
            try:
                self._remove_hook(handle, callback)
            except Exception as exc:
                failures.append(f"{name}钩子释放失败：{exc}")
        self._cleanup_ok = not failures
        if failures:
            self._report_cleanup_error("；".join(failures))
        else:
            self._cleanup_error = ""
        return self._cleanup_ok

    def _remove_hook(self, handle_attr, callback_attr):
        handle = getattr(self, handle_attr)
        if not handle:
            setattr(self, handle_attr, None)
            setattr(self, callback_attr, None)
            return
        backend = self._backend
        assert backend is not None
        ctypes.set_last_error(0)
        removed = backend.user32.UnhookWindowsHookEx(handle)
        if not removed:
            error = ctypes.get_last_error()
            # Windows can remove hooks when their owning thread exits.
            # Keep the callback alive until native removal is confirmed.
            if error != ERROR_INVALID_HOOK_HANDLE:
                raise ctypes.WinError(error) if error else OSError("UnhookWindowsHookEx 失败")
        setattr(self, handle_attr, None)
        setattr(self, callback_attr, None)

    def _modifiers_down(self):
        return any(self._backend.user32.GetAsyncKeyState(vk) & 0x8000 for vk in MODIFIER_VKS)

    def _callback(self, n_code: int, w_param: int, l_param: int) -> int:
        backend = self._backend
        assert backend is not None
        try:
            if n_code == HC_ACTION and w_param in (
                WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP
            ):
                event = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                key = VK_TO_KEY.get(int(event.vkCode), "")
                injected = bool(event.flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))
                scan = int(event.scanCode)
                physical_key = (scan, bool(event.flags & LLKHF_EXTENDED)) if scan else None
                if not injected and (key or physical_key is not None):
                    down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    modified = down and bool(key) and (
                        bool(event.flags & LLKHF_ALTDOWN) or
                        self._modifiers_down()
                    )
                    with self._state_lock:
                        suppress, events = self._state.transition(
                            key, down, physical_key=physical_key, modified=modified,
                        )
                        for queued in events:
                            self._emit(queued)
                    if suppress:
                        return 1
        except Exception as exc:
            self._emit(("error", f"键盘钩子处理失败: {exc}"))
        return backend.user32.CallNextHookEx(self._handle, n_code, w_param, l_param)

    def _mouse_callback(self, n_code: int, w_param: int, l_param: int) -> int:
        backend = self._backend
        assert backend is not None
        try:
            if n_code == HC_ACTION and w_param in (WM_XBUTTONDOWN, WM_XBUTTONUP, WM_MOUSEWHEEL):
                event = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not event.flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED):
                    data = (event.mouseData >> 16) & 0xFFFF
                    modified = w_param != WM_XBUTTONUP and self._modifiers_down()
                    with self._state_lock:
                        if w_param == WM_MOUSEWHEEL:
                            delta = ctypes.c_short(data).value
                            suppress, events = self._state.wheel(delta, monotonic(), modified=modified)
                        else:
                            key = MOUSE_BUTTONS.get(data, "")
                            suppress, events = self._state.transition(
                                key, w_param == WM_XBUTTONDOWN, modified=modified, mouse=True,
                            )
                        for queued in events:
                            self._emit(queued)
                    if suppress:
                        return 1
        except Exception as exc:
            self._emit(("error", f"鼠标钩子处理失败：{exc}"))
        return backend.user32.CallNextHookEx(self._mouse_handle, n_code, w_param, l_param)

    def _run(self) -> None:
        backend = self._backend
        assert backend is not None
        try:
            self._thread_id = int(backend.kernel32.GetCurrentThreadId())
            msg = wintypes.MSG()
            # Create this thread's message queue before close() can post WM_QUIT.
            backend.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            self._callback_ref = backend.callback_type(self._callback)
            self._handle = backend.user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._callback_ref,
                backend.kernel32.GetModuleHandleW(None), 0
            )
            if not self._handle:
                raise ctypes.WinError(ctypes.get_last_error())
            self._mouse_callback_ref = backend.callback_type(self._mouse_callback)
            self._mouse_handle = backend.user32.SetWindowsHookExW(
                WH_MOUSE_LL, self._mouse_callback_ref, backend.kernel32.GetModuleHandleW(None), 0
            )
            if not self._mouse_handle:
                raise ctypes.WinError(ctypes.get_last_error())
            with self._state_lock:
                for key, vk in XBUTTON_VKS.items():
                    if backend.user32.GetAsyncKeyState(vk) & 0x8000:
                        self._state.seed_held(key)
                for key, vk in VK_CODES.items():
                    if backend.user32.GetAsyncKeyState(vk) & 0x8000:
                        # Preserve an existing game's key-down/up pair and do
                        # not mistake its next autorepeat for a new trigger.
                        scan = backend.user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC_EX)
                        physical_key = (scan & 0xFF, bool(scan & 0xFF00)) if scan else None
                        self._state.seed_held(key, physical_key)
                for key, alias_vk in NUMPAD_NAVIGATION_ALIASES.items():
                    if backend.user32.GetAsyncKeyState(alias_vk) & 0x8000:
                        # Async VK state cannot distinguish the separate arrow
                        # from the numpad. Prefer no accidental macro: pass the
                        # matching numpad hold through until its first key-up.
                        # If only the separate arrow was held, the first numpad
                        # press also passes through; following presses work.
                        scan = backend.user32.MapVirtualKeyW(VK_CODES[key], MAPVK_VK_TO_VSC_EX)
                        physical_key = (scan & 0xFF, False) if scan else None
                        self._state.seed_held(key, physical_key)
            self._ready.set()
            while not self._stop.is_set():
                result = backend.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                if result == 0:
                    break
                backend.user32.TranslateMessage(ctypes.byref(msg))
                backend.user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            error = OSError(f"键鼠监听失败: {exc}")
            if not self._ready.is_set():
                self._startup_error = error
            self._emit(("error", str(error)))
        finally:
            self._remove_hooks()
            self._ready.set()
            self._thread_id = None
