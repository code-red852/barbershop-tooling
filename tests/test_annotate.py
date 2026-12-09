import shutil

import pytest
from music21 import clef, harmony, key, stream, tie

from src.annotate import annotate_score, lilypond_chord_track, study_engraving
from src.chord_analysis import CHORD_TYPES, HarmonyAnalysis, HarmonySlice, analyze_harmony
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


def voice_labels(staff, voice_id):
    """Map note offset -> (lyric number, text) of the label line in one voice."""
    out = {}
    for m in staff.getElementsByClass(stream.Measure):
        for v in m.voices:
            if str(v.id) != voice_id:
                continue
            for n in v.notes:
                if n.lyrics:
                    top = max(n.lyrics, key=lambda lyr: lyr.number)
                    out[float(m.offset + n.offset)] = (top.number, top.text)
    return out


def test_study_score_keeps_the_two_staff_layout(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "Lead", score.metadata))
    assert [p.partName for p in out.parts] == ["Tenor / Lead", "Bari / Bass"]
    clefs = [p.recurse().getElementsByClass(clef.Clef)[0] for p in out.parts]
    assert isinstance(clefs[0], clef.Treble8vbClef) and isinstance(clefs[1], clef.BassClef)
    first = out.parts[0].getElementsByClass(stream.Measure)[0]
    upper, lower = sorted(first.voices, key=lambda v: str(v.id))
    assert [n.nameWithOctave for n in upper.notes] == ["C4", "C#4"]   # Tenor, stems up
    assert [n.nameWithOctave for n in lower.notes] == ["G3"]          # Lead, stems down
    assert {n.stemDirection for n in upper.notes} == {"up"}
    assert {n.stemDirection for n in lower.notes} == {"down"}


def test_labels_only_on_the_chosen_part(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "Lead", score.metadata))
    top, bottom = out.parts
    lead = voice_labels(top, "2")
    assert lead[0.0] == (2, "5→7")       # original lyric stays on line 1
    assert lead[9.0] == (2, "p")
    assert all(num == 2 for num, _ in lead.values())
    assert voice_labels(top, "1") == {}
    assert all(not n.lyrics for n in bottom.recurse().notes)


def test_original_lyrics_are_kept(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "Lead", score.metadata))
    first_lead = next(n for m in out.parts[0].getElementsByClass(stream.Measure)
                      for v in m.voices if str(v.id) == "2" for n in v.notes)
    assert [(lyr.number, lyr.text) for lyr in first_lead.lyrics] == [(1, "Oh"), (2, "5→7")]


def test_all_parts_labeled_on_separate_lines(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "All", score.metadata))
    for staff in out.parts:
        voices = sorted({str(v.id) for v in staff.recurse().getElementsByClass(stream.Voice)})
        upper, lower = (voice_labels(staff, vid) for vid in voices)
        assert upper and lower
        assert {n for n, _ in upper.values()} != {n for n, _ in lower.values()}


def test_study_engraving_puts_upper_part_labels_above(demo):
    _, split, analysis = demo
    assert study_engraving(split, analysis, "Tenor")["lyrics_above"] == {2}
    assert study_engraving(split, analysis, "Lead")["lyrics_above"] == set()
    assert study_engraving(split, analysis, "All")["lyrics_above"] == {2}


def test_chord_symbols_above_the_top_staff(demo):
    score, split, analysis = demo
    out = roundtrip_score(annotate_score(split, analysis, "Bass", score.metadata))
    symbols = [(float(cs.getOffsetInHierarchy(out.parts[0])), cs.figure)
               for cs in out.parts[0].recurse().getElementsByClass(harmony.ChordSymbol)]
    assert symbols == [(0.0, "C"), (2.0, "A7"), (4.0, "D7"), (6.0, "G7"),
                       (8.0, "C"), (12.0, "Fm6"), (14.0, "C")]
    assert not out.parts[1].recurse().getElementsByClass(harmony.ChordSymbol)


@pytest.mark.skipif(not (shutil.which("lilypond") and shutil.which("musicxml2ly")),
                    reason="LilyPond not installed")
def test_annotated_score_renders_to_pdf(demo, tmp_path):
    score, split, analysis = demo
    pdf, error = score_to_pdf(annotate_score(split, analysis, "Tenor", score.metadata),
                              tmp_path / "demo.pdf", **study_engraving(split, analysis, "Tenor"))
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


