"""Write chord-member labels into a study score.

The study score keeps the standard barbershop layout: Tenor and Lead share
the treble staff, Baritone and Bass the bass staff (upper part stems up,
lower part stems down).  On top of the notes it adds:

* the chord name above the top staff wherever the chord changes, and
* each chosen part's role (R/3/5/7/6/9, p/n/x for non-chord tones, "5→7"
  when a held note's role changes, "?" where the call is doubtful) as an
  extra lyric line.  Existing lyrics are kept.

``study_engraving`` returns what ``score_to_pdf`` needs to engrave it well:
LilyPond's MusicXML importer misplaces and misnames chord symbols, so the
PDF gets a chord track built straight from the analysis instead, and the
upper part's labels are put above its staff.
"""

from __future__ import annotations

import copy
from fractions import Fraction

from music21 import (articulations, bar, clef, dynamics, expressions, harmony, key, layout,
                     metadata, meter, note, spanner, stream)

from src.chord_analysis import HarmonyAnalysis, HarmonySlice
from src.voices import VoiceSplit, copy_endings

LEGEND = (
    "R root · 3 third · 5 fifth · 7 seventh · 6 sixth · 9 ninth · "
    "p passing · n neighbor · x non-chord tone · 5→7 role changes on a held note · "
    "? check this one"
)
SHORT_LEGEND = "R 3 5 7 6 9 = chord member · p n x = non-chord tone · ? = check"

# (upper part, lower part, staff name, clef)
_STAVES = [
    ("Tenor", "Lead", "Tenor / Lead", clef.Treble8vbClef),
    ("Baritone", "Bass", "Bari / Bass", clef.BassClef),
]
_UPPER = {upper for upper, _, _, _ in _STAVES}

# Tag on chord-name text the engraver should drop (it draws its own chord track).
CHORD_LABEL_GROUP = "chord-label"

# Placeholder metadata music21 adds to scores that had none.
_PLACEHOLDERS = {"Music21 Fragment", "Music21"}

# ChordType.name -> LilyPond chordmode modifier.  Types missing here are
# written as text (LilyPond has no stock name for them).
_LY_MODIFIER = {
    "barbershop 7th": ":7", "major": "", "minor": ":m", "major 6th": ":6",
    "minor 6th": ":m6", "minor 7th": ":m7", "half-diminished 7th": ":m7.5-",
    "diminished 7th": ":dim7", "dominant 9th": ":9", "augmented 7th": ":aug7",
    "7th flat 5": ":7.5-", "major 7th": ":maj7", "augmented": ":aug",
    "diminished": ":dim", "7sus4": ":7sus4", "sus4": ":sus4",
}


def annotate_score(split: VoiceSplit, analysis: HarmonyAnalysis, which: str = "Lead",
                   source_metadata: metadata.Metadata | None = None,
                   clean_markings: bool = False) -> stream.Score:
    """Return a new study score with chord symbols and role labels.

    ``which`` is a part name ("Tenor", "Lead", "Baritone", "Bass") or "All".
    ``clean_markings`` drops dynamics, articulations and ornaments, which OMR
    tends to invent (misread lyric letters become "p", "f", ...); fermatas,
    breath marks, ties and lyrics are kept.
    """
    lines = label_lines(split, which)
    parts = {}
    for name, part in split.parts.items():
        p = copy.deepcopy(part)
        if clean_markings:
            _clean(p)
        if name in lines:
            _add_labels(p, analysis.labels.get(name, {}), lines[name])
        parts[name] = p

    out = stream.Score()
    out.insert(0, _metadata(source_metadata, which))
    timeline = _timeline(split)
    if timeline is not None:
        pickup = _starts_with_pickup(split.parts.values())
        staves = [_combine(parts[upper], parts[lower], label, clef_cls(), pickup, timeline)
                  for upper, lower, label, clef_cls in _STAVES]
        for staff in staves:
            out.insert(0, staff)
        out.insert(0, layout.StaffGroup(staves, symbol="bracket"))
    else:  # parts couldn't be separated: show what there is, one staff each
        for p in parts.values():
            out.insert(0, p)

    if out.parts:
        _add_chord_symbols(out.parts[0], analysis, timeline)
    return out


def label_lines(split: VoiceSplit, which: str) -> dict[str, int]:
    """Lyric line number for each labeled part (after any existing lyrics).

    With every part labeled, the two parts sharing a staff get different
    lines so their labels don't collide.
    """
    targets = list(split.parts) if which == "All" else [which]
    used = [lyr.number for p in split.parts.values() for n in p.recurse().notes
            for lyr in n.lyrics if lyr.number]
    base = max(used, default=0) + 1
    return {name: base + (1 if which == "All" and name not in _UPPER else 0)
            for name in targets if name in split.parts}


