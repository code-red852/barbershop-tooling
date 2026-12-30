"""Checks that catch typical OMR (PDF reading) errors before chords are labeled.

All scores here are tiny synthetic excerpts that reproduce error patterns
seen when Audiveris read real barbershop PDFs: a stray rest at the start of
a bar, bars whose rhythm doesn't add up, a lost clef that mixes up staves,
and text-only pages in the PDF.
"""

import subprocess

import pytest
from music21 import clef, key, meter, note, stream

from src import pdf_parser
from src.chord_analysis import analyze_harmony
from src.voices import split_voices
from tests.helpers import build_score, demo_progression, roundtrip_score

# One bar = (upper voice line, lower voice line); a line is [(pitch|None, ql)].
C_MAJOR = ([("E4", 4)], [("C4", 4)]), ([("G3", 4)], [("C3", 4)])
F_MAJOR = ([("F4", 4)], [("C4", 4)]), ([("A3", 4)], [("F2", 4)])
G7 = ([("F4", 4)], [("B3", 4)]), ([("D3", 4)], [("G2", 4)])


def _staff(bars, clf, start_number=1, clefs=None):
    staff = stream.PartStaff()
    staff.partName = "Voice"  # what Audiveris calls every staff
    for i, (upper, lower) in enumerate(bars):
        m = stream.Measure(number=start_number + i)
        if i == 0:
            m.insert(0, clf)
            m.insert(0, key.KeySignature(0))
            m.insert(0, meter.TimeSignature("4/4"))
        if clefs and i in clefs:
            m.insert(0, clefs[i])
        for vid, line in (("1", upper), ("2", lower)):
            v = stream.Voice(id=vid)
            off = 0.0
            for p, ql in line:
                if p is None:
                    v.insert(off, note.Rest(quarterLength=ql))
                else:
                    v.insert(off, note.Note(p, quarterLength=ql))
                off += ql
            m.insert(0, v)
        staff.append(m)
    return staff


def _score(top_bars, bottom_bars):
    # Not round-tripped through MusicXML: music21's writer pads short bars
    # with rests, which would hide exactly the defects these tests need.
    # (Audiveris's own MusicXML keeps them, and music21 parses them as-is.)
    s = stream.Score()
    s.insert(0, _staff(top_bars, clef.Treble8vbClef()))
    s.insert(0, _staff(bottom_bars, clef.BassClef()))
    return s


def _chords(analysis):
    return [(s.measure, s.beat, s.symbol, s.confidence) for s in analysis.changes()]


def test_stray_leading_rest_is_removed():
    # Bar 2 of the top staff: OMR added a 3/8-beat rest before the notes.
    top = [C_MAJOR[0],
           ([(None, 0.375), ("F4", 2), ("F4", 2)], [(None, 0.375), ("C4", 4)]),
           C_MAJOR[0]]
    bottom = [C_MAJOR[1], F_MAJOR[1], C_MAJOR[1]]
    split = split_voices(_score(top, bottom))

    assert any("stray rest" in w and "m. 2" in w for w in split.warnings)
    assert not split.suspect_measures
    tenor_bar2 = split.parts["Tenor"].measure(2).notesAndRests
    assert [(n.offset, n.nameWithOctave) for n in tenor_bar2 if n.isNote] == [(0.0, "F4"), (2.0, "F4")]
    chords = _chords(analyze_harmony(split))
    assert ("F" in [c[2] for c in chords]) and all(c[3] == "high" for c in chords)
    assert all(c[1] == 1.0 for c in chords)  # every change lands on beat 1


