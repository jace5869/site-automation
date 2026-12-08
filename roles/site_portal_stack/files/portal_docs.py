"""Offline portal documentation. Only indexed local files can be opened."""
import json
import posixpath
import re
from functools import lru_cache
from html import escape
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def breakable(text):
    """Emit escaped text with optional breaks after identifier separators."""
    return re.sub(r"([_./-])(?=\S)", r"\1<wbr>", escape(text))


def wrap_long_tokens(text):
    return "".join(breakable(part) if len(part) >= 20 else escape(part)
                   for part in re.split(r"(\s+)", text))


TOKEN = re.compile(r"(`+[^`\n]+?`+|\[[^\]\n]+\]\([^\s()]+\)|\*\*[^*\n]+?\*\*|"
                   r"(?<!\w)\*[^*\n]+?\*(?!\w)|(?<!\w)_[^_\n]+?_(?!\w))")
LIST = re.compile(r"^( *)([-*+]|\d+\.)\s+(.*)")
HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*$")
RULE = re.compile(r"^ {0,3}(?:-{3,}|\*{3,}|_{3,})\s*$")


def plain(text):
    return re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text).replace("`", "").replace("**", "")


def cells(line):
    return [cell.strip().replace(r"\|", "|") for cell in re.split(
        r"(?<!\\)\|", line.strip().strip("|"))]


class Renderer:
    def __init__(self, base, by_file):
        self.base = base.rstrip("/") + "/docs/"
        self.by_file = by_file
        self.headings = []
        self.ids = set()
        self.sections = [{"id": "", "heading": "", "lines": []}]

    def href(self, target):
        if "\\" in target or any(ord(char) < 32 for char in target):
            return None
        try:
            url = urlsplit(target)
        except ValueError:
            return None
        if url.scheme and url.scheme.lower() not in ("https", "http", "mailto"):
            return None
        if url.path and not (url.scheme or url.netloc or url.path.startswith("/")):
            path = posixpath.normpath(posixpath.join("docs", url.path))
            if path.startswith("docs/") and path[5:] in self.by_file:
                return urlunsplit(("", "", self.base + self.by_file[path[5:]], url.query, url.fragment))
            return ""  # An unserved repository path is still useful as text.
        return target

    def inline(self, text, table=False):
        clean = breakable if table else wrap_long_tokens
        out = []
        end = 0
        for match in TOKEN.finditer(text):
            out.append(clean(text[end:match.start()]))
            token = match.group()
            if token.startswith("`"):
                out.append("<code>%s</code>" % breakable(token.strip("`")))
            elif token.startswith("["):
                label, target = token[1:-1].rsplit("](", 1)
                href = self.href(target)
                rendered_label = self.inline(label, table)
                if href == "":
                    path = "<code>%s</code>" % breakable(target)
                    out.append(path if plain(label) == target
                               else "%s (%s)" % (rendered_label, path))
                elif href:
                    out.append('<a href="%s">%s</a>' % (escape(href, quote=True), rendered_label))
                else:
                    out.append(rendered_label)
            else:
                bold = token.startswith("**")
                tag, width = ("strong", 2) if bold else ("em", 1)
                out.append("<%s>%s</%s>" % (tag, self.inline(token[width:-width], table), tag))
            end = match.end()
        out.append(clean(text[end:]))
        return "".join(out)

    def title(self, level, title):
        label = plain(title)
        stem = re.sub(r"[^\w\s-]", "", label.lower()).strip().replace(" ", "-") or "section"
        key = stem
        count = 0
        while key in self.ids:
            count += 1
            key = "%s-%d" % (stem, count)
        self.ids.add(key)
        if level in (2, 3):
            self.headings.append({"level": level, "id": key, "title": label})
            self.sections.append({"id": key, "heading": label, "lines": []})
        return '<h%d id="%s">%s</h%d>' % (level, escape(key), self.inline(title), level)

    def blocks(self, lines, skip_first_title=False):
        out = []
        i = 0

        def table_at(n):
            return (n + 1 < len(lines) and "|" in lines[n] and "|" in lines[n + 1]
                    and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells(lines[n + 1])))

        def starts_block(n):
            line = lines[n]
            return (not line.strip() or HEADING.match(line) or LIST.match(line) or FENCE.match(line)
                    or line.startswith(">") or RULE.match(line) or table_at(n))

        while i < len(lines):
            line = lines[i]
            i += 1
            if not line.strip():
                continue
            heading = HEADING.match(line)
            fence = FENCE.match(line)
            item = LIST.match(line)
            if heading:
                level = len(heading[1])
                if skip_first_title and level == 1 and not out:
                    continue
                out.append(self.title(level, heading[2]))
                continue
            if fence:
                start = i
                close = re.compile(r"^ {0,3}%s{%d,}\s*$" % (fence[1][0], len(fence[1])))
                while i < len(lines) and not close.match(lines[i]):
                    i += 1
                body = "\n".join(lines[start:i])
                self.sections[-1]["lines"].append(body)
                out.append("<pre><code>%s</code></pre>" % escape(body))
                i += 1
            elif table_at(i - 1):
                headers = cells(line)
                out.append("<table><thead><tr>%s</tr></thead><tbody>" % "".join(
                    '<th scope="col">%s</th>' % self.inline(col, True) for col in headers))
                self.sections[-1]["lines"].extend(headers)
                i += 1
                while i < len(lines) and "|" in lines[i] and not HEADING.match(lines[i]):
                    row = cells(lines[i])
                    self.sections[-1]["lines"].extend(row)
                    out.append("<tr>%s</tr>" % "".join(
                        '<td data-label="%s">%s</td>' % (escape(plain(col)), self.inline(
                            row[j] if j < len(row) else "", True)) for j, col in enumerate(headers)))
                    i += 1
                out.append("</tbody></table>")
            elif item:
                indent = len(item[1])
                ordered = item[2][0].isdigit()
                tag = "ol" if ordered else "ul"
                start = ' start="%s"' % item[2][:-1] if ordered and item[2] != "1." else ""
                out.append("<%s%s>" % (tag, start))
                while True:
                    content = [item[3]]
                    content_indent = item.start(3)
                    while i < len(lines):
                        following = lines[i]
                        leading = len(following) - len(following.lstrip(" "))
                        if following.strip() and leading <= indent:
                            if starts_block(i) or not content[-1]:
                                break
                        content.append(following[min(leading, content_indent):])
                        i += 1
                    out.append("<li>%s</li>" % self.blocks(content))
                    item = LIST.match(lines[i]) if i < len(lines) else None
                    if not item or len(item[1]) != indent or item[2][0].isdigit() != ordered:
                        break
                    i += 1
                out.append("</%s>" % tag)
            elif line.startswith(">"):
                note = [line[1:].lstrip(" ")]
                while i < len(lines) and lines[i].startswith(">"):
                    note.append(lines[i][1:].lstrip(" "))
                    i += 1
                out.append("<blockquote>%s</blockquote>" % self.blocks(note))
            elif RULE.match(line):
                out.append("<hr>")
            else:
                parts = [line.strip()]
                while i < len(lines) and not starts_block(i):
                    parts.append(lines[i].strip())
                    i += 1
                paragraph = " ".join(parts)
                self.sections[-1]["lines"].append(paragraph)
                out.append("<p>%s</p>" % self.inline(paragraph))
        return "\n".join(out)


