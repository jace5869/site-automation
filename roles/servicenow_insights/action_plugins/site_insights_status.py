"""Show only the role's public diagnostics, never the hidden task result."""
from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    _requires_connection = False
    _VALID_ARGS = frozenset(("warning", "failure"))

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        args = self._task.args
        if args.get("warning"):
            self._display.warning(args["warning"])
        if args.get("failure"):
            # Recent callbacks repeat msg in the error header. Keep the reason in one place.
            result.update(failed=True, msg="Ticket insights failed", reason=args["failure"])
        return result
