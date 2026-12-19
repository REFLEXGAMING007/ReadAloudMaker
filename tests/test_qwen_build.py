"""End-to-end tests for the Qwen3 pipeline using the deterministic aligner."""

import json
import os
import shutil
import tempfile
import unittest
import zipfile

from lxml import etree

from qwen_pipeline.align import ProportionalAligner
from qwen_pipeline.build import BuildOptions, build
from qwen_pipeline.errors import PipelineError
from qwen_pipeline.validate import validate_epub

try:
    from .qwen_fixtures import make_audio_folder, make_epub
except ImportError:  # discover -s tests imports test modules as top-level
    from qwen_fixtures import make_audio_folder, make_epub


class PipelineFixture(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.epub = make_epub(os.path.join(self.folder, "book.epub"))
        make_audio_folder(self.folder)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def options(self, **overrides):
        values = dict(
            folder=self.folder,
            fake_aligner=True,
            out=os.path.join(self.folder, "result"),
        )
        values.update(overrides)
        return BuildOptions(**values)

    def build(self, **overrides):
        from unittest import mock

        with mock.patch("qwen_pipeline.build.probe_duration", return_value=30.0), \
                mock.patch("qwen_pipeline.build.detect_silences", return_value=[]):
            return build(self.options(**overrides), aligner=ProportionalAligner())


class BuildTests(PipelineFixture):
    def test_end_to_end_epub(self):
        destination = self.build()
        self.assertTrue(os.path.isfile(destination))

        with zipfile.ZipFile(destination) as archive:
            infos = archive.infolist()
            self.assertEqual(infos[0].filename, "mimetype")
            self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.read("mimetype"), b"application/epub+zip")
            self.assertIn("OEBPS/audio/chapter0001.mp3", archive.namelist())
            self.assertIn("OEBPS/overlays/chapter0001.smil", archive.namelist())
            self.assertIn("OEBPS/audio/chapter0002.mp3", archive.namelist())

            opf = etree.fromstring(archive.read("OEBPS/content.opf"))
            namespace = {"opf": "http://www.idpf.org/2007/opf"}
            items = {item.get("id"): item
                     for item in opf.findall(".//opf:manifest/opf:item", namespace)}
            self.assertEqual(items["ch1"].get("media-overlay"), "ra-smil-0001")
            self.assertEqual(items["ch2"].get("media-overlay"), "ra-smil-0002")
            self.assertEqual(items["ra-smil-0001"].get("href"),
                             "overlays/chapter0001.smil")
            self.assertEqual(items["ra-audio-0001"].get("media-type"), "audio/mpeg")

            chapter = archive.read("OEBPS/chapter1.xhtml").decode("utf-8")
            self.assertIn("ra0001-", chapter)

            smil = archive.read("OEBPS/overlays/chapter0001.smil").decode("utf-8")
            self.assertIn("../chapter1.xhtml#ra0001-", smil)
            self.assertIn("../audio/chapter0001.mp3", smil)

        with open(os.path.join(self.folder, "result", "report.json"),
                  encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertEqual(report["book"], "Test Book")
        self.assertEqual(report["language"], "English")
        self.assertEqual(report["chapters"][0]["coverage"], 1.0)
        self.assertEqual(report["validation"]["overlays"], 2)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "_qwen_work")))

        validate_epub(destination)

    def test_keep_work_writes_timings(self):
        self.build(keep_work=True)
        work = os.path.join(self.folder, "_qwen_work")
        self.assertTrue(os.path.isfile(os.path.join(work, "align", "chapter0001.json")))
        with open(os.path.join(work, "align", "chapter0001.json"),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
        self.assertGreater(len(payload["fragments"]), 0)
        self.assertTrue(payload["fragments"][0]["id"])

    def test_sentence_clips_include_natural_pauses(self):
        from unittest import mock
        from qwen_pipeline.align import Token

        class GapAligner(ProportionalAligner):
            def align_file_slice(self, path, start, duration, text, language,
                                 sample_rate=16000):
                tokens = super().align_file_slice(
                    path, start, duration, text, language, sample_rate)
                return [
                    Token(text=token.text,
                          start_time=token.start_time + 0.1,
                          end_time=token.end_time - 0.1)
                    for token in tokens
                ]

        with mock.patch("qwen_pipeline.build.probe_duration", return_value=30.0), \
                mock.patch("qwen_pipeline.build.detect_silences", return_value=[]):
            destination = build(self.options(), aligner=GapAligner())

        with zipfile.ZipFile(destination) as archive:
            smil = etree.fromstring(
                archive.read("OEBPS/overlays/chapter0001.smil"))
        namespace = {"s": "http://www.w3.org/ns/SMIL"}
        clips = [
            (par.find("s:audio", namespace).get("clipBegin"),
             par.find("s:audio", namespace).get("clipEnd"))
            for par in smil.findall(".//s:par", namespace)
        ]
        self.assertGreaterEqual(len(clips), 2)
        for (_, previous_end), (next_begin, _) in zip(clips, clips[1:]):
            self.assertEqual(previous_end, next_begin)
        self.assertEqual(clips[-1][1], "30.000s")

    def test_dry_run_needs_no_model(self):
        from unittest import mock

        with mock.patch("qwen_pipeline.build.probe_duration", return_value=30.0), \
                mock.patch("qwen_pipeline.build.detect_silences", return_value=[]):
            result = build(self.options(dry_run=True))
        self.assertIsNone(result)
        with open(os.path.join(self.folder, "_qwen_work", "plan.json"),
                  encoding="utf-8") as handle:
            plan = json.load(handle)
        self.assertEqual(len(plan["chapters"]), 2)
        self.assertEqual(plan["chapters"][0]["chunks"][0]["end"], 30.0)

    def test_audio_count_must_match_chapters(self):
        os.remove(os.path.join(self.folder, "chapter02.mp3"))
        with self.assertRaises(PipelineError) as caught:
            self.build()
        self.assertIn("exactly one audio file", str(caught.exception))

    def test_epub2_is_rejected(self):
        episode = make_epub(os.path.join(self.folder, "old.epub"), version="2.0")
        with self.assertRaises(PipelineError) as caught:
            self.build(epub=episode)
        self.assertIn("EPUB 3", str(caught.exception))

    def test_exclude_empty_string_keeps_cover(self):
        from unittest import mock

        with mock.patch("qwen_pipeline.build.probe_duration", return_value=30.0), \
                mock.patch("qwen_pipeline.build.detect_silences", return_value=[]):
            with self.assertRaises(PipelineError):
                build(self.options(exclude=""), aligner=ProportionalAligner())


class TxtBuildTests(PipelineFixture):
    def write_chapters(self, *texts, remove_epub=True):
        if remove_epub:
            os.remove(self.epub)
        for index, text in enumerate(texts, start=1):
            path = os.path.join(self.folder, "chapter%02d.txt" % index)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)

    def test_multiple_txt_files_end_to_end(self):
        self.write_chapters(
            "Chapter One\n\nFirst chapter sentence. Another sentence follows.",
            "Chapter Two\n\nSecond chapter sentence. It has two sentences too.",
        )
        destination = self.build(lang="en", title="TXT Book", author="Writer")
        self.assertTrue(destination.endswith("TXT_Book_readaloud.epub"))
        validate_epub(destination)
        with zipfile.ZipFile(destination) as archive:
            first = archive.read("OEBPS/chapter0001.xhtml").decode("utf-8")
            self.assertIn("First chapter sentence.", first)
            self.assertIn("OEBPS/audio/chapter0001.mp3", archive.namelist())
            self.assertIn("OEBPS/overlays/chapter0002.smil", archive.namelist())
        with open(os.path.join(self.folder, "result", "report.json"),
                  encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertEqual(report["book"], "TXT Book")
        self.assertEqual(report["language"], "English")
        self.assertEqual(len(report["chapters"]), 2)
        self.assertEqual(report["chapters"][0]["coverage"], 1.0)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "_qwen_work")))

    def test_single_txt_can_be_split_into_chapters(self):
        self.write_chapters(
            "Preface.\n\nChapter 1\n\nFirst chapter words.\n\n"
            "Chapter 2\n\nSecond chapter words.\n"
        )
        with open(os.path.join(self.folder, "chapter03.mp3"), "wb") as handle:
            handle.write(b"ID3fake-audio-3" * 8)
        destination = self.build(lang="en", split="auto", title="Split Book")
        validate_epub(destination)
        with open(os.path.join(self.folder, "result", "report.json"),
                  encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertEqual(len(report["chapters"]), 3)
        self.assertTrue(all(item["coverage"] == 1.0 for item in report["chapters"]))

    def test_single_txt_without_split_is_one_chapter(self):
        self.write_chapters(
            "Chapter 1\n\nFirst chapter words.\n\n"
            "Chapter 2\n\nSecond chapter words.\n"
        )
        with self.assertRaises(PipelineError) as caught:
            self.build(lang="en")
        self.assertIn("exactly one audio file", str(caught.exception))

    def test_txt_defaults_to_english(self):
        self.write_chapters(
            "Chapter One\n\nFirst chapter sentence. Another sentence.",
            "Chapter Two\n\nSecond chapter sentence. One more sentence.",
        )
        destination = self.build()
        validate_epub(destination)
        with zipfile.ZipFile(destination) as archive:
            opf = archive.read("OEBPS/content.opf").decode("utf-8")
        self.assertIn("<dc:language>en</dc:language>", opf)
        with open(os.path.join(self.folder, "result", "report.json"),
                  encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertEqual(report["language"], "English")
        self.assertFalse(os.path.exists(os.path.join(self.folder, "_qwen_work")))

    def test_txt_counts_must_match_audio(self):
        self.write_chapters("Chapter One\n\nSome sentence.")
        with self.assertRaises(PipelineError) as caught:
            self.build(lang="en")
        message = str(caught.exception)
        self.assertIn("Chapter documents in the source", message)
        self.assertIn("exactly one audio file", message)

    def test_epub_wins_when_both_epub_and_txt_exist(self):
        self.write_chapters(
            "Text chapter one.\n\nA second sentence.",
            "Text chapter two.\n\nAnother sentence.",
            remove_epub=False,
        )
        self.build()
        with open(os.path.join(self.folder, "result", "report.json"),
                  encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertEqual(report["book"], "Test Book")

    def test_explicit_txt_option_uses_txt_even_with_epub(self):
        self.write_chapters(
            "Text chapter one.\n\nA second sentence.",
            "Text chapter two.\n\nAnother sentence.",
            remove_epub=False,
        )
        txt_paths = [os.path.join(self.folder, "chapter%02d.txt" % index)
                     for index in (1, 2)]
        destination = self.build(lang="en", title="From TXT", txt=txt_paths)
        with zipfile.ZipFile(destination) as archive:
            first = archive.read("OEBPS/chapter0001.xhtml").decode("utf-8")
        self.assertIn("Text chapter one.", first)

    def test_keep_work_keeps_generated_source_epub(self):
        self.write_chapters(
            "Chapter One\n\nFirst chapter sentence.",
            "Chapter Two\n\nSecond chapter sentence.",
        )
        self.build(lang="en", keep_work=True)
        source = os.path.join(self.folder, "_qwen_work", "source", "book.epub")
        self.assertTrue(os.path.isfile(source))

    def test_txt_input_uses_utf8_and_escapes_markup(self):
        self.write_chapters(
            "Chapter One\n\nCaf\u00e9 & <b>not markup</b>.",
            "Chapter Two\n\nSecond chapter sentence.",
        )
        destination = self.build(lang="English")
        with zipfile.ZipFile(destination) as archive:
            first = archive.read("OEBPS/chapter0001.xhtml").decode("utf-8")
        self.assertIn("Caf\u00e9 &amp; &lt;b&gt;not markup&lt;/b&gt;.", first)


if __name__ == "__main__":
    unittest.main()
