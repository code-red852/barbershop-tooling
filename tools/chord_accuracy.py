"""Measure the chord analysis against chords whose names are known.

The answers are the Roman-numeral analyses of Bach chorales that ship with
music21 (Andrew Jones and Dmitri Tymoczko, proofread by Hamish Robb).  They
are four-voice pieces in the public domain with a published answer for every
beat, which no freely usable barbershop collection has.

Read the figures with that in mind.  Bach is not barbershop: he writes far
more plain triads and passing eighth notes and fewer 7ths, so this shows
whether a change makes the analysis better or worse, not how often it is right
on a barbershop chart.

The second set, "made-up barbershop", covers the chords Bach doesn't use:
random progressions in barbershop voicings with passing tones and suspensions
added.  The answers are known because the program chose the chords, so it is an
easier test than real music, there to catch a change that helps Bach and hurts
barbershop.

    python tools/chord_accuracy.py            # the figures
    python tools/chord_accuracy.py --errors   # and what gets confused with what
"""

from __future__ import annotations

import argparse
import random
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from music21 import chord, clef, converter, corpus, key, meter, note, roman, stream  # noqa: E402

from src.chord_analysis import CHORD_TYPES, analyze_harmony  # noqa: E402
from src.voices import BARBERSHOP_PARTS, split_voices  # noqa: E402

# Named differently in the analyses and in the music21 corpus.  Chorale 11
# (BWV 41.6) is left out: the corpus only has it with trumpets and timpani,
# and it does not line up with the analysis.  Two others are analysed in
# another key than the corpus has them in; ``load`` transposes those.
_CORPUS_NAME = {"248(2).12": "bwv248.12-2"}
_LEFT_OUT = {"41.6s"}
_MIN_FIT = 0.75  # below this the score and the analysis are not the same bars
_TYPE_BY_TONES = {frozenset(t.tones): t for t in CHORD_TYPES}


