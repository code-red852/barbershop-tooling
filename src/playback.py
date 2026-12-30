"""The order bars are sung in, and a straight-through copy of the parts.

A score's repeats, endings and D.S./D.C. jumps apply to the whole quartet,
but files often write them on the top staff only.  Expanding each part by its
own marks (what music21 does) then fails, or sends the parts to different
places.  So the marks of all staves are read together into one bar order, and
every part is laid out in that order.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from music21 import bar, expressions, harmony, repeat, spanner, stream, tempo

_EPS = 1e-6
# A file with broken marks must not send playback round in circles.
_MAX_PASSES = 20


@dataclass
class _Marks:
    """Navigation marks of one bar, from every staff."""

    repeat_start: bool = False
    repeat_end: int = 0                     # times the section is sung (0: no repeat)
    endings: set[int] = field(default_factory=set)
    segno: bool = False
    coda: bool = False                      # start of the coda section
    to_coda: str = ""                       # "before" or "after" this bar
    fine: bool = False
    jump: str = ""                          # "capo" or "segno"
    jump_until: str = ""                    # "fine", "coda" or ""


def play_order(parts: list[stream.Part]) -> tuple[list[int], list[str]]:
    """Bar indices in the order they are sung, and notes about unusable marks."""
    marks = _all_marks(parts)
    problems = _drop_dead_jumps(marks) + _drop_doubled_repeats(marks)
    return _walk(marks), problems


def _all_marks(parts: list[stream.Part]) -> list[_Marks]:
    per_part = [list(p.getElementsByClass(stream.Measure)) for p in parts]
    count = max((len(ms) for ms in per_part), default=0)
    marks = [_Marks() for _ in range(count)]
    coda_signs: dict[int, str] = {}
    for part, measures in zip(parts, per_part):
        _read_part(part, measures, marks, coda_signs)
    _assign_coda_signs(marks, coda_signs)
    return marks


def drop_stray_endings(score: stream.Score) -> list[str]:
    """Remove 1st/2nd ending brackets that belong to no repeat.

    OMR takes the long lines after a held syllable ("Ooo____") for ending
    brackets, and a bar under a stray "2" would then never be sung.  Real
    brackets have a repeat or a jump at the end of one of them.
    """
    parts = list(score.parts)
    marks = _all_marks(parts)
    stray: set[int] = set()
    i = 0
    while i < len(marks):
        j = i
        while j < len(marks) and marks[j].endings:
            j += 1
        if j > i and not any(m.repeat_end or m.jump for m in marks[i:j]):
            stray.update(range(i, j))
        i = max(j, i + 1)
    if not stray:
        return []
    numbers = []
    for part in parts:
        measures = list(part.getElementsByClass(stream.Measure))
        index = {id(m): i for i, m in enumerate(measures)}
        for br in list(part.recurse().getElementsByClass(spanner.RepeatBracket)):
            covered = [index[id(m)] for m in br.getSpannedElements() if id(m) in index]
            if stray.issuperset(covered):
                numbers += [measures[i].number for i in covered]
                br.activeSite.remove(br)
    bars = ", ".join(str(n) for n in sorted(set(numbers)))
    return [f"Ignored 1st/2nd ending brackets with no repeat to go with them (bars {bars})."]


def has_jump(score: stream.Score) -> bool:
    """Whether the score has a D.S. or D.C."""
    return any(m.jump for m in _all_marks(list(score.parts)))


def _read_part(part, measures, marks: list[_Marks], coda_signs: dict[int, str]) -> None:
    index = {id(m): i for i, m in enumerate(measures)}
    for br in part.recurse().getElementsByClass(spanner.RepeatBracket):
        for m in br.getSpannedElements():
            if id(m) in index:
                marks[index[id(m)]].endings.update(br.numberRange)
    for i, m in enumerate(measures):
        mk = marks[i]
        for line in (m.leftBarline, m.rightBarline):
            if isinstance(line, bar.Repeat):
                if line.direction == "start":
                    mk.repeat_start = True
                else:
                    mk.repeat_end = max(mk.repeat_end, line.times or 2)
        length = float(m.highestTime)
        for e in m.recurse():
            if not isinstance(e, (repeat.RepeatExpression, expressions.TextExpression)):
                continue
            late = float(e.getOffsetInHierarchy(m)) >= length / 2 > 0
            text = _text(e)
            if isinstance(e, repeat.Segno):
                mk.segno = True
            elif isinstance(e, repeat.Fine) or text == "fine":
                mk.fine = True
            elif _is_jump(e, text):
                name = type(e).__name__.lower() + text
                mk.jump = "capo" if "dacapo" in name or re.match(r"d\.? ?c\b|da capo", text) else "segno"
                mk.jump_until = next((w for w in ("fine", "coda") if w in name), "")
            elif re.match(r"(to|al) coda", text):
                mk.to_coda = "after" if late else "before"
            elif isinstance(e, repeat.Coda) or text == "coda":
                coda_signs.setdefault(i, "after" if late else "before")


def _text(e) -> str:
    content = e.content if isinstance(e, expressions.TextExpression) else e.getText()
    return re.sub(r"\s+", " ", content or "").strip().lower()


def _is_jump(e, text: str) -> bool:
    if isinstance(e, (repeat.DaCapo, repeat.DalSegno)):
        return True
    return re.match(r"(d\.? ?[cs]\b|da capo|dal segno)", text) is not None


def _assign_coda_signs(marks: list[_Marks], signs: dict[int, str]) -> None:
    """The same sign marks where to leave ("to coda") and where to land."""
    order = sorted(signs)
    if not order:
        return
    marks[order[-1]].coda = True
    if len(order) > 1 and not any(m.to_coda for m in marks):
        marks[order[0]].to_coda = signs[order[0]]


def _drop_dead_jumps(marks: list[_Marks]) -> list[str]:
    """Ignore jumps whose target isn't in the score; say so instead of guessing."""
    problems = []
    for i, m in enumerate(marks):
        if not m.jump:
            continue
        missing = None
        if m.jump == "segno" and not any(k.segno for k in marks[:i + 1]):
            missing = "segno sign"
        elif m.jump_until == "coda" and not (any(k.coda for k in marks[i + 1:])
                                             and any(k.to_coda for k in marks[:i + 1])):
            missing = "pair of coda signs"
        elif m.jump_until == "fine" and not any(k.fine for k in marks[:i + 1]):
            missing = "Fine"
        if missing:
            name = "D.C." if m.jump == "capo" else "D.S."
            problems.append(f"The score has a {name} jump but no {missing} to go with it, "
                            "so the tracks don't make that jump.")
            m.jump = ""
    return problems