def test_bar_that_does_not_add_up_is_flagged():
    # Bar 2 of the top staff lost a beat (a dot or a note was misread).
    top = [C_MAJOR[0], ([("F4", 3)], [("C4", 3)]), C_MAJOR[0]]
    bottom = [C_MAJOR[1], F_MAJOR[1], C_MAJOR[1]]
    split = split_voices(_score(top, bottom))

    assert 2 in split.suspect_measures
    assert any("don't add up" in w and "m. 2" in w for w in split.warnings)
    analysis = analyze_harmony(split)
    bar2 = [s for s in analysis.slices if s.measure == 2]
    assert bar2 and all(s.confidence == "low" for s in bar2)
    assert all("misread" in s.reason for s in bar2)
    assert {s.measure for s in analysis.flagged()} == {2}
    # Every voice's label in bar 2 (offset 4) carries a "?"; bars 1 and 3 don't.
    for voice in ("Tenor", "Lead", "Baritone", "Bass"):
        labels = analysis.labels[voice]
        assert "?" in labels[4.0], (voice, labels)
        assert "?" not in labels[0.0] and "?" not in labels[max(labels)]


def test_bar_split_in_two_halves_is_not_flagged():
    # A 4/4 bar written as two half-bars (e.g. across a section break).
    half_top = ([("E4", 2)], [("C4", 2)])
    half_bottom = ([("G3", 2)], [("C3", 2)])
    top = [C_MAJOR[0], half_top, half_top, C_MAJOR[0]]
    bottom = [C_MAJOR[1], half_bottom, half_bottom, C_MAJOR[1]]
    split = split_voices(_score(top, bottom))
    assert not split.suspect_measures
    assert not any("add up" in w or "agree" in w for w in split.warnings)


def test_staves_that_disagree_on_bar_length_are_flagged():
    # The first bar can't be judged on its own (could be a pickup), but the
    # other staff shows it should be a full bar.
    top = [([("E4", 3)], [("C4", 3)]), C_MAJOR[0], C_MAJOR[0]]
    bottom = [C_MAJOR[1], C_MAJOR[1], C_MAJOR[1]]
    split = split_voices(_score(top, bottom))
    assert split.suspect_measures == {1}
    assert any("don't agree" in w for w in split.warnings)


def test_clef_switch_warns_about_mixed_up_staves():
    # OMR lost a clef: the bass staff's first bars hold treble-clef music.
    top = [C_MAJOR[0], C_MAJOR[0], C_MAJOR[0], C_MAJOR[0]]
    bottom = [C_MAJOR[0], C_MAJOR[1], C_MAJOR[1], C_MAJOR[1]]
    s = stream.Score()
    s.insert(0, _staff(top, clef.Treble8vbClef()))
    s.insert(0, _staff(bottom, clef.Treble8vbClef(), clefs={1: clef.BassClef()}))
    split = split_voices(roundtrip_score(s))

    warning = next(w for w in split.alerts if "clef" in w)
    assert "Staff 2" in warning and "'Voice'" not in warning  # placeholder name not shown
    assert "m. 1" in warning and "shifted" in warning
    assert 1 in split.suspect_measures


# --------------------------------------------------------------------------
# PDF pages without music
# --------------------------------------------------------------------------

def _fake_audiveris(calls, outdir_files):
    """subprocess.run stand-in: fails while text pages are included."""
    def run(cmd, **kwargs):
        if cmd[0] == "pdftotext":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        calls.append(cmd)
        out = cmd[cmd.index("-output") + 1]
        if "-sheets" not in cmd:
            log = ("INFO [x] Book 560 | 3 sheets in /tmp/x.pdf\n"
                   "INFO [x#3] SheetStub 1194 | Sheet x#3 flagged as invalid.\n"
                   "WARN [x] CLI 956 | Exception occurred java.lang.Exception: Error in export\n")
            return subprocess.CompletedProcess(cmd, 1, stdout=log, stderr="Picked up JAVA_TOOL_OPTIONS: ...")
        from pathlib import Path
        Path(out, "x.mxl").write_text("<score-partwise/>")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    return run


def test_text_pages_are_skipped(tmp_path, monkeypatch):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    calls = []
    monkeypatch.setattr(pdf_parser, "check_audiveris_installed", lambda: True)
    monkeypatch.setattr(pdf_parser.subprocess, "run", _fake_audiveris(calls, None))

    result = pdf_parser.run_omr(str(pdf), str(tmp_path / "out"))

    assert result.skipped_pages == [3]
    assert result.path.name == "x.mxl"
    assert calls[1][calls[1].index("-sheets") + 1] == "1-2"


