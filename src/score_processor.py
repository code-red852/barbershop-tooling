"""Process MusicXML scores: parse parts, transpose, export."""

import copy
from pathlib import Path
import re
import tempfile

from music21 import converter, interval, midi, note, stream, key

from src.voices import BARBERSHOP_PARTS, split_voices


def load_score(file_path: str) -> stream.Score:
    return converter.parse(file_path)


def identify_parts(score: stream.Score) -> dict[str, stream.Part]:
    """Map the score to barbershop voices (Tenor, Lead, Baritone, Bass).

    Handles both 4-staff scores and the standard 2-staff layout (Tenor/Lead
    on one staff, Baritone/Bass on the other); see ``src.voices``.
    """
    return split_voices(score).parts


def get_key_signature(score: stream.Score) -> key.Key:
    """Extract the key signature from the score."""
    ks = score.flatten().getElementsByClass(key.KeySignature)
    if ks:
        return ks[0].asKey()
    analysis = score.analyze("key")
    return analysis


def transpose_score(score: stream.Score, semitones: int) -> stream.Score:
    """Transpose the entire score by the given number of semitones."""
    if semitones == 0:
        return score
    i = interval.ChromaticInterval(semitones)
    return score.transpose(i)


def transpose_to_key(score: stream.Score, target_key_str: str) -> stream.Score:
    """Transpose the score to a target key."""
    current = get_key_signature(score)
    target = key.Key(target_key_str)
    i = interval.Interval(current.tonic, target.tonic)
    return score.transpose(i)


def score_to_midi(score: stream.Score, output_path: str | None = None) -> Path:
    """Export the full score to a MIDI file."""
    if output_path is None:
        output_path = tempfile.mktemp(suffix=".mid", prefix="barbershop_")
    output_path = Path(output_path)

    mf = midi.translate.music21ObjectToMidiFile(score)
    mf.open(str(output_path), "wb")
    mf.write()
    mf.close()
    return output_path


def part_to_midi(part: stream.Part, output_path: str | None = None) -> Path:
    """Export a single part to a MIDI file."""
    if output_path is None:
        output_path = tempfile.mktemp(suffix=".mid", prefix="barbershop_part_")
    output_path = Path(output_path)

    s = stream.Score()
    s.append(part)
    mf = midi.translate.music21ObjectToMidiFile(s)
    mf.open(str(output_path), "wb")
    mf.write()
    mf.close()
    return output_path


def generate_learning_tracks(
    score: stream.Score,
) -> dict[str, Path]:
    """Generate individual MIDI learning tracks per part.

    Each track has the featured part at full volume and others reduced.
    """
    parts = identify_parts(score)
    tracks = {}

    for featured_name, featured_part in parts.items():
        learning_score = stream.Score()

        for part_name, part in parts.items():
            track = part.coreCopyAsDerivation("learning_track")
            if part_name == featured_name:
                for n in track.flatten().notes:
                    n.volume.velocity = 100
            else:
                for n in track.flatten().notes:
                    n.volume.velocity = 40

            learning_score.append(track)

        midi_path = score_to_midi(
            learning_score,
            tempfile.mktemp(suffix=f"_{featured_name}.mid", prefix="learning_"),
        )
        tracks[featured_name] = midi_path

    tracks["Full Mix"] = score_to_midi(score)
    return tracks


def _find_lilypond() -> str | None:
    """Find lilypond binary, checking PATH and common install locations."""
    import shutil

    found = shutil.which("lilypond")
    if found:
        return found

    for path in [
        "/usr/bin/lilypond",
        "/usr/local/bin/lilypond",
        "/snap/bin/lilypond",
    ]:
        if Path(path).is_file():
            return path
    return None


def _find_binary(name: str) -> str | None:
    """Find a binary by name, checking PATH and common locations."""
    import shutil

    found = shutil.which(name)
    if found:
        return found

    for prefix in ["/usr/bin", "/usr/local/bin", "/snap/bin"]:
        path = f"{prefix}/{name}"
        if Path(path).is_file():
            return path
    return None


_CHORDMODE_BLOCK = re.compile(r"\\chordmode\s*\{[^}]*\}")
# musicxml2ly writes plain triads as "c:5" / "c:m5", which current LilyPond
# prints as power chords ("C5"), dropping the minor quality entirely.
_CHORD_NAME_FIXES = [
    (re.compile(r":m5(?=[\s|}])"), ":m"),
    (re.compile(r":5(?=[\s|}])"), ""),
    (re.compile(r":dim5(?=[\s|}])"), ":dim"),   # else printed "C♭5"
    (re.compile(r":aug5(?=[\s|}])"), ":aug"),   # else printed "C♯5"
]


