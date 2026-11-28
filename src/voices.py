"""Split a barbershop score into its four voices: Tenor, Lead, Baritone, Bass.

Barbershop arrangements come in two common layouts:

* **2 staves** (the standard): Tenor + Lead on the treble staff, Baritone +
  Bass on the bass staff, each staff holding two voices (stems up/down),
  merged chords, or a single line when both parts sing in unison.
* **4 staves**: one staff per part.

``split_voices`` turns either layout into four monophonic ``stream.Part``
objects that keep the original measure numbers, so learning tracks and
harmony analysis can treat every score the same way.  Anything it had to
guess is reported in ``VoiceSplit.warnings`` (OMR output in particular is
often messy), so the UI can tell the singer which measures to double-check.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from music21 import chord, harmony, note, stream, tempo

BARBERSHOP_PARTS = ["Tenor", "Lead", "Baritone", "Bass"]

# First word of a staff name -> barbershop voice.
_NAME_TOKENS = {
    "tenor": "Tenor", "ten": "Tenor", "tnr": "Tenor", "t": "Tenor",
    "lead": "Lead", "ld": "Lead", "l": "Lead", "melody": "Lead",
    "baritone": "Baritone", "bari": "Baritone", "bar": "Baritone", "br": "Baritone",
    "bass": "Bass", "bs": "Bass", "b": "Bass",
}

_EPS = 1e-6


@dataclass
class VoiceSplit:
    """Result of splitting a score into barbershop voices."""

    parts: dict[str, stream.Part]
    layout: str  # "2-staff", "3-staff", "4-staff", or "unrecognized"
    warnings: list[str] = field(default_factory=list)
    # Chord symbols already written in the score: (absolute offset, symbol).
    chord_symbols: list[tuple[float, harmony.ChordSymbol]] = field(default_factory=list)


def split_voices(score: stream.Score) -> VoiceSplit:
    """Split ``score`` into Tenor/Lead/Baritone/Bass monophonic parts."""
    staves = [p for p in score.parts if p.recurse().notesAndRests]
    warnings: list[str] = []
    chord_symbols = _collect_chord_symbols(score)

    if not staves:
        return VoiceSplit({}, "unrecognized", ["Score contains no notes."], chord_symbols)

    measure_offsets = [m.offset for m in staves[0].getElementsByClass(stream.Measure)]

    if len(staves) >= 4:
        names = _names_for_four_staves(staves, warnings)
        if len(staves) > 4:
            extra = ", ".join(_staff_label(s, i) for i, s in enumerate(staves[4:], start=4))
            warnings.append(f"Score has {len(staves)} staves; ignored extra staves: {extra}.")
        parts = {}
        for staff, name in zip(staves[:4], names):
            which = "bottom" if name == "Bass" else "top"
            parts[name] = _extract_single_line(staff, name, which, measure_offsets, warnings)
        return VoiceSplit(_ordered(parts), "4-staff", warnings, chord_symbols)

    if len(staves) == 2:
        top, bottom = staves
        if _average_ps(top) < _average_ps(bottom):
            warnings.append("The first staff sounds lower than the second; swapped them.")
            top, bottom = bottom, top
        tenor, lead = _split_staff(top, "Tenor", "Lead", measure_offsets, warnings)
        bari, bass = _split_staff(bottom, "Baritone", "Bass", measure_offsets, warnings)
        parts = {"Tenor": tenor, "Lead": lead, "Baritone": bari, "Bass": bass}
        return VoiceSplit(parts, "2-staff", warnings, chord_symbols)

    if len(staves) == 3:
        # One staff carries two voices; split the busiest one.
        counts = [_staff_voice_count(s) for s in staves]
        double = counts.index(max(counts))
        warnings.append(
            f"3-staff layout: treated {_staff_label(staves[double], double)} as holding two parts."
        )
        names = iter(BARBERSHOP_PARTS)
        parts = {}
        for i, staff in enumerate(staves):
            if i == double:
                upper, lower = next(names), next(names)
                parts[upper], parts[lower] = _split_staff(
                    staff, upper, lower, measure_offsets, warnings
                )
            else:
                name = next(names)
                which = "bottom" if name == "Bass" else "top"
                parts[name] = _extract_single_line(staff, name, which, measure_offsets, warnings)
        return VoiceSplit(_ordered(parts), "3-staff", warnings, chord_symbols)

    # One staff: can't tell the parts apart reliably.
    warnings.append(
        "Only one staff found, so the four parts can't be separated. "
        "Export the arrangement with 2 or 4 staves."
    )
    name = BARBERSHOP_PARTS[0]
    parts = {name: _extract_single_line(staves[0], name, "top", measure_offsets, warnings)}
    return VoiceSplit(parts, "unrecognized", warnings, chord_symbols)


# --------------------------------------------------------------------------
# Staff naming
# --------------------------------------------------------------------------

def _names_for_four_staves(staves: list[stream.Part], warnings: list[str]) -> list[str]:
    """Use staff names when they clearly name the four parts, else staff order."""
    by_name = [_voice_from_name(s.partName) for s in staves[:4]]
    if sorted(n for n in by_name if n) == sorted(BARBERSHOP_PARTS):
        return by_name  # type: ignore[return-value]
    if any(by_name):
        warnings.append(
            "Staff names don't clearly match Tenor/Lead/Baritone/Bass; "
            "assigned parts by staff order (top to bottom)."
        )
    return list(BARBERSHOP_PARTS)


def _voice_from_name(name: str | None) -> str | None:
    if not name:
        return None
    tokens = re.findall(r"[a-z]+", name.lower())
    if not tokens:
        return None
    return _NAME_TOKENS.get(tokens[0])


def _staff_label(staff: stream.Part, index: int) -> str:
    return f"'{staff.partName}'" if staff.partName else f"staff {index + 1}"


def _ordered(parts: dict[str, stream.Part]) -> dict[str, stream.Part]:
    return {name: parts[name] for name in BARBERSHOP_PARTS if name in parts}


# --------------------------------------------------------------------------
# Line extraction
# --------------------------------------------------------------------------

def _measure_lines(measure: stream.Measure) -> list[tuple[str, list[tuple[float, note.GeneralNote]]]]:
    """Return the measure's lines as (voice id, [(offset, element), ...])."""
    lines = []
    direct = [
        (float(e.offset), e)
        for e in measure.getElementsByClass(note.GeneralNote)
        if not isinstance(e, harmony.Harmony)
    ]
    if direct:
        lines.append(("", direct))
    for v in measure.voices:
        events = [
            (float(v.offset + e.offset), e)
            for e in v.getElementsByClass(note.GeneralNote)
            if not isinstance(e, harmony.Harmony)
        ]
        if events:
            lines.append((str(v.id), events))
    return lines


