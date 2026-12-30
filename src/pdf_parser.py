"""Parse PDF scores into MusicXML using Audiveris OMR."""

import re
import subprocess
import tempfile
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .omr_install import find_audiveris, omr_environment

# Audiveris log lines we rely on (stable across 5.x releases).
_INVALID_SHEET = re.compile(r"Sheet \S*#(\d+) flagged as invalid")
_SHEET_COUNT = re.compile(r"\b(\d+) sheets? in ")
_TIMEOUT_S = 600
# "D.S. al Coda", "D.C.", "Da Capo al Fine"... as printed in a score.
_JUMP_TEXT = re.compile(r"(?:\bD ?\. ?[SC] ?\.|\bDa Capo\b|\bDal Segno\b)(?: al (?:Coda|Fine)\b)?", re.IGNORECASE)


@dataclass
class OmrResult:
    path: Path
    # 1-based PDF pages Audiveris found no music on (cover, notes pages...).
    skipped_pages: list[int] = field(default_factory=list)
    # The D.S. or D.C. printed in the PDF, "" if none was found.
    printed_jump: str = ""


def check_audiveris_installed() -> bool:
    return find_audiveris() is not None


def pdf_to_musicxml(pdf_path: str, output_dir: str | None = None) -> Path:
    """Convert a PDF score to MusicXML using Audiveris."""
    return run_omr(pdf_path, output_dir).path


def run_omr(pdf_path: str, output_dir: str | None = None) -> OmrResult:
    """Convert a PDF score to MusicXML, skipping pages that hold no music.

    Barbershop PDFs often include text pages (performance notes, lyrics).
    Audiveris flags those sheets as invalid and then refuses to export the
    whole book, so in that case we rerun it on the remaining pages only.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    if output_dir is None:
        output_dir = tempfile.mkdtemp(prefix="barbershop_")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if not check_audiveris_installed():
        raise RuntimeError(
            "Audiveris is not installed. Please install it from "
            "https://github.com/Audiveris/audiveris or provide a MusicXML file directly."
        )

    result = _run_audiveris(pdf_path, output_dir)
    mxl = _find_output(output_dir)
    skipped: list[int] = []

    if result.returncode != 0 or mxl is None:
        log = result.stdout + "\n" + result.stderr
        invalid = sorted({int(n) for n in _INVALID_SHEET.findall(log)})
        total = _SHEET_COUNT.search(log)
        valid = [p for p in range(1, int(total.group(1)) + 1) if p not in invalid] if total else []
        if not invalid or not valid:
            raise RuntimeError(f"Audiveris failed: {_summarize(log)}")
        skipped = invalid
        result = _run_audiveris(pdf_path, output_dir, sheets=valid)
        mxl = _find_output(output_dir)
        if result.returncode != 0 or mxl is None:
            raise RuntimeError(
                f"Audiveris failed even after skipping page(s) {_pages(invalid)}: "
                f"{_summarize(result.stdout + chr(10) + result.stderr)}"
            )

    return OmrResult(mxl, skipped, printed_jump(pdf_path))


def printed_jump(pdf_path: Path) -> str:
    """The D.S. or D.C. instruction in the PDF's own text ("" if there's none).

    Audiveris often drops these words and their signs, and the tracks then
    follow the wrong route without anything looking odd.  Scans have no text.
    """
    try:
        # Raw order keeps words together that are set letter by letter.
        result = subprocess.run(["pdftotext", "-raw", str(pdf_path), "-"],
                                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    found = _JUMP_TEXT.search(" ".join(result.stdout.split()))
    return found.group(0) if found else ""


def _run_audiveris(pdf_path: Path, output_dir: Path, sheets: list[int] | None = None):
    cmd = [find_audiveris() or "audiveris", "-batch", "-export"]
    if sheets:
        cmd += ["-sheets", *_sheet_ranges(sheets)]
    cmd += ["-output", str(output_dir), str(pdf_path)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT_S, env=omr_environment())


def _find_output(output_dir: Path) -> Path | None:
    files = sorted(output_dir.glob("*.mxl")) + sorted(output_dir.glob("*.musicxml"))
    return files[0] if files else None


def _sheet_ranges(pages: list[int]) -> list[str]:
    """[1, 2, 3, 5] -> ['1-3', '5'] (Audiveris -sheets syntax)."""
    out, start, prev = [], pages[0], pages[0]
    for p in pages[1:] + [None]:
        if p is not None and p == prev + 1:
            prev = p
            continue
        out.append(str(start) if start == prev else f"{start}-{prev}")
        if p is not None:
            start = prev = p
    return out


def _pages(pages: list[int]) -> str:
    return ", ".join(_sheet_ranges(pages))


def _summarize(log: str, limit: int = 6) -> str:
    """The log lines that explain a failure, without JVM start-up noise."""
    lines = [l.strip() for l in log.splitlines()
             if re.search(r"\b(WARN|ERROR|SEVERE|Exception)\b", l) and "Picked up" not in l]
    return "\n".join(lines[-limit:]) or log.strip()[-1500:] or "no output"


def pdf_to_images(pdf_path: str) -> list:
    """Convert PDF pages to images for preview."""
    try:
        from pdf2image import convert_from_path
        return convert_from_path(pdf_path, dpi=150)
    except Exception:
        return []
