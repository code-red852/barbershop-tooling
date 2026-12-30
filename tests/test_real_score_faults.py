"""Faults that showed up on real barbershop PDFs, rebuilt with made-up music.

Audiveris gave: voices holding only rests, one part scattered over several
voices, lyric lines read as 1st/2nd endings, a page continued as two extra
staves, and lost D.S. signs.  Each one silenced a part or sent the tracks
down the wrong route without an error.
"""

import hashlib
import subprocess
from pathlib import Path

import pytest
from music21 import chord, clef, converter, key, metadata, meter, note, spanner, stream

from src import omr_install, pdf_parser
from src.omr_repair import is_from_omr, repair_omr
from src.playback import drop_stray_endings, has_jump, play_order
from src.score_processor import (
    _find_lilypond,
    _with_full_bars,
    _without_open_tuplets,
    score_to_musicxml,
    score_to_pdf,
)
from src.voices import split_voices
from tests.scores import BACKWARD, C, F, FORWARD, G7, bar, ending, musicxml, sign, words


def _staff(bars, clf):
    """Bars given as voices; a voice is [(offset, pitch or None, length, stem)]."""
    staff = stream.PartStaff()
    for i, voices in enumerate(bars):
        m = stream.Measure(number=i + 1)
        if i == 0:
            m.insert(0, clf)
            m.insert(0, key.KeySignature(0))
            m.insert(0, meter.TimeSignature("4/4"))
        for n, events in enumerate(voices):
            v = stream.Voice(id=str(n + 1))
            for offset, pitch, length, stem in events:
                el = note.Note(pitch, quarterLength=length) if pitch else note.Rest(quarterLength=length)
                if pitch:
                    el.stemDirection = stem
                v.insert(offset, el)
            m.insert(0, v)
        staff.append(m)
    return staff


def _score(*staves):
    s = stream.Score()
    for staff in staves:
        s.insert(0, staff)
    return s


BASS_STAFF = [[(0, "G3", 4, "up")], [(0, "C3", 4, "down")]]
UPPER = [(0, "E4", 2, "up"), (2, "F4", 2, "up")]


def _sung(split, part, number):
    return [(float(n.offset), n.nameWithOctave) for n in split.parts[part].measure(number).notes]


def test_a_voice_of_rests_does_not_silence_the_lead():
    lower = [(0, "C4", 4, "down")]
    split = split_voices(_score(
        _staff([[UPPER, lower, [(0, None, 1, None)]]], clef.Treble8vbClef()),
        _staff([BASS_STAFF], clef.BassClef())))
    assert _sung(split, "Lead", 1) == [(0.0, "C4")]
    assert _sung(split, "Tenor", 1) == [(0.0, "E4"), (2.0, "F4")]


def test_a_part_scattered_over_voices_is_put_together():
    first, second = [(0, "C4", 2, "down")], [(2, "D4", 2, "down")]
    split = split_voices(_score(
        _staff([[UPPER, first, second]], clef.Treble8vbClef()),
        _staff([BASS_STAFF], clef.BassClef())))
    assert _sung(split, "Lead", 1) == [(0.0, "C4"), (2.0, "D4")]
    assert _sung(split, "Tenor", 1) == [(0.0, "E4"), (2.0, "F4")]


def test_a_voice_of_rests_on_a_staff_of_its_own():
    def one(pitch, clf, extra=()):
        return _staff([[[(0, pitch, 4, None)], *extra]], clf)
    split = split_voices(_score(
        one("E4", clef.Treble8vbClef()), one("C4", clef.Treble8vbClef()), one("G3", clef.BassClef()),
        one("C3", clef.BassClef(), [[(0, None, 1, None)]])))
    assert _sung(split, "Bass", 1) == [(0.0, "C3")]


def test_a_dropped_divisi_note_is_reported():
    staff = _staff([BASS_STAFF], clef.BassClef())
    split_note = staff.measure(1).voices[1].notes[0]
    staff.measure(1).voices[1].replace(split_note, chord.Chord(["C3", "E3"], quarterLength=4))
    split = split_voices(_score(_staff([[UPPER, [(0, "C4", 4, "down")]]], clef.Treble8vbClef()), staff))
    assert _sung(split, "Bass", 1) == [(0.0, "C3")]
    assert any("Bass staff, m. 1: chords with 3+ notes" in w for w in split.warnings)


