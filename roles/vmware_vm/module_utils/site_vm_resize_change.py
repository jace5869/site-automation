# -*- coding: utf-8 -*-
"""One VM, one restart obligation. Never overlap a pending vCenter task."""
import time

from ansible.module_utils.site_vm_resize import OFF, ON, Refused, key, plain, require, size_of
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
        self.result = outcome(row)
        self.vm = None
        self.touched = self.restored = False

    def topology(self, cfg):
        auto = bool(getattr(cfg.hardware, "autoCoresPerSocket", False))
        return (auto == self.row["auto_cores_per_socket"]
                and (auto or getattr(cfg.hardware, "numCoresPerSocket", None) == self.row["cores_per_socket"]))

    def tools(self):
        return getattr(self.vm.guest, "toolsRunningStatus", None) == "guestToolsRunning"

    def answered(self):
        """The guest is on and its Tools answer. A lost session is only a reason to log in again."""
        try:
            return self.vm.runtime.powerState == ON and self.tools()
        except Exception:
            if self.reconnect:
                try:
                    self.vm = self.reconnect()
                except Exception:
                    pass
            return False

    def record(self, status, fault=None):
        self.result.update(outcome=status, code=fault.code if fault else "", why=fault.why if fault else "")

    def finish(self, cfg):
        cpu, mem = size_of(cfg)
        self.result.update(final_cpu=cpu, final_memory_mb=mem)
        if self.result["outcome"] in ("changed", "put_back"):
            expected = self.target if self.result["outcome"] == "changed" else self.old
            require(self.topology(cfg) and (cpu, mem) == expected, 34,
                    "Final verification failed. Check power and size.")

    def observe(self, end, submit, shutdown=False, start=False):
        """Submit once. Return only a settled observation of the original VM."""
        owner = self.vm
        task_end = time.monotonic() + self.options["task_timeout"] + self.options["task_late_timeout"]
        pending = failed = idle_since = None
        reconnect = ambiguous = False

        def pause(seconds):
            time.sleep(min(seconds, max(0, end - time.monotonic())))

        if time.monotonic() < end:
            try:
                pending = submit()
                ambiguous = not shutdown and pending is None
            except Exception:
                # Even a failed Tools request may have reached the guest.
                ambiguous = reconnect = True
                pause(10)
        while time.monotonic() < end:
            try:
                if reconnect and self.reconnect:
                    self.vm = self.reconnect()
                reconnect = False
                vm = self.vm
                if pending is not None:
                    # Follow the same task ID on a replacement login.
                    task = pending if vm is owner else type(pending)(pending._moId, vm._stub)
                    state = task.info.state
                    if state not in ("success", "error"):
                        pause(2)
                        continue
                    pending = None
                    if state == "error":
                        name = task._moId if plain(task._moId) else "unknown"
                        failed = Refused(30, "Task %s failed. Inspect it in vCenter." % name)
                        if start and self.result["outcome"] != "changed":
                            pause(10)
                            continue
                if any(t.info.state in ("queued", "running") for t in vm.recentTask):
                    idle_since = None
                    pause(2)
                    continue
                # A lost reply can precede visibility of the submitted task.
                if ambiguous and not shutdown:
                    if idle_since is None:
                        idle_since = time.monotonic()
                    remaining = idle_since + 5 - time.monotonic()
                    if remaining > 0:
                        pause(remaining)
                        continue
                power, cfg = vm.runtime.powerState, vm.config
                if not cfg or not cfg.instanceUuid or not vm._moId or power not in (ON, OFF):
                    raise ValueError("Incomplete VM state")
                if vm._moId != self.row["moid"] or cfg.instanceUuid.lower() != key(self.row)[1]:
                    break
                if None in size_of(cfg):
                    raise ValueError("Incomplete VM size")
                if shutdown and power != OFF:
                    pause(2)
                    continue
                if start and power == OFF and not (failed or ambiguous):
                    # A completed start can precede the power update.
                    pause(10)
                    ambiguous = True
                    continue
                if time.monotonic() < end:
                    return cfg, power, failed, ambiguous
            except Exception:
                # A missing VM, unreadable config or lost session is temporary.
                if pending is not None and time.monotonic() >= task_end:
                    pending, ambiguous = None, True
                reconnect = True
                idle_since = None
                pause(10)
        else:
            why = "The vCenter task or power state is unresolved. Check the VM."
            if self.row["mode"] == "shutdown":
                why += " The VM may be off and must be started by hand."
            if shutdown:
                why += " The guest may still switch off later."
                raise Refused(32 if ambiguous else 33, why)
            raise Refused(29, why)
        raise Refused(23, "The VM identity changed. Verify the original VM in vCenter.")

    def change(self, cfg):
        restart = self.row["mode"] == "shutdown"
        end = time.monotonic() + self.options["task_timeout"] + self.options["task_late_timeout"]
        self.touched = True
        if restart:
            shutdown_end = time.monotonic() + self.options["shutdown_timeout"]
            cfg, power, _, lost = self.observe(shutdown_end + self.options["late_timeout"],
                                                lambda: self.vm.ShutdownGuest(), shutdown=True)
            end = time.monotonic() + self.options["late_timeout"]
            if lost:
                self.record("failed", Refused(32, "Guest shutdown was not confirmed. Check Tools and power."))
            elif time.monotonic() > shutdown_end:
                self.record("failed", Refused(33, "The guest stopped late. The job skipped the resize."))
            elif size_of(cfg) != self.old or not self.topology(cfg) or not getattr(cfg, "changeVersion", None):
                self.record("failed", Refused(26, "The VM changed during shutdown. Verify its settings."))
            elif self.cancelled():
                self.record("failed", Refused(28, "The job was interrupted. Verify the VM."))

        if self.result["outcome"] == "not_attempted":
            cfg, power, fault, lost = self.observe(end, lambda: self.vm.ReconfigVM_Task(spec(cfg, self.target, write=True)))
            if fault:
                self.record("failed", fault)
            elif size_of(cfg) == self.target and self.topology(cfg):
                self.record("changed")
            elif lost and size_of(cfg) == self.old:
                self.record("failed" if restart else "unchanged", Refused(34, "The size did not change. Check the VM."))
            else:
                self.record("failed", Refused(34, "The requested size was not verified. Check the VM."))

        # A start is owed even after a failed, late or cancelled resize. Only
        # an actual failed start task can authorize the one old-size write.
        tried = False
        while restart and power == OFF:
            cfg, power, fault, lost = self.observe(end, lambda: self.vm.PowerOnVM_Task(), start=True)
            if lost and self.result["outcome"] == "changed" and size_of(cfg) != self.target:
                self.record("failed", Refused(34, "The size changed during restart. Check the VM."))
            if fault and power == OFF:
                put_back = self.result["outcome"] == "changed" and size_of(cfg) == self.target and self.topology(cfg)
                tried = tried or put_back
                self.record("failed", fault)
                if put_back:
                    cfg, power, fault, _ = self.observe(end, lambda: self.vm.ReconfigVM_Task(spec(cfg, self.old, write=True)))
                    self.restored = not fault and size_of(cfg) == self.old and self.topology(cfg)
        if tried and power == ON:
            if self.restored:
                self.record("put_back", Refused(36, "The old size was restored. Check capacity before retrying."))
            elif size_of(cfg) == self.target and self.topology(cfg):
                self.record("failed", Refused(36, "The first start failed and the old size could not be put back."
                                              " The VM now runs at the new size. Check it in vCenter."))
        require(power == self.row["power"], 34, "The power state changed. Check the VM.")
        self.finish(cfg)

    def run(self, preview=False):
        started = time.monotonic()
        try:
            self.vm, cfg = self.fresh()
            require(cfg.changeVersion, 11, "The configuration version is missing. Check the VM.")
            require(self.topology(cfg) and size_of(cfg) == self.old, 26, "The VM changed. Request a new plan.")
            if preview:
                self.record("unchanged")
                self.result["why"] = "Would resize (%s)." % self.row["mode"]
                self.finish(cfg)
            else:
                if self.row["mode"] == "shutdown":
                    require(self.tools(), 31, "VMware Tools is unavailable. Start it and request the change again.")
                require(not self.cancelled(), 28, "The job was interrupted. Verify power.")
                self.change(cfg)
                if self.row["mode"] == "shutdown":
                    if not wait_for(lambda: self.cancelled() or self.answered(), self.options["tools_timeout"]):
                        # The outcome stands: a changed VM can still get its old size back by request.
                        self.result["code"] = self.result["code"] or "SA-RESIZE-37"
                        self.result["why"] = (self.result["why"] + " VMware Tools did not answer after the start."
                                              " Check the console.").strip()
        except Exception as exc:
            skip = isinstance(exc, Refused) and not self.touched and exc.code not in (
                "SA-RESIZE-17", "SA-RESIZE-18", "SA-RESIZE-19", "SA-RESIZE-20", "SA-RESIZE-21",
                "SA-RESIZE-22", "SA-RESIZE-28")
            self.record("skipped" if skip else "failed", error(exc))
            if self.restored:
                self.result["why"] += " The old size was put back before that."
        self.result["minutes"] = round((time.monotonic() - started) / 60, 2)
        return self.result