def _sounding(events: list[tuple[float, note.GeneralNote]]) -> list[float]:
    """MIDI pitch numbers of all sounding pitches in a line."""
    out = []
    for _, e in events:
        if isinstance(e, chord.Chord):
            out.extend(p.ps for p in e.pitches)
        elif isinstance(e, note.Note):
            out.append(e.pitch.ps)
    return out


def _voice_sort_key(line: tuple[str, list]) -> tuple[float, int]:
    """Sort lines high-to-low by average pitch; all-rest lines fall back to voice id."""
    voice_id, events = line
    pitches = _sounding(events)
    try:
        vid = int(voice_id)
    except ValueError:
        vid = 0
    if pitches:
        return (-sum(pitches) / len(pitches), vid)
    return (float("inf"), vid)


def _pick(element: note.GeneralNote, which: str) -> note.GeneralNote:
    """Copy one line's note out of an element: top or bottom of a chord."""
    if isinstance(element, chord.Chord):
        pitches = sorted(element.pitches, key=lambda p: p.ps)
        p = pitches[-1] if which == "top" else pitches[0]
        n = note.Note(copy.deepcopy(p))
        n.duration = copy.deepcopy(element.duration)
        tie = element.getTie(p) or element.tie
        if tie is not None:
            n.tie = copy.deepcopy(tie)
        for lyric in element.lyrics:
            n.lyrics.append(copy.deepcopy(lyric))
        return n
    return copy.deepcopy(element)


def _new_measure_like(measure: stream.Measure) -> stream.Measure:
    m = stream.Measure(number=measure.number)
    m.numberSuffix = measure.numberSuffix
    m.paddingLeft = measure.paddingLeft
    m.paddingRight = measure.paddingRight
    for e in measure.getElementsNotOfClass([stream.Voice, note.GeneralNote]):
        if isinstance(e, harmony.Harmony):
            continue
        m.insert(e.offset, copy.deepcopy(e))
    # Tempo marks sometimes live inside voices; keep them so MIDI tempo survives.
    for v in measure.voices:
        for t in v.getElementsByClass(tempo.MetronomeMark):
            m.insert(v.offset + t.offset, copy.deepcopy(t))
    return m


def _fill(m: stream.Measure, events: list[tuple[float, note.GeneralNote]], length: float) -> None:
    """Insert events into ``m``, filling gaps with rests up to ``length``."""
    cursor = 0.0
    for off, e in sorted(events, key=lambda x: x[0]):
        if off > cursor + _EPS:
            m.insert(cursor, note.Rest(quarterLength=off - cursor))
        if off < cursor - _EPS:
            # Overlapping notes within one line (OMR artefact): skip the overlap.
            continue
        m.insert(off, e)
        cursor = max(cursor, off + float(e.quarterLength))
    if length > cursor + _EPS:
        m.insert(cursor, note.Rest(quarterLength=length - cursor))


def _measure_length(measure: stream.Measure) -> float:
    return max(float(measure.highestTime), 0.0)


def _new_part(staff: stream.Part, name: str) -> stream.Part:
    p = stream.Part(id=name)
    p.partName = name
    p.partAbbreviation = {"Tenor": "T", "Lead": "L", "Baritone": "Br", "Bass": "Bs"}.get(name, name)
    inst = staff.getInstrument(returnDefault=False)
    if inst is not None:
        inst = copy.deepcopy(inst)
        inst.partName = name
        p.insert(0, inst)
    return p


