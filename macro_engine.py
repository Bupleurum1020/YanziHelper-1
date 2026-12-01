"""Serialize macro output without reading Tk widgets from worker threads."""

from __future__ import annotations

# YH-ORIGIN: Yukki / ssyb | MAC-01 | publication trace; see NOTICE.md.
import math
import threading
import time
from dataclasses import dataclass


@dataclass
class PeriodicKey:
    key: str
    interval: float
    due_at: float


@dataclass(frozen=True)
class FlowTargets:
    """Optional selectors around the two skill steps, looked up at dispatch."""

    keys: dict[str, tuple[str, str]]
    select_delay: float


@dataclass
class _Sequence:
    token: int
    trigger: str
    steps: tuple[tuple[str, float], ...]
    repeat: bool
    interval: float
    selected_at: float
    periodic: PeriodicKey | None = None
    released: bool = False
    completed_round: bool = False
    wait_for_hx: bool = False
    wheel: bool = False
    skill_key: str = ""
    keep_after: str = ""
    kept_steps: tuple[tuple[str, float], ...] = ()
    keeping_target: bool = False
    flow_targets: FlowTargets | None = None


class _OutputBlocked(Exception):
    pass


class MacroEngine:
    """Run the latest requested sequence on one persistent worker.

    Each step contains a key and a delay *before* pressing that key. Repeats
    wait ``interval`` seconds after the preceding sequence has finished.

    Releasing a trigger always allows its first sequence to finish, including
    a tap released before the worker starts. It prevents further repeats and
    interrupts a repeat already in progress. A new submission, ``stop()``, or
    ``close()`` cancels every uncommitted step of the old sequence, even its
    first iteration. A held repeat marked wait_for_hx instead hands off after
    the current round and its interval. A wheel detent is a protected one-shot.
    During a protected round and its interval, only the latest next selection
    waits to run. Stop and close always cancel both.
    Entering the dispatch critical section commits a step;
    its ``dd.key_press`` must finish so the corresponding key-up can run.
    ``stop()`` returns False while a committed call is still finishing and
    then reports ``("stopped", "")``. Only True or that completion event
    confirms that stopping has finished. Cancellation never waits indefinitely
    for native code.

    A driver error cancels all work, retries releasing held inputs on this
    worker, and sends ``("error", message)`` to the supplied queue. Further
    submissions are ignored until ``recover()`` retries cleanup on the worker
    and reports ``("recovered", "")``. Stopping alone never clears a fault.
    """

    def __init__(self, dd, events_queue, output_allowed=None, *, skip_key=None) -> None:
        self._dd = dd
        self._events = events_queue
        self._output_allowed = output_allowed
        self._skip_key = skip_key
        self._condition = threading.Condition()
        self._dispatch_lock = threading.Lock()
        self._token = 0
        self._stop_generation = 0
        self._hx_until = 0.0
        self._recent_hx_until = 0.0
        self._recent_hx_since = 0.0
        self._last_skill = ""
        self._progress = None
        self._flow_id = "manual"
        self._held: set[str] = set()
        self._pending: _Sequence | None = None
        self._deferred: _Sequence | None = None
        self._active: _Sequence | None = None
        self._closed = False
        self._faulted = False
        self._dispatching = False
        self._stopping = False
        self._stop_checks = 0
        self._recovering = False
        self._recovery_requested: int | None = None
        self._worker = threading.Thread(
            target=self._run, name="YanziMacroWorker", daemon=True
        )
        self._worker.start()

    @property
    def ready(self) -> bool:
        """Whether new sequences may be accepted, without waiting on native code."""
        with self._condition:
            return not (self._closed or self._faulted or self._recovering or self._stopping)

    @property
    def idle(self) -> bool:
        """Whether there is no committed output, queued work, or recovery."""
        with self._condition:
            return (not self._dispatching and self._pending is None
                    and self._deferred is None and self._active is None and not self._recovering)

    def current_triggers(self):
        with self._condition:
            current = self._pending or self._active
            return (current.trigger if current else None,
                    self._deferred.trigger if self._deferred else None)

    def set_flow(self, flow_id: str) -> None:
        """Apply the flow to selectors that have yet to commit, including deferred work."""
        with self._condition:
            self._flow_id = flow_id

    def wheel_is_protected_at(self, when: float) -> bool:
        """Whether a detent received at `when` already had a round ahead of it."""
        with self._condition:
            current = self._pending or self._active
            return self._recent_hx_since <= when < self._recent_hx_until or bool(
                current and current.token == self._token and current.wait_for_hx
                and current.selected_at <= when and (not current.completed_round or current.repeat))

    def overlay_state(self):
        """Snapshot the dispatched step and its handoff without blocking on the driver."""
        with self._condition:
            current = self._pending or self._active
            waiting = self._hx_until > time.monotonic()
            progress = self._progress
            if progress and not waiting and (current is None or progress[0] is not current):
                progress = None
            next_round = self._deferred
            if next_round is None and current and current.wait_for_hx and current.repeat and not current.released:
                next_round = current
            dispatched = None
            if progress:
                sequence, index, key = progress
                dispatched = (sequence.trigger, index)
                if sequence.keeping_target:
                    dispatched += (True,)
                elif sequence.flow_targets is not None:
                    dispatched += (False, key)
            return (current.trigger if current else None,
                    next_round.trigger if next_round else None,
                    dispatched, waiting)

    def submit(
        self,
        trigger: str,
        steps: tuple[tuple[str, float], ...],
        repeat: bool = False,
        interval: float = 1.2,
        *, periodic: PeriodicKey | None = None, wait_for_hx: bool = False, wheel: bool = False,
        skill_key: str = "", keep_after: str = "", kept_steps: tuple[tuple[str, float], ...] = (),
        flow_targets: FlowTargets | None = None,
    ) -> bool:
        """Queue the new sequence and return whether it was accepted."""
        trigger = trigger.strip().lower()
        if not trigger:
            raise ValueError("触发按键不能为空")
        normalized = tuple((key.strip().lower(), float(delay)) for key, delay in steps)
        if not normalized or any(not key for key, _ in normalized):
            raise ValueError("按键序列不能为空，且每一步必须指定按键")
        if any(not math.isfinite(delay) or delay < 0 for _, delay in normalized):
            raise ValueError("按键延迟必须是非负有限数值")
        repeat = bool(repeat and not wheel)
        interval = float(interval)
        if not math.isfinite(interval) or interval < 0 or (repeat and interval == 0):
            raise ValueError("循环间隔必须是有限数值，重复执行时必须大于零")

        with self._condition:
            if self._closed:
                raise RuntimeError("按键执行器已关闭")
            if (self._faulted or self._recovering or self._stopping
                    or (not wheel and trigger in self._held)):
                return False
            if not wheel:
                self._held.add(trigger)
            now = time.monotonic()
            if wheel and self._hx_until < self._recent_hx_until and now < self._recent_hx_until:
                self._hx_until = self._recent_hx_until
            self._promote_deferred_locked(now)
            current = self._pending or self._active
            defer = now < self._hx_until or (
                current is not None and current.token == self._token and current.wait_for_hx
                and (wheel or not current.repeat or not current.released or self._deferred is not None)
            )
            if not defer:
                self._token += 1
            request = _Sequence(self._token, trigger, normalized, repeat, interval, selected_at=now,
                                periodic=periodic, wait_for_hx=wait_for_hx or wheel, wheel=wheel, skill_key=skill_key,
                                keep_after=keep_after, kept_steps=kept_steps, flow_targets=flow_targets)
            if defer:
                self._deferred = request
            else:
                self._pending = request
                self._deferred = None
            self._condition.notify_all()
            return True

    def _promote_deferred_locked(self, now):
        if (self._active is None and self._pending is None and self._deferred is not None
                and now >= self._hx_until):
            self._pending = self._deferred
            self._pending.selected_at = now
            self._deferred = None

    def release(self, trigger: str) -> None:
        """Finish the first sequence, but cancel subsequent repeats."""
        trigger = trigger.strip().lower()
        with self._condition:
            self._held.discard(trigger)
            for sequence in (self._deferred, self._pending, self._active):
                if sequence is not None and not sequence.wheel and sequence.trigger == trigger:
                    sequence.released = True
            self._condition.notify_all()

    def _cancel_locked(self) -> None:
        self._last_skill = ""
        self._stop_generation += 1
        self._token += 1
        self._pending = None
        self._deferred = None
        self._hx_until = 0.0
        self._recent_hx_until = 0.0
        self._recent_hx_since = 0.0
        self._progress = None
        self._recovery_requested = None
        self._recovering = False
        self._held.clear()
        self._condition.notify_all()

    def stop(self, timeout: float = 0.0) -> bool:
        """Cancel immediately; True confirms no committed call is outstanding.

        False is asynchronous completion: wait for ``("stopped", "")`` before
        enabling output again. The default never blocks on a native call.
        """
        timeout = self._checked_timeout(timeout)
        with self._condition:
            self._cancel_locked()
            self._stopping = True
            self._stop_checks += 1
        # Do not hold the condition while acquiring this lock: the dispatcher
        # needs the condition to perform its final cancellation check.
        acquired = self._dispatch_lock.acquire(timeout=timeout)
        if acquired:
            try:
                with self._condition:
                    self._stop_checks -= 1
                    self._stopping = False
                return True
            finally:
                self._dispatch_lock.release()
        with self._condition:
            self._stop_checks -= 1
            # A dispatcher that has not yet passed its final check will see
            # the cancelled token. It cannot send an old step after True.
            if not self._dispatching:
                self._stopping = False
                return True
            self._condition.notify_all()
        return False

    def recover(self) -> bool:
        """Request worker-side input cleanup; report success asynchronously.

        Return False while stopping, so callers can retry after ``stopped``.
        Repeated requests during one recovery are coalesced.
        """
        with self._condition:
            if self._closed:
                raise RuntimeError("按键执行器已关闭")
            if self._stopping:
                return False
            if self._recovering:
                return True
            self._cancel_locked()
            self._faulted = True
            self._recovering = True
            self._recovery_requested = self._token
            self._condition.notify_all()
            return True

    @staticmethod
    def _checked_timeout(timeout: float) -> float:
        timeout = float(timeout)
        if not math.isfinite(timeout) or not 0 <= timeout <= threading.TIMEOUT_MAX:
            raise ValueError("等待时间必须是系统支持范围内的非负有限数值")
        return timeout

    def close(self, timeout: float = 2.0) -> bool:
        """Stop and join the worker; only True permits unloading the driver.

        A False result means a driver call is still running. The caller must
        keep the driver loaded and retry closing later. Once True is returned
        the worker cannot emit any further output. Repeated calls are safe.
        """
        timeout = self._checked_timeout(timeout)
        with self._condition:
            self._closed = True
            self._cancel_locked()
        self._worker.join(timeout)
        return not self._worker.is_alive()

    def _cancelled_locked(self, sequence: _Sequence, first: bool) -> bool:
        return (
            self._closed
            or sequence.token != self._token
            or (not first and sequence.released and self._deferred is None)
        )

    def _wait(self, sequence: _Sequence, delay: float, first: bool) -> bool:
        """Return False when cancelled, waking immediately on state changes."""
        deadline = time.monotonic() + delay
        with self._condition:
            while not self._cancelled_locked(sequence, first):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._condition.wait(min(remaining, threading.TIMEOUT_MAX))
            return False

    def _send_step(self, sequence: _Sequence, key: str | None, first: bool, index: int) -> bool | None:
        """Return True on output, None for a skipped step, and False on cancellation."""
        # Yukki / ssyb [MAC-02]: commit under the dispatch lock before native output.
        # This gate is also used to confirm stop completion. Final validation
        # and the complete down/up pair are one committed dispatch operation.
        with self._dispatch_lock:
            with self._condition:
                if self._cancelled_locked(sequence, first):
                    return False
                self._dispatching = True
            try:
                if self._output_allowed is not None and not self._output_allowed():
                    raise _OutputBlocked("目标窗口已切换，宏已停止")
                skipped = key is not None and self._skip_key is not None and self._skip_key(key)
                # A foreground or skip check may itself yield to a cancellation.
                with self._condition:
                    if self._cancelled_locked(sequence, first):
                        return False
                    if key is None:
                        key = sequence.flow_targets.keys[self._flow_id][index // 2]
                    if not key or skipped:
                        return None
                    self._progress = (sequence, index, key)
                    generation = self._stop_generation
                self._dd.key_press(key)
                if key == sequence.skill_key:
                    with self._condition:
                        if generation == self._stop_generation:
                            self._last_skill = key
                return True
            except _OutputBlocked:
                raise
            except Exception:
                # Close the acceptance gate before releasing dispatch ownership.
                with self._condition:
                    self._faulted = True
                    self._cancel_locked()
                raise
            finally:
                with self._condition:
                    self._dispatching = False

    def _execute_flow_round(self, sequence: _Sequence, first: bool) -> bool:
        (skill, first_delay), (hx, hx_delay) = sequence.steps
        select_delay = sequence.flow_targets.select_delay
        selected = self._send_step(sequence, None, first, 0)
        if selected is False or not self._wait(sequence, first_delay + (select_delay if selected else 0), first):
            return False
        if self._send_step(sequence, skill, first, 1) is False or not self._wait(sequence, hx_delay, first):
            return False
        selected = self._send_step(sequence, None, first, 2)
        if selected is False or (selected and not self._wait(sequence, select_delay, first)):
            return False
        return self._send_step(sequence, hx, first, 3) is not False

    def _execute(self, sequence: _Sequence) -> None:
        first = True
        with self._condition:
            sequence.keeping_target = bool(sequence.kept_steps and sequence.keep_after
                                           and sequence.keep_after == self._last_skill)
            generation = self._stop_generation
        steps = sequence.kept_steps if sequence.keeping_target else sequence.steps
        while True:
            periodic = sequence.periodic
            if periodic is not None and time.monotonic() >= periodic.due_at:
                if self._send_step(sequence, periodic.key, first, -1) is False:
                    return
                periodic.due_at = time.monotonic() + periodic.interval
                if not self._wait(sequence, sequence.interval, first):
                    return
            if sequence.flow_targets is not None and not sequence.keeping_target:
                if not self._execute_flow_round(sequence, first):
                    return
            else:
                for index, (key, delay) in enumerate(steps):
                    if not self._wait(sequence, delay, first):
                        return
                    if self._send_step(sequence, key, first, index) is False:
                        return
            with self._condition:
                sequence.completed_round = True
                remaining = sequence.interval
                if sequence.wait_for_hx and generation == self._stop_generation:
                    # key_press returns only after key-up. Use that completion as
                    # the start of the interval, including when a handoff waits.
                    self._recent_hx_since = sequence.selected_at
                    self._recent_hx_until = time.monotonic() + sequence.interval
                    # A keyboard tap historically does not arm its own interval.
                    # A later wheel can still adopt the actual completed round.
                    if not sequence.repeat or not first or not sequence.released or self._deferred is not None:
                        self._hx_until = self._recent_hx_until
                        remaining = max(0, self._hx_until - time.monotonic())
            if not sequence.repeat:
                return
            first = False
            if not self._wait(sequence, remaining, first):
                return
            with self._condition:
                if self._deferred is not None:
                    return

    def _release_inputs(self) -> None:
        with self._dispatch_lock:
            with self._condition:
                self._dispatching = True
            try:
                release_all = getattr(self._dd, "release_all", None)
                if release_all is not None:
                    release_all()
            finally:
                with self._condition:
                    self._dispatching = False

    def _recover(self, token: int) -> None:
        try:
            self._release_inputs()
        except Exception as exc:
            with self._condition:
                if self._closed or token != self._token:
                    return
                self._faulted = True
                self._cancel_locked()
                self._events.put(("error", f"释放按键失败：{exc}"))
            return
        with self._condition:
            if self._closed or token != self._token:
                return
            self._faulted = False
            self._recovering = False
            self._events.put(("recovered", ""))

    def _report_failure(self, exc: Exception) -> None:
        with self._condition:
            self._faulted = True
            self._cancel_locked()
        message = str(exc)
        try:
            self._release_inputs()
        except Exception as cleanup_exc:
            message += f"\n释放按键失败：{cleanup_exc}"
        with self._condition:
            # A recovery requested before this failure is delivered must not
            # revive work or overwrite the final cleanup result.
            self._faulted = True
            self._cancel_locked()
            self._events.put(("error", message))

    def _notify_stopped_locked(self) -> None:
        if (self._stopping and not self._stop_checks and not self._dispatching
                and self._pending is None and not self._recovering):
            self._stopping = False
            if not self._closed:
                self._events.put(("stopped", ""))

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._closed:
                    now = time.monotonic()
                    self._promote_deferred_locked(now)
                    if self._pending is not None or self._recovery_requested is not None:
                        break
                    self._notify_stopped_locked()
                    remaining = self._hx_until - now if self._deferred is not None else None
                    self._condition.wait(min(remaining, threading.TIMEOUT_MAX) if remaining is not None else None)
                if self._closed:
                    return
                recovery = self._recovery_requested
                self._recovery_requested = None
                if recovery is None:
                    sequence = self._pending
                    self._pending = None
                    self._active = sequence
            try:
                if recovery is not None:
                    self._recover(recovery)
                else:
                    self._execute(sequence)
            except _OutputBlocked as exc:
                with self._condition:
                    self._cancel_locked()
                    self._events.put(("error", str(exc)))
            except Exception as exc:
                self._report_failure(exc)
            finally:
                with self._condition:
                    self._active = None
                    self._notify_stopped_locked()