def study_engraving(split: VoiceSplit, analysis: HarmonyAnalysis, which: str) -> dict:
    """Keyword arguments for ``score_to_pdf`` when rendering the study score."""
    lines = label_lines(split, which)
    return {
        "chord_track": lilypond_chord_track(analysis, _timeline(split)),
        "lyrics_above": {n for name, n in lines.items() if name in _UPPER},
    }


# --------------------------------------------------------------------------
# Building the score
# --------------------------------------------------------------------------

def _metadata(source: metadata.Metadata | None, which: str) -> metadata.Metadata:
    md = metadata.Metadata()
    title = source.title if source is not None else None
    md.title = title if title and title not in _PLACEHOLDERS else "Untitled"
    composer = source.composer if source is not None else None
    # An empty string, not None: music21 writes "Music21" for a missing composer.
    md.composer = composer if composer and composer not in _PLACEHOLDERS else ""
    part = "all parts" if which == "All" else which
    md.movementName = f"Chord roles, {part}: {SHORT_LEGEND}"
    return md


def _clean(part: stream.Part) -> None:
    """Remove dynamics, articulations (except breaths) and ornaments (except fermatas)."""
    for d in list(part.recurse().getElementsByClass(dynamics.Dynamic)):
        d.activeSite.remove(d)
    for sp in list(part.recurse().getElementsByClass(spanner.Spanner)):
        if isinstance(sp, (dynamics.DynamicWedge, expressions.TrillExtension)):
            sp.activeSite.remove(sp)
    for n in part.recurse().notesAndRests:
        n.articulations = [a for a in n.articulations if isinstance(a, articulations.BreathMark)]
        n.expressions = [e for e in n.expressions if isinstance(e, expressions.Fermata)]


def _add_labels(part: stream.Part, labels: dict[float, str], line: int) -> None:
    for n in part.flatten().notes:
        if isinstance(n, harmony.Harmony):
            continue
        if n.tie is not None and n.tie.type in ("stop", "continue"):
            continue
        text = labels.get(round(float(n.offset), 6))
        if text:
            n.addLyric(text, lyricNumber=line)


def _starts_with_pickup(parts) -> bool:
    """True only if the first bar is short in every part.

    OMR marks any short bar as implicit, including a first bar that is short
    in one part only because a note was misread.  Engraving that as a pickup
    would throw every following bar line out of place.
    """
    for p in parts:
        first = p.getElementsByClass(stream.Measure).first()
        if first is None:
            return False
        content = max((float(n.offset + n.quarterLength) for n in first.notes), default=0.0)
        try:
            bar = float(first.barDuration.quarterLength)
        except Exception:
            return False
        if content >= bar - 1e-6:
            return False
    return True


class _Timeline:
    """Bar positions in the source (OMR) score and in the engraved study score.

    The engraved bars follow the time signature (see ``_bar_spans``), so an
    overfull OMR bar is shorter in print; everything placed by time (measures,
    chord names) goes through ``engraved`` to stay over the right notes.
    """

    def __init__(self, source_starts: list[float], spans: list[float]):
        self.source_starts = source_starts
        self.spans = spans
        self.starts = [0.0]
        for sp in spans[:-1]:
            self.starts.append(self.starts[-1] + sp)

    def engraved(self, offset: float) -> float:
        i = max((k for k, st in enumerate(self.source_starts) if st <= offset + 1e-6), default=0)
        return self.starts[i] + min(offset - self.source_starts[i], self.spans[i])

    @property
    def end(self) -> float:
        return self.starts[-1] + self.spans[-1]


def _timeline(split: VoiceSplit) -> "_Timeline | None":
    """The engraving timeline, or None when the four parts aren't all there."""
    if not all(name in split.parts for upper, lower, _, _ in _STAVES for name in (upper, lower)):
        return None
    parts = list(split.parts.values())
    measures = list(parts[0].getElementsByClass(stream.Measure))
    spans = _bar_spans(parts, _starts_with_pickup(parts))
    if not spans:
        return None
    return _Timeline([float(m.offset) for m in measures[:len(spans)]], spans)