def _place(part: stream.Part, m: stream.Measure, index: int, source: stream.Measure,
           measure_offsets: list[float]) -> None:
    offset = measure_offsets[index] if index < len(measure_offsets) else source.offset
    part.insert(offset, m)


def _split_staff(staff: stream.Part, upper_name: str, lower_name: str,
                 measure_offsets: list[float], warnings: list[str]) -> tuple[stream.Part, stream.Part]:
    """Split a two-part staff into its upper and lower voices."""
    upper = _new_part(staff, upper_name)
    lower = _new_part(staff, lower_name)
    unison, crowded, extra_voices = [], [], []

    for index, m in enumerate(staff.getElementsByClass(stream.Measure)):
        mu, ml = _new_measure_like(m), _new_measure_like(m)
        length = _measure_length(m)
        lines = _measure_lines(m)
        up_events, low_events = [], []

        if len(lines) >= 2:
            lines.sort(key=_voice_sort_key)
            if len(lines) > 2:
                extra_voices.append(m.number)
            up_events = [(o, _pick(e, "top")) for o, e in lines[0][1]]
            low_events = [(o, _pick(e, "bottom")) for o, e in lines[-1][1]]
        elif len(lines) == 1:
            for o, e in lines[0][1]:
                if isinstance(e, chord.Chord) and len({p.ps for p in e.pitches}) >= 2:
                    if len(e.pitches) > 2:
                        crowded.append(m.number)
                elif isinstance(e, (note.Note, chord.Chord)):
                    unison.append(m.number)
                up_events.append((o, _pick(e, "top")))
                low_events.append((o, _pick(e, "bottom")))

        _fill(mu, up_events, length)
        _fill(ml, low_events, length)
        _place(upper, mu, index, m, measure_offsets)
        _place(lower, ml, index, m, measure_offsets)

    pair = f"{upper_name}/{lower_name}"
    if unison:
        warnings.append(
            f"{pair} staff, {_ranges(unison)}: single line treated as unison "
            "(if one part is actually resting, the score is missing a rest)."
        )
    if crowded:
        warnings.append(f"{pair} staff, {_ranges(crowded)}: chords with 3+ notes; kept top and bottom.")
    if extra_voices:
        warnings.append(f"{pair} staff, {_ranges(extra_voices)}: 3+ voices; kept highest and lowest.")
    return upper, lower


def _extract_single_line(staff: stream.Part, name: str, which: str,
                         measure_offsets: list[float], warnings: list[str]) -> stream.Part:
    """Copy a one-part staff, reducing any divisi to a single line."""
    part = _new_part(staff, name)
    divisi = []
    for index, m in enumerate(staff.getElementsByClass(stream.Measure)):
        new_m = _new_measure_like(m)
        lines = _measure_lines(m)
        if len(lines) > 1:
            divisi.append(m.number)
            lines.sort(key=_voice_sort_key)
        events = []
        if lines:
            chosen = lines[0] if which == "top" else lines[-1]
            for o, e in chosen[1]:
                if isinstance(e, chord.Chord) and len(e.pitches) > 1:
                    divisi.append(m.number)
                events.append((o, _pick(e, which)))
        _fill(new_m, events, _measure_length(m))
        _place(part, new_m, index, m, measure_offsets)
    if divisi:
        warnings.append(
            f"{name}, {_ranges(sorted(set(divisi)))}: divisi or chords; kept the "
            f"{'lowest' if which == 'bottom' else 'highest'} note."
        )
    return part


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _staff_voice_count(staff: stream.Part) -> int:
    best = 1
    for m in staff.getElementsByClass(stream.Measure):
        lines = _measure_lines(m)
        best = max(best, len(lines))
        for _, events in lines:
            for _, e in events:
                if isinstance(e, chord.Chord):
                    best = max(best, len({p.ps for p in e.pitches}))
    return best


def _average_ps(staff: stream.Part) -> float:
    ps = [p.ps for n in staff.recurse().notes if not isinstance(n, harmony.Harmony) for p in n.pitches]
    return sum(ps) / len(ps) if ps else 0.0


def _collect_chord_symbols(score: stream.Score) -> list[tuple[float, harmony.ChordSymbol]]:
    found = []
    for part in score.parts:
        for cs in part.recurse().getElementsByClass(harmony.ChordSymbol):
            found.append((float(cs.getOffsetInHierarchy(part)), cs))
    found.sort(key=lambda x: x[0])
    # Several staves may carry the same symbol; keep one per offset.
    unique: dict[float, harmony.ChordSymbol] = {}
    for off, cs in found:
        unique.setdefault(round(off, 6), cs)
    return sorted(unique.items())


def _ranges(numbers: list[int | None]) -> str:
    """[1, 2, 3, 7] -> 'm. 1-3, 7'."""
    nums = sorted({n for n in numbers if n is not None})
    if not nums:
        return "some measures"
    spans = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        spans.append((start, prev))
        start = prev = n
    spans.append((start, prev))
    text = ", ".join(f"{a}" if a == b else f"{a}-{b}" for a, b in spans)
    return f"m. {text}"
