"""Start only the project's IdM source in the inventory of this job."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'plugins/module_utils'))
from site_aap import Api, connection


def start(api, inventory):
    if not inventory.isdecimal() or api.probe():
        return False
    code, data = api.call('GET', 'inventories/%s/inventory_sources/?source=scm&page_size=200' % inventory)
    if code != 200 or data.get('next'):
        return False
    sources = [s['id'] for s in data['results'] if s.get('source_path') == 'inventories/idm/idm.yml']
    if len(sources) != 1:
        return False
    code, _ = api.call('POST', 'inventory_sources/%d/update/' % sources[0], {})
    return code in (201, 202)


if __name__ == '__main__':
    sys.exit(0 if start(Api(connection(), ca_path=sys.argv[2], timeout=10), sys.argv[1]) else 1)
