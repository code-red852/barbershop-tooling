"""The measured accuracy must not slip: see tools/chord_accuracy.py.

A sample, to keep the suite quick.  The floors sit a little under the figures
at the time of writing, so an improvement never fails them.
"""

from tools.chord_accuracy import Tally, analysis_files, made_up_song, measure, measure_made_up


def total(tallies):
    out = Tally()
    for t in tallies:
        out.add(t)
    return out


def test_bach_chorales():
    t = total(measure(p) for p in analysis_files()[:4])
    assert t.beats > 190
    assert t.chord / t.beats >= 0.84
    assert t.label / t.sung >= 0.86


def test_made_up_barbershop():
    t = total(measure_made_up(seed) for seed in range(4))
    assert t.chord / t.beats >= 0.93
    assert t.label / t.sung >= 0.96


def test_made_up_songs_are_repeatable():
    first, second = (made_up_song(3)[2] for _ in range(2))
    assert [(a, c.pitchNames) for a, _, c in first] == [(a, c.pitchNames) for a, _, c in second]
