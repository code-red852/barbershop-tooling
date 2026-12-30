"""Process MusicXML scores: parse parts, transpose, export."""

import copy
from pathlib import Path
import re
import tempfile
import zipfile
from xml.etree import ElementTree

import mido
from music21 import converter, harmony, interval, key, layout, midi, note, pitch, stream

from src.omr_repair import is_from_omr
from src.playback import play_order, unfold
from src.voices import BARBERSHOP_PARTS, bar_length, split_voices


class ScoreError(ValueError):
    """The file can't be used; the message says why in plain words."""


def load_score(file_path: str) -> stream.Score:
    """Read a MusicXML/MXL file, or raise ``ScoreError`` with a reason."""
    try:
        score = converter.parse(file_path)
    except Exception as e:
        raise ScoreError(_why_unreadable(Path(file_path), e)) from e
    if not isinstance(score, stream.Score) or not score.recurse().notes:
        raise ScoreError("The file opened, but there are no notes in it.")
    md = score.metadata
    if md is not None and _is_junk_movement_name(md.movementName, file_path):
        # Otherwise it prints as the PDF's subtitle and is written back into
        # exported MusicXML, where it looks like a real movement title.
        md.movementName = None
    return score


def _why_unreadable(path: Path, error: Exception) -> str:
    """What is wrong with a file music21 couldn't read, and what to do."""
    again = "Export it again as MusicXML from your notation program."
    data = path.read_bytes()
    if not data.strip():
        return f"The file is empty. {again}"
    if data[:4] == b"%PDF":
        return "This is a PDF with a different file ending. Rename it to .pdf and upload it again."
    if data[:4] == b"MThd":
        return "This is a MIDI file, which has no staves to read. Upload MusicXML instead."
    if path.suffix.lower() == ".mxl" and not zipfile.is_zipfile(path):
        return f"The file ends in .mxl but isn't compressed MusicXML, or it was cut off. {again}"
    if path.suffix.lower() == ".mxl":
        return f"There is no readable score inside this .mxl file ({error}). {again}"
    try:
        root = ElementTree.fromstring(data).tag
    except ElementTree.ParseError as e:
        return f"The file is damaged or incomplete, or isn't MusicXML ({e}). {again}"
    if root not in ("score-partwise", "score-timewise"):
        return f"This isn't a MusicXML score (it starts with <{root}>). {again}"
    return f"The score has something in it that can't be read: {error}"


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


# Every major key has a spelling with at most this many sharps or flats.
_MOST_ACCIDENTALS = 6
_TONIC_NAMES = ["C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#",
                "F", "B-", "E-", "A-", "D-", "G-", "C-"]


def _transposing_interval(score: stream.Score, semitones: int,
                          target: pitch.Pitch | None = None) -> interval.Interval:
    """The interval that moves the score by ``semitones`` and reads best.

    A semitone count doesn't say how to spell the result: C up one could be
    C# or Db, and counting alone turns a D# into an Eb and Ab into the
    nonexistent key of G# (8 sharps).  An interval between two named tonics
    keeps every spelling, so this picks the tonic name that leaves every key
    in the song (it may change key) with the fewest accidentals.  ``target``,
    if given, is used unless its key needs more than six of them.
    """
    current = get_key_signature(score)
    signatures = [ks.sharps for ks in score.recurse().getElementsByClass(key.KeySignature)]
    signatures = signatures or [current.sharps]
    home = _fifths(current.tonic)

    def accidentals(name: str) -> int:
        sizes = [abs(s + _fifths(pitch.Pitch(name)) - home) for s in signatures]
        # A key that would need more than six is respelled: see below.
        return sum(12 - size if size > _MOST_ACCIDENTALS else size for size in sizes)

    wanted = (current.tonic.pitchClass + semitones) % 12
    names = [n for n in _TONIC_NAMES if pitch.Pitch(n).pitchClass == wanted]
    flats = signatures[0] < 0
    best = min(names, key=lambda n: (accidentals(n), (_fifths(pitch.Pitch(n)) < 0) != flats))
    if target is not None and target.pitchClass == wanted and abs(
            signatures[0] + _fifths(target) - home) <= _MOST_ACCIDENTALS:
        best = target.name
    start = pitch.Pitch(current.tonic.name, octave=4)
    end = next(p for octave in range(2, 7) for p in [pitch.Pitch(best, octave=octave)]
               if round(p.ps - start.ps) == semitones)
    return interval.Interval(start, end)


