"""Tests for TXT input: decoding, chapter splitting, and EPUB 3 source generation."""

import os
import re
import shutil
import tempfile
import unittest
import zipfile

from lxml import etree

from qwen_pipeline.align import language_code, language_name
from qwen_pipeline.epub import EpubArchive
from qwen_pipeline.errors import PipelineError
from qwen_pipeline.text import analyse_document
from qwen_pipeline.textbook import (
    DEFAULT_SPLIT_PATTERN,
    find_text_files,
    natural_key,
    prepare_source,
    read_text,
    split_text,
    split_text_auto,
    write_source_epub,
)
from qwen_pipeline.xmlutil import parse_xml


class ReadTextTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, name, payload):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as handle:
            handle.write(payload)
        return path

    def test_utf8_bom_is_stripped(self):
        path = self.write("book.txt", b"\xef\xbb\xbfHello caf\xc3\xa9.")
        self.assertEqual(read_text(path), "Hello caf\u00e9.")

    def test_utf16_bom(self):
        path = self.write("book.txt", "Hello \u4e16\u754c".encode("utf-16"))
        self.assertEqual(read_text(path), "Hello \u4e16\u754c")

    def test_windows_1252_fallback(self):
        path = self.write("book.txt", "Caf\u00e9 d\u00e9j\u00e0 vu.".encode("cp1252"))
        self.assertEqual(read_text(path), "Caf\u00e9 d\u00e9j\u00e0 vu.")

    def test_crlf_and_cr_are_normalised(self):
        path = self.write("book.txt", b"one\r\ntwo\rthree\n")
        self.assertEqual(read_text(path), "one\ntwo\nthree\n")

    def test_explicit_encoding(self):
        path = self.write("book.txt", "Caf\u00e9".encode("cp1252"))
        self.assertEqual(read_text(path, "cp1252"), "Caf\u00e9")
        with self.assertRaises(PipelineError):
            read_text(path, "utf-8")

    def test_unknown_encoding(self):
        path = self.write("book.txt", b"text")
        with self.assertRaises(PipelineError):
            read_text(path, "no-such-codec")

    def test_find_text_files_is_natural(self):
        for name in ("chapter 10.txt", "chapter 2.txt", "chapter 1.txt", "notes.md"):
            self.write(name, b"x")
        found = [os.path.basename(path) for path in find_text_files(self.folder)]
        self.assertEqual(found, ["chapter 1.txt", "chapter 2.txt", "chapter 10.txt"])


class SplitTests(unittest.TestCase):
    def test_plain_file_is_one_chapter(self):
        chapters = split_text("First line.\n\nSecond paragraph.")
        self.assertEqual(len(chapters), 1)
        self.assertEqual(chapters[0].body, "First line.\n\nSecond paragraph.")

    def test_form_feeds_split_without_a_pattern(self):
        chapters = split_text("One.\fTwo.\f\fThree.")
        self.assertEqual([chapter.body for chapter in chapters], ["One.", "Two.", "Three."])

    def test_auto_splits_on_chapter_headings(self):
        text = (
            "Preface text.\n\n"
            "Chapter 1\n\nFirst chapter body.\n\n"
            "CHAPTER IV\n\nFourth chapter body.\n\n"
            "Chapter Ten\n\nTenth chapter body.\n"
        )
        chapters = split_text_auto(text)
        self.assertEqual(
            [chapter.body for chapter in chapters],
            [
                "Preface text.",
                "Chapter 1\n\nFirst chapter body.",
                "CHAPTER IV\n\nFourth chapter body.",
                "Chapter Ten\n\nTenth chapter body.",
            ],
        )
        self.assertEqual(chapters[1].title, "Chapter 1")
        self.assertEqual(chapters[2].title, "CHAPTER IV")

    def test_default_pattern_matches_common_headings(self):
        self.assertIsNotNone(re.search(DEFAULT_SPLIT_PATTERN, "Part 2"))
        self.assertIsNotNone(re.search(DEFAULT_SPLIT_PATTERN, "Book One"))
        self.assertIsNone(re.search(DEFAULT_SPLIT_PATTERN, "Chapters are long"))

    def test_auto_falls_back_to_one_chapter_without_headings(self):
        chapters = split_text_auto("Just prose.\n\nMore prose.")
        self.assertEqual(len(chapters), 1)

    def test_custom_pattern(self):
        text = "***\nFirst.\n***\nSecond.\n"
        chapters = split_text(text, r"^\*\*\*$")
        self.assertEqual(len(chapters), 2)
        self.assertEqual(chapters[0].body, "***\nFirst.")
        self.assertEqual(chapters[1].body, "***\nSecond.")

    def test_invalid_pattern_is_reported(self):
        with self.assertRaises(PipelineError):
            split_text("text", "(")

    def test_form_feed_also_splits_with_a_pattern(self):
        chapters = split_text("Chapter 1\n\nA.\fChapter 2\n\nB.", DEFAULT_SPLIT_PATTERN)
        self.assertEqual([chapter.title for chapter in chapters], ["Chapter 1", "Chapter 2"])

    def test_whitespace_only_file_has_no_chapters(self):
        self.assertEqual(split_text(" \n\n\f "), [])


class SourceEpubTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, name, text):
        path = os.path.join(self.folder, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def test_multiple_files_become_chapters_in_natural_order(self):
        self.write("chapter 1.txt", "First chapter.\n\nSecond paragraph.")
        self.write("chapter 2.txt", "Second chapter.")
        destination = os.path.join(self.folder, "source.epub")
        paths = find_text_files(self.folder)
        path, chapters = prepare_source(
            paths, destination, title="TXT Book", author="A. Writer",
            language="en",
        )
        self.assertEqual(path, destination)
        self.assertEqual([chapter.body for chapter in chapters],
                         ["First chapter.\n\nSecond paragraph.",
                          "Second chapter."])

        with zipfile.ZipFile(destination) as archive:
            infos = archive.infolist()
            self.assertEqual(infos[0].filename, "mimetype")
            self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.read("mimetype"), b"application/epub+zip")
            opf = etree.fromstring(archive.read("OEBPS/content.opf"))
            ns = {"opf": "http://www.idpf.org/2007/opf",
                  "dc": "http://purl.org/dc/elements/1.1/"}
            self.assertEqual(opf.findtext(".//dc:title", namespaces=ns), "TXT Book")
            self.assertEqual(opf.findtext(".//dc:creator", namespaces=ns), "A. Writer")
            self.assertEqual(opf.findtext(".//dc:language", namespaces=ns), "en")
            self.assertIsNotNone(opf.find(".//opf:meta[@property='dcterms:modified']", ns))
            nav = archive.read("OEBPS/nav.xhtml").decode("utf-8")
            self.assertIn("chapter0001.xhtml", nav)
            self.assertIn("chapter0002.xhtml", nav)
            first = archive.read("OEBPS/chapter0001.xhtml").decode("utf-8")
            self.assertIn("<p>First chapter.</p>", first)
            self.assertIn("<p>Second paragraph.</p>", first)
            self.assertNotIn("ra000", first)

        with EpubArchive(destination) as epub:
            self.assertTrue(epub.is_epub3())
            documents = epub.text_documents(r"(?i)(^|/)nav\.xhtml$")
            self.assertEqual([doc.href for doc in documents],
                             ["chapter0001.xhtml", "chapter0002.xhtml"])
            tree = parse_xml(epub.read(documents[0].zip_name), documents[0].href)
            parsed = analyse_document(tree, 1)
            self.assertEqual(len(parsed.fragments), 2)
            self.assertEqual(parsed.text, "First chapter.\nSecond paragraph.")

    def test_xml_special_characters_are_escaped(self):
        one = self.write("only.txt", "Tom & Jerry <3 \"quotes\".")
        destination = os.path.join(self.folder, "source.epub")
        prepare_source([one], destination, title="A & B", language="en")
        with zipfile.ZipFile(destination) as archive:
            chapter = archive.read("OEBPS/chapter0001.xhtml").decode("utf-8")
            self.assertIn("Tom &amp; Jerry &lt;3", chapter)
            opf = archive.read("OEBPS/content.opf").decode("utf-8")
            self.assertIn("A &amp; B", opf)

    def test_language_defaults_to_english(self):
        one = self.write("only.txt", "Some text.")
        destination = os.path.join(self.folder, "source.epub")
        prepare_source([one], destination)
        with EpubArchive(destination) as epub:
            self.assertEqual(epub.metadata["language"], "en")

    def test_empty_file_is_rejected(self):
        one = self.write("only.txt", " \n\n")
        with self.assertRaises(PipelineError):
            prepare_source([one], os.path.join(self.folder, "source.epub"),
                           language="en")

    def test_empty_chapter_is_rejected(self):
        with self.assertRaises(PipelineError):
            write_source_epub([], os.path.join(self.folder, "source.epub"),
                              "Title", "", "en")

    def test_split_with_multiple_files_is_rejected(self):
        one = self.write("one.txt", "One.")
        two = self.write("two.txt", "Two.")
        with self.assertRaises(PipelineError) as caught:
            prepare_source([one, two], os.path.join(self.folder, "source.epub"),
                           pattern="^Chapter", language="en")
        self.assertIn("single .txt", str(caught.exception))

    def test_auto_split_is_ignored_for_multiple_files(self):
        one = self.write("one.txt", "One.")
        two = self.write("two.txt", "Two.")
        _, chapters = prepare_source([one, two],
                                     os.path.join(self.folder, "source.epub"),
                                     pattern="auto", language="en")
        self.assertEqual(len(chapters), 2)

    def test_single_file_split_and_language_codes(self):
        book = self.write(
            "book.txt",
            "Preface.\n\nChapter 1\n\nFirst body.\n\nChapter 2\n\nSecond body.\n",
        )
        destination = os.path.join(self.folder, "source.epub")
        _, chapters = prepare_source([book], destination, pattern="auto",
                                     language=language_code("English"))
        self.assertEqual(len(chapters), 3)
        self.assertEqual(language_code("Chinese"), "zh")
        self.assertEqual(language_code("Cantonese"), "yue")
        self.assertEqual(language_name("eng"), "English")
        with EpubArchive(destination) as epub:
            self.assertEqual(epub.metadata["title"], "book")
            self.assertEqual(epub.metadata["language"], "en")

    def test_natural_key(self):
        values = ["chapter 10.txt", "chapter 2.txt", "chapter 1.txt", "a.txt"]
        self.assertEqual(sorted(values, key=natural_key),
                         ["a.txt", "chapter 1.txt", "chapter 2.txt", "chapter 10.txt"])


if __name__ == "__main__":
    unittest.main()
