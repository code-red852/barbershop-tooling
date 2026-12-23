"""Scores with the notation real arrangements use, through the whole pipeline."""

import re
import shutil
import wave

import mido
import numpy as np
import pytest

from src import score_processor
from src.annotate import annotate_score, study_engraving
from src.audio_generator import midi_to_wav_sine
from src.chord_analysis import analyze_harmony
from src.playback import play_order
from src.score_processor import (ScoreError, generate_learning_tracks, get_key_signature,
                                 load_score, score_to_pdf, semitones_to_key, transpose_score,
                                 transpose_to_key)
from src.voices import split_voices
from tests.helpers import build_score, demo_progression
from tests.scores import (BACKWARD, C, F, FORWARD, G7, bar, ending, musicxml, sign, symbol, words)

needs_lilypond = pytest.mark.skipif(not shutil.which("lilypond"), reason="LilyPond not installed")


@pytest.fixture
def load(tmp_path):
    def _load(*args, **kwargs):
        path = tmp_path / "score.musicxml"
        path.write_text(musicxml(*args, **kwargs), encoding="utf-8")
        return load_score(str(path))
    return _load


def names(part):
    return [n.nameWithOctave for n in part.flatten().notes]


def analyze(score, **kwargs):
    split = split_voices(score)
    return split, analyze_harmony(split, get_key_signature(score), **kwargs)


def onsets(path):
    """Note starts in quarters, per part."""
    mid, out = mido.MidiFile(str(path)), []
    for track in mid.tracks:
        now, starts = 0, []
        for m in track:
            now += m.time
            if m.type == "note_on" and m.velocity:
                starts.append(now / mid.ticks_per_beat)
        if starts:
            out.append(starts)
    return out


# --- Which line is whose ---------------------------------------------------

def test_lead_pickup_stays_with_the_lead(load):
    score = load([{"T": [(None, 1)], "L": [("G3", 1)], "B": [(None, 1)], "S": [(None, 1)]},
                  bar(C), bar(F)])
    parts = split_voices(score).parts
    assert names(parts["Lead"]) == ["G3", "G3", "A3"]
    assert names(parts["Tenor"]) == ["C4", "C4"]


def test_bass_solo_stays_with_the_bass(load):
    run = [("C3", 1), ("D3", 1), ("E3", 1), ("F3", 1)]
    score = load([bar(C), {"T": [(None, 4)], "L": [(None, 4)], "B": [(None, 4)], "S": run}])
    parts = split_voices(score).parts
    assert names(parts["Bass"]) == ["C3", "C3", "D3", "E3", "F3"]
    assert names(parts["Baritone"]) == ["E3"]


@pytest.mark.parametrize("beats", [2, 4])  # with stems, and whole notes without
def test_crossed_voices_keep_their_parts(load, beats):
    score = load([bar(C), bar("C4 E4 G2 C3", beats), bar(F)])
    parts = split_voices(score).parts
    assert names(parts["Tenor"])[1] == "C4" and names(parts["Lead"])[1] == "E4"
    assert names(parts["Baritone"])[1] == "G2" and names(parts["Bass"])[1] == "C3"


# --- Which staves are the quartet ------------------------------------------

@pytest.mark.parametrize("staves", [2, 4])
def test_solo_staff_above_the_quartet_is_left_out(load, staves):
    split = split_voices(load([bar(C), bar(F)], staves=staves, extra_first="Solo"))
    assert split.layout == f"{staves}-staff"
    assert [names(p)[0] for p in split.parts.values()] == C.split()
    assert any("Solo" in w for w in split.warnings)


def test_unnamed_staff_gets_the_missing_part(load):
    split = split_voices(load([bar("G3 C4 E3 C3")], staves=4, names=["Melodie", "Tenor", "Bari", "Bass"]))
    assert names(split.parts["Lead"]) == ["G3"]
    assert names(split.parts["Tenor"]) == ["C4"]


# --- Repeats and jumps -----------------------------------------------------

