"""Turn plain-text books into a small EPUB 3 source document.

The rest of the tool builds read-aloud books by patching an existing EPUB.
Text input has no EPUB to patch, so this module creates a minimal, valid
EPUB 3 package with one XHTML chapter per text chapter.  The normal pipelines
then add audio, SMIL overlays and the generated navigation/cover metadata.

Two chapter models are supported:

* several ``.txt`` files -> each file is one chapter, in natural sort order;
* one ``.txt`` file -> one chapter, or split on chapter headings/form feeds.
"""

import datetime
import os
import re
import uuid
import zipfile
from dataclasses import dataclass
from xml.sax.saxutils import escape, quoteattr

from .errors import PipelineError

TEXT_EXTENSIONS = (".txt",)

_NATURAL_RE = re.compile(r"(\d+)")


def natural_key(value):
    """Sort key that orders ``chapter 2`` before ``chapter 10``."""
    return [
        int(part) if part.isdigit() else part.lower()
        for part in _NATURAL_RE.split(str(value))
    ]

#: Headings such as "Chapter 1", "CHAPTER IV", "Part 2", "Book One".
DEFAULT_SPLIT_PATTERN = r"(?i)^\s*(?:chapter|part|book)\s+(?:\d+|[ivxlcdm]+\b|one|two|three|four|five|six|seven|eight|nine|ten)\b"

_HEADING_STRIP = re.compile(r"^[\s#>*_`-]+")
_INVALID_XML = re.compile("[\x00-\x08\x0b\x0e-\x1f\ufffe\uffff]")
_BLOCK_BREAK = re.compile(r"\n\s*\n")


@dataclass
class TextChapter:
    title: str
    body: str


def find_text_files(folder):
    """Return ``.txt`` files in ``folder`` in natural sort order."""
    found = []
    for name in os.listdir(str(folder)):
        path = os.path.join(str(folder), name)
        if not os.path.isfile(path):
            continue
        if os.path.splitext(name)[1].lower() in TEXT_EXTENSIONS:
            found.append(path)
    found.sort(key=lambda value: natural_key(os.path.basename(value)))
    return found


def read_text(path, encoding=None):
    """Read a text file, detecting BOM/UTF-8 and falling back to Windows-1252."""
    try:
        with open(str(path), "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise PipelineError("cannot read TXT file %s: %s" % (path, exc))

    if encoding:
        try:
            text = raw.decode(encoding)
        except LookupError:
            raise PipelineError("unknown text encoding: %s" % encoding)
        except UnicodeDecodeError as exc:
            raise PipelineError(
                "could not decode %s as %s: %s"
                % (os.path.basename(str(path)), encoding, exc)
            )
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    elif raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        text = raw.decode("utf-32")
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = raw.decode("cp1252")
            except UnicodeDecodeError:
                text = raw.decode("latin-1")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "")


def _clean_body(text):
    text = text.replace("\f", "\n\n")
    text = _INVALID_XML.sub("", text)
    lines = [line.rstrip() for line in text.split("\n")]
    cleaned = "\n".join(lines).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned


def _heading_title(body, index):
    for line in body.split("\n"):
        candidate = _HEADING_STRIP.sub("", line).strip()
        if candidate:
            candidate = re.sub(r"\s+", " ", candidate)
            if len(candidate) > 80:
                candidate = candidate[:77].rstrip() + "..."
            return candidate
    return "Chapter %d" % index


