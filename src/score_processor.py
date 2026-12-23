"""Process MusicXML scores: parse parts, transpose, export."""

import copy
from pathlib import Path
import re
import tempfile

from music21 import converter, interval, layout, midi, note, stream, key

from src.voices import BARBERSHOP_PARTS, split_voices


def load_score(file_path: str) -> stream.Score:
    score = converter.parse(file_path)
    md = score.metadata
    if md is not None and _is_junk_movement_name(md.movementName, file_path):
        # Otherwise it prints as the PDF's subtitle and is written back into
        # exported MusicXML, where it looks like a real movement title.
        md.movementName = None
    return score


def score_title(score: stream.Score, file_path) -> str:
    """The title to give an uploaded score: its own, else its movement title,
    else the file name.

    MuseScore keeps a title carried over from an import as the movement title
    alone. A movement title that is just the file's name (OMR output may name
    the movement after the file) gets the file name's spaced-out form.
    """
    from music21 import defaults

    md = score.metadata
    title = md.title if md is not None else None
    if title and not title.startswith(defaults.author):  # "Music21", "Music21 Fragment"
        return title
    stem = Path(file_path).stem
    movement = (md.movementName or "").strip() if md is not None else ""
    if movement and movement not in (stem, stem.replace("_", " ")):
        return movement
    return stem.replace("_", " ")


# A movement title that is a file name: music21 sets the file's own name when
# it has no <movement-title>, and earlier exports saved such names into files.
_FILE_NAME = re.compile(r".+\.(?:musicxml|mxl|xml)", re.IGNORECASE)


def _is_junk_movement_name(name: str | None, file_path) -> bool:
    from music21 import defaults

    if not name:
        return False
    name = name.strip()
    return (name == Path(file_path).name or name == defaults.title
            or _FILE_NAME.fullmatch(name) is not None)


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


def _without_chord_labels(score: stream.Score) -> stream.Score:
    """Engraving copy without chord symbols (a chord track replaces them)."""
    from music21 import harmony as m21harmony
    from src.annotate import CHORD_LABEL_GROUP

    out = copy.deepcopy(score)
    for e in list(out.recurse()):
        if isinstance(e, m21harmony.Harmony) or CHORD_LABEL_GROUP in e.groups:
            e.activeSite.remove(e)
    return out


def _staves_as_parts(score: stream.Score) -> stream.Score:
    """Engraving copy with each PartStaff as a plain Part.

    music21 writes the PartStaffs of a StaffGroup (a 2-staff score) as one
    MusicXML part with <staves>2</staves> and lets the second staff reuse the
    first staff's voice numbers.  musicxml2ly puts each voice number on the
    staff it first appears on, so every note lands on the first staff and the
    second is left empty.  As plain Parts, the staves are separate MusicXML
    parts; the StaffGroup still draws the brace or bracket.
    """
    if not any(isinstance(p, stream.PartStaff) for p in score.parts):
        return score
    out = copy.deepcopy(score)
    split = set()
    for old in list(out.parts):  # every part re-inserted in turn, so the order holds
        offset = out.elementOffset(old)
        out.remove(old)
        new = old
        if isinstance(old, stream.PartStaff):
            new = stream.Part()
            new.mergeAttributes(old)  # id, partName, partAbbreviation
            new.elements = old
            # On its own staff, voices go 1, 2 (MuseScore's lower staff has 5,
            # 6): musicxml2ly gives stems by the order voices first appear.
            for m in new.getElementsByClass(stream.Measure):
                for number, voice in enumerate(m.voices, start=1):
                    voice.id = str(number)
            for group in old.getSpannerSites():
                group.replaceSpannedElement(old, new)
            split.add(id(new))
        out.insert(offset, new)
    # Every staff of a multi-staff part carries that part's name: print it
    # once, on the top staff.  music21 also copies it onto the StaffGroup,
    # marked hidden, which musicxml2ly ignores.
    for group in out.getElementsByClass(layout.StaffGroup):
        staves = group.getSpannedElements()
        if (len(staves) > 1 and all(id(s) in split for s in staves)
                and len({(s.partName, s.partAbbreviation) for s in staves}) == 1):
            for s in staves[1:]:
                # "", not None: an unset name falls back to the instrument's.
                s.partName = s.partAbbreviation = ""
        if group.style.hideObjectOnPrint:
            group.name = group.abbreviation = None
    return out