ROADMAPS = {
    "repeat": ([bar(C), bar(F, left=FORWARD), bar(G7, right=BACKWARD), bar(C)], [0, 1, 2, 1, 2, 3]),
    "repeat from the top": ([bar(C), bar(F, right=BACKWARD), bar(C)], [0, 1, 0, 1, 2]),
    "endings": ([bar(C, left=FORWARD), bar(F), bar(G7, left=ending(1), right=ending(1, "stop", True)),
                 bar(C, left=ending(2), right=ending(2, "discontinue")), bar(C)],
                [0, 1, 2, 0, 1, 3, 4]),
    "ds al coda": ([bar(C), bar(F, top=sign("segno")), bar(G7, top_end=sign("coda")),
                    bar(C, top_end=words("D.S. al Coda")), bar(F, top=sign("coda")), bar(C)],
                   [0, 1, 2, 3, 1, 2, 4, 5]),
    "coda sign at the start of a bar": (
        [bar(C), bar(F, top=sign("segno")), bar(G7, top=sign("coda")),
         bar(C, top_end=words("D.S. al Coda")), bar(F, top=sign("coda"))], [0, 1, 2, 3, 1, 4]),
    "dc al fine": ([bar(C), bar(F, top_end=words("Fine")), bar(G7, top_end=words("D.C. al Fine"))],
                   [0, 1, 2, 0, 1]),
    "dc after endings": (
        [bar(C), bar(F, left=ending(1), right=ending(1, "stop", True)),
         bar(G7, left=ending(2), right=ending(2, "stop"), top_end=words("Fine")),
         bar(C, top_end=words("D.C. al Fine"))], [0, 1, 0, 2, 3, 0, 2]),
}


@pytest.mark.parametrize("name", ROADMAPS)
def test_every_track_follows_the_same_roadmap(load, name):
    bars, expected = ROADMAPS[name]
    score = load(bars)
    assert play_order(list(score.parts)) == (expected, [])
    tracks = generate_learning_tracks(score)
    assert set(tracks) == {"Tenor", "Lead", "Baritone", "Bass", "Full Mix"}
    for path in tracks.values():
        assert onsets(path) == [[4.0 * i for i in range(len(expected))]] * 4


def test_jump_without_a_target_is_reported_not_guessed(load):
    order, problems = play_order(list(load([bar(C), bar(F, top_end=words("D.S. al Coda"))]).parts))
    assert order == [0, 1]
    assert "segno" in problems[0]


# --- Bars split in two -----------------------------------------------------

def test_split_bar_keeps_its_own_notes_in_the_study_score(load):
    score = load([bar(C), bar(F, 2, number="2"), bar(G7, 2, number="X1"), bar(C, number="3")])
    split, analysis = analyze(score)
    study = annotate_score(split, analysis, "Lead")
    lower = [[n.nameWithOctave for v in m.voices for n in v.notes]
             for m in study.parts[0].getElementsByClass("Measure")]
    assert lower == [["C4", "G3"], ["C4", "A3"], ["D4", "F3"], ["C4", "G3"]]


@needs_lilypond
def test_engraving_keeps_split_bars_and_repeats_in_step(load, tmp_path, monkeypatch):
    score = load([bar(C), bar(F, 2, number="2", right=BACKWARD), bar(G7, 2, number="X1"),
                  bar(C, left=ending(1), right=ending(1, "stop", True)),
                  bar(C, left=ending(2), right=ending(2, "stop"))])
    seen = []
    real = score_processor._with_room_for_names
    monkeypatch.setattr(score_processor, "_with_room_for_names",
                        lambda ly, short: seen.append(ly) or real(ly, short))
    split, analysis = analyze(score)
    for study in (False, True):
        kwargs = study_engraving(split, analysis, "Lead") if study else {}
        target = annotate_score(split, analysis, "Lead") if study else score
        path, error = score_to_pdf(target, str(tmp_path / "out.pdf"), **kwargs)
        assert path, error
    for ly in seen:
        assert not re.search(r"\bs2\b", ly)     # no padding after the half bars
        assert '\\bar "|"' not in ly            # nothing printed over the repeat dots
        assert "\\alternative" in ly


# --- Transposing -----------------------------------------------------------

@pytest.mark.parametrize("target, semitones", [("Bb", -2), ("B", -1), ("Db", 1), ("G", -5), ("F#", 6)])
def test_key_is_reached_the_short_way(target, semitones):
    score = build_score(demo_progression())
    assert semitones_to_key(score, target) == semitones
    moved = transpose_to_key(score, target)
    assert moved.pitches[0].ps - score.pitches[0].ps == semitones
    assert get_key_signature(moved).tonic.name == target.replace("b", "-")


@pytest.mark.parametrize("sharps", range(-6, 7))
def test_transposing_never_writes_an_impossible_key(sharps):
    score = build_score(demo_progression(), key_sharps=sharps)
    for semitones in range(-12, 13):
        moved = transpose_score(score, semitones)
        assert abs(get_key_signature(moved).sharps) <= 6
        assert moved.pitches[0].ps - score.pitches[0].ps == semitones
        assert all(abs(p.alter) <= 1 for p in moved.pitches)