def _fifths(tonic: pitch.Pitch) -> int:
    """Place on the circle of fifths (C = 0, G = 1, F = -1)."""
    return "FCGDAEB".index(tonic.step) - 1 + 7 * int(tonic.alter)


def _transpose(score: stream.Score, by: interval.Interval) -> stream.Score:
    out = score.transpose(by)
    for part in out.parts:
        _respell_impossible_keys(part)
    for old, new in zip(score.recurse().notes, out.recurse().notes):
        if isinstance(new, harmony.Harmony):
            continue
        for p, q in zip(old.pitches, new.pitches):
            # No double sharps or flats the original didn't have.
            if abs(q.alter) > 1 >= abs(p.alter):
                q.simplifyEnharmonic(inPlace=True)
    return out


def _respell_impossible_keys(part: stream.Part) -> None:
    """Rewrite sections in keys of 7 or more sharps or flats: Bbb major is A major.

    A song that lifts from C to Db has no single interval down to Ab that
    also spells the second key sensibly (Ab, then Bbb), so that section is
    respelled by itself.
    """
    shift = None
    for m in part.getElementsByClass(stream.Measure):
        for ks in list(m.getElementsByClass(key.KeySignature)):
            shift = None
            if abs(ks.sharps) > _MOST_ACCIDENTALS:
                shift = interval.Interval("d2" if ks.sharps > 0 else "-d2")
                new = key.KeySignature(ks.sharps - 12 if ks.sharps > 0 else ks.sharps + 12)
                m.replace(ks, new.asKey(ks.mode) if isinstance(ks, key.Key) else new)
        if shift is not None:
            for n in m.recurse().notes:
                n.transpose(shift, inPlace=True)


def transpose_score(score: stream.Score, semitones: int) -> stream.Score:
    """Transpose the entire score by the given number of semitones."""
    if semitones == 0:
        return score
    return _transpose(score, _transposing_interval(score, semitones))


def semitones_to_key(score: stream.Score, target_key_str: str) -> int:
    """The shortest way to a key: between 5 semitones down and 6 up.

    Voices only stretch so far: C to Bb is a step down, not a seventh up.
    """
    target = key.Key(target_key_str)
    up = (target.tonic.pitchClass - get_key_signature(score).tonic.pitchClass) % 12
    return up if up <= 6 else up - 12


def transpose_to_key(score: stream.Score, target_key_str: str) -> stream.Score:
    """Transpose the score to a target key, by the shortest way there."""
    semitones = semitones_to_key(score, target_key_str)
    target = key.Key(target_key_str).tonic
    if semitones == 0 and target.name == get_key_signature(score).tonic.name:
        return score
    return _transpose(score, _transposing_interval(score, semitones, target))


def score_to_midi(score: stream.Score, output_path: str | None = None) -> Path:
    """Export a score to a MIDI file, each part on a channel of its own.

    On a shared channel two parts singing the same pitch are one note: the
    first to stop silences both.
    """
    if output_path is None:
        output_path = tempfile.mktemp(suffix=".mid", prefix="barbershop_")
    output_path = Path(output_path)

    mf = midi.translate.music21ObjectToMidiFile(score)
    mf.open(str(output_path), "wb")
    mf.write()
    mf.close()

    mid = mido.MidiFile(str(output_path))
    channels = [c for c in range(16) if c != 9]  # 9 is percussion
    voices = [t for t in mid.tracks if any(m.type == "note_on" for m in t)]
    for i, track in enumerate(voices):
        for j, m in enumerate(track):
            if not m.is_meta and hasattr(m, "channel"):
                track[j] = m.copy(channel=channels[i % len(channels)])
    mid.save(str(output_path))
    return output_path


_FEATURED, _BACKGROUND, _FULL_MIX = 100, 40, 90


def playback_warnings(score: stream.Score) -> list[str]:
    """Repeats or jumps in the score that the tracks can't follow."""
    return play_order(list(score.parts))[1]


