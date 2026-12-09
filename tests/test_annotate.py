import shutil

import pytest
from music21 import harmony, key

from src.annotate import annotate_score
from src.chord_analysis import analyze_harmony
from src.score_processor import score_to_pdf
from src.voices import split_voices
from tests.helpers import DEMO_LYRICS, build_score, demo_progression, roundtrip_score


@pytest.fixture(scope="module")
def demo():
    score = build_score(demo_progression(), lyrics=DEMO_LYRICS, bpm=76)
    split = split_voices(score)
    analysis = analyze_harmony(split, key.Key("C"))
    return score, split, analysis


def label_line(part):
    """Map note offset -> label lyric (the highest-numbered lyric line)."""
    out = {}
    for n in part.flatten().notes:
        if isinstance(n, harmony.Harmony) or not n.lyrics:
            continue
        top = max(n.lyrics, key=lambda lyr: lyr.number)
        out[float(n.offset)] = (top.number, top.text)
    return out


def test_demo_analysis(demo):
    _, _, analysis = demo
    assert [s.symbol for s in analysis.changes()] == ["C", "A7", "D7", "G7", "C", "Fm6", "C"]
    assert analysis.labels["Lead"][0.0] == "5→7"
    assert analysis.labels["Lead"][9.0] == "p"
    assert analysis.flagged() == []


def test_labels_only_on_the_chosen_part(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "Lead", score.metadata))
    parts = {p.partName: p for p in out.parts}
    assert list(parts) == ["Tenor", "Lead", "Baritone", "Bass"]

    lead = label_line(parts["Lead"])
    assert lead[0.0] == (2, "5→7")       # original lyric stays on line 1
    assert lead[9.0] == (2, "p")
    assert all(num == 2 for num, _ in lead.values())

    for name in ("Tenor", "Baritone", "Bass"):
        assert label_line(parts[name]) == {}


def test_original_lyrics_are_kept(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "Lead", score.metadata))
    lead = next(p for p in out.parts if p.partName == "Lead")
    first = lead.flatten().notes[0]
    assert [(lyr.number, lyr.text) for lyr in first.lyrics] == [(1, "Oh"), (2, "5→7")]


def test_all_parts_labeled(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "All", score.metadata))
    for p in out.parts:
        assert label_line(p), p.partName


def test_chord_symbols_above_the_top_staff(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "Bass", score.metadata))
    symbols = [(float(cs.getOffsetInHierarchy(out.parts[0])), cs.figure)
               for cs in out.parts[0].recurse().getElementsByClass(harmony.ChordSymbol)]
    assert symbols == [(0.0, "C"), (2.0, "A7"), (4.0, "D7"), (6.0, "G7"),
                       (8.0, "C"), (12.0, "Fm6"), (14.0, "C")]
    for p in out.parts[1:]:
        assert not p.recurse().getElementsByClass(harmony.ChordSymbol)


@pytest.mark.skipif(not (shutil.which("lilypond") and shutil.which("musicxml2ly")),
                    reason="LilyPond not installed")
def test_annotated_score_renders_to_pdf(demo, tmp_path):
    score, split, analysis = demo
    pdf, error = score_to_pdf(annotate_score(split, analysis, "Lead", score.metadata),
                              tmp_path / "demo.pdf")
    assert pdf is not None, error
    assert pdf.read_bytes().startswith(b"%PDF")


def test_musicxml2ly_triads_are_not_printed_as_power_chords():
    from src.score_processor import _fix_chord_names
    ly = "melody = { c4:5 }\nchords = \\chordmode {\n | % 1\n c4:5 a4:m5 g2:7 f2.:5 d4:m7.5- }\n"
    fixed = _fix_chord_names(ly)
    assert "c4 a4:m g2:7 f2. d4:m7.5- }" in fixed
    assert "melody = { c4:5 }" in fixed  # only chordmode blocks are touched


def test_musicxml2ly_dim_and_aug_triads_get_their_symbols():
    from src.score_processor import _fix_chord_names
    ly = "chords = \\chordmode {\n c4:dim5 c4:aug5 c4:dim7 c4:7.5+ }\n"
    # :dim5 / :aug5 would print as "C♭5" / "C♯5"; :dim / :aug print "C°" / "C+".
    assert "c4:dim c4:aug c4:dim7 c4:7.5+ }" in _fix_chord_names(ly)


def test_chord_changes_under_a_held_note_are_split_for_engraving():
    """musicxml2ly pins a chord symbol to the next note in its staff, so a chord
    that changes while the top voice holds (or rests) must get a note start."""
    from music21 import harmony, note, stream
    from src.score_processor import _align_harmony_to_onsets

    m = stream.Measure(number=1)
    m.insert(0, note.Note("D4", quarterLength=4))
    m.insert(0, harmony.ChordSymbol("G"))
    m.insert(2, harmony.ChordSymbol("D7"))
    m2 = stream.Measure(number=2)
    m2.insert(0, note.Rest(quarterLength=4))
    m2.insert(1, harmony.ChordSymbol("C"))
    p = stream.Part([m, m2])
    score = stream.Score([p])

    out = _align_harmony_to_onsets(score)
    bar1 = [(float(n.offset), n.quarterLength, n.tie.type if n.tie else None)
            for n in out.parts[0].measure(1).notesAndRests if not isinstance(n, harmony.Harmony)]
    assert bar1 == [(0.0, 2.0, "start"), (2.0, 2.0, "stop")]
    bar2 = [float(n.offset) for n in out.parts[0].measure(2).notesAndRests
            if not isinstance(n, harmony.Harmony)]
    assert bar2 == [0.0, 1.0]
    # The original (used for the MusicXML download) is untouched.
    assert len([n for n in score.parts[0].measure(1).notes if not isinstance(n, harmony.Harmony)]) == 1


def test_no_placeholder_composer_in_study_score(demo):
    from music21 import metadata
    _, split, analysis = demo
    out = annotate_score(split, analysis, "Lead", metadata.Metadata())
    assert "Music21" not in out.write("musicxml").read_text()


def test_rare_chord_types_written_as_text(demo):
    from music21 import expressions
    from tests.helpers import homophonic
    score = build_score(homophonic([("E4", "D4", "G3", "C3", 4)]))  # C add9
    split = split_voices(score)
    out = annotate_score(split, analyze_harmony(split, key.Key("C")), "Lead")
    texts = [t.content for t in out.parts[0].recurse().getElementsByClass(expressions.TextExpression)]
    assert texts == ["Cadd9"]
    assert not out.parts[0].recurse().getElementsByClass(harmony.ChordSymbol)
