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

from music21 import bar, chord, clef, harmony, note, spanner, stream, tempo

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
    # Measures whose notes look misread (rhythm doesn't fill the bar, staff
    # confusion); chords found there shouldn't be trusted.
    suspect_measures: set[int] = field(default_factory=set)
    # Problems serious enough to show up front (e.g. staves mixed up by OMR,
    # so measure numbers may not match the printed score).
    alerts: list[str] = field(default_factory=list)


def split_voices(score: stream.Score) -> VoiceSplit:
    """Split ``score`` into Tenor/Lead/Baritone/Bass monophonic parts."""
    warnings: list[str] = []
    staves = _choose_staves(list(score.parts), warnings)
    chord_symbols = _collect_chord_symbols(score)

    if not staves:
        return VoiceSplit({}, "unrecognized", ["Score contains no notes."], chord_symbols)

    suspect: set[int] = set()
    alerts: list[str] = []
    for i, staff in enumerate(staves):
        _check_clefs(staff, _staff_label(staff, i), alerts, suspect)
    _check_staff_agreement(staves, warnings, suspect)

    measure_offsets = [m.offset for m in staves[0].getElementsByClass(stream.Measure)]

    if len(staves) == 4:
        names = _names_for_four_staves(staves, warnings)
        parts = {}
        for staff, name in zip(staves, names):
            which = "bottom" if name == "Bass" else "top"
            parts[name] = _extract_single_line(staff, name, which, measure_offsets, warnings, suspect)
        return VoiceSplit(_ordered(parts), "4-staff", warnings, chord_symbols, suspect, alerts)

    if len(staves) == 2:
        top, bottom = staves
        named = [_voices_from_name(s.partName) for s in staves]
        if named == [_LOWER_PAIR, _UPPER_PAIR]:
            top, bottom = bottom, top
        elif named != [_UPPER_PAIR, _LOWER_PAIR] and _average_ps(top) < _average_ps(bottom):
            warnings.append("The first staff sounds lower than the second; swapped them.")
            top, bottom = bottom, top
        tenor, lead = _split_staff(top, "Tenor", "Lead", measure_offsets, warnings, suspect)
        bari, bass = _split_staff(bottom, "Baritone", "Bass", measure_offsets, warnings, suspect)
        parts = {"Tenor": tenor, "Lead": lead, "Baritone": bari, "Bass": bass}
        return VoiceSplit(parts, "2-staff", warnings, chord_symbols, suspect, alerts)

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
                    staff, upper, lower, measure_offsets, warnings, suspect
                )
            else:
                name = next(names)
                which = "bottom" if name == "Bass" else "top"
                parts[name] = _extract_single_line(staff, name, which, measure_offsets, warnings, suspect)
        return VoiceSplit(_ordered(parts), "3-staff", warnings, chord_symbols, suspect, alerts)

    # One staff: can't tell the parts apart reliably.
    warnings.append(
        "Only one staff found, so the four parts can't be separated. "
        "Export the arrangement with 2 or 4 staves."
    )
    name = BARBERSHOP_PARTS[0]
    parts = {name: _extract_single_line(staves[0], name, "top", measure_offsets, warnings, suspect)}
    return VoiceSplit(parts, "unrecognized", warnings, chord_symbols, suspect, alerts)


# --------------------------------------------------------------------------
# Staff naming
# --------------------------------------------------------------------------

_UPPER_PAIR = ("Tenor", "Lead")
_LOWER_PAIR = ("Baritone", "Bass")


