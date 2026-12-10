"""Management hosts from the inventory attached to the running job."""
from ansible.errors import AnsibleError
from ansible.plugins.lookup import LookupBase
from ansible.vars.hostvars import HostVars


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        # With hash_behaviour=merge, extra vars can add absent keys to the magic
        # groups dict. Read Ansible's loaded inventory before variables are merged.
        hostvars = (variables or {}).get("hostvars")
        if not isinstance(hostvars, HostVars):
            raise AnsibleError("Cannot read the inventory for the snapshot cluster allowlist")
        return hostvars._inventory.get_groups_dict().get("ontap_snapshot_clusters", [])