def _bar_spans(parts: list[stream.Part], pickup: bool = False) -> list[float]:
    """Length of each bar on the shared timeline (measure i of every part).

    OMR leaves some bars short or overfull in one part (a stray rest, a
    misread dot).  Engraving needs every voice of a bar to last exactly as
    long, or the parts drift apart for the rest of the piece.  A bar is as
    long as its time signature says, unless every part agrees it is shorter
    and there is a reason for it: a pickup, a final bar, or a bar split in
    two.  Any other short bar is filled up with rests; LilyPond's importer
    would do that anyway, and the chord names have to match.
    """
    per_part = [list(p.getElementsByClass(stream.Measure)) for p in parts]
    count = min(len(ms) for ms in per_part)
    agreed = []  # the length all parts agree on, None if they don't
    nominals = []
    for i in range(count):
        ends = [_content_end(ms[i]) for ms in per_part]
        try:
            nominal = float(per_part[0][i].barDuration.quarterLength)
        except Exception:
            nominal = max(ends)
        short = all(e < nominal - 1e-6 for e in ends)
        same = max(ends) - min(ends) < 1e-6 or (i == 0 and pickup)
        agreed.append(max(ends) if short and same else None)
        nominals.append(nominal)
    spans = []
    for i, (length, nominal) in enumerate(zip(agreed, nominals)):
        edge = i in (0, count - 1)
        halves = [agreed[j] for j in (i - 1, i + 1) if 0 <= j < count and agreed[j] is not None]
        if length is not None and (edge or any(abs(length + h - nominal) < 1e-6 for h in halves)):
            spans.append(length)
        else:
            spans.append(nominal)
    return spans


def _content_end(m: stream.Measure) -> float:
    return max((float(n.offset + n.quarterLength) for n in m.notesAndRests), default=0.0)


def _fit_to_span(notes: list, span: float, stem: str | None) -> list:
    """Copies of ``notes`` trimmed to ``span``, with a rest filling any gap at the end."""
    out, end = [], 0.0
    for n in notes:
        start = float(n.offset)
        if start >= span - 1e-6:
            break  # overfull bar (OMR misread): drop what spills over
        c = copy.deepcopy(n)
        if start + float(c.quarterLength) > span + 1e-6:
            c.quarterLength = span - start
            if c.tie is not None and c.tie.type == "start":
                c.tie = None
        if not c.isRest and stem:
            c.stemDirection = stem
        out.append((start, c))
        end = max(end, start + float(c.quarterLength))
    if span > end + 1e-6:
        out.append((end, note.Rest(quarterLength=span - end)))
    return out


def _signature(e):
    """A comparable value for key and time signatures, None for anything else."""
    if isinstance(e, key.KeySignature):
        return ("key", e.sharps, getattr(e, "mode", None))
    if isinstance(e, meter.TimeSignature):
        return ("time", e.ratioString, e.symbol)
    return None


def _combine(upper: stream.Part, lower: stream.Part, name: str, staff_clef,
             pickup: bool = False, timeline: _Timeline | None = None) -> stream.Part:
    """Two monophonic parts -> one staff with two voices (upper stems up)."""
    # A plain Part, not a PartStaff: music21 merges grouped PartStaffs into
    # one MusicXML part with a single name ("Tenor / Lead" on both staves).
    staff = stream.Part()
    staff.partName = name
    staff.partAbbreviation = {"Tenor / Lead": "T/L", "Bari / Bass": "Br/Bs"}.get(name, name)
    # Paired by position: numbers repeat when a bar is split ("2" and "X1") or
    # numbering restarts, and then the wrong bar would land under the Tenor.
    lower_measures = list(lower.getElementsByClass(stream.Measure))
    current: dict = {}
    for i, mu in enumerate(upper.getElementsByClass(stream.Measure)):
        ml = lower_measures[i] if i < len(lower_measures) else None
        m = stream.Measure(number=mu.number)
        m.numberSuffix = mu.numberSuffix
        m.paddingLeft, m.paddingRight = mu.paddingLeft, mu.paddingRight
        if mu.leftBarline is not None:
            m.leftBarline = copy.deepcopy(mu.leftBarline)
        if mu.rightBarline is not None:
            m.rightBarline = copy.deepcopy(mu.rightBarline)
        if i == 0:
            m.insert(0, staff_clef)
            if pickup:
                # A pickup: written as implicit="yes", so LilyPond engraves it as
                # \partial and numbers bars like the printed score (pickup = 0).
                m.showNumber = stream.enums.ShowNumber.NEVER
        # Key, time, tempo, text: from the upper part only, so nothing doubles.
        # OMR clefs are dropped: barbershop staves don't change clef, and a
        # misread one put the bass staff in treble clef.
        for e in mu.getElementsNotOfClass([note.GeneralNote, clef.Clef, bar.Barline]):
            sig = _signature(e)
            if sig is not None:
                # OMR re-reads the key/time at every system; a repeat engraves
                # as a spurious change with a courtesy signature.
                if sig == current.get(sig[0]):
                    continue
                current[sig[0]] = sig
            m.insert(e.offset, copy.deepcopy(e))
        if timeline is not None and i < len(timeline.spans):
            span, start = timeline.spans[i], timeline.starts[i]
        else:
            span, start = _content_end(mu), float(mu.offset)
        for vid, src, stem in (("1", mu, "up"), ("2", ml, "down")):
            v = stream.Voice(id=vid)
            notes = list(src.notesAndRests) if src is not None else []
            for off, c in _fit_to_span(notes, span, stem):
                v.insert(off, c)
            m.insert(0, v)
        staff.insert(start, m)
    copy_endings(upper, staff)
    return staff


