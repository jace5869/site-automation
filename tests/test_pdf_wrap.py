#!/usr/bin/env python3
"""Check discretionary PDF wrapping and the text extracted from every shipped guide."""
from pathlib import Path
import re
import subprocess
import sys
import unittest
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docs/pdf"))
try:
    import actpdf
except ModuleNotFoundError as error:
    if error.name != "reportlab":
        raise
    actpdf = None


def table_words():
    """Use source spellings to distinguish a broken word from two legitimate words."""
    words, phrases = set(), set()
    for path in [*ROOT.glob("docs/*.md"), *ROOT.glob("docs/pdf/build_*.py")]:
        for line in path.read_text().splitlines():
            for cell in line.split("|"):
                tokens = re.findall(r"[\w./-]+", cell)
                if path.suffix == ".py" or line.lstrip().startswith("|"):
                    words.update(word.strip("./-") for word in tokens)
                phrases.update(zip(tokens, tokens[1:]))
    return words, phrases


def bad_cuts(lines, words, phrases=()):
    for start, upper in enumerate(lines[:-1]):
        first = (upper[-1].text or "").lstrip("('\"")
        joined = first
        cuts = []
        for lower in lines[start + 1:]:
            if abs(float(upper.get("xMin")) - float(lower.get("xMin"))) > 2:
                break
            if not (0 < float(lower.get("yMin")) - float(upper.get("yMin")) < 20):
                break
            right = lower[0].text or ""
            left = (upper[-1].text or "").lstrip("('\"")
            if left[-1:].isalpha() and right[:1].isalpha() and (left, right.rstrip(".,:;)'\"")) not in phrases:
                cuts.append((left, right))
            joined += right
            if cuts and joined.rstrip(".,:;)'\"") in words:
                yield from cuts
                break
            # Only a one-word line can continue the same identifier at both ends.
            if len(lower) > 1:
                break
            upper = lower


