# -*- coding: utf-8 -*-
"""One VM, one restart obligation. Never overlap a pending vCenter task."""
import time

from ansible.module_utils.site_vm_resize import OFF, ON, Refused, key, require, size_of
from ansible.module_utils.site_vm_resize_live import spec, wait_for


def outcome(row, status="not_attempted", code="", why=""):
    fields = ("vc_uuid", "vm_uuid", "name", "vcenter", "old_cpu", "old_memory_mb",
              "new_cpu", "new_memory_mb", "mode")
    return dict({k: row[k] for k in fields}, outcome=status, code=code, why=why, minutes=0,
                final_cpu=None, final_memory_mb=None)


def error(exc):
    if isinstance(exc, Refused):
        return exc
    return Refused(27, "A vCenter operation failed (%s). Check power, size and tasks." % type(exc).__name__)


class Change:
    def __init__(self, row, options, fresh, cancelled, reconnect=None):
        self.reconnect = reconnect
        self.row, self.options, self.fresh, self.cancelled = row, options, fresh, cancelled
        self.old = row["old_cpu"], row["old_memory_mb"]
        self.target = row["new_cpu"], row["new_memory_mb"]
        self.vm = self.pending = self.late_end = None
        self.restart = self.submitted = False
        self.result = outcome(row)

    def identity(self, vm, cfg):
        require(cfg and vm._moId == self.row["moid"] and (cfg.instanceUuid or "").lower() == key(self.row)[1],
                23, "The VM identity changed. Verify the original VM in vCenter.")
        return cfg

    def read(self, fetch, deadline=None):
        try:
            return fetch(self.vm)
        except Exception:
            if not self.restart:
                raise
        # Retry reads only. A lost session says nothing about whether a write landed.
        if deadline is None:
            if self.late_end is None:
                self.late_end = time.monotonic() + self.options["late_timeout"]
            deadline = self.late_end
        while True:
            try:
                vm = self.reconnect() if self.reconnect else self.vm
                self.identity(vm, vm.config)
                self.vm = vm
                return fetch(vm)
            except Refused:
                raise
            except Exception:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise
                time.sleep(min(10, left))

    def config(self):
        cfg = self.read(lambda vm: vm.config)
        return self.identity(self.vm, cfg)

    def power(self):
        return self.read(lambda vm: vm.runtime.powerState)

    def tools(self):
        return self.read(lambda vm: vm.guest.toolsRunningStatus) == "guestToolsRunning"

    def idle(self):
        return self.read(lambda vm: not any(t.info.state in ("running", "queued") for t in vm.recentTask))

    def record(self, status, exc=None):
        self.result["outcome"] = status
        if exc:
            fault = error(exc)
            prior = self.result["why"]
            self.result.update(code=fault.code, why=(prior + " " + fault.why).strip())

    def topology(self, cfg):
        auto = bool(getattr(cfg.hardware, "autoCoresPerSocket", False))
        return (auto == self.row["auto_cores_per_socket"]
                and (auto or cfg.hardware.numCoresPerSocket == self.row["cores_per_socket"]))

    def ready(self, after=False):
        if not after:
            self.vm = self.fresh()
        power = self.power()
        cfg = self.config()
        require(self.topology(cfg) and size_of(cfg) == self.old
                and power == (OFF if after else self.row["power"]), 26,
                "The VM changed since approval. Request a new plan.")
        require(not self.cancelled(), 28, "The job was interrupted. Verify the VM before retrying.")
        return cfg

    def task(self, task):
        self.pending = task
        original = self.vm
        info = None
        deadline = time.monotonic() + self.options["task_timeout"] + self.options["task_late_timeout"]

        def status(vm):
            # A task proxy uses the login that created it. Follow the same ID on a new session.
            current = task if vm is original else type(task)(task._moId, vm._stub)
            return current.info

        def terminal():
            nonlocal info
            try:
                info = self.read(status, deadline)
                return info.state in ("success", "error")
            except Exception:
                # A transient property read fault does not imply task failure.
                return False

        if not wait_for(terminal, self.options["task_timeout"]):
            # A lost task must never race a second write.
            left = max(0, deadline - time.monotonic())
            require(wait_for(terminal, left), 29,
                    "Task %s is unresolved. Check it and VM power in vCenter." % task._moId)
        self.pending = None
        require(info.state == "success", 30, "Task %s failed (%s). Inspect it in vCenter." %
                (task._moId, type(getattr(info.error, "fault", info.error)).__name__))

    def resize(self):
        cfg = self.ready()
        if self.row["mode"] == "shutdown":
            require(self.tools(), 31, "VMware Tools is unavailable. Start it and request the change again.")
            require(not self.cancelled(), 28, "The job was interrupted. Verify power.")
            self.restart = True
            try:
                self.vm.ShutdownGuest()
            except Exception as exc:
                raise Refused(32, "The guest shutdown request failed (%s). Check Tools and power." % type(exc).__name__)
            self.late_end = time.monotonic() + self.options["shutdown_timeout"] + self.options["late_timeout"]
            require(wait_for(lambda: self.power() == OFF, self.options["shutdown_timeout"], strict=True), 33,
                    "Guest shutdown timed out. Verify VM power before retrying.")
            self.late_end = None
            cfg = self.ready(after=True)
        require(not self.cancelled(), 28, "The job was interrupted. Verify power.")
        change = spec(cfg, self.target, write=True)
        self.submitted = True
        self.task(self.vm.ReconfigVM_Task(change))
        cfg = self.config()
        require(self.topology(cfg) and size_of(cfg) == self.target and self.power() == (ON if self.row["mode"] == "live" else OFF),
                34, "The size or power state is unexpected. Check the VM in vCenter.")
        self.record("changed")

    def start(self):
        self.task(self.vm.PowerOnVM_Task())
        require(wait_for(lambda: self.power() == ON, self.options["task_timeout"]), 35,
                "The VM did not start in time. Verify power and placement.")

    def restart_guest(self):
        if not self.submitted:
            # Even a failed Tools call can have reached the guest.
            if self.late_end is None:
                self.late_end = time.monotonic() + self.options["late_timeout"]
            if not wait_for(lambda: self.power() == OFF, max(0, self.late_end - time.monotonic())):
                state = self.power()
                if state == ON:
                    self.result["why"] += " The guest may still switch off later and must then be started by hand."
                    return
                require(state == OFF, 34, "The power state is unknown. Check the VM.")
            self.late_end = None
            if self.result["code"] == "SA-RESIZE-33":
                self.result["why"] = "The guest stopped late. The job skipped the resize. Verify the restart."
        self.config()
        if self.power() == OFF:
            try:
                self.start()
            except Exception as exc:
                if self.pending is not None or self.result["outcome"] != "changed":
                    raise
                if not self.idle() or self.power() != OFF:
                    raise
                cfg = self.config()
                if size_of(cfg) != self.target or not self.topology(cfg):
                    raise
                self.record("failed", exc)
                try:
                    self.task(self.vm.ReconfigVM_Task(spec(cfg, self.old, write=True)))
                    require(size_of(self.config()) == self.old, 36, "The old size was not restored. Inspect the VM.")
                finally:
                    if self.pending is None and self.idle() and self.power() == OFF:
                        self.config()
                        self.start()
                self.record("put_back", Refused(36, "The old size was restored. Check capacity before retrying."))
        require(self.power() == ON and wait_for(self.tools, self.options["tools_timeout"]) and self.power() == ON,
                37, "The job could not verify the restart or Tools. Check the console and VMware Tools.")
        if self.submitted:
            expected = self.target if self.result["outcome"] == "changed" else self.old
            require(size_of(self.config()) == expected, 34, "The final size is unexpected. Verify it in vCenter.")

    def run(self, preview=False):
        started = time.monotonic()
        try:
            if preview:
                self.ready()
                self.record("unchanged")
                self.result["why"] = "Would resize (%s)." % self.row["mode"]
            else:
                self.resize()
        except Exception as exc:
            skip = isinstance(exc, Refused) and not self.restart and not self.submitted and exc.code not in (
                "SA-RESIZE-17", "SA-RESIZE-18", "SA-RESIZE-19", "SA-RESIZE-20", "SA-RESIZE-21",
                "SA-RESIZE-22", "SA-RESIZE-28")
            self.record("skipped" if skip else "failed", exc)
        finally:
            if self.restart and self.pending is None:
                try:
                    self.restart_guest()
                except Exception as exc:
                    self.record("failed", exc)
            if self.vm is not None and self.pending is None:
                try:
                    cfg = self.config()
                    actual = size_of(cfg)
                    self.result.update(final_cpu=actual[0], final_memory_mb=actual[1])
                    if self.result["outcome"] == "changed":
                        require(self.topology(cfg) and actual == self.target and self.power() == self.row["power"], 34,
                                "Final verification failed. Check power and size.")
                except Exception as exc:
                    self.record("failed", exc)
            if self.cancelled():
                self.record("failed", Refused(28, "The job was interrupted. Verify the VM before retrying."))
            self.result["minutes"] = round((time.monotonic() - started) / 60, 2)
        return self.result
