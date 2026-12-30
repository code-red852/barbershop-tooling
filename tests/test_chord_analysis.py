import pytest
from music21 import key

from src.chord_analysis import analyze_harmony
from src.voices import split_voices
from tests.helpers import build_score, homophonic

C_MAJOR = key.Key("C")


def analyze(lines, use_score_symbols=True, **kw):
    split = split_voices(build_score(lines, **kw))
    return analyze_harmony(split, C_MAJOR, use_score_symbols=use_score_symbols)


def one_chord(tenor, lead, bari, bass):
    analysis = analyze(homophonic([(tenor, lead, bari, bass, 4)]))
    assert len(analysis.slices) == 1
    return analysis.slices[0]


def roles(sl):
    return (sl.roles.get("Tenor"), sl.roles.get("Lead"), sl.roles.get("Baritone"), sl.roles.get("Bass"))


@pytest.mark.parametrize("voicing, expected_roles", [
    (("G4", "E4", "B-3", "C3"), ("5", "3", "7", "R")),   # root position
    (("C5", "G4", "B-3", "E3"), ("R", "5", "7", "3")),   # 1st inversion
    (("C5", "E4", "B-3", "G2"), ("R", "3", "7", "5")),   # 2nd inversion
    (("G4", "E4", "C4", "B-2"), ("5", "3", "R", "7")),   # 3rd inversion
    (("C5", "E4", "B-3", "C3"), ("R", "3", "7", "R")),   # no 5th, doubled root
])
def test_barbershop_seventh_in_every_voicing(voicing, expected_roles):
    sl = one_chord(*voicing)
    assert sl.symbol == "C7"
    assert roles(sl) == expected_roles
    assert sl.confidence == "high"


def test_c6_vs_am7_decided_by_the_bass():
    # Same four pitch classes; plain music21 calls both of these Am7.
    c6 = one_chord("A4", "G4", "E4", "C3")
    assert c6.symbol == "C6" and roles(c6) == ("6", "5", "3", "R")
    am7 = one_chord("C4", "G3", "E3", "A2")
    assert am7.symbol == "Am7" and roles(am7) == ("3", "7", "5", "R")


def test_minor_sixth_vs_half_diminished_decided_by_the_bass():
    assert one_chord("D4", "C4", "A-3", "F2").symbol == "Fm6"
    assert one_chord("F4", "C4", "A-3", "D3").symbol == "Dø7"


def test_ninth_chord_with_lead_on_the_ninth():
    sl = one_chord("B3", "A3", "F3", "G2")
    assert sl.symbol == "G9"
    assert roles(sl) == ("3", "9", "7", "R")


def test_diminished_seventh():
    sl = one_chord("A3", "G-3", "E-3", "C3")
    assert sl.symbol == "C°7"
    assert roles(sl) == ("7", "5", "3", "R")


def test_truly_ambiguous_chord_is_flagged():
    sl = one_chord("C4", "A3", "G3", "E3")  # C6 or Am7 with the bass on E
    assert sl.confidence == "low"
    assert "could also be" in sl.reason
    assert sl.doubtful == {"Tenor", "Lead", "Baritone", "Bass"}


def test_unrecognized_cluster_is_flagged_for_checking():
    analysis = analyze(homophonic([("E-4", "D4", "C#3", "C3", 4)]))
    [sl] = analysis.slices
    assert sl.confidence == "low"
    assert "unrecognized" in sl.reason
    assert analysis.flagged() == [sl]


def test_lead_passing_tone_over_a_held_chord():
    analysis = analyze({
        "Tenor": [("G4", 4)],
        "Lead": [("E4", 1), ("D4", 1), ("C4", 2)],
        "Baritone": [("G3", 4)],
        "Bass": [("C3", 4)],
    })
    assert [s.symbol for s in analysis.slices] == ["C", "C", "C"]
    assert [s.roles["Lead"] for s in analysis.slices] == ["3", "p", "R"]
    assert analysis.labels["Lead"] == {0.0: "3", 1.0: "p", 2.0: "R"}
    assert analysis.flagged() == []


def test_neighbor_tone():
    analysis = analyze({
        "Tenor": [("G4", 1), ("A4", 1), ("G4", 2)],
        "Lead": [("E4", 4)],
        "Baritone": [("C4", 4)],
        "Bass": [("C3", 4)],
    })
    assert [s.roles["Tenor"] for s in analysis.slices] == ["5", "n", "5"]
    assert {s.symbol for s in analysis.slices} == {"C"}


def test_held_note_whose_role_changes():
    # The lead holds G while the chord moves from C to A7: the 5th becomes the 7th.
    analysis = analyze({
        "Tenor": [("C5", 1), ("C#5", 1), ("D5", 2)],
        "Lead": [("G4", 2), ("F#4", 2)],
        "Baritone": [("E3", 1), ("E3", 1), ("A3", 2)],
        "Bass": [("C3", 1), ("A2", 1), ("D3", 2)],
    })
    assert [s.symbol for s in analysis.slices] == ["C", "A7", "D"]
    assert analysis.labels["Lead"] == {0.0: "5→7", 2.0: "3"}