def _slice(offset, duration, root, type_name):
    from music21 import pitch
    ct = next((t for t in CHORD_TYPES if t.name == type_name), None) if type_name else None
    return HarmonySlice(offset, duration, 1, 1.0, pitch.Pitch(root) if root else None, ct,
                        "high", "", "analysis", {}, {})


def test_chord_track_places_chords_at_exact_times_without_touching_notes():
    """musicxml2ly pins chord symbols to the next note, so the PDF gets its own
    chord track: chords may change under held notes or at tuplet offsets."""
    slices = [
        _slice(0.0, 1.0, None, None),                  # pickup: nothing printed
        _slice(1.0, 2.0, "G", "major"),
        _slice(3.0, 2 / 3, "D", "barbershop 7th"),     # changes under a held note
        _slice(3 + 2 / 3, 1 / 3, "B-", "half-diminished 7th"),
        _slice(4.0, 4.0, None, None),                  # N.C.
    ]
    track = lilypond_chord_track(HarmonyAnalysis(slices, {}))
    assert track.startswith("\\new ChordNames \\with {") and "\\chordmode {" in track
    body = track.split("\\chordmode {", 1)[1].split()
    assert body[:5] == ["s1*1/4", "g1*1/2", "d1*1/6:7", "bes1*1/12:m7.5-", "r1"]


def test_chord_track_writes_text_only_names_in_chord_font():
    slices = [_slice(0.0, 4.0, "E-", "add9"), _slice(4.0, 4.0, "C", "open 5th"),
              _slice(8.0, 4.0, "F#", None)]
    track = lilypond_chord_track(HarmonyAnalysis(slices, {}))
    assert track.count("\\override ChordName.text") == 3
    assert '"E" \\fontsize #-2 \\raise #0.6 \\flat "add9"' in track
    assert '"C" "5"' in track
    assert '\\sharp "?"' in track and "??" not in track


def test_unrecognized_chord_has_a_single_question_mark(demo):
    from music21 import expressions
    from tests.helpers import homophonic
    score = build_score(homophonic([("D4", "A3", "C4", "B-2", 4)]))  # Bb C D A: no template
    split = split_voices(score)
    out = annotate_score(split, analyze_harmony(split, key.Key("F")), "Lead")
    texts = [t.content for t in out.parts[0].recurse().getElementsByClass(expressions.TextExpression)]
    assert len(texts) == 1 and texts[0].endswith("?") and not texts[0].endswith("??")


def test_clean_markings_drops_omr_junk_but_keeps_fermatas_breaths_and_ties():
    from music21 import articulations, dynamics, expressions, note
    from src.voices import VoiceSplit
    parts = {}
    for name, pitch_name in (("Tenor", "E4"), ("Lead", "C4"), ("Baritone", "G3"), ("Bass", "C3")):
        p = stream.Part(id=name)
        m = stream.Measure(number=1)
        m.insert(0, dynamics.Dynamic("p"))
        a = note.Note(pitch_name, quarterLength=2)
        a.articulations = [articulations.Staccato(), articulations.BreathMark()]
        a.expressions = [expressions.Trill(), expressions.Fermata()]
        a.tie = tie.Tie("start")
        b = note.Note(pitch_name, quarterLength=2)
        b.tie = tie.Tie("stop")
        m.append([a, b])
        p.append(m)
        parts[name] = p
    split = VoiceSplit(parts, "4-staff")
    analysis = analyze_harmony(split)
    for clean in (True, False):
        out = annotate_score(split, analysis, "Lead", clean_markings=clean)
        notes = list(out.recurse().notes)
        has_dyn = bool(out.recurse().getElementsByClass(dynamics.Dynamic))
        arts = {type(a).__name__ for n in notes for a in n.articulations}
        exprs = {type(e).__name__ for n in notes for e in n.expressions}
        ties = {n.tie.type for n in notes if n.tie}
        if clean:
            assert not has_dyn and arts == {"BreathMark"} and exprs == {"Fermata"}
        else:
            assert has_dyn and "Staccato" in arts and "Trill" in exprs
        assert ties == {"start", "stop"}


