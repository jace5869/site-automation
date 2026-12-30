# -*- coding: utf-8 -*-
"""Emit completed VM results before play-end stats, without callback quoting."""
import json

from ansible.plugins.action.normal import ActionModule as Normal


class ActionModule(Normal):
    def run(self, tmp=None, task_vars=None):
        response = super().run(tmp, task_vars)
        if "result" in response and isinstance(self._task.args.get("batch"), dict):
            for row in response["batch"]["results"][len(self._task.args["batch"]["results"]):]:
                self._display.display("SA-RESIZE-RESULT " + json.dumps(row, separators=(",", ":"), ensure_ascii=False))
        return response
