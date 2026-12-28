"""Check raw Sources inputs before Ansible templates any of their values."""
import json

from ansible.plugins.lookup import LookupBase


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        for key in variables:
            if key.startswith("src_"):
                value = json.dumps(variables[key])
                if any(marker in value for marker in ("{{", "{%", "{#")):
                    return [False]
        return [True]
