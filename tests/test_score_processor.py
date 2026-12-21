"""Engraving a plain (not annotated) score with ``score_to_pdf``."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from music21 import converter, stream

from src.score_processor import _staves_as_parts, score_to_pdf
from tests.helpers import build_score, demo_progression

needs_lilypond = pytest.mark.skipif(
    not (shutil.which("lilypond") and shutil.which("musicxml2ly")), reason="LilyPond not installed")

# A note in musicxml2ly's output: Dutch pitch name ("cis", "as"), octave marks, duration.
_NOTE = re.compile(r"(?<![\\\w])([a-g](?:isis|eses|is|es|s)?)[',]*\d")


def _lilypond_source(score, tmp_path, monkeypatch) -> str:
    """Engrave ``score`` with ``score_to_pdf`` and return the LilyPond source it used.

    ``score_to_pdf`` deletes its intermediates, so the .ly is read on its way
    into LilyPond.
    """
    sources = []
    run = subprocess.run

    def keep_lilypond_source(cmd, *args, **kwargs):
        if "--pdf" in cmd:  # the LilyPond call
            sources.append(Path(cmd[-1]).read_text())
        return run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", keep_lilypond_source)
    pdf, error = score_to_pdf(score, tmp_path / "score.pdf")
    assert pdf is not None, error
    assert pdf.read_bytes().startswith(b"%PDF")
    return sources[0]


def _staff_notes(ly: str) -> list[set[str]]:
    """Pitch names on each staff of musicxml2ly output, top to bottom."""
    bodies = dict(re.findall(r"^(\w+) =(.*?)(?=^\w+ =|^\\score)", ly, re.S | re.M))
    score = ly[ly.index("\\score"):]
    staves = re.split(r'\\new Staff\b|\\context Staff = "', score)[1:]
    return [{name for voice in re.findall(r'\\context Voice = "(\w+)"', staff)
             for name in _NOTE.findall(bodies.get(voice, ""))}
            for staff in staves]


def _musescore_style() -> stream.Score:
    """One 2-staff part, voices numbered as MuseScore does (staff 2: 5 and 6).

    Bar 1 is chord-only (one voice per staff), bar 2 has two voices per staff.
    """
    def note(pitch, voice, staff, chord=False):
        return (f"<note>{'<chord/>' if chord else ''}<pitch><step>{pitch[0]}</step>"
                f"<octave>{pitch[1]}</octave></pitch><duration>2</duration>"
                f"<voice>{voice}</voice><type>half</type><staff>{staff}</staff></note>")
    backup = "<backup><duration>2</duration></backup>"
    bar1 = backup.join([note("E4", 1, 1) + note("C4", 1, 1, chord=True),
                        note("G3", 5, 2) + note("C3", 5, 2, chord=True)])
    bar2 = backup.join([note("F4", 1, 1), note("D4", 2, 1), note("B3", 5, 2), note("G2", 6, 2)])
    return converter.parse(
        '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
        '<part-list><score-part id="P1"><part-name>Men</part-name></score-part></part-list>'
        '<part id="P1"><measure number="1"><attributes><divisions>1</divisions>'
        '<time><beats>2</beats><beat-type>4</beat-type></time><staves>2</staves>'
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        f'{bar1}</measure><measure number="2">{bar2}</measure></part></score-partwise>',
        format="musicxml")


@needs_lilypond
def test_two_staff_score_pdf_has_notes_on_both_staves(tmp_path, monkeypatch):
    """The 2-staff layout parses as grouped PartStaffs, which music21 writes as
    one MusicXML part with <staves>2</staves>; musicxml2ly used to put every
    note of it on the first staff and leave the second empty."""
    staves = _staff_notes(_lilypond_source(build_score(demo_progression()), tmp_path, monkeypatch))
    assert len(staves) == 2
    upper, lower = staves
    assert upper and lower
    assert "cis" in upper - lower  # the Tenor's C#4
    assert "fis" in lower - upper  # the Bari's F#3


@needs_lilypond
def test_lower_staff_voices_get_the_usual_stem_directions(tmp_path, monkeypatch):
    """musicxml2ly gives stem directions by the order voices first appear on a
    staff: after a chord-only bar (read as voice 1), voices 5 and 6 came out as
    \\voiceTwo and \\voiceThree, the Bari's stems down and the Bass's up."""
    ly = _lilypond_source(_musescore_style(), tmp_path, monkeypatch)
    assert "\\voiceThree" not in ly
    assert all(_staff_notes(ly))


def test_grouped_part_staffs_are_engraved_as_plain_parts():
    score = build_score(demo_progression())
    assert [type(p) for p in score.parts] == [stream.PartStaff, stream.PartStaff]
    out = _staves_as_parts(score)
    assert [type(p) for p in out.parts] == [stream.Part, stream.Part]
    assert [type(p) for p in score.parts] == [stream.PartStaff, stream.PartStaff]  # untouched
    assert ([len(p.recurse().notes) for p in out.parts]
            == [len(p.recurse().notes) for p in score.parts])
    # music21 names both staves after their one MusicXML part: print it once.
    assert [p.partName for p in out.parts] == ["Tenor/Lead", ""]
    xml = out.write("musicxml").read_text()
    assert xml.count("<score-part ") == 2 and "<staves>" not in xml
    assert "<group-symbol>brace</group-symbol>" in xml
    assert "<group-name>" not in xml  # musicxml2ly would print it, hidden or not

    four = build_score(demo_progression(), "4-staff")
    assert _staves_as_parts(four) is four


def test_split_staves_number_their_voices_from_one():
    """A staff on its own numbers its voices 1, 2 (MuseScore's lower staff: 5, 6)."""
    out = _staves_as_parts(_musescore_style())
    assert [[[str(v.id) for v in m.voices] for m in p.getElementsByClass(stream.Measure)]
            for p in out.parts] == [[[], ["1", "2"]], [[], ["1", "2"]]]