def test_transposing_keeps_the_spelling():
    moved = transpose_score(build_score(demo_progression()), 2)
    assert "D#4" in [p.nameWithOctave for p in moved.pitches]  # C#, the 3rd of A7; not Eb
    assert "E-4" not in [p.nameWithOctave for p in moved.pitches]


def test_half_step_lift_is_spelled_sensibly_in_every_key(load):
    # C then Db, down to Ab: the same interval makes the second key Bbb (9 flats).
    score = load([bar(C), bar("Db4 Ab3 F3 Db3", key=-5)])
    for semitones in range(-6, 7):
        moved = transpose_score(score, semitones)
        assert all(abs(k.sharps) <= 6 for k in moved.recurse().getElementsByClass("KeySignature"))
        assert all(abs(p.alter) <= 1 for p in moved.pitches)
        assert [p.ps for p in moved.pitches] == [p.ps + semitones for p in score.pitches]
        labels = analyze(moved)[1].labels
        assert labels == analyze(score)[1].labels


def test_labels_do_not_change_when_transposed():
    # A tie between Am/C and C6-like readings used to fall to the lower pitch class.
    score = build_score(demo_progression())
    _, before = analyze(score)
    for semitones in range(-6, 7):
        _, after = analyze(transpose_score(score, semitones))
        assert after.labels == before.labels


# --- Chord symbols in the score --------------------------------------------

def test_one_written_symbol_does_not_rename_the_rest(load):
    _, analysis = analyze(load([bar(C, top=symbol("C", "major")), bar(F), bar(G7), bar(C)]))
    assert [s.symbol for s in analysis.changes()] == ["C", "F", "G7", "C"]
    assert analysis.changes()[0].source == "score symbol"


def test_written_symbol_rules_its_bar_and_holds_while_it_fits(load):
    _, analysis = analyze(load([bar(C, top=symbol("A", "minor-seventh")), bar(C), bar(F)]))
    assert [s.symbol for s in analysis.slices] == ["Am7", "Am7", "F"]


def test_unlisted_chord_type_keeps_the_arrangers_name(load):
    split, analysis = analyze(load([bar(C, top=symbol("C", "major-ninth", "maj9"))]))
    assert analysis.slices[0].symbol == "Cmaj9"
    assert '"maj9"' in study_engraving(split, analysis, "Lead")["chord_track"]


def test_chord_symbols_are_not_heard(load):
    tracks = generate_learning_tracks(load([bar(C, top=symbol("C", "major")), bar(F)]))
    assert onsets(tracks["Full Mix"]) == [[0, 4]] * 4


# --- Audio -----------------------------------------------------------------

def test_parts_have_separate_channels(load):
    mid = mido.MidiFile(str(generate_learning_tracks(load([bar(C)]))["Lead"]))
    used = [{m.channel for m in t if m.type == "note_on"} for t in mid.tracks]
    assert sorted(c for s in used for c in s) == [0, 1, 2, 3]


def test_fallback_synth_keeps_the_featured_part_in_front(tmp_path):
    def level(velocity):
        mid = mido.MidiFile()
        mid.tracks.append(mido.MidiTrack([
            mido.Message("note_on", note=60, velocity=velocity, time=0),
            mido.Message("note_off", note=60, time=960)]))
        mid.save(str(tmp_path / f"{velocity}.mid"))
        with wave.open(str(midi_to_wav_sine(str(tmp_path / f"{velocity}.mid")))) as w:
            return np.abs(np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)).max()
    assert level(100) > 2 * level(40)


# --- Files that can't be used ----------------------------------------------

@pytest.mark.parametrize("name, data, reason", [
    ("a.musicxml", b"", "empty"),
    ("a.musicxml", b"hello", "isn't MusicXML"),
    ("a.xml", b"<html></html>", "<html>"),
    ("a.mxl", b"not a zip", "compressed"),
    ("a.xml", b"%PDF-1.7", "PDF"),
    ("a.musicxml", b"MThd\x00\x00", "MIDI"),
    ("a.musicxml", musicxml([bar(C)]).encode()[:500], "damaged or incomplete"),
    ("a.musicxml", musicxml([{v: [(None, 4)] for v in "TLBS"}]).encode(), "no notes"),
    ("a.musicxml", b'<score-partwise version="4.0"><part-list/></score-partwise>', "no notes"),
])
def test_unusable_files_say_what_is_wrong(tmp_path, name, data, reason):
    path = tmp_path / name
    path.write_bytes(data)
    with pytest.raises(ScoreError, match=re.escape(reason)):
        load_score(str(path))