@dataclass
class Tally:
    """Beats (quarter lengths) counted, by outcome."""

    name: str = ""
    beats: float = 0.0
    root: float = 0.0
    chord: float = 0.0
    sure: float = 0.0          # beats the app did not flag
    sure_chord: float = 0.0    # ... and got right
    sung: float = 0.0          # beats of single notes, all four parts
    label: float = 0.0
    errors: Counter = field(default_factory=Counter)

    def add(self, other: "Tally") -> None:
        for k in ("beats", "root", "chord", "sure", "sure_chord", "sung", "label"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        self.errors.update(other.errors)


def analysis_files() -> list[str]:
    found = (str(p) for p in corpus.getCorePaths())
    return sorted(p for p in found if re.search(r"riemenschneider\d+\.rntxt$", p))


def load(path: str):
    """(BWV number, four-staff score, [(start, end, RomanNumeral)]) or None."""
    text = Path(path).read_text(encoding="utf-8")
    bwv = re.search(r"BWV:\s*(\S+)", text).group(1)
    if bwv in _LEFT_OUT:
        return None
    score = corpus.parse("bach/" + _CORPUS_NAME.get(bwv, "bwv" + bwv))
    parts = list(score.parts)
    for part, name in zip(parts, BARBERSHOP_PARTS):
        part.partName = name
    flat = converter.parse(path, format="romanText").parts[0].flatten()
    numerals = list(flat.getElementsByClass(roman.RomanNumeral))
    starts = [float(n.offset) for n in numerals]
    ends = [*starts[1:], float(score.highestTime)]
    truth = list(zip(starts, ends, numerals))
    if fit(score, truth) < _MIN_FIT:
        score = max((score.transpose(i) for i in range(-6, 7) if i), key=lambda s: fit(s, truth))
    return bwv, score, truth


def fit(score: stream.Score, truth) -> float:
    """Share of sung time whose note belongs to the named chord."""
    inside = total = 0.0
    for part in score.parts:
        for n in part.flatten().getElementsByClass(note.Note):
            t = float(n.offset)
            rn = next((r for a, b, r in truth if a <= t < b), None)
            if rn is not None:
                total += float(n.quarterLength)
                inside += float(n.quarterLength) * (n.pitch.pitchClass in {p.pitchClass for p in rn.pitches})
    return inside / total if total else 0.0


def compare(slices, truth, name: str = "") -> Tally:
    """Score the app's ``slices`` against ``truth``: [(start, end, chord)]."""
    out = Tally(name)
    for start, end, answer in truth:
        root = answer.root().pitchClass
        tones = frozenset((p.pitchClass - root) % 12 for p in answer.pitches)
        kind = _TYPE_BY_TONES.get(tones)
        right_name = f"{answer.root().name}{kind.suffix if kind else '?'}"
        for sl in slices:
            beats = min(end, sl.offset + sl.duration) - max(start, sl.offset)
            if beats <= 1e-6 or len(sl.pitches) < 3:
                continue
            same_root = sl.root is not None and sl.root.pitchClass == root
            same = same_root and sl.chord_type is not None and sl.chord_type is kind
            out.beats += beats
            out.root += beats * same_root
            out.chord += beats * same
            if sl.confidence == "high":
                out.sure += beats
                out.sure_chord += beats * same
            for voice, p in sl.pitches.items():
                rel = (p.pitchClass - root) % 12
                if rel in tones:
                    ok = sl.roles.get(voice) == (kind.tones[rel] if kind else None)
                else:
                    ok = sl.roles.get(voice) in ("p", "n", "x")
                out.sung += beats
                out.label += beats * ok
            if not same:
                got = (f"{(sl.root.pitchClass - root) % 12:+d}" if sl.root is not None else "none",
                       sl.suffix if sl.root is not None else "", sl.confidence)
                out.errors[(kind.name if kind else str(sorted(tones)), *got)] += beats
    return out


def measure(path: str) -> Tally | None:
    loaded = load(path)
    if loaded is None:
        return None
    name, score, truth = loaded
    fitting = fit(score, truth)
    if fitting < _MIN_FIT:
        print(f"BWV {name}: left out, only {fitting:.0%} of the notes fit the analysis", file=sys.stderr)
        return None
    return compare(analyze_harmony(split_voices(score)).slices, truth, name)


# --------------------------------------------------------------------------
# Made-up barbershop
# --------------------------------------------------------------------------

# Scale degree in semitones, chord type, and what tends to follow.
_PROGRESSION = {
    "I": (0, "", ["VI7", "II7", "IV", "I7", "vi", "V7", "I6", "bVI7", "III7", "#io"]),
    "I6": (0, "6", ["VI7", "II7", "V7"]), "I7": (0, "7", ["IV", "IV7"]),
    "II7": (2, "7", ["V7", "V9", "ii7"]), "ii7": (2, "m7", ["V7", "V9"]), "ii0": (2, "ø7", ["V7", "I"]),
    "III7": (4, "7", ["VI7", "vi"]), "IV": (5, "", ["iv6", "#ivo", "I", "V7"]), "IV7": (5, "7", ["I", "#ivo"]),
    "iv6": (5, "m6", ["I"]), "V7": (7, "7", ["I", "I", "V+7", "vi"]), "V9": (7, "9", ["I"]),
    "V+7": (7, "+7", ["I"]), "vi": (9, "m", ["II7", "ii7", "ii0"]), "VI7": (9, "7", ["II7", "ii7", "II9"]),
    "II9": (2, "9", ["V7"]), "bVI7": (8, "7", ["V7", "I"]), "#io": (1, "°7", ["ii7", "V7"]),
    "#ivo": (6, "°7", ["I", "V7"]),
}
_RANGES = [(57, 72), (52, 67), (47, 64), (40, 57)]  # tenor, lead, baritone, bass
_BY_SUFFIX = {t.suffix: t for t in CHORD_TYPES}


def _voicing(rng, root: int, kind, last):
    """Four notes for a chord: every tone sung, bass on a sturdy one, little movement."""
    tones = [(root + r) % 12 for r in kind.tones]
    if len(tones) == 5:
        tones.remove((root + 7) % 12)  # a 9th chord has one tone too many for four voices
    bass_role = rng.choices([0, 7, 4], [75, 20, 5])[0] if len(kind.tones) != 5 else 0
    bass_pc = (root + bass_role) % 12
    if bass_pc not in tones:
        bass_pc = root % 12
    best = None
    for bass in (p for p in range(_RANGES[3][0], _RANGES[3][1]) if p % 12 == bass_pc):
        rows = [[p for p in range(*_RANGES[v]) if p % 12 in tones] for v in (0, 1, 2)]
        for tenor in rows[0]:
            for lead in (p for p in rows[1] if p < tenor):
                for bari in (p for p in rows[2] if bass < p < tenor and p != lead):
                    if {p % 12 for p in (tenor, lead, bari, bass)} != set(tones):
                        continue
                    notes = (tenor, lead, bari, bass)
                    cost = (sum(abs(a - b) for a, b in zip(notes, last)) if last else 0) + 3 * rng.random()
                    if best is None or cost < best[0]:
                        best = (cost, notes)
    return best[1] if best else None


def made_up_song(seed: int, chords: int = 48):
    """(name, four-staff score, truth) for one random song of two-beat chords."""
    rng = random.Random(seed)
    tonic = key.Key(rng.choice(["C", "F", "B-", "E-", "A-", "D-", "G", "D"]))
    scale = {p.pitchClass for p in tonic.pitches}
    plan, now, last = [], "I", None
    while len(plan) < chords:
        degree, suffix, following = _PROGRESSION[now]
        root = (tonic.tonic.pitchClass + degree) % 12
        notes = _voicing(rng, root, _BY_SUFFIX[suffix], last)
        plan.append((root, _BY_SUFFIX[suffix], notes))
        now, last = rng.choice(following), notes
    lines = [[] for _ in range(4)]
    for i, (_, _, notes) in enumerate(plan):
        after = plan[i + 1][2] if i + 1 < len(plan) else notes
        before = plan[i - 1][2] if i else notes
        for v, p in enumerate(notes):
            between = [q for q in range(min(p, after[v]) + 1, max(p, after[v])) if q % 12 in scale]
            if v != 3 and 1 <= before[v] - p <= 2 and rng.random() < 0.15:
                lines[v] += [(before[v], 1.0), (p, 1.0)]          # suspension
            elif 3 <= abs(after[v] - p) <= 4 and between and rng.random() < 0.35:
                lines[v] += [(p, 1.5), (rng.choice(between), 0.5)]  # passing tone
            else:
                lines[v] += [(p, 2.0)]
    score = stream.Score()
    for v, name in enumerate(BARBERSHOP_PARTS):
        part = stream.Part()
        part.partName = name
        part.append([clef.Treble8vbClef() if v < 2 else clef.BassClef(), key.KeySignature(tonic.sharps),
                     meter.TimeSignature("4/4")])
        for p, length in lines[v]:
            part.append(note.Note(p, quarterLength=length))
        score.insert(0, part.makeNotation())
    truth = []
    for i, (root, kind, _) in enumerate(plan):
        answer = chord.Chord([60 + root + r for r in kind.tones])
        answer.root(answer.pitches[0])
        truth.append((2.0 * i, 2.0 * i + 2, answer))
    return f"song {seed}", score, truth


def measure_made_up(seed: int) -> Tally:
    name, score, truth = made_up_song(seed)
    return compare(analyze_harmony(split_voices(score)).slices, truth, name)


def run_made_up(songs: int = 20) -> list[Tally]:
    with ProcessPoolExecutor() as pool:
        return list(pool.map(measure_made_up, range(songs)))


def run() -> list[Tally]:
    with ProcessPoolExecutor() as pool:
        return [t for t in pool.map(measure, analysis_files()) if t]


def report(tallies: list[Tally], errors: bool = False) -> str:
    total = Tally("all")
    for t in tallies:
        total.add(t)
    lines = [f"{'BWV':>10} {'beats':>6} {'root':>6} {'chord':>6} {'label':>6} {'unflagged':>10} {'right when unflagged':>21}"]
    for t in [*tallies, total]:
        lines.append(f"{t.name:>10} {t.beats:6.0f} {t.root / t.beats:6.1%} {t.chord / t.beats:6.1%} "
                     f"{t.label / t.sung:6.1%} {t.sure / t.beats:10.1%} {t.sure_chord / t.sure:21.1%}")
    if errors:
        lines += ["", "beats  answer -> app's root (semitones above), type, confidence"]
        lines += [f"{b:5.1f}  {k[0]} -> {' '.join(k[1:])}" for k, b in total.errors.most_common(30)]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--errors", action="store_true", help="also list the most common confusions")
    show_errors = parser.parse_args().errors
    print("Bach chorales")
    print(report(run(), show_errors))
    print("\nMade-up barbershop")
    print(report(run_made_up(), show_errors))