class PdfWrap(unittest.TestCase):
    @unittest.skipUnless(actpdf, "run with the PDF builder environment for ReportLab checks")
    def test_allowed_breaks(self):
        for word, parts in [
            ("vmware_esxi_ssh_inbox", ["vmware_", "esxi_", "ssh_", "inbox"]),
            ("automation", ["automation"]),
            ("https://site.example/path/to/file-a", ["https:/", "/", "site.", "example/", "path/", "to/", "file-", "a"]),
        ]:
            self.assertEqual(actpdf.break_opportunities(word).split("\u200b"), parts)

    @unittest.skipUnless(actpdf, "run with the PDF builder environment for ReportLab checks")
    def test_rendered_narrow_cell_and_inline_code(self):
        token = "vmware_esxi_ssh_inbox"
        for markup, style in [(token, "cell"), (actpdf.md("`" + token + "`"), "body")]:
            p = actpdf.Paragraph(markup, actpdf.ST[style])
            p.wrap(43, 500)
            lines = ["".join(w.text for w in line.words) for line in p.blPara.lines]
            self.assertGreater(len(lines), 1)
            self.assertEqual("".join(lines), token)
            self.assertTrue(all(line.endswith("_") for line in lines[:-1]))
            self.assertTrue(all(line.extraSpace >= -0.01 for line in p.blPara.lines))

    @unittest.skipUnless(actpdf, "run with the PDF builder environment for ReportLab checks")
    def test_entity_inside_link_does_not_hide_its_width(self):
        token = "https://portal.example/path/fetch?target=demo&template=jobs&view=details"
        p = actpdf.P("`" + token + "`")
        p.wrap(150, 500)
        self.assertTrue(all(line.extraSpace >= -0.01 for line in p.blPara.lines))
        lines = ["".join(w.text for w in line.words) for line in p.blPara.lines]
        self.assertEqual("".join(lines), token)
        self.assertTrue(all(line.endswith(("_", ".", "/", "-")) for line in lines[:-1]))

    @unittest.skipUnless(actpdf, "run with the PDF builder environment for ReportLab checks")
    def test_oversized_code_token(self):
        from build_ops_guide import wrap_code, code

        digest = "0123456789abcdef" * 8
        for token in (digest, digest * 3):
            block = code(wrap_code("sha512sum: " + token + " end"))
            parts = block._cellvalues[0][0]
            lines = [(line.strip(), part.style.fontSize) for part in parts for line in part.lines]
            self.assertEqual(lines[0][0], "sha512sum:")
            self.assertEqual(lines[-1][0], "end")
            middle = lines[1:-1]
            self.assertTrue(all(size < actpdf.ST["code"].fontSize for _, size in middle))
            self.assertTrue(all(actpdf.pdfmetrics.stringWidth(line, "Mono", size) <= actpdf.CONTENT_W - 18
                                for line, size in middle))
            if token == digest:
                self.assertEqual([line for line, _ in middle], [digest])
            else:
                self.assertGreater(len(middle), 1)
                self.assertTrue(all(line.endswith("\\") for line, _ in middle[:-1]))
                self.assertEqual("".join(line.rstrip("\\") for line, _ in middle), token)

    def test_wrapped_inline_comment_stays_a_comment(self):
        from build_ops_guide import wrap_code, code

        digest = "0123456789abcdef" * 8
        for token in (digest, digest * 3):
            block = code(wrap_code("enabled: true  # SHA-512: " + token))
            lines = [line for part in block._cellvalues[0][0] for line in part.lines]
            self.assertTrue(lines[0].startswith("enabled: true"))
            # every line after the one holding "#" is itself a comment: copied YAML stays valid
            seen = False
            for line in lines:
                if seen:
                    self.assertTrue(line.lstrip().startswith("#"), line)
                seen = seen or "#" in line

    def test_detects_an_identifier_cut(self):
        def line(text, y):
            element = ElementTree.Element("line", xMin="40", yMin=str(y))
            ElementTree.SubElement(element, "word").text = text
            return element
        identifiers = {"vmware_esxi_ssh_inbox"}
        self.assertEqual(list(bad_cuts([line("vmware_esxi_ss", 30), line("h_inbox", 42)], identifiers)),
                         [("vmware_esxi_ss", "h_inbox")])
        self.assertEqual(list(bad_cuts([line("vmware_", 30), line("esxi_ss", 42), line("h_inbox", 54)],
                                       identifiers)), [("esxi_ss", "h_inbox")])
        self.assertEqual(list(bad_cuts([line("automa", 30), line("tion", 42)], {"automation"})),
                         [("automa", "tion")])
        self.assertFalse(list(bad_cuts([line("vmware_esxi_", 30), line("ssh_inbox", 42)], identifiers)))

    def test_shipped_guides(self):
        words, phrases = table_words()
        source = " ".join(path.read_text() for pattern in ("docs/pdf/*.py", "docs/*.md")
                          for path in ROOT.glob(pattern))
        identifiers = set(re.findall(r"[A-Za-z0-9][A-Za-z0-9_.:/-]*[_.:/-][A-Za-z0-9_.:/-]*[A-Za-z0-9]", source))
        guides = sorted(ROOT.glob("guides/*.pdf"))
        self.assertTrue(guides)
        for guide in guides:
            with self.subTest(guide=guide.name):
                raw = subprocess.check_output(["pdftotext", "-raw", str(guide), "-"], text=True)
                lines = [line.split() for line in raw.splitlines()]
                for upper, lower in zip(lines, lines[1:]):
                    if upper and lower:
                        left, right = upper[-1], lower[0]
                        if (left[-1].isalnum() and right[0].isalnum() and left not in identifiers
                                and left + right in identifiers):
                            self.fail(f"{guide.name}: split identifier {left}|{right}")

                margin = 0.75 * 72
                if guide.name.startswith("ACT-5Ws-"):
                    margin = 0.42 * 72
                elif guide.name == "Site-Automation-New-Site-Checklist.pdf":
                    margin = 0.34 * 72
                xml = subprocess.check_output(["pdftotext", "-bbox-layout", str(guide), "-"])
                pages = ElementTree.fromstring(xml).findall(".//{*}page")
                self.assertTrue(pages)
                for n, page in enumerate(pages, 1):
                    # -bbox-layout includes the same word coordinates as -bbox.
                    right_edge = float(page.get("width")) - margin
                    for word in page.iterfind(".//{*}word"):
                        self.assertLessEqual(float(word.get("xMax")), right_edge + 0.01,
                                             (guide.name, n, word.text, right_edge))
                    for block in page.iterfind(".//{*}block"):
                        cuts = list(bad_cuts(block.findall("{*}line"), words, phrases))
                        self.assertFalse(cuts, (guide.name, n, cuts))


if __name__ == "__main__":
    unittest.main()
