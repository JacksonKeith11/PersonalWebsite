"""Turn an EPUB into the files described in store.py.

Chapter markup is rebuilt from scratch with a small whitelist of tags, so nothing from the
EPUB's own HTML (scripts, styles, attributes) reaches the reader page.
"""

import hashlib
import io
import logging
import os
import posixpath
import re
import shutil
import struct
import time
import uuid
import unicodedata
import zipfile
import zlib
from html import escape
from html.entities import name2codepoint
from urllib.parse import quote, unquote
from xml.etree import ElementTree

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import CData, Comment, Declaration, Doctype, ProcessingInstruction

from . import store

log = logging.getLogger(__name__)
# Bumped when reading EPUBs changes how chapters come out; books stored by an older version are
# rebuilt from their EPUB at startup (see refresh_all).
FORMAT = 3

BLOCK = {
    "address", "article", "aside", "blockquote", "body", "center", "dd", "div", "dl", "dt", "figcaption",
    "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p",
    "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}
SKIP = {"script", "style", "head", "title", "meta", "link", "noscript", "iframe", "object", "video", "audio", "form"}
INLINE = {
    "em": "em", "i": "em", "cite": "em", "dfn": "em", "var": "em", "strong": "strong", "b": "strong",
    "u": "u", "sup": "sup", "sub": "sub", "small": "small", "s": "s", "strike": "s", "del": "s",
    "code": "code", "tt": "code", "kbd": "code",
}
LEAF_TAG = {"h1": "h1", "h2": "h2", "h3": "h3", "h4": "h4", "h5": "h5", "h6": "h6", "blockquote": "blockquote", "pre": "pre"}
NOT_TEXT = (Comment, Declaration, Doctype, ProcessingInstruction, CData)


class EpubError(Exception):
    pass


XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}


def _xml(data: bytes) -> ElementTree.Element:
    """Parse XML and drop namespaces, which EPUBs use inconsistently. Some EPUB makers write
    titles with HTML entities (&rsquo;) or a bare &, or start the file with a byte-order mark;
    other readers shrug those off, so this cleans them up and tries again."""
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        text = data.decode("utf-8", "replace").lstrip("\ufeff \t\r\n")
        text = re.sub(r"^<\?xml[^>]*\?>", "", text)  # it may name an encoding the text isn't in now
        text = re.sub(
            r"&([A-Za-z][A-Za-z0-9]*);",
            lambda m: m.group(0) if m.group(1) in XML_ENTITIES or m.group(1) not in name2codepoint
            else f"&#{name2codepoint[m.group(1)]};",
            text,
        )
        text = re.sub(r"&(?!#\d+;|#x[0-9A-Fa-f]+;|[A-Za-z][A-Za-z0-9]*;)", "&amp;", text)
        root = ElementTree.fromstring(text.encode("utf-8"))
    for el in root.iter():
        if isinstance(el.tag, str):
            el.tag = el.tag.rsplit("}", 1)[-1]
        el.attrib = {k.rsplit("}", 1)[-1]: v for k, v in el.attrib.items()}
    return root


class _Epub(zipfile.ZipFile):
    """An EPUB's zip, forgiving about how its file names are written. Some zip tools store UTF-8
    names without the flag saying so (Python would read them as cp437 gibberish), macOS may store
    "é" as e plus an accent, and links may be percent-encoded or differ in case. Books with
    accented or curly-quoted titles hit these, since their files are often named after them."""

    def __init__(self, file):
        try:
            super().__init__(file, metadata_encoding="utf-8")
        except UnicodeDecodeError:  # names really are in the old zip encoding
            if hasattr(file, "seek"):
                file.seek(0)
            super().__init__(file)
        self._loose = {}
        for name in self.namelist():
            self._loose.setdefault(self._key(name), name)

    @staticmethod
    def _key(name: str) -> str:
        return unicodedata.normalize("NFC", unquote(name)).casefold()

    def read(self, name, pwd=None):
        if isinstance(name, str) and name not in self.NameToInfo:
            name = self._loose.get(self._key(name), name)
        return super().read(name, pwd)