class Catalog:
    def __init__(self, docs_dir, guides_dir, base="/portal/"):
        self.docs_dir = Path(docs_dir)
        self.guides_dir = Path(guides_dir)
        self.base = base
        self.entries = {}
        self.by_file = {}
        self.pdf_names = set()
        self.search = []
        # The shipped YAML index uses JSON syntax so the portal needs only the standard library.
        rows = json.loads((self.docs_dir / "portal_docs_index.yml").read_text(encoding="utf-8"))
        for entry in rows:
            slug, file = entry["slug"], entry["file"]
            if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or slug in self.entries
                    or not re.fullmatch(r"[\w.-]+\.md", file) or file in self.by_file):
                raise ValueError("Invalid documentation entry: %s" % slug)
            self.entries[slug] = entry
            self.by_file[file] = slug
            names = entry.get("related_pdfs", [])
            if "pdf" in entry:
                names = [entry["pdf"]] + names
            for name in names:
                if not re.fullmatch(r"[\w.-]+\.pdf", name):
                    raise ValueError("Invalid guide name for %s" % slug)
                self.pdf_names.add(name)
        for slug, entry in self.entries.items():
            renderer = self._renderer()
            renderer.blocks(self._lines(entry), skip_first_title=True)
            sections = []
            for section in renderer.sections:
                text = " ".join(plain(" ".join(section["lines"])).split())
                sections.append({"id": section["id"], "heading": section["heading"], "text": text})
            self.search.append({"slug": slug, "title": entry["title"], "sections": sections})

    def _renderer(self):
        return Renderer(self.base, self.by_file)

    def _lines(self, entry):
        return (self.docs_dir / entry["file"]).read_text(encoding="utf-8").splitlines()

    @lru_cache(maxsize=12)
    def read(self, slug):
        renderer = self._renderer()
        article = renderer.blocks(self._lines(self.entries[slug]), skip_first_title=True)
        return article, renderer.headings

    def pdf_path(self, name):
        if name in self.pdf_names:
            path = self.guides_dir / name
            if path.is_file():
                return path
        return None
