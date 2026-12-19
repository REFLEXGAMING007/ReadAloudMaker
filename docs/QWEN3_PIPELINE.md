# Qwen3 pipeline (v2)

ReadAloudMaker has two independent pipelines:

| | v1 (default) | v2 (this document) |
|---|---|---|
| Launcher | `run.bat --v1` / `run.sh --v1` | `run.bat --v2` / `run.sh --v2` |
| Web UI | `run.bat` (no argument) offers both | same |
| Alignment | [aeneas](https://www.readbeyond.it/aeneas/) (DTW) | [Qwen3-ForcedAligner-0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B) |
| Packaging | [syncabook](https://github.com/r4victor/syncabook) | built-in `zipfile` + `lxml` |
| EPUB handling | unpacked and rebuilt | modified at ZIP level |
| Python | 3.9 | 3.10+ (3.12 recommended) |
| GPU | not required | strongly recommended |

Only one launcher exists now. `run.bat` / `run.sh` with no argument opens the
web UI; add `--v1` or `--v2` to run a pipeline from the terminal. v2 is an
additional pipeline for maximum synchronization accuracy: Qwen3 predicts a
timestamp for every word instead of matching an estimated speech signal with
DTW. The model card reports an average alignment error in the 32–43 ms range
depending on language; that is a benchmark figure, not a guarantee for every
recording.

---

## What v2 does differently

- **Surgical EPUB packaging and TXT input.** With an existing EPUB, untouched
  entries (fonts, images, CSS, the navigation document, the cover) are copied
  byte for byte; only the chapter XHTML, the package document, and the new
  SMIL/audio entries change. With TXT input, a minimal EPUB 3 source is
  generated first, then packaged the same way. The
  `mimetype` entry stays first and uncompressed.
- **Sentence-level fragments.** Text is flattened, split at sentence
  boundaries, and re-serialized with one `<span id="...">` per sentence.
  Inline markup (`<em>`, `<strong>`, `<a>`, nested spans) is preserved, even
  when a sentence boundary falls inside it.
- **Word-level alignment.** Qwen3 returns `(text, start, end)` for every word
  or CJK character. Fragment times are the min start / max end of the words
  that fall inside the fragment, then clamped to stay monotonic.
- **Windowed long chapters.** A chapter can be much longer than one alignment
  call. qwen-asr caps forced alignment at 180 seconds of audio per pass (the
  model card advertises up to five minutes; the pipeline uses the conservative
  package limit). Chapters are split at sentence boundaries, and each pass gets
  a 30-second audio tail. If the aligned text reaches that tail, the pass is
  repeated with a larger window (up to 180 s). The next pass starts where the
  previous narration actually ended, so errors do not accumulate.
- **Fail fast.** A chapter is rejected when too little of its text can be
  matched, when clips are out of bounds, or when the timeline is not monotonic.
  It will not silently produce a drifting book.

---

## Install

Use a dedicated environment; v2 does **not** need aeneas/syncabook.

### 1. Python 3.12 environment

```bat
py -3.12 -m venv .venv-qwen
.venv-qwen\Scripts\python.exe -m pip install --upgrade pip
.venv-qwen\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cu124
.venv-qwen\Scripts\python.exe -m pip install -r requirements-qwen.txt
```

On Linux/macOS:

```bash
python3.12 -m venv .venv-qwen
.venv-qwen/bin/python -m pip install --upgrade pip
.venv-qwen/bin/python -m pip install torch
.venv-qwen/bin/python -m pip install -r requirements-qwen.txt
```

Pick the PyTorch CUDA wheel that matches your driver. The package index above
is for CUDA 12.4; see <https://pytorch.org/get-started/locally/>.

`run.py` (called by `run.bat` / `run.sh`) automatically picks the interpreter
that has the requested engine: it probes `.venv-qwen` in the repository folder,
`py -3.12` / `python3.12`, then `python`. You do not have to activate the venv.
Only FFmpeg (`ffmpeg` + `ffprobe`) has to be on `PATH`.

### 2. Model download

The first run downloads `Qwen/Qwen3-ForcedAligner-0.6B` from Hugging Face
(about 1.2 GB). Set `HF_HOME` if you want the cache somewhere else. To use a
local copy, pass `--model C:\models\Qwen3-ForcedAligner-0.6B`.

---

## Quick start

Put the EPUB (or chapter `.txt` files) and one audio file per chapter in a
folder (same rules as v1), then either choose **Qwen3 Forced Aligner** in the
web UI, or run:

```bat
run.bat --v2 --folder "C:\books\my book"
```

```bash
./run.sh --v2 --folder "/books/my book"
```

The result is written to `<folder>/output/<title>_readaloud.epub`. Media
Overlays need a reader that implements them; **Thorium Reader** is the easiest
choice.

### Check the setup first

```bat
run.bat --v2 --folder "C:\books\my book" --dry-run
```

`--dry-run` only needs `lxml` and FFmpeg. It parses the EPUB, counts
fragments, plans audio windows, and writes `_qwen_work/plan.json` — without
loading torch or the model.

To produce a real EPUB without a GPU (useful for testing the packager), use
`--fake-aligner`. Timings are proportional and **not** accurate, but the EPUB
structure and overlays are real.

### TXT input

v2 accepts plain text as an alternative to an EPUB:

```bat
run.bat --v2 --folder "C:\books\my text book"
run.bat --v2 --folder "C:\books\my text book" --split
```

- **Several `.txt` files** — each file is one chapter, sorted naturally by name.
  No splitting is applied, so the count must equal the audio count.
- **One `.txt` file** — one chapter by default. Pass `--split` to split it on
  lines matching the default chapter-heading pattern (`Chapter 1`,
  `CHAPTER IV`, `Part 2`, `Book One`, ...), falling back to form feeds and then
  one chapter. Pass `--split REGEX` to use your own line pattern.
- **Form feeds** — a single file without `--split` is also split on `\f`
  (page/chapter breaks) when there is more than one block.
- **Front matter** — text before the first heading becomes its own chapter.
- **Language defaults to English** — plain text has no `dc:language`, so
  English is assumed. Pass `--lang` with a Qwen3-supported name or code (see
  below) to change it.
- **Title/author** — `--title` defaults to the TXT file name (single file) or
  folder name (multiple files); `--author` is optional.
- **Encoding** — UTF-8/UTF-16 BOMs are detected, then strict UTF-8, then
  Windows-1252/Latin-1. Override with `--encoding cp1252` if needed.
- **Output** — a minimal EPUB 3 is generated in `_qwen_work/source/book.epub`,
  then the normal pipeline adds audio, SMIL overlays and validation. The output
  has no cover, CSS or images because TXT carries none.

If a folder contains both an EPUB and TXT files, the EPUB is used unless you
pass `--txt` or `--text-dir`.

---

## Options

Pass these after `--v2`, e.g. `run.bat --v2 --folder . --device cuda:0`.

| Option | Meaning |
|---|---|
| `--folder PATH` | Folder with the EPUB or TXT files and audio (default: current folder). |
| `--epub PATH` | Use a specific EPUB (wins over TXT). |
| `--txt PATH` | Use a TXT file as one chapter (repeatable). |
| `--text-dir PATH` | Read the chapter `.txt` files from another folder. |
| `--split [REGEX]` | Split a single `.txt` on lines matching `REGEX` (no value: chapter headings, then form feeds). |
| `--encoding NAME` | TXT encoding (default: auto-detect UTF-8/UTF-16, then Windows-1252). |
| `--title TEXT` | Book title (TXT default: file or folder name). |
| `--author TEXT` | Author name (optional, TXT). |
| `--audio-dir PATH` | Read audio from another folder. |
| `--out PATH` | Output folder (default: `<folder>/output`). |
| `--lang CODE` | Language name or code: `en`, `eng`, `English`, … Default: EPUB `dc:language`; English for TXT or when the EPUB has none. |
| `--exclude REGEX` | Skip matching EPUB documents. Default skips `cover`, `nav`, `toc`, `titlepage`. Pass `""` to keep everything. |
| `--max-chunk-seconds N` | Planned narration length per alignment pass (default 150). Maximum 170: with the safety tail, no pass exceeds qwen-asr's 180-second audio limit. |
| `--min-coverage F` | Reject a chapter when less than this fraction of characters align (default 0.98). |
| `--device DEV` | `auto`, `cpu`, `cuda:0`, `cuda:N`, … `auto` picks the best card (see below). |
| `--dtype TYPE` | `auto`, `bfloat16`, `float16`, `float32`. `auto` picks bfloat16 on Ampere+ and float16 on older NVIDIA cards. |
| `--model ID` | Hugging Face id or local folder. |
| `--compile` | Try `torch.compile` for a slower first run and faster later runs. |
| `--keep-work` | Keep `_qwen_work/` (text dumps, per-fragment timings, report). |
| `--dry-run` | Plan without loading the model. |
| `--fake-aligner` | Deterministic proportional aligner, for tests. |
| `--epubcheck [PATH]` | Also run EPUBCheck. |
| `--version`, `-h` | Version and help. |

Supported languages: Chinese, English, Cantonese, French, German, Italian,
Japanese, Korean, Portuguese, Russian, Spanish.

### Choosing the GPU

`--device auto` (the default) ranks every CUDA device by compute capability,
then free VRAM, then total VRAM, and skips any card with less than 2.5 GB free.
It is not "cuda:0": on a machine with a GTX 1050 Ti in slot 0 and two GTX 1060s
in slots 1 and 2, `auto` uses a 1060.

The first log line of a real build reports what it actually chose:

```text
[readaloud-qwen] loading Qwen/Qwen3-ForcedAligner-0.6B (device=auto) ...
[readaloud-qwen] device:   cuda:1 · torch.float16 (NVIDIA GeForce GTX 1060 6GB, 5.1 GB free of 6.0 GB; best of 3)
```

Builds run with `CUDA_DEVICE_ORDER=PCI_BUS_ID`, so `cuda:N` means the same card
in the UI, in `nvidia-smi`, and in the log. `CUDA_VISIBLE_DEVICES` is honoured:
the UI renumbers the visible cards from zero exactly as torch does.

Pin a specific card with `--device cuda:2`. An index that does not exist is
rejected before the model loads, with the real device list in the message.

---

## How a build works

1. `qwen_pipeline.epub` reads `META-INF/container.xml`, the OPF, the manifest,
   and the spine. Cover and nav documents are skipped. For TXT input,
   `qwen_pipeline.textbook` first writes a minimal EPUB 3 at
   `_qwen_work/source/book.epub` and the same steps continue from there.
2. Each spine document is parsed with lxml. Text blocks are flattened into a
   string plus an index map, split into sentences, and wrapped in spans.
3. Audio and chapters are paired by natural sort order, exactly as in v1.
4. `qwen_pipeline.chunk` plans alignment windows from the chapter's
   speech-rate estimate, with a 30-second tail and optional snapping to
   detected silences.
5. `qwen_pipeline.align` reads 16 kHz mono audio slices with librosa and calls
   `Qwen3ForcedAligner.align(audio=(wave, sr), text=..., language=...)`.
6. Aligner tokens are matched back to the flattened text on a
   punctuation-free character stream. Matched characters become fragment
   timestamps.
7. `qwen_pipeline.overlay` writes one SMIL file per chapter, adds the audio and
   SMIL items to the OPF manifest, sets `media-overlay` on each chapter item,
   and records `media:duration`.
8. `qwen_pipeline.epub.write_epub` copies the original archive entry by entry,
   replacing only the changed documents and adding the new files.
9. `qwen_pipeline.validate` re-opens the result and checks the mimetype, every
   fragment reference, every audio reference, clip bounds, and monotonicity.

Per-chapter timings and a JSON report are written to
`<out>/report.json`; the detailed per-fragment timings live in
`_qwen_work/align/` when `--keep-work` is used.

---

## Accuracy notes

- Qwen3 timestamps are rounded to milliseconds by the model itself.
- Sentence highlights use the first word's start and the last word's end, so
  a highlight never starts late or ends early inside its sentence. Each clip
  is extended to the next sentence's start (and the last one to the end of the
  audio), so the pauses between sentences play instead of being skipped. Pauses
  inside a sentence are already contained in its clip.
- Windows overlap slightly (`last word end - 0.25s` starts the next pass), so
  a word at a boundary is never cut. Text chunks do not overlap, so no word is
  highlighted twice.
- If the narration is slower than estimated and the text reaches the audio
  tail, the pass is re-run with up to 60 more seconds, never more than 180
  seconds per call. If that is still not enough the build stops with a clear
  message instead of producing a drifting book.
- `--min-coverage` is checked per chunk *and* per chapter. A chapter with
  skipped front matter, ad-libs, or audio in the wrong order fails loudly.

### GPUs with 4–6 GB

The model is small, but a two-and-a-half-minute window is not. On a GTX 1050 Ti
(4 GB) or GTX 1060 (6 GB):

- use the default `float16` (selected automatically on these cards);
- lower `--max-chunk-seconds` to `90` if you see out-of-memory errors;
- close other GPU applications.

CPU works with `--device cpu`, but is much slower.

---

## Limitations

- **EPUB 3 only.** EPUB 2 has no Media Overlays. Convert old books first.
- One audio file per spine document, in natural sort order. It does not split
  a single full-book audio file.
- The EPUB text must match the narration. If the TTS skipped or added text,
  alignment coverage drops and the build stops instead of guessing.
- DRM-protected EPUBs cannot be opened.
- The model does not return timestamps for pure punctuation; those fragments
  inherit the previous fragment's end time.
- `epubcheck` is optional and not bundled. Structural checks run every time.

---

## Tests

The v2 tests do not need torch, a GPU, or FFmpeg:

```bash
python -m unittest discover -s tests -v
```

They cover EPUB read/write preservation, sentence splitting, nested inline
markup, token mapping, chunk planning, SMIL/OPF generation, structural
validation, and an end-to-end build with the deterministic aligner. The UI has
its own tests (`tests/test_ui_jobs.py`, `tests/test_ui_server.py`) which also
run without any build tool.

---

## Package layout

```text
run.py               unified launcher (--ui / --v1 / --v2)
readaloud_ui/        local web UI (standard library HTTP server + static SPA)
    cli.py           --port / --host / --no-browser
    server.py        routes, localhost guard, uploads, downloads
    jobs.py          option validation, subprocess, progress, log parsing
    environment.py   engine detection across Python interpreters
    scan.py          EPUB/audio preview without loading the model
qwen_pipeline/
    __init__.py      version
    __main__.py      python -m qwen_pipeline
    cli.py           argument parsing
    build.py         orchestration and self-correction
    epub.py          ZIP/OPF reader and byte-preserving writer
    text.py          flat text, sentences, spans, token mapping
    chunk.py         ffprobe, silences, window planning
    align.py         Qwen3 wrapper (lazy torch import) + test aligner
    overlay.py       SMIL and OPF updates
    validate.py      structural checks
    xmlutil.py       lxml parsing, entity repair, serialization
    errors.py        user-facing exception type
```