def _drop_doubled_repeats(marks: list[_Marks]) -> list[str]:
    """Treat a repeat sign and an "al Coda" back to the same bar as one instruction.

    Arrangers write both to say "back to verse 2, then the coda".  Obeying
    them one after the other would sing verse 2 twice.
    """
    problems = []
    for i, m in enumerate(marks):
        if not (m.repeat_end and m.jump and m.jump_until == "coda") or m.endings:
            continue
        section = max((k for k in range(i + 1) if marks[k].repeat_start), default=0)
        target = 0 if m.jump == "capo" else max(k for k in range(i + 1) if marks[k].segno)
        if section == target:
            m.repeat_end = 0
            name = "D.C." if m.jump == "capo" else "D.S."
            problems.append(f"A repeat sign and a {name} al Coda both lead back to the same bar; "
                            "the tracks go back once, then to the coda.")
    return problems


def _last_endings(marks: list[_Marks]) -> list[int]:
    """For each bar with an ending, the highest number in its run of endings."""
    out = [0] * len(marks)
    i = 0
    while i < len(marks):
        j = i
        while j < len(marks) and marks[j].endings:
            j += 1
        if j > i:
            out[i:j] = [max(max(m.endings) for m in marks[i:j])] * (j - i)
        i = max(j, i + 1)
    return out


