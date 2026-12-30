"""Repairs for structural OMR mistakes that the rest of the pipeline can't see.

``repair_omr`` runs them all.

Audiveris sometimes reads the two staves of one system as two separate
one-staff systems, typically on the first system, where the part names
("Tenor / Lead", "Bari / Bass") sit next to the bracket.  It then writes
the upper staff's bars, followed by the lower staff's bars, all into one
part, and fills the other part with hidden rests.  Every bar after that is
shifted, and the opening shows the melody on the bass staff.
"""

from __future__ import annotations

import copy

from music21 import clef, layout, meter, spanner, stream
from music21 import key as m21key

from .playback import drop_stray_endings


def is_from_omr(score: stream.Score) -> bool:
    """Whether Audiveris wrote the score, whichever way it reached the app."""
    software = score.metadata.software if score.metadata else ()
    return any("Audiveris" in name for name in software)


def repair_omr(score: stream.Score) -> list[str]:
    """Undo the structural misreads we can recognize; one message per repair."""
    return rejoin_moved_staves(score) + merge_split_systems(score) + drop_stray_endings(score) \
        + drop_octave_signs(score)


def drop_octave_signs(score: stream.Score) -> list[str]:
    """Remove 8va/8vb lines, which voices never have.

    Audiveris takes the small 8 under the tenor clef, or a dashed slur, for
    one.  If the line begins and ends in the same bar it has moved the notes
    there by the octave, so they go back.  Longer lines moved nothing.
    """
    bars = set()
    for part in score.parts:
        for line in list(part.recurse().getElementsByClass(spanner.Ottava)):
            notes = [e for e in line.getSpannedElements() if e.isNote or e.isChord]
            numbers = {e.measureNumber for e in notes}
            if len(numbers) == 1:
                bars |= numbers
                octaves = 1 if line.shiftMagnitude() == 8 else 2
                back = 12 * octaves * (-1 if line.shiftDirection() == "up" else 1)
                for e in notes:
                    e.transpose(back, inPlace=True)
            line.activeSite.remove(line)
    if not bars:
        return []
    return [f"Ignored octave signs that OMR saw in bars {', '.join(map(str, sorted(bars)))} "
            "and put the notes back in their octave."]


def rejoin_moved_staves(score: stream.Score) -> list[str]:
    """Put back a pair of staves that OMR continued as a new pair.

    When a page is spaced differently, Audiveris can take its two staves for
    two more instruments: four parts, of which only two ever have notes at a
    time.  Read as a 4-staff score, that gives each singer half a song.
    """
    parts = list(score.parts)
    if len(parts) != 4:
        return []
    measures = [list(p.getElementsByClass(stream.Measure)) for p in parts]
    count = len(measures[0])
    if any(len(ms) != count for ms in measures):
        return []
    sung = [{i for i in range(count) if measures[p][i].recurse().notes} for p in range(4)]
    first, second = sung[0] | sung[1], sung[2] | sung[3]
    if not all(sung) or first & second:
        return []
    # Same clefs in both pairs, or they aren't the same two staves.
    signs = [getattr(_clef_at(measures[p], max(sung[p])), "sign", None) for p in range(4)]
    if None in signs or signs[:2] != signs[2:]:
        return []

    keep, extra = ((0, 1), (2, 3)) if min(first) < min(second) else ((2, 3), (0, 1))
    moved = sorted(second if keep == (0, 1) else first)
    for home, away in zip(keep, extra):
        for i in moved:
            new = copy.deepcopy(measures[away][i])
            new.number = measures[home][i].number
            measures[home][i] = new
        _rebuild(parts[home], measures[home], 0, after=count)
        score.remove(parts[away])
    numbers = [measures[keep[0]][i].number for i in (moved[0], moved[-1])]
    return [f"OMR read bars {numbers[0]}–{numbers[1]} as two more staves; "
            "put them back on the two staves they continue."]


def merge_split_systems(score: stream.Score) -> list[str]:
    """Undo one-staff "systems" that are really two staves of one system.

    Changes ``score`` in place and returns a message for each repair.
    Only the unambiguous pattern is touched: in a two-part score, two
    consecutive systems of equal length whose notes are all in the same
    part, the first in that part's upper clef and the second in the other
    part's clef, followed by systems where both parts have notes.
    """
    parts = list(score.parts)
    if len(parts) != 2:
        return []
    measures = [list(p.getElementsByClass(stream.Measure)) for p in parts]
    if not measures[0] or len(measures[0]) != len(measures[1]):
        return []

    systems = _systems(measures)
    messages = []
    i = 0
    while i + 1 < len(systems):
        merged = _try_merge(parts, measures, systems, i)
        if merged is None:
            i += 1
            continue
        messages.append(merged)
        measures = [list(p.getElementsByClass(stream.Measure)) for p in parts]
        systems = _systems(measures)
        i += 1
    return messages