def _salvage(data: bytes) -> bytes | None:
    """Rebuild a zip whose index (the central directory at its end) is damaged or cut short,
    from the entries themselves, as Apple Books and most readers manage to. Entries cut off
    partway are left out. None if nothing could be recovered."""
    out, found, view = io.BytesIO(), 0, memoryview(data)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        pos = data.find(b"PK\x03\x04")
        while 0 <= pos and pos + 30 <= len(data):
            _, _, flags, method, _, _, _, size, _, name_len, extra_len = struct.unpack("<IHHHHHIIIHH", data[pos:pos + 30])
            raw = data[pos + 30:pos + 30 + name_len]
            name = _name(raw)
            start = pos + 30 + name_len + extra_len
            content = None
            if method == zipfile.ZIP_DEFLATED:
                d = zlib.decompressobj(-15)
                try:
                    content = d.decompress(view[start:])
                except zlib.error:
                    content = None
                if content is not None and d.eof:
                    end = len(data) - len(d.unused_data)
                else:
                    content, end = None, start + 1
            elif method == zipfile.ZIP_STORED:
                if flags & 0x08 and not size:  # size only in a descriptor after the data
                    nxt = [i for i in (data.find(b"PK\x07\x08", start), data.find(b"PK\x03\x04", start)) if i >= 0]
                    end = min(nxt) if nxt else len(data)
                else:
                    end = start + size
                content = data[start:end] if end <= len(data) else None
            else:
                end = start + 1
            if content is not None and name and not name.endswith("/"):
                z.writestr(name, bytes(content))
                found += 1
            pos = data.find(b"PK\x03\x04", end)
    return out.getvalue() if found else None


def _name(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp437")


def _what_it_is(data: bytes) -> str:
    """Why a file that won't open as a zip isn't an EPUB, as best it can be told."""
    head = data[:2048].lstrip().lower()
    if not data:
        return "the file is empty"
    if data[60:68] in (b"BOOKMOBI", b"TEXtREAd"):
        return "it's a Kindle book (MOBI or AZW3), not an EPUB; Calibre can convert it"
    if head.startswith(b"%pdf"):
        return "it's a PDF, not an EPUB"
    if head.startswith((b"<!doctype html", b"<html")) or b"<html" in head:
        return "it's a web page, not an EPUB, so the download probably failed; download it again"
    if data.startswith((b"Rar!", b"7z\xbc\xaf", b"\x1f\x8b")):
        return "it's a compressed archive (RAR, 7z or gzip) with something inside, not an EPUB; unpack it first"
    if data.startswith(b"PK"):
        return "it's a damaged zip archive with nothing recoverable in it (the download may be incomplete); download it again"
    return "it isn't a zip archive, which every EPUB is (it may be damaged or another kind of file)"


def repair(data: bytes) -> bytes:
    """The EPUB's bytes, rebuilt if its zip index is damaged. Raises EpubError saying what the file
    is instead when it can't be read as an EPUB at all."""
    try:
        zipfile.ZipFile(io.BytesIO(data)).close()
        return data
    except (zipfile.BadZipFile, ValueError, struct.error, EOFError):
        pass
    fixed = _salvage(data) if data.startswith(b"PK") or b"PK\x03\x04" in data[:4096] else None
    if fixed:
        # A file cut off early can be missing the part that says what's in the book.
        try:
            z = open_epub(fixed)
            z.read(_xml(z.read("META-INF/container.xml")).find(".//rootfile").get("full-path"))
        except (KeyError, AttributeError, TypeError, ElementTree.ParseError):
            raise EpubError(
                "That doesn't look like a valid EPUB file: it's incomplete (cut off partway, as an "
                "interrupted download is) and the part listing what's in the book is missing; download it again."
            ) from None
        log.info("Rebuilt a damaged zip index (%d bytes)", len(data))
        return fixed
    raise EpubError(f"That doesn't look like a valid EPUB file: {_what_it_is(data)}.")


def open_epub(file) -> zipfile.ZipFile:
    """Open an EPUB (bytes or a path) for reading its files."""
    return _Epub(io.BytesIO(file) if isinstance(file, bytes) else file)


def _resolve(base: str, href: str) -> tuple[str, str]:
    """Resolve an href relative to the file it appears in; returns (zip path, fragment)."""
    path, _, frag = href.partition("#")
    path = unquote(path)
    if not path:
        return base, frag
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), path)), frag


# --- picture sizes ---------------------------------------------------------------------------
# The EPUB's own styles are dropped, but how it sizes and floats its pictures is kept: a small
# drop-cap picture floated into the text, or a plate given a width, should look as it does in
# other readers instead of every picture filling the page (and looking blurry, enlarged).