def _choose_staves(parts: list[stream.Part], warnings: list[str]) -> list[stream.Part]:
    """The staves that carry the quartet, at most four.

    Scores also hold staves that aren't the quartet: a solo line, a piano
    reduction, an empty staff.  Staff names say which is which; without
    usable names, the first four staves with notes are the best guess.
    """
    staves = [p for p in parts if p.recurse().notes]
    named = [_voices_from_name(p.partName) for p in staves]
    chosen = staves[:4]
    for wanted in ([_UPPER_PAIR, _LOWER_PAIR], [(v,) for v in BARBERSHOP_PARTS]):
        if all(named.count(w) == 1 for w in wanted):
            chosen = [p for p, n in zip(staves, named) if n in wanted]
            break
    ignored = [_staff_label(p, i) for i, p in enumerate(staves) if not any(p is c for c in chosen)]
    if ignored:
        warnings.append(f"Score has {len(staves)} staves; ignored extra staves: {', '.join(ignored)}.")
    return chosen


def _voices_from_name(name: str | None) -> tuple[str, ...]:
    """Voices a staff name lists: "Lead" -> (Lead,), "Bari / Bass" -> (Baritone, Bass)."""
    found = []
    for piece in re.split(r"[/&+,|]|\band\b", (name or "").lower()):
        voice = _voice_from_name(piece)
        if voice and voice not in found:
            found.append(voice)
    return tuple(sorted(found, key=BARBERSHOP_PARTS.index))


def _names_for_four_staves(staves: list[stream.Part], warnings: list[str]) -> list[str]:
    """Use staff names when they clearly name the four parts, else staff order."""
    by_name = [_voice_from_name(s.partName) for s in staves[:4]]
    if sorted(n for n in by_name if n) == sorted(BARBERSHOP_PARTS):
        return by_name  # type: ignore[return-value]
    missing = [v for v in BARBERSHOP_PARTS if v not in by_name]
    if len(missing) == 1 and by_name.count(None) == 1:
        index = by_name.index(None)
        warnings.append(f"{_staff_label(staves[index], index)} doesn't name a part; "
                        f"took it as {missing[0]}, the one part no other staff is named for.")
        by_name[index] = missing[0]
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
    # "Lead (Melody)" starts with the part; "1st Tenor" and "High Lead" don't.
    # Past the first word only full names count: a stray "b" or "t" is no part.
    return _NAME_TOKENS.get(tokens[0]) or next(
        (_NAME_TOKENS[t] for t in tokens[1:] if len(t) > 2 and t in _NAME_TOKENS), None)


# Names OMR tools and notation programs give staves they couldn't name.
_PLACEHOLDER_NAMES = {"voice", "staff", "part", "music21 part", "piano", "p1", "p2"}


def _staff_label(staff: stream.Part, index: int) -> str:
    name = (staff.partName or "").strip()
    if name and name.lower() not in _PLACEHOLDER_NAMES and not re.fullmatch(r"(voice|staff|part)\s*\d+", name.lower()):
        return f"'{name}'"
    return f"Staff {index + 1}"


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
    return _rejoined(lines)


def _rejoined(lines: list) -> list:
    """Undo a part being scattered over several voices.

    OMR opens a new voice when it loses a line halfway through a bar, and
    leaves voices behind that hold nothing but a rest.  Taken as parts of
    their own, those push out the real ones: the Lead comes out silent.  So
    with more than two voices, the ones with only rests go, and voices that
    are never heard together are pieces of one line.
    """
    if len(lines) <= 2:
        return lines
    sounding = [line for line in lines if _sounding(line[1])]
    if len(sounding) < 2:
        return sounding + [line for line in lines if not _sounding(line[1])][:2 - len(sounding)]
    lines = sounding
    while len(lines) > 2:
        pairs = [(_distance(a, b), i, j) for i, a in enumerate(lines)
                 for j, b in enumerate(lines) if i < j and _can_be_one_line(a, b)]
        if not pairs:
            break
        _, i, j = min(pairs)
        # The gaps between the pieces are filled with rests later on.
        notes = [(o, e) for o, e in lines[i][1] + lines[j][1] if not e.isRest]
        lines[i] = (lines[i][0], sorted(notes, key=lambda x: x[0]))
        del lines[j]
    return lines