def test_staves_continued_as_two_more_are_put_back():
    def staves(rng, chord_top, chord_low):
        upper = [[chord_top[0]], [chord_top[1]]]
        lower = [[chord_low[0]], [chord_low[1]]]
        rest = [[(0, None, 4, None)]]
        return (_staff([upper if i in rng else rest for i in range(4)], clef.Treble8vbClef()),
                _staff([lower if i in rng else rest for i in range(4)], clef.BassClef()))
    top, low = ((0, "E4", 4, "up"), (0, "C4", 4, "down")), ((0, "G3", 4, "up"), (0, "C3", 4, "down"))
    s = _score(*staves(range(0, 3), top, low), *staves(range(3, 4), top, low))

    messages = repair_omr(s)

    assert len(s.parts) == 2 and any("two more staves" in m for m in messages)
    split = split_voices(s)
    assert [_sung(split, p, 4) for p in ("Tenor", "Lead", "Baritone", "Bass")] == [
        [(0.0, "E4")], [(0.0, "C4")], [(0.0, "G3")], [(0.0, "C3")]]


def test_a_real_four_staff_score_is_left_alone():
    s = converter.parse(musicxml([bar(C), bar(F)], staves=4), format="musicxml")
    assert repair_omr(s) == [] and len(s.parts) == 4


def _with_octave_line(pitches_by_bar):
    top = _staff([[[(0, p, 4, None)]] for p in pitches_by_bar], clef.Treble8vbClef())
    notes = list(top.recurse().notes)
    top.insert(0, spanner.Ottava(notes, type="8vb", transposing=False))
    return _score(top, _staff([BASS_STAFF] * len(pitches_by_bar), clef.BassClef())), notes


def test_a_bar_moved_by_an_octave_sign_goes_back():
    s, notes = _with_octave_line(["E3"])
    assert "bars 1" in repair_omr(s)[0]
    assert notes[0].nameWithOctave == "E4"
    assert not list(s.recurse().getElementsByClass(spanner.Ottava))


def test_a_long_octave_line_is_removed_without_moving_notes():
    s, notes = _with_octave_line(["E4", "F4"])
    assert repair_omr(s) == []
    assert [n.nameWithOctave for n in notes] == ["E4", "F4"]
    assert not list(s.recurse().getElementsByClass(spanner.Ottava))


# --------------------------------------------------------------------------
# Exporting scores whose bars don't add up
# --------------------------------------------------------------------------

def _overlong_bar(event):
    """Bar 1 has a third voice that runs over; bar 2 has no such voice."""
    lower = [(0, "C4", 4, "down")]
    s = _score(_staff([[UPPER, lower, [event]], [UPPER, lower]], clef.Treble8vbClef()),
               _staff([BASS_STAFF] * 2, clef.BassClef()))
    s.insert(0, metadata.Metadata())
    s.metadata.software = ("Audiveris 5.6.2",)
    return s


@pytest.mark.parametrize("event", [(3, None, 2, None), (3, "A4", 2, "up")])
def test_musicxml_export_survives_an_overlong_bar(event, tmp_path):
    s = _overlong_bar(event)
    out = converter.parse(score_to_musicxml(s, str(tmp_path / "x.musicxml")))
    second = out.parts[0].measure(2)
    assert sorted(n.nameWithOctave for n in second.recurse().notes) == ["C4", "E4", "F4"]


def test_a_tuplet_bracket_without_an_end_is_removed():
    def part(*types):
        notes = "".join(f'<note><voice>1</voice><notations><tuplet type="{t}"/></notations></note>' for t in types)
        return f"<score-partwise><part><measure>{notes}</measure></part></score-partwise>"
    assert _without_open_tuplets(part("start", "stop")) == part("start", "stop")
    assert _without_open_tuplets(part("start", "start", "stop", "stop")).count("<tuplet") == 2


@pytest.mark.skipif(_find_lilypond() is None, reason="LilyPond not installed")
def test_pdf_export_survives_an_overlong_bar(tmp_path):
    path, error = score_to_pdf(_overlong_bar((3, None, 2, None)), str(tmp_path / "x.pdf"))
    assert path and path.exists(), error


def test_every_misread_bar_is_filled_for_engraving():
    short = [[(0, "E4", 3, "up")], [(0, "C4", 5, "down")]]
    s = _score(_staff([[UPPER, [(0, "C4", 4, "down")]], short], clef.Treble8vbClef()),
               _staff([BASS_STAFF] * 2, clef.BassClef()))
    out = _with_full_bars(s)
    assert [v.highestTime for v in out.parts[0].measure(2).voices] == [4, 4]
    assert [v.highestTime for v in s.parts[0].measure(2).voices] == [3, 5]