SIZE_PROPS = ("float", "width", "height")
LENGTH_RE = re.compile(r"^(\d+(?:\.\d+)?|\.\d+)(px|em|rem|%|pt)?$")
COMPOUND_RE = re.compile(r"^([a-z][a-z0-9]*|\*)?((?:\.[\w-]+)*)$", re.I)


def _length(value: str) -> str | None:
    """A CSS length the reader can use, from an EPUB's (or an HTML width attribute's) value."""
    m = LENGTH_RE.match(value.strip().lower())
    if not m:
        return None
    n, unit = float(m.group(1)), m.group(2) or "px"
    if unit == "pt":
        n, unit = n * 4 / 3, "px"
    if unit == "rem":
        unit = "em"
    limit = {"px": 2000, "em": 60, "%": 100}[unit]
    if not 0 < n <= limit:
        return None
    return f"{round(n, 2):g}{unit}"


def _declarations(text: str) -> dict[str, str]:
    out = {}
    for decl in text.split(";"):
        prop, _, value = decl.partition(":")
        prop, value = prop.strip().lower(), value.replace("!important", "").strip().lower()
        if prop in SIZE_PROPS and value:
            out[prop] = value
    return out


def _css_rules(text: str) -> list[tuple[list[tuple[str | None, set[str]]], dict[str, str]]]:
    """(selector compounds, size declarations) for the rules of a stylesheet that size or float
    things. Only selectors like `img`, `.letra`, `div.fig img` are understood; others are skipped."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    rules, i = [], 0
    while (start := text.find("{", i)) >= 0:
        selector, depth, end = text[i:start].strip(), 1, start + 1
        while depth and end < len(text):
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        body, i = text[start + 1:end - 1], end
        if selector.startswith("@"):
            if selector.lower().startswith("@media"):
                rules += _css_rules(body)
            continue
        decls = _declarations(body)
        if not decls:
            continue
        for sel in selector.split(","):
            parts = [COMPOUND_RE.match(c) for c in sel.split()]
            if 1 <= len(parts) <= 2 and all(parts):
                compounds = [((m.group(1) or "").lower().strip("*") or None, set(m.group(2).split(".")) - {""}) for m in parts]
                rules.append((compounds, decls))
    return rules


class _Styles:
    """Size and float of elements in one chapter file, from the stylesheets it uses."""

    def __init__(self, z: zipfile.ZipFile, path: str, soup: BeautifulSoup, sheets: dict):
        self.rules = []
        for link in soup.find_all("link", href=True):
            if "stylesheet" in (link.get("rel") or []):
                sheet = _resolve(path, link["href"])[0]
                if sheet not in sheets:
                    try:
                        sheets[sheet] = _css_rules(z.read(sheet).decode("utf-8", "replace"))
                    except KeyError:
                        sheets[sheet] = []
                self.rules += sheets[sheet]
        for style in soup.find_all("style"):
            self.rules += _css_rules(style.get_text())

    @staticmethod
    def _matches(el: Tag, compound) -> bool:
        tag, classes = compound
        return (tag is None or el.name == tag) and classes <= set(el.get("class") or [])

    def of(self, el: Tag) -> dict[str, str]:
        out = {}
        for attr in ("width", "height"):  # presentational attributes count for less than CSS
            if isinstance(el.get(attr), str):
                out[attr] = el[attr].lower()
        for compounds, decls in self.rules:
            if self._matches(el, compounds[-1]) and (
                len(compounds) == 1 or any(self._matches(a, compounds[0]) for a in el.parents if isinstance(a, Tag))
            ):
                out.update(decls)
        if isinstance(el.get("style"), str):
            out.update(_declarations(el["style"]))
        return out

    def picture(self, img: Tag) -> tuple[str, str]:
        """(float: "left", "right" or "", inline style) for a picture. Float and width can come
        from a wrapper holding just the picture and its caption, as in `<div class="figleft">`."""
        own = self.of(img)
        floated, width, height = own.get("float"), _length(own.get("width", "")), _length(own.get("height", ""))
        node = img
        for _ in range(3):
            node = node.parent
            if not isinstance(node, Tag) or node.name in ("body", "html") or len(node.get_text()) > 400 or len(node.find_all("img")) > 1:
                break
            st = self.of(node)
            floated = floated or st.get("float")
            if width is None and height is None and node.name in ("div", "span", "figure", "p"):
                width = _length(st.get("width", ""))
        floated = floated if floated in ("left", "right") else ""
        if width:
            height = None  # keep the picture's shape when it has to shrink to fit
        style = ";".join(f"{k}:{v}" for k, v in (("width", width), ("height", height)) if v)
        return floated, style


# How a line that ends a sentence ends: the sentence's mark, then maybe closing quotes or brackets.
SENTENCE_END = re.compile(r"""[.!?…:;*~—–-][\s"'”’»)\]*_]*$""")