def test_omr_failure_message_skips_jvm_noise(tmp_path, monkeypatch):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    log = "INFO starting\nWARN [x] CLI | Exception occurred: Error in export\n"
    monkeypatch.setattr(pdf_parser, "check_audiveris_installed", lambda: True)
    monkeypatch.setattr(pdf_parser.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, stdout=log, stderr="Picked up JAVA_TOOL_OPTIONS: -Dfoo"))
    with pytest.raises(RuntimeError) as err:
        pdf_parser.run_omr(str(pdf), str(tmp_path / "out"))
    assert "Error in export" in str(err.value) and "Picked up" not in str(err.value)


def test_sheet_ranges():
    assert pdf_parser._sheet_ranges([1, 2, 3, 5, 7, 8]) == ["1-3", "5", "7-8"]


def _split_system_score():
    """Audiveris output where system 1's two staves came out as two systems.

    Printed: 4 bars on 2 staves (2 per system).  OMR: part 1 has hidden
    rests for 4 bars, then its music; part 2 has the upper staff's 2 bars,
    then the lower staff's 2 bars, then its own music.
    """
    from music21 import layout, meter, note
    def bar(number, pitch=None, new_system=False, clf=None):
        m = stream.Measure(number=number)
        if number == 1:
            m.insert(0, meter.TimeSignature("4/4"))
        if clf is not None:
            m.insert(0, clf)
        if new_system:
            m.insert(0, layout.SystemLayout(isNew=True))
        m.append(note.Note(pitch, quarterLength=4) if pitch else note.Rest(quarterLength=4))
        return m
    top, bottom = stream.Part(), stream.Part()
    for m in [bar(1, clf=clef.Treble8vbClef()), bar(2), bar(3, new_system=True), bar(4),
              bar(5, "E4", new_system=True), bar(6, "E4")]:
        top.append(m)
    for m in [bar(1, "D4", clf=clef.Treble8vbClef()), bar(2, "D4"),
              bar(3, "G3", new_system=True, clf=clef.BassClef()), bar(4, "G3"),
              bar(5, "C3", new_system=True), bar(6, "C3")]:
        bottom.append(m)
    score = stream.Score()
    score.insert(0, top)
    score.insert(0, bottom)
    return score


def test_staves_read_as_separate_systems_are_merged_back():
    from src.omr_repair import merge_split_systems
    score = _split_system_score()
    messages = merge_split_systems(score)
    assert len(messages) == 1 and "bars 1–2" in messages[0]
    top, bottom = score.parts
    def content(part):
        return [(m.number, float(m.offset), [n.nameWithOctave for n in m.recurse().notes])
                for m in part.getElementsByClass(stream.Measure)]
    assert content(top) == [(1, 0.0, ["D4"]), (2, 4.0, ["D4"]), (3, 8.0, ["E4"]), (4, 12.0, ["E4"])]
    assert content(bottom) == [(1, 0.0, ["G3"]), (2, 4.0, ["G3"]), (3, 8.0, ["C3"]), (4, 12.0, ["C3"])]
    first_bass_bar = bottom.getElementsByClass(stream.Measure).first()
    assert first_bass_bar.getElementsByClass(clef.Clef).first().sign == "F"
    split = split_voices(score)
    assert split.alerts == []
    assert [n.nameWithOctave for n in split.parts["Lead"].recurse().notes] == ["D4", "D4", "E4", "E4"]


def test_normal_scores_are_left_alone():
    from src.omr_repair import merge_split_systems
    score = build_score(demo_progression())
    before = [len(p.getElementsByClass(stream.Measure)) for p in score.parts]
    assert merge_split_systems(score) == []
    assert [len(p.getElementsByClass(stream.Measure)) for p in score.parts] == before