def _can_be_one_line(a: tuple[str, list], b: tuple[str, list]) -> bool:
    if _stem_vote(a) * _stem_vote(b) < 0:
        return False
    return not any(o1 < o2 + float(e2.quarterLength) - _EPS and o2 < o1 + float(e1.quarterLength) - _EPS
                   for o1, e1 in a[1] if not e1.isRest for o2, e2 in b[1] if not e2.isRest)


def _distance(a: tuple[str, list], b: tuple[str, list]) -> float:
    pa, pb = _sounding(a[1]), _sounding(b[1])
    return abs(sum(pa) / len(pa) - sum(pb) / len(pb))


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


def _stem_vote(line: tuple[str, list]) -> int:
    """+1 if the line's stems mostly point up, -1 if down, 0 if there are none."""
    dirs = [getattr(e, "stemDirection", None) for _, e in line[1]]
    diff = dirs.count("up") - dirs.count("down")
    return (diff > 0) - (diff < 0)


class _LineOrder:
    """Decides which of a staff's two lines is the upper part.

    What makes a line the Tenor's is how it is written (stems up), not how
    high it sounds: the Lead crosses above the Tenor, the Bari dips below the
    Bass, and a part singing alone has no pitch to compare with.  So stems
    decide first.  Without stems (whole notes, rests), the voice number does,
    as long as it has meant the same line through the staff; OMR numbers
    voices unpredictably, and there pitch is the last resort.
    """

    def __init__(self, measures: list[stream.Measure]):
        self.votes: dict[tuple[str, str], list[int]] = {}
        for m in measures:
            lines = _measure_lines(m)
            if len(lines) != 2:
                continue
            above = self._by_stems(*lines)
            if above is None:
                pitches = [_sounding(events) for _, events in lines]
                if not all(pitches):
                    continue
                diff = sum(pitches[0]) / len(pitches[0]) - sum(pitches[1]) / len(pitches[1])
                if diff == 0:
                    continue
                above = diff > 0
            self._vote(lines[0][0], lines[1][0], above)

    def _vote(self, a: str, b: str, above: bool) -> None:
        self.votes.setdefault((a, b), []).append(1 if above else -1)
        self.votes.setdefault((b, a), []).append(-1 if above else 1)

    @staticmethod
    def _by_stems(a, b) -> bool | None:
        diff = _stem_vote(a) - _stem_vote(b)
        if diff == 0:
            return None
        # One line alone with stems (the other rests) counts as well.
        return diff > 0

    def _by_voice_id(self, a: str, b: str) -> bool | None:
        votes = self.votes.get((a, b), [])
        if votes:
            net = sum(votes)
            # Two bars in three must agree; crossings are the exception.
            return net > 0 if net and abs(net) * 3 >= len(votes) else None
        # No bar shows both lines: go by the usual numbering (upper voice first).
        try:
            return int(a) < int(b)
        except ValueError:
            return None

    def arrange(self, lines: list) -> list:
        """The bar's lines from upper to lower part."""
        lines = sorted(lines, key=_voice_sort_key)
        if len(lines) != 2:
            return lines
        a, b = lines
        above = self._by_stems(a, b)
        if above is None:
            above = self._by_voice_id(a[0], b[0])
        return [b, a] if above is False else lines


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
        if isinstance(e, (harmony.Harmony, bar.Barline)):
            continue
        m.insert(e.offset, copy.deepcopy(e))
    # Set as barlines, not inserted: an end repeat left among the notes gets
    # pushed past the bar it closes, and the repeat with it.
    m.leftBarline = copy.deepcopy(measure.leftBarline)
    m.rightBarline = copy.deepcopy(measure.rightBarline)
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