def _has_content(nodes: list) -> bool:
    return any(not isinstance(n, NavigableString) or (str(n).strip() and not isinstance(n, NOT_TEXT)) for n in nodes)


def _text_of(nodes: list) -> str:
    return "".join(n.get_text() if isinstance(n, Tag) else str(n) for n in nodes if not isinstance(n, NOT_TEXT)).strip()


class _Chapter:
    def __init__(self, path: str, res_url, styles: _Styles | None = None):
        self.path = path
        self.res_url = res_url
        self.styles = styles
        self.blocks: list[tuple[int | None, str]] = []  # (segment or None, markup with a {s} slot)
        self.texts: list[str] = []
        self.anchors: dict[str, int] = {}
        self.pending: list[str] = []  # ids seen since the last spoken block; they point at the next one

    def walk(self, el: Tag) -> None:
        self._note_ids(el)
        run: list = []
        for child in el.children:
            if isinstance(child, Tag) and child.name in SKIP:
                continue
            if isinstance(child, Tag) and child.name in BLOCK:
                self._emit("p", run)
                run = []
                if child.name == "hr":
                    self.blocks.append((None, "<hr>"))
                elif any(d.name in BLOCK for d in child.find_all(True)):
                    self.walk(child)
                else:
                    self._note_ids(child)
                    self._emit(LEAF_TAG.get(child.name, "p"), list(child.children))
            else:
                run.append(child)
        self._emit("p", run)

    def _note_ids(self, el: Tag) -> None:
        for attr in ("id", "name"):
            value = el.get(attr)
            if isinstance(value, str) and value:
                self.pending.append(value)

    def _emit(self, tag: str, nodes: list) -> None:
        """A block of text. Line breaks split it into separately spoken blocks, since forum posts
        and some EPUBs have no paragraphs, only <br>s: a blank line starts a new paragraph, and a
        single break a block that sits flush under the last one (class "joined" on that one)."""
        if tag not in ("p", "blockquote"):
            self._emit_one(tag, nodes)
            return
        pieces: list[tuple[list, int]] = []  # (nodes, how many <br>s follow)
        cur: list = []
        for node in nodes:
            if isinstance(node, Tag) and node.name == "br":
                if _has_content(cur):
                    pieces.append((cur, 1))
                elif pieces:
                    pieces[-1] = (pieces[-1][0], pieces[-1][1] + 1)
                cur = []
                continue
            cur.append(node)
        if _has_content(cur) or not pieces:
            pieces.append((cur, 0))
        merged: list[tuple[list, int]] = []
        for piece, breaks in pieces:
            if merged and merged[-1][1] == 1 and not SENTENCE_END.search(_text_of(merged[-1][0])):
                # A break mid-sentence (a hard-wrapped line, a poem): keep it in the one block.
                merged[-1] = (merged[-1][0] + [Tag(name="br")] + piece, breaks)
            else:
                merged.append((piece, breaks))
        for k, (piece, breaks) in enumerate(merged):
            self._emit_one(tag, piece, joined=breaks == 1 and k < len(merged) - 1)

    def _emit_one(self, tag: str, nodes: list, joined: bool = False) -> None:
        parts = [self._inline(n) for n in nodes]
        html = "".join(p[0] for p in parts).strip()
        text = " ".join("".join(p[1] for p in parts).split())
        if text:
            index = len(self.texts)
            self.texts.append(text)
            for anchor in self.pending:
                self.anchors.setdefault(anchor, index)
            self.pending = []
            cls = ' class="joined"' if joined else ""
            self.blocks.append((index, f'<{tag}{cls} data-s="{{s}}">{html.replace("{", "{{").replace("}", "}}")}</{tag}>'))
        elif any(p[2] for p in parts):
            self.blocks.append((None, f'<div class="fig">{html.replace("{", "{{").replace("}", "}}")}</div>'))

    def _inline(self, node) -> tuple[str, str, bool]:
        """Returns (markup, spoken text, has image)."""
        if isinstance(node, NavigableString):
            if isinstance(node, NOT_TEXT):
                return "", "", False
            return escape(str(node), quote=False), str(node), False
        if not isinstance(node, Tag) or node.name in SKIP:
            return "", "", False
        self._note_ids(node)
        if node.name == "br":
            return "<br>", " ", False
        if node.name in ("img", "image"):
            src = node.get("src") or node.get("xlink:href") or node.get("href")
            if not src:
                return "", "", False
            url = self.res_url(_resolve(self.path, src)[0])
            alt = node.get("alt", "")
            # A one- or two-letter alt is a drop cap drawn as an image; it's part of the first word.
            spoken = alt if 0 < len(alt.strip()) <= 2 else ""
            attrs = ""
            if self.styles and node.name == "img":  # an SVG <image>'s size is in the SVG's units
                floated, style = self.styles.picture(node)
                attrs = (f' class="float-{floated}"' if floated else "") + (f' style="{style}"' if style else "")
            return f'<img src="{escape(url)}" alt="{escape(alt)}"{attrs}>', spoken, True
        parts = [self._inline(c) for c in node.children]
        html = "".join(p[0] for p in parts)
        tag = INLINE.get(node.name)
        if tag and html.strip():
            html = f"<{tag}>{html}</{tag}>"
        return html, "".join(p[1] for p in parts), any(p[2] for p in parts)


