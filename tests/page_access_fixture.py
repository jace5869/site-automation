"""Grant fixture identities the pages exercised by portal integration tests."""


def grant_pages(cfg, keys, people):
    cfg.page_access_enforce = True
    store = cfg.access
    doc, warning = store.read()
    rows = dict(doc.get("portal_page_access", {}))
    for key in keys:
        rows[key] = {"View": {"group": [], "person": list(people)}}
    store.save(dict(doc, portal_page_access=rows), store.revision(doc, warning), "Test admin", "2026-01-01T00:00:00Z")