def generate_learning_tracks(
    score: stream.Score, output_dir: str | None = None,
) -> dict[str, Path]:
    """Generate individual MIDI learning tracks per part, plus the full mix.

    Each track has the featured part at full volume and others reduced.  All
    of them, the full mix included, are the same performance of the same four
    parts, so they can be used together: same repeats, same length.
    """
    output_dir = Path(output_dir or tempfile.mkdtemp(prefix="learning_"))
    split = split_voices(score)
    # One staff can't be told apart into parts: play it whole, feature nothing.
    separated = split.layout != "unrecognized"
    parts = split.parts if separated else {str(i): p for i, p in enumerate(score.parts)}
    order, _ = play_order(list(score.parts))
    performed = dict(zip(parts, unfold(list(parts.values()), order)))

    def render(name: str, velocity) -> Path:
        mix = stream.Score()
        for part_name, part in performed.items():
            for n in part.recurse().notes:
                n.volume.velocity = velocity(part_name)
            mix.insert(0, part)
        return score_to_midi(mix, str(output_dir / f"{name.lower().replace(' ', '_')}.mid"))

    tracks = {name: render(name, lambda p, n=name: _FEATURED if p == n else _BACKGROUND)
              for name in performed if separated}
    tracks["Full Mix"] = render("Full Mix", lambda p: _FULL_MIX)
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


def _joining_split_bars(score: stream.Score) -> stream.Score:
    """Engraving copy where the second half of a split bar continues the first.

    A bar broken by a repeat sign or double bar is two short measures in the
    file.  musicxml2ly fills up every short measure to a full bar unless the
    next one is marked implicit, so without the mark each split bar pushes
    everything after it (chord names included) out of place.
    """
    parts = [list(p.getElementsByClass(stream.Measure)) for p in score.parts]
    halves = [i for i in range(2, min(map(len, parts), default=0))
              if all(_completes(ms, i) for ms in parts)]
    if not halves:
        return score
    out = copy.deepcopy(score)
    for p in out.parts:
        ms = list(p.getElementsByClass(stream.Measure))
        for i in halves:
            ms[i].showNumber = stream.enums.ShowNumber.NEVER
    return out


def _completes(measures: list[stream.Measure], i: int) -> bool:
    """Whether bar ``i`` is the rest of a bar that ``i - 1`` started."""
    full = bar_length(measures[i])
    if full is None:
        return False
    first, second = float(measures[i - 1].highestTime), float(measures[i].highestTime)
    # Of three short bars in a row only the first two make a pair.
    before = float(measures[i - 2].highestTime) if i >= 3 else full
    return (0 < first < full and 0 < second < full and abs(first + second - full) < 1e-6
            and not (before < full and abs(before + first - full) < 1e-6))


_REGULAR_BARLINE = re.compile(r"[ \t]*<bar-style>regular</bar-style>\n?")
_NAME = re.compile(r'instrumentName = "([^"]*)"')


def _with_room_for_names(ly: str, short_indent: bool) -> str:
    """Indent the first system enough for the longest staff name.

    LilyPond's default indent runs "Tenor / Lead" off the edge of the page.
    """
    longest = max((len(n) for n in _NAME.findall(ly)), default=0)
    settings = f"indent = {min(max(15, 4 + 1.9 * longest), 60):g}\\mm"
    if short_indent:  # the abbreviated names ("Br/Bs") on later systems
        settings += " short-indent = 12\\mm"
    return ly.replace("\\layout {}", "\\layout { " + settings + " }")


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


def score_to_musicxml(score: stream.Score, output_path: str) -> Path:
    """Write the score as MusicXML, overlong bars included."""
    return Path(_within_bars(score).write("musicxml", fp=str(output_path)))


def _within_bars(score: stream.Score) -> stream.Score:
    """The score with notes and rests cut off at the end of their bar.

    OMR often gives a bar too many beats.  music21 ties what runs over into
    the next bar, on top of the notes there, and stops with an error if the
    next bar has no voice of the same number.  Notes that begin after the
    bar's end are written as they are, so a bar can still show too many beats.
    """
    def running_over(sc):
        for m in sc.recurse().getElementsByClass(stream.Measure):
            end = m.barDuration.quarterLength
            for line in (m, *m.voices):
                for e in line.notesAndRests:
                    late = e.offset >= end
                    if e.offset + e.quarterLength > end and (e.isRest or not late):
                        yield line, e, end - e.offset
    if next(running_over(score), None) is None:
        return score
    score = copy.deepcopy(score)
    for line, e, room in list(running_over(score)):
        if room > 0:
            e.quarterLength = room
        else:
            line.remove(e)
    return score