def _nav_toc(z: zipfile.ZipFile, path: str) -> list[dict]:
    soup = BeautifulSoup(z.read(path), "html.parser")
    nav = soup.find("nav", attrs={"epub:type": "toc"}) or soup.find("nav")
    entries = []

    def walk(ol: Tag, depth: int) -> None:
        for li in ol.find_all("li", recursive=False):
            link = li.find(["a", "span"], recursive=False)
            if link and link.get("href"):
                entries.append({"title": " ".join(link.get_text().split()), "target": _resolve(path, link["href"]), "depth": depth})
            child = li.find("ol", recursive=False)
            if child:
                walk(child, depth + 1)

    if nav and nav.find("ol"):
        walk(nav.find("ol"), 0)
    return entries


def _ncx_toc(z: zipfile.ZipFile, path: str) -> list[dict]:
    root = _xml(z.read(path))
    entries = []

    def walk(el: ElementTree.Element, depth: int) -> None:
        for point in el.findall("navPoint"):
            label = point.find("navLabel/text")
            content = point.find("content")
            if content is not None and content.get("src"):
                title = " ".join((label.text or "").split()) if label is not None else ""
                entries.append({"title": title, "target": _resolve(path, content.get("src")), "depth": depth})
            walk(point, depth + 1)

    nav_map = root.find("navMap")
    if nav_map is not None:
        walk(nav_map, 0)
    return entries