def _split_block(block, regex):
    pieces = []
    current = []
    for line in block.split("\n"):
        if regex is not None and regex.search(line):
            if current:
                pieces.append("\n".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        pieces.append("\n".join(current))
    return [piece for piece in pieces if piece.strip()]


def split_text(text, pattern=None):
    """Split one text into chapters.

    With no pattern, form feeds (``\\f``) act as chapter breaks; a file
    without form feeds is a single chapter.  With a pattern, every line that
    matches starts a new chapter (form feeds also start one).  Matching lines
    stay in the chapter body, so a spoken heading still aligns normally.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []

    regex = None
    if pattern:
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            raise PipelineError("invalid --split pattern %r: %s" % (pattern, exc))

    if regex is None:
        if "\f" in text:
            blocks = [block for block in text.split("\f") if block.strip()]
            if len(blocks) > 1:
                chapters = []
                for index, block in enumerate(blocks, start=1):
                    body = _clean_body(block)
                    if body:
                        chapters.append(
                            TextChapter(_heading_title(body, index), body)
                        )
                return chapters
        body = _clean_body(text)
        if not body:
            return []
        return [TextChapter(_heading_title(body, 1), body)]

    bodies = []
    for block in text.split("\f"):
        if block.strip():
            bodies.extend(_split_block(block, regex))
    chapters = []
    for index, raw in enumerate(bodies, start=1):
        body = _clean_body(raw)
        if body:
            chapters.append(TextChapter(_heading_title(body, index), body))
    return chapters


def split_text_auto(text):
    """Split a single TXT file using the default chapter-heading pattern.

    Falls back to form feeds / one chapter when no heading matches.
    """
    if not text.strip():
        return []
    chapters = split_text(text, DEFAULT_SPLIT_PATTERN)
    if len(chapters) > 1:
        return chapters
    return split_text(text)


def chapter_count(folder_or_files, pattern=None):
    """Number of chapters a text input would produce (used by the UI)."""
    paths = _as_paths(folder_or_files)
    return len(_load_chapters(paths, pattern, None))


def _as_paths(value):
    if isinstance(value, (str, os.PathLike)):
        if os.path.isdir(str(value)):
            return find_text_files(str(value))
        return [str(value)]
    return list(value)


def _load_chapters(paths, pattern, encoding):
    paths = list(paths)
    if not paths:
        raise PipelineError("no .txt files found")
    auto = pattern in ("auto", "AUTO")
    if len(paths) == 1:
        text = read_text(paths[0], encoding)
        chapters = split_text_auto(text) if auto else split_text(text, pattern)
        if not chapters:
            raise PipelineError(
                "TXT file has no readable text: " + os.path.basename(paths[0])
            )
        return chapters

    if pattern and not auto:
        raise PipelineError(
            "--split only applies to a single .txt file; %d .txt files were "
            "found, and each one is used as a chapter." % len(paths),
            hint="Remove --split or keep a single .txt file.",
        )
    chapters = []
    for path in paths:
        body = _clean_body(read_text(path, encoding))
        if not body:
            raise PipelineError(
                "TXT file has no readable text: " + os.path.basename(path)
            )
        title = os.path.splitext(os.path.basename(path))[0]
        chapters.append(TextChapter(title or "Chapter %d" % (len(chapters) + 1),
                                    body))
    return chapters


def _paragraphs(body):
    blocks = []
    for block in _BLOCK_BREAK.split(body):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if lines:
            blocks.append(" ".join(lines))
    return blocks


def _xhtml_page(title, body, language, nav=False):
    heading = "Contents" if nav else title
    items = []
    for paragraph in _paragraphs(body):
        items.append("<p>%s</p>" % escape(paragraph))
    content = "\n".join(items)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" '
        'xml:lang=%s lang=%s>\n'
        "<head>\n"
        "  <title>%s</title>\n"
        "</head>\n"
        "<body>\n"
        "%s\n"
        "</body>\n"
        "</html>\n"
        % (
            quoteattr(language),
            quoteattr(language),
            escape(heading),
            content,
        )
    )


def _nav_xhtml(chapters, language):
    links = []
    for index, chapter in enumerate(chapters, start=1):
        links.append(
            '      <li><a href="chapter%04d.xhtml">%s</a></li>'
            % (index, escape(chapter.title))
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" '
        'xml:lang=%s lang=%s>\n'
        "<head>\n"
        "  <title>Contents</title>\n"
        "</head>\n"
        "<body>\n"
        '  <nav epub:type="toc" id="toc">\n'
        "    <h1>Contents</h1>\n"
        "    <ol>\n"
        "%s\n"
        "    </ol>\n"
        "  </nav>\n"
        "</body>\n"
        "</html>\n"
        % (quoteattr(language), quoteattr(language), "\n".join(links))
    )


def _container_xml():
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" '
        'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )


def _opf_xml(chapters, title, author, language):
    identifier = "urn:uuid:" + str(uuid.uuid4())
    modified = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
        'unique-identifier="book-id" xml:lang=%s>' % quoteattr(language),
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">',
        '    <dc:identifier id="book-id">%s</dc:identifier>' % escape(identifier),
        "    <dc:title>%s</dc:title>" % escape(title),
        "    <dc:language>%s</dc:language>" % escape(language),
    ]
    if author:
        lines.append("    <dc:creator>%s</dc:creator>" % escape(author))
    lines.extend([
        '    <meta property="dcterms:modified">%s</meta>' % modified,
        "  </metadata>",
        "  <manifest>",
        '    <item id="nav" href="nav.xhtml" '
        'media-type="application/xhtml+xml" properties="nav"/>',
    ])
    for index in range(1, len(chapters) + 1):
        lines.append(
            '    <item id="chapter%04d" href="chapter%04d.xhtml" '
            'media-type="application/xhtml+xml"/>' % (index, index)
        )
    lines.extend(["  </manifest>", "  <spine>"])
    for index in range(1, len(chapters) + 1):
        lines.append('    <itemref idref="chapter%04d"/>' % index)
    lines.extend(["  </spine>", "</package>", ""])
    return "\n".join(lines)


def write_source_epub(chapters, destination, title, author, language):
    """Write ``chapters`` as a minimal EPUB 3 at ``destination``."""
    if not chapters:
        raise PipelineError("no text chapters were found to build an EPUB")
    parent = os.path.dirname(os.path.abspath(str(destination)))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with zipfile.ZipFile(str(destination), "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            zipfile.ZipInfo("mimetype"),
            b"application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )
        archive.writestr("META-INF/container.xml", _container_xml())
        archive.writestr(
            "OEBPS/content.opf",
            _opf_xml(chapters, title, author, language),
        )
        archive.writestr("OEBPS/nav.xhtml", _nav_xhtml(chapters, language))
        for index, chapter in enumerate(chapters, start=1):
            archive.writestr(
                "OEBPS/chapter%04d.xhtml" % index,
                _xhtml_page(chapter.title, chapter.body, language),
            )
    return str(destination)


def prepare_source(paths, destination, pattern=None, encoding=None,
                   title=None, author=None, language=None):
    """Create an EPUB 3 source from TXT files and return ``(path, chapters)``.

    ``language`` must be supplied because plain text has no metadata to read
    it from; the caller validates it against the engine's language list.
    """
    if not language:
        raise PipelineError(
            "TXT input needs a language: pass --lang (for example --lang en) "
            "or choose a language in the UI.",
            hint="Plain text has no dc:language to inherit from an EPUB.",
        )
    paths = [os.path.abspath(str(path)) for path in _as_paths(paths)]
    chapters = _load_chapters(paths, pattern, encoding)
    if not title:
        if len(paths) == 1:
            title = os.path.splitext(os.path.basename(paths[0]))[0]
        else:
            folder = os.path.dirname(paths[0])
            title = os.path.basename(folder.rstrip("\\/")) or "Read Aloud Book"
    write_source_epub(
        chapters,
        destination,
        title=title,
        author=(author or ""),
        language=language,
    )
    return str(destination), chapters


__all__ = [
    "DEFAULT_SPLIT_PATTERN",
    "TEXT_EXTENSIONS",
    "TextChapter",
    "chapter_count",
    "find_text_files",
    "prepare_source",
    "read_text",
    "split_text",
    "split_text_auto",
    "write_source_epub",
]
