"""Exercise the Docs endpoints through the portal's verified-card request handler."""
import json
import tempfile
import unittest
from unittest.mock import patch

from test_portal_docs import make_docs_portal
from test_snapmirror_page import request


class DocsRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.cfg, cls.portal, cls.handler = make_docs_portal(cls.tmp.name)

    def get(self, path, **kwargs):
        return request(self.portal, self.handler, "GET", path, **kwargs)

    def test_signed_in_reader(self):
        for path in ("/docs", "/docs/start-here"):
            status, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn('data-page="docs"', body)
            self.assertIn('href="/portal/docs" aria-current="page"', body)
        status, body = self.get("/docs/search.json")
        self.assertEqual(status, 200)
        self.assertTrue(any(doc["slug"] == "start-here" for doc in json.loads(body)))

    def test_card_required(self):
        for path in ("/docs", "/docs/search.json", "/docs/pdf/Site-Automation-EE-Guide.pdf"):
            self.assertIn(self.get(path, cn=None)[0], (401, 403))

    def test_admin_only_reader(self):
        cn = "DOCS.ADMIN.A.1000000002"
        with patch.object(self.cfg, "admins", [cn]):
            self.assertFalse(self.cfg.viewer_133(cn))
            self.assertEqual(self.get("/docs", cn=cn)[0], 200)
        self.assertEqual(self.get("/docs", cn=cn)[0], 403)

    def test_only_indexed_downloads(self):
        status, body = self.get("/docs/pdf/Site-Automation-EE-Guide.pdf")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith("%PDF-"))
        for name in ("absent.pdf", "../site_portal.py", "%2e%2e%2fsite_portal.py",
                     "../guides/Site-Automation-EE-Guide.pdf"):
            self.assertEqual(self.get("/docs/pdf/" + name)[0], 404, name)
        self.assertEqual(self.get("/docs/unknown-guide")[0], 404)


if __name__ == "__main__":
    unittest.main()