def _read(data: bytes, book_id: str, rev: int) -> tuple[dict, list[dict]]:
    """The book.json fields describing an EPUB's contents, and its sections' markup and text.
    Image links carry `rev`, so a book rebuilt by an update doesn't show cached images."""
    # Say which part is wrong, so a bad file can be told apart from a gap in this reader.
    try:
        z = open_epub(data)
    except zipfile.BadZipFile as e:
        raise EpubError("That doesn't look like a valid EPUB file: it doesn't open as a zip archive (it may be damaged or not an EPUB).") from e
    try:
        container = _xml(z.read("META-INF/container.xml"))
        rootfile = container.find(".//rootfile")
        opf_path = rootfile.get("full-path")
        opf = _xml(z.read(opf_path))
    except KeyError as e:
        missing = e.args[0] if e.args else ""
        raise EpubError(f"That doesn't look like a valid EPUB file: {missing}.") from e
    except (AttributeError, TypeError) as e:
        raise EpubError("That doesn't look like a valid EPUB file: META-INF/container.xml doesn't say where the book is.") from e
    except (ElementTree.ParseError, UnicodeDecodeError, zipfile.BadZipFile) as e:
        raise EpubError(f"That doesn't look like a valid EPUB file: its book details can't be read ({e}).") from e

    metadata = opf.find("metadata")
    title = (metadata.findtext("title") or "").strip() if metadata is not None else ""
    authors = [c.text.strip() for c in metadata.findall("creator") if c.text] if metadata is not None else []

    manifest = {}
    for item in opf.iterfind("manifest/item"):
        manifest[item.get("id")] = {
            "path": _resolve(opf_path, item.get("href", ""))[0],
            "type": item.get("media-type", ""),
            "props": item.get("properties", "").split(),
        }
    spine = opf.find("spine")
    if spine is None:
        raise EpubError("The EPUB has no reading order (spine).")

    cover = next((m["path"] for m in manifest.values() if "cover-image" in m["props"]), None)
    if not cover and metadata is not None:
        cover_meta = next((m for m in metadata.iter("meta") if m.get("name") == "cover"), None)
        if cover_meta is not None and cover_meta.get("content") in manifest:
            cover = manifest[cover_meta.get("content")]["path"]
    images = {m["path"]: m["type"] for m in manifest.values() if m["type"].startswith("image/")}

    def res_url(path: str) -> str:
        return f"/books/api/{book_id}/res/{quote(path)}?v={rev}"

    chapters, chapter_of, anchors, sheets = [], {}, [], {}
    for ref in spine.iterfind("itemref"):
        item = manifest.get(ref.get("idref"))
        if not item or "html" not in item["type"] or ref.get("linear") == "no":
            continue
        try:
            soup = BeautifulSoup(z.read(item["path"]), "html.parser")
        except KeyError:
            continue
        chapter = _Chapter(item["path"], res_url, _Styles(z, item["path"], soup, sheets))
        chapter.walk(soup.body or soup)
        chapter_of[item["path"]] = len(chapters)  # sections with nothing in them point at the next chapter
        if not chapter.blocks:
            continue
        chapters.append(chapter)
        anchors.append(chapter.anchors)
    if not chapters:
        raise EpubError("Couldn't find any text in that EPUB.")

    nav = next((m["path"] for m in manifest.values() if "nav" in m["props"]), None)
    ncx = manifest.get(spine.get("toc") or "", {}).get("path")
    try:
        raw_toc = (_nav_toc(z, nav) if nav else []) or (_ncx_toc(z, ncx) if ncx else [])
    except (KeyError, ElementTree.ParseError):
        raw_toc = []
    toc = []
    for entry in raw_toc:
        path, frag = entry["target"]
        index = chapter_of.get(path)
        if index is None or index >= len(chapters):
            continue
        toc.append({
            "title": entry["title"] or f"Section {index + 1}",
            "chapter": index,
            "segment": anchors[index].get(frag, 0) if frag else 0,
            "depth": entry["depth"],
        })
    if not toc:
        toc = [{"title": f"Section {i + 1}", "chapter": i, "segment": 0, "depth": 0} for i in range(len(chapters))]

    # Many EPUBs put several chapters in one file. Split files at table-of-contents entries so
    # each section is a real chapter: narration, downloads and listening start per section.
    sections, starts_of = [], []
    for i, c in enumerate(chapters):
        starts = sorted({0} | {t["segment"] for t in toc if t["chapter"] == i and 0 < t["segment"] < len(c.texts)})
        starts_of.append([(start, len(sections) + k) for k, start in enumerate(starts)])
        parts = [{"blocks": [], "texts": c.texts[a:b], "start": a} for a, b in zip(starts, [*starts[1:], len(c.texts)])]
        waiting = []  # images and rules go with the next spoken block
        for seg, markup in c.blocks:
            if seg is None:
                waiting.append(markup)
                continue
            k = max(k for k, start in enumerate(starts) if start <= seg)
            part = parts[k]
            part["blocks"] += [m.format() for m in waiting] + [markup.format(s=seg - part["start"])]
            waiting = []
        parts[-1]["blocks"] += [m.format() for m in waiting]
        sections += parts
    for t in toc:
        start, index = max((p for p in starts_of[t["chapter"]] if p[0] <= t["segment"]), key=lambda p: p[0])
        t["chapter"], t["segment"] = index, t["segment"] - start

    def chapter_title(index: int) -> str:
        titles = [t["title"] for t in toc if t["chapter"] <= index]
        return titles[-1] if titles else title

    book = {
        "id": book_id,
        "title": title or "Untitled",
        "author": ", ".join(authors),
        "cover": cover if cover in images else None,
        "rev": rev,
        "format": FORMAT,
        "chapters": [
            {"title": chapter_title(i), "segments": len(c["texts"]), "chars": sum(map(len, c["texts"]))}
            for i, c in enumerate(sections)
        ],
        "toc": toc,
        "images": images,
    }
    return book, sections


def book_id_for(owner: str, data: bytes) -> str:
    return hashlib.sha256(owner.encode() + b"\0" + data).hexdigest()[:12]