def _order(bars):
    s = converter.parse(musicxml(bars), format="musicxml")
    messages = drop_stray_endings(s)
    order, problems = play_order(list(s.parts))
    return [i + 1 for i in order], messages, problems


def test_endings_without_a_repeat_are_ignored():
    order, messages, _ = _order([
        bar(C), bar(F, top=ending(2), top_end=ending(2, "stop")), bar(G7), bar(C)])
    assert order == [1, 2, 3, 4]
    assert len(messages) == 1 and "bars 2" in messages[0]


def test_real_endings_are_kept():
    order, messages, _ = _order([
        bar(C), bar(F, left=ending(1), right=ending(1, "stop", repeat=True)),
        bar(G7, left=ending(2), right=ending(2, "stop")), bar(C)])
    assert order == [1, 2, 1, 3, 4] and messages == []


def test_repeat_sign_and_ds_al_coda_to_one_bar_go_back_once():
    order, _, problems = _order([
        bar(C), bar(F, left=FORWARD, top=sign("segno")), bar(C, top_end=words("To Coda")),
        bar(G7, top_end=words("D.S. al Coda"), right=BACKWARD), bar(C, top=sign("coda"))])
    assert order == [1, 2, 3, 4, 2, 3, 5]
    assert any("go back once" in p for p in problems)


def test_repairs_run_only_on_omr_output():
    def parsed(software):
        xml = musicxml([bar(C)]).replace(
            "<part-list>", f"<identification><encoding><software>{software}</software></encoding>"
            "</identification><part-list>")
        return converter.parse(xml, format="musicxml")
    assert is_from_omr(parsed("Audiveris 5.6.2")) and not is_from_omr(parsed("MuseScore 4.4"))


# --------------------------------------------------------------------------
# D.S. and D.C. in the PDF's text
# --------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("in the night\nD.\nS. al\nCoda", "D.S. al Coda"),
    ("D.C. al Fine", "D.C. al Fine"),
    ("Dal Segno", "Dal Segno"),
    ("D minor. So I'll be a fine old coda", ""),
    ("", ""),
])
def test_printed_jump(text, expected, monkeypatch):
    monkeypatch.setattr(pdf_parser.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=text, stderr=""))
    assert pdf_parser.printed_jump(Path("x.pdf")).replace("D. S.", "D.S.") == expected


def test_has_jump():
    def parsed(*bars):
        return converter.parse(musicxml(list(bars)), format="musicxml")
    assert has_jump(parsed(bar(C, top=sign("segno")), bar(F, top_end=words("D.S. al Fine"))))
    assert not has_jump(parsed(bar(C), bar(F, right=BACKWARD)))


# --------------------------------------------------------------------------
# Setting up Audiveris
# --------------------------------------------------------------------------

@pytest.fixture
def bare_machine(tmp_path, monkeypatch):
    """No Audiveris anywhere, and a download that is a small file."""
    package = tmp_path / "package.deb"
    package.write_bytes(b"package")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(omr_install.shutil, "which",
                        lambda name: "/usr/bin/dpkg-deb" if name == "dpkg-deb" else None)
    monkeypatch.setattr(omr_install.platform, "system", lambda: "Linux")
    monkeypatch.setattr(omr_install.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(omr_install, "_URL", package.as_uri())
    monkeypatch.setattr(omr_install, "_SHA256", hashlib.sha256(b"package").hexdigest())
    unpacked = []

    def unpack(cmd, **kwargs):
        unpacked.append(cmd)
        launcher = Path(cmd[-1]) / omr_install._LAUNCHER
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    monkeypatch.setattr(omr_install.subprocess, "run", unpack)
    return unpacked


def test_audiveris_is_set_up_once(bare_machine):
    assert omr_install.find_audiveris() is None
    path = omr_install.install_audiveris()
    assert Path(path).exists() and omr_install.find_audiveris() == path
    assert omr_install.install_audiveris() == path
    assert len(bare_machine) == 1


def test_a_changed_download_is_never_unpacked(bare_machine, monkeypatch):
    monkeypatch.setattr(omr_install, "_SHA256", "0" * 64)
    with pytest.raises(RuntimeError, match="checksum"):
        omr_install.install_audiveris()
    assert bare_machine == [] and omr_install.find_audiveris() is None


def test_no_setup_on_other_machines(bare_machine, monkeypatch):
    monkeypatch.setattr(omr_install.platform, "system", lambda: "Darwin")
    with pytest.raises(RuntimeError, match="Debian or Ubuntu"):
        omr_install.install_audiveris()
