from music21 import chord, clef, converter, key, meter, note, stream, tempo

from src.score_processor import generate_learning_tracks, identify_parts
from src.voices import split_voices
from tests.helpers import build_score, homophonic, roundtrip_score

ROWS = [
    ("G4", "E4", "B-3", "C3", 2),
    ("A4", "F4", "C4", "F2", 2),
]


def pitches(part):
    return [n.nameWithOctave for n in part.recurse().notes]


def test_two_staff_score_splits_into_four_parts():
    split = split_voices(build_score(homophonic(ROWS)))
    assert split.layout == "2-staff"
    assert list(split.parts) == ["Tenor", "Lead", "Baritone", "Bass"]
    assert pitches(split.parts["Tenor"]) == ["G4", "A4"]
    assert pitches(split.parts["Lead"]) == ["E4", "F4"]
    assert pitches(split.parts["Baritone"]) == ["B-3", "C4"]
    assert pitches(split.parts["Bass"]) == ["C3", "F2"]
    assert split.warnings == []


def test_four_staff_named_parts_keep_the_tenor():
    # Regression: the old alias table mapped "tenor" to Baritone and lost the Tenor part.
    split = split_voices(build_score(homophonic(ROWS), layout_kind="4-staff"))
    assert split.layout == "4-staff"
    assert pitches(split.parts["Tenor"]) == ["G4", "A4"]
    assert pitches(split.parts["Baritone"]) == ["B-3", "C4"]


def test_four_staff_unrecognized_names_use_staff_order():
    names = {"Tenor": "Voice 1", "Lead": "Voice 2", "Baritone": "Voice 3", "Bass": "Voice 4"}
    split = split_voices(build_score(homophonic(ROWS), layout_kind="4-staff", names=names))
    assert pitches(split.parts["Tenor"]) == ["G4", "A4"]
    assert pitches(split.parts["Bass"]) == ["C3", "F2"]


def _single_voice_staff(elements, clf):
    staff = stream.PartStaff()
    m = stream.Measure(number=1)
    m.append([clf, key.KeySignature(0), meter.TimeSignature("4/4")])
    for e in elements:
        m.append(e)
    staff.append(m)
    return staff


def test_merged_chords_and_unison_notes_on_one_staff():
    top = _single_voice_staff(
        [chord.Chord(["E4", "G4"], quarterLength=2), note.Note("C4", quarterLength=2)],
        clef.Treble8vbClef(),
    )
    bottom = _single_voice_staff(
        [chord.Chord(["C3", "C4"], quarterLength=2), chord.Chord(["C3", "G3"], quarterLength=2)],
        clef.BassClef(),
    )
    score = stream.Score()
    score.insert(0, top)
    score.insert(0, bottom)
    split = split_voices(roundtrip_score(score))

    assert pitches(split.parts["Tenor"]) == ["G4", "C4"]
    assert pitches(split.parts["Lead"]) == ["E4", "C4"]  # unison on beat 3
    assert pitches(split.parts["Baritone"]) == ["C4", "G3"]
    assert pitches(split.parts["Bass"]) == ["C3", "C3"]
    assert any("unison" in w and "m. 1" in w for w in split.warnings)


def test_resting_voice_stays_silent():
    lines = homophonic(ROWS)
    lines["Tenor"] = [(None, 2), ("A4", 2)]
    split = split_voices(build_score(lines))
    tenor = split.parts["Tenor"]
    assert pitches(tenor) == ["A4"]
    assert tenor.recurse().notesAndRests[0].isRest
    assert pitches(split.parts["Lead"]) == ["E4", "F4"]


def test_tempo_and_measure_numbers_survive_the_split():
    rows = ROWS * 3  # 3 measures of 4/4
    split = split_voices(build_score(homophonic(rows), bpm=72))
    for part in split.parts.values():
        assert [m.number for m in part.getElementsByClass(stream.Measure)] == [1, 2, 3]
    marks = split.parts["Tenor"].recurse().getElementsByClass(tempo.MetronomeMark)
    assert marks and marks[0].number == 72


def test_identify_parts_and_learning_tracks_on_two_staff_score():
    score = build_score(homophonic(ROWS))
    assert list(identify_parts(score)) == ["Tenor", "Lead", "Baritone", "Bass"]
    tracks = generate_learning_tracks(score)
    assert set(tracks) == {"Tenor", "Lead", "Baritone", "Bass", "Full Mix"}
    for path in tracks.values():
        assert path.exists() and path.stat().st_size > 0
    # The Bass track contains the bass notes at full velocity.
    bass_midi = converter.parse(str(tracks["Bass"]))
    loud = sorted(n.pitch.midi for n in bass_midi.recurse().notes
                  if isinstance(n, note.Note) and n.volume.velocity and n.volume.velocity > 90)
    assert loud == sorted([note.Note("C3").pitch.midi, note.Note("F2").pitch.midi])