def save(data: bytes, owner: str, source: str = "") -> str:
    """Store an uploaded EPUB for `owner`; returns the book id. Uploading the same file twice is a no-op,
    and two people uploading the same file each get their own copy. `source` is the story link of a
    book the importer built, which lets it be updated later."""
    book_id = book_id_for(owner, data)
    if store.book_dir(book_id):
        return book_id
    data = repair(data)  # stored repaired, so the reader's later reads of it work
    book, sections = _read(data, book_id, 0)
    book.update(owner=owner, added=time.time(), source=source)

    # Build in a hidden folder and rename, so the worker never sees a half-written book.
    store.BOOKS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = store.BOOKS_DIR / f".{book_id}"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "chapters").mkdir(parents=True)
    (tmp / "audio").mkdir()
    (tmp / "book.epub").write_bytes(data)
    for i, c in enumerate(sections):
        (tmp / "chapters" / f"{i}.html").write_text("\n".join(c["blocks"]))
        store.write_json(tmp / "chapters" / f"{i}.json", c["texts"])
    store.write_json(tmp / "book.json", book)
    tmp.rename(store.BOOKS_DIR / book_id)
    return book_id


def update(book_id: str, data: bytes) -> str | None:
    """Replace a book's contents with a newer EPUB of the same story, keeping its id, reading
    position and the narration of every section whose text didn't change (an update usually just
    adds chapters at the end). Returns None if the book is gone."""
    folder = store.book_dir(book_id)
    old = folder and store.read_json(folder / "book.json")
    if not old:
        return None
    data = repair(data)
    book, sections = _read(data, book_id, old.get("rev", 0) + 1)
    book.update(owner=old["owner"], added=old["added"], source=old.get("source", ""), updated=time.time())

    # Sections are rewritten one file at a time; the worker notices the new rev in book.json and
    # drops narration it started on text that changed.
    chapters, audio = folder / "chapters", folder / "audio"

    def drop_audio(n: int) -> None:
        for path in (audio / f"{n}.json", audio / f"{n}.mp3", *store.partial_paths(folder, n)):
            path.unlink(missing_ok=True)

    for i, c in enumerate(sections):
        if store.read_json(chapters / f"{i}.json") != c["texts"]:
            drop_audio(i)
        store.write_text(chapters / f"{i}.html", "\n".join(c["blocks"]))
        store.write_json(chapters / f"{i}.json", c["texts"])
    for path in chapters.glob("*.json"):
        if path.stem.isdigit() and int(path.stem) >= len(sections):
            drop_audio(int(path.stem))
            path.unlink(missing_ok=True)
            path.with_suffix(".html").unlink(missing_ok=True)
    tmp = folder / ".book.epub.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, folder / "book.epub")
    store.write_json(folder / "book.json", book)

    progress = store.read_json(folder / "progress.json")
    if progress and progress.get("chapter", 0) >= len(sections):
        store.write_json(folder / "progress.json", {**progress, "chapter": len(sections) - 1, "segment": 0})
    return book_id


def source_of(book: dict) -> str:
    """The story link of a book the importer built, or "" for an upload. Books imported before
    book.json recorded it get it from the EPUB, whose identifier the importer derives from the link."""
    if "source" in book:
        return book["source"]
    source = ""
    try:
        with open_epub(store.BOOKS_DIR / book["id"] / "book.epub") as z:
            opf = _xml(z.read("OEBPS/content.opf"))
        link = (opf.findtext("metadata/source") or "").strip()
        if link and opf.findtext("metadata/identifier") == f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, link)}":
            source = link
    except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError):
        pass
    path = store.BOOKS_DIR / book["id"] / "book.json"
    fresh = store.read_json(path)
    if fresh and "source" not in fresh:
        store.write_json(path, {**fresh, "source": source})
    book["source"] = source
    return source


def refresh_all() -> None:
    """Rebuild books stored by an older version of this module from their EPUBs. Narration and
    reading positions stay, since the spoken text comes out the same."""
    for book in store.list_books():
        if book.get("format", 1) >= FORMAT:
            continue
        try:
            update(book["id"], (store.BOOKS_DIR / book["id"] / "book.epub").read_bytes())
            log.info("Rebuilt %s for format %d", book["id"], FORMAT)
        except (OSError, EpubError):
            log.exception("Couldn't rebuild %s", book["id"])