def _systems(measures: list[list[stream.Measure]]) -> list[range]:
    """Measure index ranges of each system (a new system starts at a SystemLayout)."""
    count = len(measures[0])
    starts = [0]
    for idx in range(1, count):
        if any(_starts_system(ms[idx]) for ms in measures):
            starts.append(idx)
    return [range(a, b) for a, b in zip(starts, starts[1:] + [count])]


def _starts_system(m: stream.Measure) -> bool:
    return any(sl.isNew for sl in m.getElementsByClass(layout.SystemLayout))


def _has_notes(ms: list[stream.Measure], rng: range) -> bool:
    return any(ms[i].recurse().notes for i in rng)


def _clef_at(ms: list[stream.Measure], end: int) -> clef.Clef | None:
    """The clef in effect at the end of measure index ``end`` (inclusive)."""
    found = None
    for m in ms[:end + 1]:
        for c in m.recurse().getElementsByClass(clef.Clef):
            found = c
    return found


def _try_merge(parts, measures, systems, i) -> str | None:
    a, b = systems[i], systems[i + 1]
    if len(a) != len(b):
        return None
    with_notes_a = [p for p in (0, 1) if _has_notes(measures[p], a)]
    with_notes_b = [p for p in (0, 1) if _has_notes(measures[p], b)]
    if len(with_notes_a) != 1 or with_notes_a != with_notes_b:
        return None
    q = with_notes_a[0]
    # The rest of the score must be normal: some later system with both parts.
    normal = next((s for s in systems[i + 2:]
                   if all(_has_notes(measures[p], s) for p in (0, 1))), None)
    if normal is None:
        return None
    home = [_clef_at(measures[p], normal.start) for p in (0, 1)]
    clef_a = _clef_at(measures[q], a.stop - 1)
    clef_b = _clef_at(measures[q], b.stop - 1)
    if None in home or clef_a is None or clef_b is None:
        return None
    target_a = next((p for p in (0, 1) if home[p].sign == clef_a.sign), None)
    target_b = next((p for p in (0, 1) if home[p].sign == clef_b.sign), None)
    if target_a is None or target_b is None or target_a == target_b:
        return None

    first_a = measures[q][a.start]
    for k, (ia, ib) in enumerate(zip(a, b)):
        number = measures[q][ia].number
        upper = copy.deepcopy(measures[q][ia])
        lower = copy.deepcopy(measures[q][ib])
        lower.number = upper.number = number
        for sl in list(lower.getElementsByClass(layout.SystemLayout)):
            lower.remove(sl)
        if k == 0:
            for m, target in ((upper, target_a), (lower, target_b)):
                _ensure(m, first_a, (m21key.KeySignature, meter.TimeSignature))
                if not m.recurse().getElementsByClass(clef.Clef):
                    m.insert(0, copy.deepcopy(home[target]))
        measures[target_a][ia] = upper
        measures[target_b][ia] = lower

    removed = set(b)
    for p, part in enumerate(parts):
        _rebuild(part, [m for idx, m in enumerate(measures[p]) if idx not in removed], len(b),
                 after=b.stop)

    first, last = measures[0][a.start].number, measures[0][a.stop - 1].number
    return (f"OMR read the two staves of bars {first}–{last} as separate systems "
            f"(the lower staff came out as {len(b)} extra bars); merged them back, "
            "so the bar numbers after them match the printed score again.")


def _ensure(m: stream.Measure, source: stream.Measure, classes) -> None:
    for cls in classes:
        if not m.getElementsByClass(cls):
            found = source.getElementsByClass(cls)
            if found:
                m.insert(0, copy.deepcopy(found[0]))


def _rebuild(part: stream.Part, new_measures: list[stream.Measure], shift: int, after: int) -> None:
    """Replace the part's measures, renumbering and re-timing them in order."""
    for m in list(part.getElementsByClass(stream.Measure)):
        part.remove(m)
    offset = 0.0
    for idx, m in enumerate(new_measures):
        # Measures that came after the removed ones keep their content but
        # move up in numbering.
        if idx >= after - shift and isinstance(m.number, int):
            m.number = m.number - shift
        part.insert(offset, m)
        offset += float(m.duration.quarterLength)
    # Spanners (slurs, wedges) pointing at notes that are no longer in the part.
    present = {id(n) for n in part.recurse()}
    for sp in list(part.recurse().getElementsByClass(spanner.Spanner)):
        if any(id(e) not in present for e in sp.getSpannedElements()):
            sp.activeSite.remove(sp)
