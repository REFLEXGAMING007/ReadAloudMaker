"""Light-weight folder inspection for the UI.

The scan never loads the alignment model and never runs FFmpeg. It reads the
source (an EPUB, or TXT files converted to a temporary EPUB) so the UI can
show how many chapters and sentences were found and warn about the classic
"one audio file per chapter" mismatch before a build starts.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile

AUDIO_EXTENSIONS = {
    ".mp3", ".m4a", ".m4b", ".wav", ".ogg", ".flac", ".aac", ".opus",
}
TEXT_EXTENSIONS = {".txt"}


class ScanError(ValueError):
    def __init__(self, message, hint=""):
        super().__init__(message)
        self.hint = hint


def natural_key(value):
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", value)]


def _list_audio(folder):
    found = []
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        if os.path.splitext(name)[1].lower() in AUDIO_EXTENSIONS:
            found.append(path)
    found.sort(key=lambda path: natural_key(os.path.basename(path)))
    return found


def _list_epubs(folder):
    found = [
        os.path.join(folder, name)
        for name in os.listdir(folder)
        if name.lower().endswith(".epub") and os.path.isfile(os.path.join(folder, name))
    ]
    found.sort(key=natural_key)
    return found


def _list_texts(folder):
    found = [
        os.path.join(folder, name)
        for name in os.listdir(folder)
        if os.path.splitext(name)[1].lower() in TEXT_EXTENSIONS
        and os.path.isfile(os.path.join(folder, name))
    ]
    found.sort(key=lambda path: natural_key(os.path.basename(path)))
    return found


def _file_info(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return {"name": os.path.basename(path), "path": path, "size": size}


def _default_exclude(engine, exclude):
    if exclude:
        return exclude
    try:
        if engine == "classic":
            import make_readaloud
            return make_readaloud.DEFAULT_EXCLUDE
        from qwen_pipeline.build import DEFAULT_EXCLUDE
        return DEFAULT_EXCLUDE
    except Exception:
        return r"(?i)(^|/)(nav|toc|cover|titlepage|title-page)(\.xhtml|\.html)?$"


def _qwen_details(epub_path, exclude):
    from qwen_pipeline.align import SUPPORTED_LANGUAGES, language_name
    from qwen_pipeline.epub import EpubArchive
    from qwen_pipeline.text import analyse_document
    from qwen_pipeline.xmlutil import parse_xml

    archive = EpubArchive(epub_path)
    try:
        documents = archive.text_documents(exclude)
        chapters = []
        fragments = 0
        for index, document in enumerate(documents, start=1):
            tree = parse_xml(archive.read(document.zip_name), document.href)
            chapter = analyse_document(tree, index)
            chapters.append({
                "href": document.href,
                "fragments": len(chapter.fragments),
            })
            fragments += len(chapter.fragments)

        language = (archive.metadata.get("language") or "").strip()
        title = (archive.metadata.get("title") or "").strip()
        author = (archive.metadata.get("author") or "").strip() or ""
        language_ok = True
        if language:
            try:
                language_name(language)
            except Exception:
                language_ok = False
        return {
            "chapters": len(chapters),
            "chapterList": chapters,
            "fragments": fragments,
            "language": language,
            "languageOk": language_ok,
            "supported": list(SUPPORTED_LANGUAGES),
            "title": title,
            "author": author,
        }
    finally:
        archive.close()


def _classic_details(epub_path, exclude, text_source=False):
    import make_readaloud

    chapters, metadata, _cover = make_readaloud.read_epub(
        epub_path,
        exclude or make_readaloud.DEFAULT_EXCLUDE,
        min_text_chars=1 if text_source else make_readaloud.MIN_TEXT_CHARS,
    )
    return {
        "chapters": len(chapters),
        "chapterList": [
            {"href": chapter.get("zip_name", ""), "title": chapter.get("title", "")}
            for chapter in chapters
        ],
        "fragments": None,
        "language": (metadata.get("language") or "").strip(),
        "languageOk": True,
        "supported": [],
        "title": (metadata.get("title") or "").strip(),
        "author": (metadata.get("author") or "").strip(),
    }


def _text_details(texts, engine, exclude, language, title, author,
                  split, encoding):
    """Build a throw-away source EPUB and inspect it like any other book."""
    from qwen_pipeline.textbook import prepare_source

    result = {}
    opf_language = language or "en"
    if language and engine == "qwen":
        try:
            from qwen_pipeline.align import language_code
            opf_language = language_code(language)
        except Exception:
            opf_language = language

    temp = tempfile.mkdtemp(prefix="readaloud-scan-")
    try:
        synthetic = os.path.join(temp, "book.epub")
        prepare_source(
            texts,
            synthetic,
            pattern=split,
            encoding=encoding,
            title=title or None,
            author=author or None,
            language=opf_language,
        )
        if engine == "classic":
            details = _classic_details(synthetic, exclude, text_source=True)
        else:
            details = _qwen_details(synthetic, exclude)
        result.update(details)
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    result["language"] = language
    result["languageOk"] = bool(language) and result.get("languageOk", True)
    result["title"] = title or result.get("title", "")
    result["author"] = author or result.get("author", "")
    return result


def scan_folder(folder, engine="qwen", exclude="", language="", title="",
                author="", split="", encoding=None, source=""):
    """Inspect ``folder`` and return a JSON-friendly summary."""
    folder = (folder or "").strip().strip('"')
    if not folder:
        raise ScanError("Choose a folder that contains the EPUB or TXT files and audio files.")
    folder = os.path.abspath(os.path.expandvars(os.path.expanduser(folder)))
    if not os.path.isdir(folder):
        raise ScanError("Folder not found: " + folder,
                        "Check the path or drag the files into the window.")

    epubs = _list_epubs(folder)
    texts = _list_texts(folder)
    audio = _list_audio(folder)
    language = (language or "").strip()
    title = (title or "").strip()
    author = (author or "").strip()
    split = (split or "").strip() or None
    source = (source or "").strip().lower()

    use_text = False
    if source == "text":
        use_text = True
    elif source != "epub" and not epubs and texts:
        use_text = True

    result = {
        "folder": folder,
        "engine": engine,
        "inputType": "text" if use_text else ("epub" if epubs else ""),
        "epub": "" if use_text else (os.path.basename(epubs[0]) if epubs else ""),
        "epubPath": "" if use_text else (epubs[0] if epubs else ""),
        "epubs": [os.path.basename(path) for path in epubs],
        "txt": os.path.basename(texts[0]) if texts else "",
        "texts": [_file_info(path) for path in texts],
        "audio": [_file_info(path) for path in audio],
        "output": os.path.join(folder, "output"),
        "chapters": None,
        "chapterList": [],
        "fragments": None,
        "language": language,
        "languageOk": True,
        "supported": [],
        "title": title,
        "author": author,
        "warnings": [],
        "ready": False,
    }

    if not epubs and not texts:
        result["warnings"].append("No .epub or .txt file in this folder.")
    elif use_text and not texts:
        result["warnings"].append("No .txt file in this folder.")
    elif not use_text and not epubs:
        result["warnings"].append("No .epub file in this folder.")
    elif not use_text and len(epubs) > 1:
        result["warnings"].append(
            "%d EPUB files found. Pick the one to build below." % len(epubs)
        )
    elif not use_text and texts:
        result["warnings"].append(
            "Both EPUB and TXT files found; the EPUB will be built. "
            "Remove the EPUB to build from the TXT files."
        )

    if not audio:
        result["warnings"].append("No chapter audio files in this folder.")

    default_exclude = _default_exclude(engine, exclude)

    if use_text and texts:
        if not language:
            result["warnings"].append(
                "TXT input needs a language. Set Language in Advanced settings."
            )
            result["languageOk"] = False
        try:
            details = _text_details(texts, engine, default_exclude, language,
                                    title, author, split, encoding)
            result.update(details)
            # A missing language still lets us show the chapter count, but
            # the build needs one and must not look ready.
            if not language:
                result["language"] = ""
                result["languageOk"] = False
        except BaseException as exc:
            result["warnings"].append(
                "Could not read the TXT input: %s"
                % (str(exc).strip() or exc.__class__.__name__)
            )
    elif not use_text and epubs:
        try:
            details = (_classic_details(epubs[0], default_exclude) if engine == "classic"
                       else _qwen_details(epubs[0], default_exclude))
            result.update(details)
        except BaseException as exc:  # scripts raise SystemExit on bad input
            result["warnings"].append(
                "Could not read the EPUB: %s" % (str(exc).strip() or exc.__class__.__name__)
            )

    if result["chapters"] is not None:
        if result["chapters"] and len(audio) != result["chapters"]:
            if use_text:
                where = "%d TXT file(s)" % len(texts)
                if len(texts) == 1:
                    where = "the TXT source"
            else:
                where = "the EPUB"
            result["warnings"].append(
                "%d chapter(s) in %s but %d audio file(s). "
                "There must be one audio file per chapter."
                % (result["chapters"], where, len(audio))
            )
        elif result["chapters"] and not audio:
            result["warnings"].append("Chapter audio is missing.")

    if engine == "qwen" and result["language"] and not result.get("languageOk", True):
        if language:
            result["warnings"].append(
                "Qwen3 does not support %r. Choose a supported language in Advanced settings."
                % result["language"]
            )

    if use_text:
        result["ready"] = (
            bool(texts)
            and bool(audio)
            and result["chapters"] is not None
            and result["chapters"] == len(audio)
            and result.get("languageOk", True)
        )
    else:
        result["ready"] = (
            len(epubs) == 1
            and bool(audio)
            and (result["chapters"] is None or result["chapters"] == len(audio))
            and result.get("languageOk", True)
        )
    return result