def copy_endings(source: stream.Part, target: stream.Part) -> None:
    """Copy 1st/2nd ending brackets onto ``target``, which has the same measures."""
    old = list(source.getElementsByClass(stream.Measure))
    new = list(target.getElementsByClass(stream.Measure))
    index = {id(m): i for i, m in enumerate(old)}
    for br in source.getElementsByClass(spanner.RepeatBracket):
        covered = [index[id(m)] for m in br.getSpannedElements() if id(m) in index]
        measures = [new[i] for i in covered if i < len(new)]
        if measures:
            target.insert(0, spanner.RepeatBracket(measures, number=br.number,
                                                   overrideDisplay=br.overrideDisplay))


def _split_staff(staff: stream.Part, upper_name: str, lower_name: str,
                 measure_offsets: list[float], warnings: list[str],
                 suspect: set[int]) -> tuple[stream.Part, stream.Part]:
    """Split a two-part staff into its upper and lower voices."""
    upper = _new_part(staff, upper_name)
    lower = _new_part(staff, lower_name)
    unison, crowded, extra_voices = [], [], []
    rhythm = _RhythmLog()
    measures = list(staff.getElementsByClass(stream.Measure))
    order = _LineOrder(measures)

    for index, m in enumerate(measures):
        mu, ml = _new_measure_like(m), _new_measure_like(m)
        lines, length = _checked_lines(measures, index, rhythm)
        up_events, low_events = [], []

        if len(lines) >= 2:
            lines = order.arrange(lines)
            if len(lines) > 2:
                extra_voices.append(m.number)
            elif any(isinstance(e, chord.Chord) and len({p.ps for p in e.pitches}) > 1
                     for _, events in lines for _, e in events):
                crowded.append(m.number)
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

    copy_endings(staff, upper)
    copy_endings(staff, lower)
    pair = f"{upper_name}/{lower_name}"
    rhythm.report(f"{pair} staff", warnings, suspect)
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
                         measure_offsets: list[float], warnings: list[str],
                         suspect: set[int]) -> stream.Part:
    """Copy a one-part staff, reducing any divisi to a single line."""
    part = _new_part(staff, name)
    divisi = []
    rhythm = _RhythmLog()
    measures = list(staff.getElementsByClass(stream.Measure))
    for index, m in enumerate(measures):
        new_m = _new_measure_like(m)
        lines, length = _checked_lines(measures, index, rhythm)
        # A voice with only rests isn't a second part here.
        lines = [line for line in lines if _sounding(line[1])] or lines[:1]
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
        _fill(new_m, events, length)
        _place(part, new_m, index, m, measure_offsets)
    copy_endings(staff, part)
    rhythm.report(name, warnings, suspect)
    if divisi:
        warnings.append(
            f"{name}, {_ranges(sorted(set(divisi)))}: divisi or chords; kept the "
            f"{'lowest' if which == 'bottom' else 'highest'} note."
        )
    return part


# --------------------------------------------------------------------------
# OMR sanity checks
# --------------------------------------------------------------------------

@dataclass
class _RhythmLog:
    repaired: list[int | None] = field(default_factory=list)
    broken: list[int | None] = field(default_factory=list)

    def report(self, label: str, warnings: list[str], suspect: set[int]) -> None:
        if self.repaired:
            warnings.append(
                f"{label}, {_ranges(self.repaired)}: removed a stray rest at the start "
                "that made the bar too long (a typical OMR misread)."
            )
        if self.broken:
            warnings.append(
                f"{label}, {_ranges(self.broken)}: the notes don't add up to the time "
                "signature (rhythm probably misread), so chords there may be wrong."
            )
            suspect.update(n for n in self.broken if n is not None)


def _checked_lines(measures: list[stream.Measure], index: int, log: _RhythmLog):
    """The measure's lines and length, with bar-length problems repaired or logged.

    OMR often misreads a rhythm so a bar no longer fills its time signature.
    One pattern is safe to undo: a bar that is too long by exactly some
    silence at the start of every voice (a stray rest).  Anything else is
    left alone and logged, so the analysis can mark those measures doubtful.
    """
    m = measures[index]
    lines = _measure_lines(m)
    status, length = _rhythm_status(measures, index)
    if status == "repair":
        excess = _measure_length(m) - length
        lines = [(vid, [(o - excess, e) for o, e in events if o >= excess - _EPS])
                 for vid, events in lines]
        log.repaired.append(m.number)
    elif status == "broken":
        log.broken.append(m.number)
    return lines, length