_STANZA = re.compile(r'\\set stanza = "[^"]*" ')
_UPPER_VOICE = re.compile(r'\\context Voice = "(\w+)" \{\s*\\voiceOne')
# musicxml2ly restarts the stanza count per voice; the lyric line number
# survives only in the variable name ("...VoiceOneLyricsTwo").
_LYRICS_LINE = re.compile(r'\\new Lyrics \\lyricsto "(\w+)" \{ (?:\\set stanza = "[^"]*" )?\\\w+?Lyrics([A-Z][a-z]+) \}')
_NUMBER_WORDS = {w: i for i, w in enumerate(
    "One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve".split(), start=1)}


def _study_layout(ly: str, chord_track: str | None, lyrics_above) -> str:
    """Post-process musicxml2ly output for the chord study score.

    * Upper-voice lyric lines numbered in ``lyrics_above`` (the Tenor's or
      Bari's labels) go above their staff instead of below it.
    * The verse number musicxml2ly prints before every lyric line ("1.") goes.
    * ``chord_track`` (a ChordNames block) is placed above the first staff.
    """
    upper_voices = set(_UPPER_VOICE.findall(ly))
    out_lines, staff, count = [], None, 0
    for line in ly.splitlines():
        named = re.search(r'\\context Staff = "([^"]+)"', line)
        if named:
            staff = named.group(1)
        elif re.search(r"\\new Staff\b(?!\s*=)", line):
            count += 1
            staff = f"studyStaff{count}"
            line = re.sub(r"\\new Staff\b", f'\\\\new Staff = "{staff}"', line, count=1)
        lyr = _LYRICS_LINE.search(line)
        if (lyr and staff and lyr.group(1) in upper_voices
                and _NUMBER_WORDS.get(lyr.group(2)) in lyrics_above):
            line = line.replace("\\new Lyrics", f'\\new Lyrics \\with {{ alignAboveContext = "{staff}" }}', 1)
        out_lines.append(_STANZA.sub("", line))
    ly = "\n".join(out_lines) + "\n"
    # Room for the abbreviated staff names ("Br/Bs") on later systems.
    ly = ly.replace("\\layout {}", "\\layout { short-indent = 12\\mm }")
    if chord_track:
        start = ly.find("\\score {")
        bracket = ly.find("<<", start)
        if start >= 0 and bracket >= 0:
            ly = ly[:bracket + 2] + "\n" + chord_track + ly[bracket + 2:]
    return ly


_MOVEMENT_TITLE = re.compile(r"[ \t]*<movement-title>([^<]*)</movement-title>\n?")
_WORK_TITLE = re.compile(r"<work-title>([^<]*)</work-title>")


def _without_placeholder_header(xml: str) -> str:
    """MusicXML for engraving without the header text music21 makes up.

    music21 always writes a <movement-title> (the movement name, else a copy
    of the title, else "Music21 Fragment") and, for a score without any
    composer, lyricist or arranger, the composer "Music21".  musicxml2ly
    prints <movement-title> under the title (as the title if there is no
    <work-title>) and the creator as the composer.  A real movement title or
    composer is kept.
    """
    from music21 import defaults

    head, part_list, rest = xml.partition("<part-list")
    movement = _MOVEMENT_TITLE.search(head)
    if movement:
        text = movement.group(1).strip()
        work = _WORK_TITLE.search(head)
        if not text or text == defaults.title or (work and text == work.group(1).strip()):
            head = head[:movement.start()] + head[movement.end():]
    head = re.sub(r'[ \t]*<creator type="composer">%s</creator>\n?' % re.escape(defaults.author),
                  "", head)
    return head + part_list + rest