def _walk(marks: list[_Marks]) -> list[int]:
    last_ending = _last_endings(marks)
    order: list[int] = []
    i = section = 0
    time_through = 1        # which time the current repeated section is being sung
    jumped = ""             # after a D.C./D.S.: "fine", "coda" or "end"
    in_endings = False
    while i < len(marks) and len(order) < _MAX_PASSES * len(marks):
        m = marks[i]
        if m.repeat_start and i != section or in_endings and not m.endings:
            section, time_through = i, 1
        in_endings = bool(m.endings)
        # After a jump repeats aren't taken again: straight to the last ending.
        if m.endings and (last_ending[i] if jumped else time_through) not in m.endings:
            i += 1
            continue
        if jumped == "coda" and m.to_coda == "before":
            i, jumped = _coda_after(marks, i), "end"
            continue
        order.append(i)
        if jumped == "coda" and m.to_coda == "after":
            i, jumped = _coda_after(marks, i), "end"
            continue
        if jumped == "fine" and m.fine:
            break
        if m.repeat_end and not jumped:
            times = max(m.repeat_end, last_ending[i])
            if time_through < times:
                time_through += 1
                i, in_endings = section, False
                continue
            if not m.endings:
                section, time_through = i + 1, 1
        if m.jump and not jumped:
            jumped = m.jump_until or "end"
            i = 0 if m.jump == "capo" else max(k for k in range(i + 1) if marks[k].segno)
            section, time_through, in_endings = i, 1, False
            continue
        i += 1
    return order


def _coda_after(marks: list[_Marks], i: int) -> int:
    return next(k for k in range(i + 1, len(marks)) if marks[k].coda)


def unfold(parts: list[stream.Part], order: list[int]) -> list[stream.Part]:
    """Copies of ``parts`` with their bars written out in ``order``, no repeats left."""
    per_part = [list(p.getElementsByClass(stream.Measure)) for p in parts]
    count = max((len(ms) for ms in per_part), default=0)
    lengths = [max((_length(ms[i]) for ms in per_part if i < len(ms)), default=0.0)
               for i in range(count)]
    out = []
    for part, measures in zip(parts, per_part):
        new = stream.Part(id=part.id)
        new.partName = part.partName
        inst = part.getInstrument(returnDefault=False)
        if inst is not None:
            new.insert(0, copy.deepcopy(inst))
        tempos = _tempo_in_force(measures)
        offset, previous = 0.0, -1
        for i in order:
            if i < len(measures):
                m = _plain_copy(measures[i])
                if i != previous + 1 and tempos[i] is not None and not any(
                        t.offset == 0 for t in m.getElementsByClass(tempo.MetronomeMark)):
                    # After a jump the tempo is the one written before the target.
                    m.insert(0, copy.deepcopy(tempos[i]))
                new.insert(offset, m)
            offset += lengths[i]
            previous = i
        out.append(new)
    return out


def _length(m: stream.Measure) -> float:
    return float(m.highestTime)


def _plain_copy(m: stream.Measure) -> stream.Measure:
    new = copy.deepcopy(m)
    new.leftBarline = new.rightBarline = None
    for e in list(new.recurse()):
        # Chord symbols are names, not notes, but music21 would play them.
        if isinstance(e, (repeat.RepeatMark, spanner.Spanner, harmony.Harmony)) and e.activeSite is not None:
            e.activeSite.remove(e)
    return new


def _tempo_in_force(measures: list[stream.Measure]) -> list:
    """The tempo mark in force at the start of each bar."""
    current, out = None, []
    for m in measures:
        out.append(current)
        for t in m.recurse().getElementsByClass(tempo.MetronomeMark):
            current = t
    return out