def _fix_chord_names(ly: str) -> str:
    """Correct musicxml2ly's chord-symbol output inside \\chordmode blocks."""
    def fix(block: re.Match) -> str:
        text = block.group(0)
        for pattern, replacement in _CHORD_NAME_FIXES:
            text = pattern.sub(replacement, text)
        return text
    return _CHORDMODE_BLOCK.sub(fix, ly)


def _align_harmony_to_onsets(score: stream.Score) -> stream.Score:
    """Copy of ``score`` where every chord symbol starts together with a note or rest.

    musicxml2ly ignores the <offset> of a <harmony> element and attaches it to
    the next note in that staff.  A chord that changes while the staff holds a
    note or rests (common: the tenor holds while the others move) would be
    drawn late, sometimes bars late.  Splitting the held note (tied) or rest
    at each chord change keeps the PDF's chord names where they belong.  Only
    the engraving copy is changed; MusicXML downloads keep the original notes.
    """
    from music21 import harmony as m21harmony
    from music21 import expressions

    if not any(score.recurse().getElementsByClass((m21harmony.ChordSymbol, expressions.TextExpression))):
        return score
    out = copy.deepcopy(score)
    for m in out.recurse().getElementsByClass(stream.Measure):
        changes = sorted({float(e.offset) for e in m.getElementsByClass(
            (m21harmony.ChordSymbol, expressions.TextExpression))})
        for t in changes:
            for n in list(m.getElementsByClass(note.GeneralNote)):
                if isinstance(n, m21harmony.Harmony):
                    continue
                start, end = float(n.offset), float(n.offset + n.quarterLength)
                if start + 1e-6 < t < end - 1e-6:
                    if not (_binary(t - start) and _binary(end - t)):
                        break  # e.g. inside a tuplet: LilyPond can't write the halves
                    try:
                        first, second = n.splitAtQuarterLength(t - start)
                    except Exception:
                        break  # unsplittable duration: leave it
                    second.lyrics = []
                    if second.isRest:
                        second.expressions = []
                    m.remove(n)
                    m.insert(start, first)
                    m.insert(t, second)
                    break
    return out


def _binary(ql: float) -> bool:
    """A length writable as plain (dotted/tied) notes: k / 2**n quarters."""
    from fractions import Fraction
    d = Fraction(ql).limit_denominator(64).denominator
    return d & (d - 1) == 0


def score_to_pdf(score: stream.Score, output_path: str | None = None) -> tuple[Path | None, str]:
    """Export score to PDF. Returns (path, error_detail).

    Bypasses music21's broken LilyPond converter by exporting MusicXML
    and using LilyPond's own musicxml2ly tool for conversion.
    """
    import subprocess

    if output_path is None:
        output_path = Path(tempfile.mktemp(suffix=".pdf", prefix="barbershop_"))
    output_path = Path(output_path)
    if output_path.suffix.lower() != ".pdf":
        output_path = output_path.with_name(output_path.name + ".pdf")
    errors = []

    lilypond_path = _find_lilypond()
    musicxml2ly_path = _find_binary("musicxml2ly")

    if lilypond_path and musicxml2ly_path:
        try:
            mxml_path = Path(tempfile.mktemp(suffix=".musicxml", prefix="barbershop_"))
            _align_harmony_to_onsets(score).write("musicxml", fp=str(mxml_path))

            ly_path = mxml_path.with_suffix(".ly")
            result = subprocess.run(
                [musicxml2ly_path, "-o", str(ly_path), str(mxml_path)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode != 0:
                errors.append(f"musicxml2ly: {result.stderr[:500]}")
            elif ly_path.exists():
                ly_path.write_text(_fix_chord_names(ly_path.read_text()))
                pdf_stem = str(output_path.with_suffix(""))
                result = subprocess.run(
                    [lilypond_path, "--pdf", "-o", pdf_stem, str(ly_path)],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if output_path.exists():
                    return output_path, ""
                errors.append(f"lilypond render: {result.stderr[:500]}")
        except Exception as e:
            errors.append(f"musicxml2ly pipeline: {e}")
    elif lilypond_path and not musicxml2ly_path:
        errors.append("musicxml2ly not found (usually ships with lilypond)")
    else:
        errors.append("LilyPond not found")

    return None, "; ".join(errors)