def _add_chord_symbols(top: stream.Part, analysis: HarmonyAnalysis,
                       timeline: _Timeline | None = None) -> None:
    measures = list(top.getElementsByClass(stream.Measure))
    if not measures:
        return
    first = True
    placed = set()
    for sl in analysis.changes():
        at = timeline.engraved(sl.offset) if timeline else sl.offset
        m = top.getElementAtOrBefore(at, [stream.Measure]) or measures[0]
        local = round(at - float(m.offset), 6)
        if local >= float(m.duration.quarterLength) - 1e-6 and m is not measures[-1]:
            continue  # in the part of an overfull OMR bar that isn't engraved
        if (id(m), local) in placed:
            continue
        placed.add((id(m), local))
        if sl.root is None:
            if first:  # no "N.C." before the first chord; pickups are obviously unaccompanied
                continue
            symbol = harmony.NoChord()
        elif sl.chord_type is None:
            # No known type: the arranger's own text, or a best guess ending in "?".
            symbol = expressions.TextExpression(sl.symbol)
            symbol.placement = "above"
        elif sl.chord_type.name == "open 5th":
            symbol = harmony.ChordSymbol(root=sl.root.name, kind="power")
        else:
            symbol = harmony.ChordSymbol(sl.root.name + sl.chord_type.figure_suffix)
        symbol.groups.append(CHORD_LABEL_GROUP)
        m.insert(local, symbol)
        first = False


# --------------------------------------------------------------------------
# LilyPond chord track
# --------------------------------------------------------------------------

def lilypond_chord_track(analysis: HarmonyAnalysis, timeline: _Timeline | None = None) -> str:
    """A ``\\new ChordNames`` block with each chord at its exact time.

    Durations are written as multiples of a whole note (``c1*3/8``), so any
    position works, including the odd tuplet lengths OMR produces, without
    splitting or retying a single note.
    """
    changes = analysis.changes()
    if not changes:
        return ""
    at = timeline.engraved if timeline else (lambda off: off)
    end = timeline.end if timeline else max(s.offset + s.duration for s in analysis.slices)
    items = []
    cursor = 0.0
    for i, sl in enumerate(changes):
        start = at(sl.offset)
        nxt = at(changes[i + 1].offset) if i + 1 < len(changes) else end
        if sl.root is None and not items:
            continue  # nothing before the first chord
        if nxt <= start + 1e-6:
            continue  # falls in the unprinted part of an overfull OMR bar
        if start > cursor + 1e-6:
            items.append("s" + _ly_duration(start - cursor))
        items.append(_ly_chord(sl, _ly_duration(nxt - start)))
        cursor = nxt
    # Keep a fixed gap to a label line above the staff: LilyPond would otherwise
    # slot the two lines together wherever their contents don't overlap.
    return ("\\new ChordNames \\with { \\override VerticalAxisGroup.nonstaff-nonstaff-spacing = "
            "#'((basic-distance . 3.5) (minimum-distance . 3.5) (padding . 1)) } "
            "\\chordmode {\n  " + "\n  ".join(items) + "\n}\n")


def _ly_duration(quarters: float) -> str:
    whole = Fraction(quarters / 4).limit_denominator(3840)
    if whole <= 0:
        whole = Fraction(1, 3840)
    return "1" if whole == 1 else f"1*{whole.numerator}/{whole.denominator}"


def _ly_pitch(p) -> str:
    alter = int(p.alter)
    return p.step.lower() + ("is" * alter if alter > 0 else "es" * -alter)


def _ly_chord(sl: HarmonySlice, dur: str) -> str:
    if sl.root is None:
        return "r" + dur  # prints N.C.
    root = _ly_pitch(sl.root)
    if sl.chord_type is not None and sl.chord_type.name in _LY_MODIFIER:
        return root + dur + _LY_MODIFIER[sl.chord_type.name]
    # Text-only names (open 5th, add9, unrecognized "Bb?"), same font as the rest.
    return f"\\once \\override ChordName.text = {_ly_markup(sl.root, sl.suffix)} {root}{dur}"


def _ly_markup(root, suffix: str) -> str:
    alter = int(root.alter)
    accidental = {1: " \\sharp", -1: " \\flat", 2: " \\doublesharp", -2: " \\doubleflat"}.get(alter, "")
    parts = [f'"{root.step}"']
    if accidental:
        parts.append(f"\\fontsize #-2 \\raise #0.6{accidental}")
    if suffix:
        text = suffix.replace("\\", "\\\\").replace('"', '\\"')
        parts.append(f'"{text}"')
    return "\\markup \\concat { " + " ".join(parts) + " }"