def _with_full_bars(score: stream.Score) -> stream.Score:
    """Engraving copy where every voice lasts exactly as long as its bar.

    LilyPond counts beats to place the barlines.  After one misread bar they
    are off for the rest of the song, and it can't break lines there.  The
    first bar is left alone, as it can be a pickup, and so are bars split in
    two (see ``_joining_split_bars``).
    """
    out = copy.deepcopy(score)
    for part in out.parts:
        measures = list(part.getElementsByClass(stream.Measure))
        second_half = [m.showNumber == stream.enums.ShowNumber.NEVER for m in measures] + [False]
        for i, m in enumerate(measures):
            if i == 0 or second_half[i] or second_half[i + 1]:
                continue
            length = m.barDuration.quarterLength
            for line in (list(m.voices) or [m]):
                events = [e for e in line.notesAndRests if not isinstance(e, harmony.ChordSymbol)]
                for e in events:
                    if e.offset >= length:
                        line.remove(e)
                    elif e.offset + e.quarterLength > length:
                        e.quarterLength = length - e.offset
                end = max((e.offset + e.quarterLength for e in events if e.offset < length), default=0)
                if end < length:
                    line.insert(end, note.Rest(quarterLength=length - end))
                line.coreElementsChanged()  # or it still reports its old length
    return out


def _without_open_tuplets(xml: str) -> str:
    """MusicXML without tuplet brackets that start or stop only.

    A misread triplet can lack its first or last note, and musicxml2ly
    crashes on a bracket without an end.  The notes keep their lengths.
    """
    root = ElementTree.fromstring(xml)
    lonely = []
    for m in root.iter("measure"):
        started: dict[tuple, tuple] = {}
        for n in m.iter("note"):
            for notations in n.findall("notations"):
                for t in notations.findall("tuplet"):
                    where = (n.findtext("voice"), n.findtext("staff"), t.get("number"))
                    before = started.pop(where, None)
                    if t.get("type") == "start":
                        started[where] = (notations, t)
                        if before:
                            lonely.append(before)
                    elif not before:
                        lonely.append((notations, t))
        lonely += started.values()
    if not lonely:
        return xml
    for notations, t in lonely:
        notations.remove(t)
    return ElementTree.tostring(root, encoding="unicode", xml_declaration=True)


def _engrave(score, tmpdir: Path, output_path: Path, lilypond_path, musicxml2ly_path,
             chord_track, lyrics_above) -> str | None:
    """MusicXML -> LilyPond -> PDF; returns an error message, or None on success."""
    import subprocess

    mxml_path = tmpdir / "score.musicxml"
    engraved = _joining_split_bars(_without_chord_labels(score) if chord_track else score)
    if is_from_omr(score):
        engraved = _with_full_bars(engraved)
    engraved = _staves_as_parts(engraved)
    score_to_musicxml(engraved, str(mxml_path))
    ly_path = mxml_path.with_suffix(".ly")
    xml = _without_placeholder_header(mxml_path.read_text(encoding="utf-8"))
    # music21 writes a style on every barline it read; "regular" would be
    # printed over the repeat dots of a 1st ending.
    mxml_path.write_text(_without_open_tuplets(_REGULAR_BARLINE.sub("", xml)), encoding="utf-8")
    result = subprocess.run([musicxml2ly_path, "-o", str(ly_path), str(mxml_path)],
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0 or not ly_path.exists():
        return f"musicxml2ly: {result.stderr[:500]}"
    ly = _fix_chord_names(ly_path.read_text())
    if chord_track or lyrics_above:
        ly = _study_layout(ly, chord_track, set(lyrics_above))
    else:
        ly = _without_lone_verse_number(ly)
    ly_path.write_text(_with_room_for_names(ly, bool(chord_track or lyrics_above)))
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