_LYRICS_VOICE = re.compile(r'\\new Lyrics \\lyricsto "(\w+)"')


def _without_lone_verse_number(ly: str) -> str:
    """Drop the "1." musicxml2ly prints before the lyrics of a single verse.

    musicxml2ly numbers the lyric lines of each voice "1.", "2.", ... whatever
    the MusicXML says, so one verse still starts with "1.".  Only when a voice
    has a second lyric line (a real second verse) are the numbers kept.
    """
    voices = _LYRICS_VOICE.findall(ly)
    if len(voices) != len(set(voices)):
        return ly
    return _STANZA.sub("", ly)


def _engrave(score, tmpdir: Path, output_path: Path, lilypond_path, musicxml2ly_path,
             chord_track, lyrics_above) -> str | None:
    """MusicXML -> LilyPond -> PDF; returns an error message, or None on success."""
    import subprocess

    mxml_path = tmpdir / "score.musicxml"
    engraved = _staves_as_parts(_without_chord_labels(score) if chord_track else score)
    engraved.write("musicxml", fp=str(mxml_path))
    ly_path = mxml_path.with_suffix(".ly")
    mxml_path.write_text(_without_placeholder_header(mxml_path.read_text(encoding="utf-8")),
                         encoding="utf-8")
    result = subprocess.run([musicxml2ly_path, "-o", str(ly_path), str(mxml_path)],
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0 or not ly_path.exists():
        return f"musicxml2ly: {result.stderr[:500]}"
    ly = _fix_chord_names(ly_path.read_text())
    if chord_track or lyrics_above:
        ly = _study_layout(ly, chord_track, set(lyrics_above))
    else:
        ly = _without_lone_verse_number(ly)
    ly_path.write_text(ly)
    result = subprocess.run([lilypond_path, "--pdf", "-o", str(output_path.with_suffix("")),
                             str(ly_path)], capture_output=True, text=True, timeout=120)
    if output_path.exists():
        return None
    return f"lilypond render: {result.stderr[:500]}"


def score_to_pdf(score: stream.Score, output_path: str | None = None,
                 chord_track: str | None = None,
                 lyrics_above=frozenset()) -> tuple[Path | None, str]:
    """Export score to PDF. Returns (path, error_detail).

    Bypasses music21's broken LilyPond converter by exporting MusicXML
    and using LilyPond's own musicxml2ly tool for conversion.

    ``chord_track`` (from ``annotate.study_engraving``) replaces the score's
    chord symbols: musicxml2ly ignores a chord symbol's position within the
    bar, pinning it to the next note, and misnames several chord types.
    ``lyrics_above`` lists lyric line numbers that belong above the staff.
    """
    if output_path is None:
        output_path = Path(tempfile.mktemp(suffix=".pdf", prefix="barbershop_"))
    output_path = Path(output_path)
    if output_path.suffix.lower() != ".pdf":
        output_path = output_path.with_name(output_path.name + ".pdf")
    errors = []

    lilypond_path = _find_lilypond()
    musicxml2ly_path = _find_binary("musicxml2ly")

    if lilypond_path and musicxml2ly_path:
        # Intermediates go in a directory removed afterwards: they hold the
        # whole score, which is often copyrighted sheet music.
        with tempfile.TemporaryDirectory(prefix="barbershop_") as tmpdir:
            try:
                error = _engrave(score, Path(tmpdir), output_path, lilypond_path,
                                 musicxml2ly_path, chord_track, lyrics_above)
            except Exception as e:
                error = f"musicxml2ly pipeline: {e}"
        if error is None:
            return output_path, ""
        errors.append(error)
    elif lilypond_path and not musicxml2ly_path:
        errors.append("musicxml2ly not found (usually ships with lilypond)")
    else:
        errors.append("LilyPond not found")

    return None, "; ".join(errors)