def _rhythm_status(measures: list[stream.Measure], index: int) -> tuple[str, float]:
    """("ok" | "repair" | "broken", length the bar should have after repair)."""
    m = measures[index]
    length = _measure_length(m)
    bar = bar_length(m)
    lines = _measure_lines(m)
    if bar is None or not lines or abs(length - bar) < _EPS:
        return "ok", length
    if length > bar:
        excess = length - bar
        if all(_leading_silence(events) >= excess - _EPS for _, events in lines):
            return "repair", bar
        return "broken", length
    # Too short.  Fine for a pickup, a final bar, or a bar split in two
    # (e.g. at a section break) whose halves add up to one full bar.
    # (paddingLeft is no help here: music21 sets it for any bar the file
    # marks as implicit, and OMR marks every short bar that way.)
    if index == 0 or index == len(measures) - 1:
        return "ok", length
    for j in (index - 1, index + 1):
        if 0 <= j < len(measures):
            other = _measure_length(measures[j])
            if other < bar - _EPS and abs(other + length - bar) < _EPS:
                return "ok", length
    return "broken", length


def _check_staff_agreement(staves: list[stream.Part], warnings: list[str],
                           suspect: set[int]) -> None:
    """Flag bars whose length differs between staves (after safe repairs)."""
    if len(staves) < 2:
        return
    per_staff = [list(s.getElementsByClass(stream.Measure)) for s in staves]
    disagree = []
    for i in range(min(len(ms) for ms in per_staff)):
        statuses = [_rhythm_status(ms, i) for ms in per_staff]
        if any(st == "broken" for st, _ in statuses):
            continue  # already reported for that staff
        if len({round(length, 4) for _, length in statuses}) > 1:
            disagree.append(per_staff[0][i].number)
    if disagree:
        warnings.append(
            f"{_ranges(disagree)}: the staves don't agree on how long the bar is "
            "(rhythm probably misread), so chords there may be wrong."
        )
        suspect.update(n for n in disagree if n is not None)


def bar_length(m: stream.Measure) -> float | None:
    try:
        return float(m.barDuration.quarterLength)
    except Exception:  # no time signature anywhere
        return None


def _leading_silence(events: list[tuple[float, note.GeneralNote]]) -> float:
    """How long a line is silent at the start of the bar."""
    for off, e in sorted(events, key=lambda x: x[0]):
        if not e.isRest:
            return off
    return float("inf")


def _check_clefs(staff: stream.Part, label: str, warnings: list[str], suspect: set[int]) -> None:
    """Flag a staff that switches between treble and bass clef.

    In barbershop each staff keeps one clef, so a switch almost always means
    the OMR lost a clef and merged or swapped staves, which also shifts the
    measure numbers after it.
    """
    kinds: list[tuple[int | None, str]] = []
    current = None
    for m in staff.getElementsByClass(stream.Measure):
        for c in m.recurse().getElementsByClass(clef.Clef):
            current = {"G": "treble", "F": "bass"}.get(c.sign, current)
        if current is not None:
            kinds.append((m.number, current))
    counts = {k: sum(1 for _, x in kinds if x == k) for k in ("treble", "bass")}
    if not counts["treble"] or not counts["bass"]:
        return
    minority = min(counts, key=counts.get)
    odd = [n for n, k in kinds if k == minority]
    suspect.update(n for n in odd if n is not None)
    warnings.append(
        f"{label} switches to {minority} clef in {_ranges(odd)}. In a barbershop score "
        "that usually means the OMR lost a clef and mixed up staves, so measure numbers "
        "after that point may be shifted. Compare the result with the original."
    )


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