def test_study_layout_moves_labels_and_drops_verse_numbers():
    from src.score_processor import _study_layout
    ly = "\n".join([
        "\\score {",
        "    <<",
        "        \\new Staff",
        "        <<",
        '            \\context Voice = "PAVoiceOne" {  \\voiceOne \\PAVoiceOne }',
        '            \\new Lyrics \\lyricsto "PAVoiceOne" { \\set stanza = "1." \\PAVoiceOneLyricsTwo }',
        '            \\context Voice = "PAVoiceTwo" {  \\voiceTwo \\PAVoiceTwo }',
        '            \\new Lyrics \\lyricsto "PAVoiceTwo" { \\set stanza = "1." \\PAVoiceTwoLyricsOne }',
        "        >>",
        "    >>",
        "}",
    ])
    out = _study_layout(ly, "\\new ChordNames \\chordmode { c1 }\n", {2})
    assert '\\new Staff = "studyStaff1"' in out
    assert 'alignAboveContext = "studyStaff1" } \\lyricsto "PAVoiceOne"' in out
    assert 'alignAboveContext' not in out.split("PAVoiceTwo")[1].split("\n")[0]
    assert "stanza" not in out
    assert out.index("ChordNames") < out.index("new Staff")


def test_no_placeholder_composer_in_study_score(demo):
    from music21 import metadata
    _, split, analysis = demo
    out = annotate_score(split, analysis, "Lead", metadata.Metadata())
    assert "Music21" not in out.write("musicxml").read_text()


def test_rare_chord_types_are_chord_symbols_in_musicxml(demo):
    from tests.helpers import homophonic
    score = build_score(homophonic([("E4", "D4", "G3", "C3", 4)]))  # C add9
    split = split_voices(score)
    out = annotate_score(split, analyze_harmony(split, key.Key("C")), "Lead")
    symbols = list(out.parts[0].recurse().getElementsByClass(harmony.ChordSymbol))
    assert len(symbols) == 1
    assert sorted(p.name for p in symbols[0].pitches) == ["C", "D", "E", "G"]


def test_repeated_omr_key_and_time_signatures_are_dropped():
    from music21 import meter, note
    from src.annotate import _combine
    def part(pitch):
        p = stream.Part()
        for i in range(3):
            m = stream.Measure(number=i + 1)
            m.insert(0, key.KeySignature(1))  # OMR repeats it every system
            m.insert(0, meter.TimeSignature("4/4"))
            if i == 2:
                m.insert(0, key.KeySignature(2))  # a real change
            m.append(note.Note(pitch, quarterLength=4))
            p.append(m)
        return p
    staff = _combine(part("D4"), part("B3"), "Tenor / Lead", clef.Treble8vbClef())
    keys = [(k.measureNumber, k.sharps) for k in staff.recurse().getElementsByClass(key.KeySignature)]
    times = [t.measureNumber for t in staff.recurse().getElementsByClass(meter.TimeSignature)]
    assert keys == [(1, 1), (3, 2)]
    assert times == [1]


def test_overfull_omr_bar_is_engraved_at_its_time_signature_length():
    """OMR read bar 1 as 4¼ beats (a stray 16th rest in one part).

    The printed bars must stay 4 beats, and the chord names after it must
    move back with the notes instead of drifting a 16th per bad bar.
    """
    from music21 import meter, note
    from src.voices import VoiceSplit
    pitches = {"Tenor": ("E4", "F4"), "Lead": ("C4", "D4"),
               "Baritone": ("G3", "A3"), "Bass": ("C3", "D3")}
    parts = {}
    for name, (p1, p2) in pitches.items():
        part = stream.Part()
        m1 = stream.Measure(number=1)
        m1.insert(0, meter.TimeSignature("4/4"))
        m1.append(note.Note(p1, quarterLength=4))
        if name == "Tenor":
            m1.append(note.Rest(quarterLength=0.25))
        m2 = stream.Measure(number=2)
        m2.append(note.Note(p2, quarterLength=4))
        part.insert(0, m1)
        part.insert(4.25, m2)  # the OMR timeline: bar 2 starts late
        parts[name] = part
    split = VoiceSplit(parts=parts, layout="4-staff")
    analysis = analyze_harmony(split, key.Key("C"))
    assert [s.offset for s in analysis.changes()] == [0.0, 4.25]

    score = annotate_score(split, analysis, "Lead")
    top = score.parts[0]
    bars = list(top.getElementsByClass(stream.Measure))
    assert [float(m.offset) for m in bars] == [0.0, 4.0]
    assert [float(m.duration.quarterLength) for m in bars] == [4.0, 4.0]
    symbols = [(h.getContextByClass(stream.Measure).number, float(h.offset))
               for h in top.recurse().getElementsByClass(harmony.ChordSymbol)]
    assert symbols == [(1, 0.0), (2, 0.0)]

    track = study_engraving(split, analysis, "Lead")["chord_track"]
    body = track.split("\\chordmode {")[1].split()
    assert body[:2] == ["c1", "d1:m"]  # not c1*17/16