def test_tied_notes_across_the_barline_get_one_label():
    analysis = analyze({
        "Tenor": [("G4", 5), ("A4", 3)],
        "Lead": [("E4", 8)],   # tied across the barline
        "Baritone": [("C4", 8)],
        "Bass": [("C3", 5), ("A2", 3)],
    })
    assert [s.symbol for s in analysis.changes()] == ["C", "Am"]
    assert analysis.labels["Lead"] == {0.0: "3→5"}
    assert analysis.labels["Tenor"] == {0.0: "5", 5.0: "R"}
    assert analysis.changes()[1].where == "m. 2, beat 2"


def test_resting_voice_does_not_break_the_chord():
    analysis = analyze({
        "Tenor": [("G4", 2), ("G4", 2)],
        "Lead": [("E4", 2), ("E4", 2)],
        "Baritone": [("B-3", 1), (None, 1), ("B-3", 2)],
        "Bass": [("C3", 2), ("C3", 2)],
    })
    resting = analysis.slices[1]
    assert "Baritone" not in resting.roles
    assert (resting.roles["Tenor"], resting.roles["Lead"], resting.roles["Bass"]) == ("5", "3", "R")
    assert analysis.flagged() == []


def test_two_voice_pickup_borrows_the_next_chord():
    analysis = analyze({
        "Tenor": [(None, 3), ("G4", 1), ("G4", 4)],
        "Lead": [(None, 3), ("E4", 1), ("E4", 4)],
        "Baritone": [(None, 4), ("C4", 4)],
        "Bass": [(None, 4), ("C3", 4)],
    })
    pickup = analysis.slices[0]
    assert pickup.symbol == "C" and pickup.confidence == "high"
    assert pickup.roles == {"Tenor": "5", "Lead": "3"}


def test_lead_alone_is_no_chord():
    analysis = analyze({
        "Tenor": [(None, 3), ("G4", 1)],
        "Lead": [("C4", 3), ("E4", 1)],
        "Baritone": [(None, 3), ("C4", 1)],
        "Bass": [(None, 3), ("C3", 1)],
    })
    assert analysis.slices[0].symbol == "N.C."
    assert analysis.slices[0].roles == {}
    assert 0.0 not in analysis.labels["Lead"]


def test_chord_symbols_in_the_score_override_the_analysis():
    lines = homophonic([("A4", "G4", "E4", "C3", 4)])
    trusted = analyze(lines, chord_symbols=[(0, "Am7")])
    assert trusted.slices[0].symbol == "Am7"
    assert trusted.slices[0].source == "score symbol"
    assert roles(trusted.slices[0]) == ("R", "7", "5", "3")

    ignored = analyze(lines, chord_symbols=[(0, "Am7")], use_score_symbols=False)
    assert ignored.slices[0].symbol == "C6"


def test_half_diminished_symbol_in_score_is_read_correctly():
    lines = homophonic([("F4", "C4", "A-3", "D3", 4)])
    sl = analyze(lines, chord_symbols=[(0, "Dm7b5")]).slices[0]
    assert sl.symbol == "Dø7"
    assert roles(sl) == ("3", "7", "5", "R")


def test_flat_key_spelling():
    split = split_voices(build_score(homophonic([("F4", "D4", "A-3", "B-2", 4)]), key_sharps=-2))
    sl = analyze_harmony(split, key.Key("B-")).slices[0]
    assert sl.symbol == "Bb7"


def test_suspension_is_named_for_the_chord_it_falls_into():
    # The lead holds C over a G7 and falls to B: a G7 all along, not G7sus4.
    analysis = analyze({
        "Tenor": [("E4", 2), ("D4", 2)],
        "Lead": [("C4", 2), ("C4", 1), ("B3", 1)],
        "Baritone": [("G3", 2), ("F3", 2)],
        "Bass": [("C3", 2), ("G2", 2)],
    })
    assert [s.symbol for s in analysis.slices] == ["C", "G7", "G7"]
    assert [s.roles["Lead"] for s in analysis.slices] == ["R", "x", "3"]
    assert analysis.flagged() == []


def test_fourth_that_does_not_resolve_stays_a_sus_chord():
    assert one_chord("G4", "F4", "C4", "C3").symbol == "Csus4"


def test_two_voices_passing_together_keep_the_chord():
    # Tenor and bass pass through D and D between C and C/E.
    analysis = analyze({
        "Tenor": [("E4", 1), ("F4", 1), ("G4", 2)],
        "Lead": [("C4", 4)],
        "Baritone": [("G3", 4)],
        "Bass": [("C3", 1), ("D3", 1), ("E3", 2)],
    })
    assert [s.symbol for s in analysis.slices] == ["C", "C", "C"]
    assert [s.roles["Bass"] for s in analysis.slices] == ["R", "p", "3"]


def test_bass_stepping_down_through_the_seventh_is_the_seventh():
    analysis = analyze({
        "Tenor": [("D4", 2), ("E4", 2)],
        "Lead": [("B3", 2), ("C4", 2)],
        "Baritone": [("G3", 4)],
        "Bass": [("G3", 1), ("F3", 1), ("E3", 2)],
    })
    assert [s.symbol for s in analysis.slices] == ["G", "G7", "C"]
    assert analysis.labels["Bass"][1.0] == "7"
