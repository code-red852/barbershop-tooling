"""Barbershop-aware chord identification and chord-member labels per voice.

For every moment where the sounding notes change, this works out the chord
and which member of it each part is singing (root, 3rd, 5th, 7th, 6th, 9th),
or whether the note is a passing/neighbor tone.

Why not just ``music21.chord.Chord.root()``?  It stacks thirds and ignores
the bass, so C-E-G-A always comes out "Am7" even when the bass sings C, and
every lead passing tone becomes a strange new chord.  Barbershop harmony is
built on a small vocabulary with strong conventions (bass on root or 5th,
the barbershop 7th everywhere), so we score each candidate chord against
those conventions instead, and flag the places where the call is close.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from music21 import chord as m21chord
from music21 import harmony as m21harmony
from music21 import key as m21key
from music21 import pitch as m21pitch
from music21 import stream

from src.voices import BARBERSHOP_PARTS, VoiceSplit

_EPS = 1e-6


@dataclass(frozen=True)
class ChordType:
    name: str
    suffix: str                 # chord-symbol suffix, e.g. "7", "m6"
    tones: dict[int, str]       # semitones above the root -> member label
    required: frozenset[int]    # tones that must be present to call it this
    prior: float                # how common the chord is in barbershop
    dominant: bool = False

    @property
    def figure_suffix(self) -> str:
        """Suffix in the spelling music21's ChordSymbol parser understands."""
        return _FIGURE_SUFFIX.get(self.suffix, self.suffix)


CHORD_TYPES: list[ChordType] = [
    ChordType("barbershop 7th", "7", {0: "R", 4: "3", 7: "5", 10: "7"}, frozenset({0, 4, 10}), 1.2, True),
    ChordType("major", "", {0: "R", 4: "3", 7: "5"}, frozenset({0, 4}), 1.0),
    ChordType("minor", "m", {0: "R", 3: "3", 7: "5"}, frozenset({0, 3}), 0.8),
    ChordType("major 6th", "6", {0: "R", 4: "3", 7: "5", 9: "6"}, frozenset({0, 4, 7, 9}), 0.6),
    ChordType("minor 6th", "m6", {0: "R", 3: "3", 7: "5", 9: "6"}, frozenset({0, 3, 7, 9}), 0.5),
    ChordType("minor 7th", "m7", {0: "R", 3: "3", 7: "5", 10: "7"}, frozenset({0, 3, 10}), 0.6),
    ChordType("half-diminished 7th", "ø7", {0: "R", 3: "3", 6: "5", 10: "7"}, frozenset({0, 3, 6, 10}), 0.45),
    ChordType("diminished 7th", "°7", {0: "R", 3: "3", 6: "5", 9: "7"}, frozenset({0, 3, 6, 9}), 0.6),
    ChordType("dominant 9th", "9", {0: "R", 4: "3", 7: "5", 10: "7", 2: "9"}, frozenset({0, 4, 10, 2}), 0.6, True),
    ChordType("augmented 7th", "+7", {0: "R", 4: "3", 8: "5", 10: "7"}, frozenset({0, 4, 8, 10}), 0.4, True),
    ChordType("7th flat 5", "7♭5", {0: "R", 4: "3", 6: "5", 10: "7"}, frozenset({0, 4, 6, 10}), 0.3, True),
    ChordType("major 7th", "maj7", {0: "R", 4: "3", 7: "5", 11: "7"}, frozenset({0, 4, 11}), 0.3),
    ChordType("augmented", "+", {0: "R", 4: "3", 8: "5"}, frozenset({0, 4, 8}), 0.35),
    ChordType("diminished", "°", {0: "R", 3: "3", 6: "5"}, frozenset({0, 3, 6}), 0.3),
    ChordType("7sus4", "7sus4", {0: "R", 5: "4", 7: "5", 10: "7"}, frozenset({0, 5, 10}), 0.25, True),
    ChordType("sus4", "sus4", {0: "R", 5: "4", 7: "5"}, frozenset({0, 5, 7}), 0.2),
    ChordType("add9", "add9", {0: "R", 4: "3", 7: "5", 2: "9"}, frozenset({0, 4, 2}), 0.2),
    ChordType("open 5th", "5", {0: "R", 7: "5"}, frozenset({0, 7}), 0.1),
]

_FIGURE_SUFFIX = {"ø7": "m7b5", "°7": "dim7", "°": "dim", "7♭5": "7b5", "+": "+", "+7": "+7"}

# MusicXML <kind> values (as music21 reports them) -> our chord types.
_KIND_TO_TYPE = {
    "major": "major", "minor": "minor", "dominant": "barbershop 7th",
    "dominant-seventh": "barbershop 7th", "major-sixth": "major 6th",
    "minor-sixth": "minor 6th", "minor-seventh": "minor 7th",
    "half-diminished": "half-diminished 7th", "diminished-seventh": "diminished 7th",
    "dominant-ninth": "dominant 9th", "augmented-seventh": "augmented 7th",
    "major-seventh": "major 7th", "augmented": "augmented", "diminished": "diminished",
    "suspended-fourth": "sus4", "suspended-fourth-seventh": "7sus4", "power": "open 5th",
}
_TYPES_BY_NAME = {t.name: t for t in CHORD_TYPES}

# Barbershop basses sing the root or the 5th almost all the time.
_BASS_BONUS = {"R": 0.5, "5": 0.15, "3": 0.0, "4": -0.1, "6": -0.2, "7": -0.2, "9": -0.4}

# Fallback member names when a note doesn't fit a known chord type.
_GENERIC_ROLE = {0: "R", 1: "b9", 2: "9", 3: "3", 4: "3", 5: "4", 6: "b5",
                 7: "5", 8: "+5", 9: "6", 10: "7", 11: "7"}

_MISSING_TONE_PENALTY = 0.25
_CONTINUITY_BONUS = 0.15
_NCT_PENALTY = 0.2
_NCT_SHAPE_BONUS = 0.1
_NCT_BREAKS_CHORD_PENALTY = 0.4
_AMBIGUITY_MARGIN = 0.2
_UNUSUAL_SCORE = 0.5

# Chords that barbershop hardly uses for their own sake: they mostly turn up
# while a voice is on its way to a note of a plainer chord.
_PASSING_CHORDS = frozenset({"sus4", "7sus4", "add9", "major 7th", "open 5th"})

NCT_LABELS = {"p": "passing tone", "n": "neighbor tone", "x": "non-chord tone"}


@dataclass
class HarmonySlice:
    """One stretch of time in which no voice changes note."""

    offset: float
    duration: float
    measure: int | None
    beat: float
    root: m21pitch.Pitch | None
    chord_type: ChordType | None
    confidence: str                         # "high" or "low"
    reason: str                             # why confidence is low ("" if high)
    source: str                             # "analysis", "held", "score symbol", "none"
    pitches: dict[str, m21pitch.Pitch]      # sounding pitch per voice
    roles: dict[str, str]                   # chord member per sounding voice
    doubtful: frozenset[str] = frozenset()  # voices whose role may be wrong
    written: str = ""                       # suffix as written, for a symbol of no known type

    @property
    def suffix(self) -> str:
        if self.chord_type is not None:
            return self.chord_type.suffix
        return self.written or "?"

    @property
    def symbol(self) -> str:
        if self.root is None:
            return "N.C."
        return _display_name(self.root) + self.suffix

    @property
    def chord_key(self) -> tuple | None:
        if self.root is None:
            return None
        return (self.root.pitchClass, self.chord_type.name if self.chord_type else self.suffix)

    @property
    def where(self) -> str:
        beat = f"{round(self.beat, 2):g}"
        return f"m. {self.measure}, beat {beat}" if self.measure is not None else f"offset {self.offset:g}"


@dataclass
class HarmonyAnalysis:
    slices: list[HarmonySlice]
    # voice -> {offset of the note's start (tie chains merged): label}
    labels: dict[str, dict[float, str]] = field(default_factory=dict)

    def changes(self) -> list[HarmonySlice]:
        """Slices where the chord changes (where a chord symbol belongs)."""
        out, last = [], object()
        for s in self.slices:
            if s.chord_key != last:
                out.append(s)
                last = s.chord_key
        return out

    def flagged(self) -> list[HarmonySlice]:
        """Low-confidence slices, one per run of the same chord."""
        out, last = [], None
        for s in self.slices:
            if s.confidence == "low":
                marker = (s.chord_key, s.reason)
                if marker != last:
                    out.append(s)
                last = marker
            else:
                last = None
        return out


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------

def analyze_harmony(split: VoiceSplit, key_hint: m21key.Key | None = None,
                    use_score_symbols: bool = True) -> HarmonyAnalysis:
    """Identify the chord at every slice and each voice's role in it."""
    voices = [v for v in BARBERSHOP_PARTS if v in split.parts]
    segments = {v: _segments(split.parts[v]) for v in voices}
    locator = _Locator(split.parts[voices[0]], key_hint) if voices else None
    symbols = split.chord_symbols if use_score_symbols else []
    symbol_offsets = [o for o, _ in symbols]
    ended_symbol = -1  # index of the last written symbol the music has moved on from

    boundaries = sorted({round(t, 6) for segs in segments.values()
                         for s in segs for t in (s.start, s.end)})
    slices: list[HarmonySlice] = []
    pending_next: list[int] = []
    prev: HarmonySlice | None = None
    prev_count = 0

    for t0, t1 in zip(boundaries, boundaries[1:]):
        sounding = {v: seg for v in voices for seg in [_sounding_at(segments[v], t0)] if seg}
        if not sounding:
            continue
        measure, beat, key_ctx = locator.locate(t0) if locator else (None, 1.0, None)
        pitches = {v: seg.pitch for v, seg in sounding.items()}

        current = _symbol_at(symbol_offsets, t0)
        if current > ended_symbol and _has_moved_on(symbols[current][1], pitches, locator,
                                                    symbol_offsets[current], t0):
            ended_symbol = current
        if current > ended_symbol:
            symbol = symbols[current][1]
            sl = _slice_from_symbol(symbol, t0, t1, measure, beat, pitches)
        else:
            sl, needs_next = _analyze_slice(t0, t1, measure, beat, key_ctx, sounding,
                                            segments, prev, prev_count)
            if needs_next:
                pending_next.append(len(slices))
        slices.append(sl)
        prev, prev_count = sl, len(sounding)

    _resolve_from_next(slices, pending_next)
    _mark_suspect(slices, split.suspect_measures)
    return HarmonyAnalysis(slices, _note_labels(slices, segments))


_SUSPECT_REASON = "notes in this measure look misread (rhythm or staves); check against the original"


def _mark_suspect(slices: list[HarmonySlice], measures: set[int]) -> None:
    """Chords built from notes the splitter thinks the OMR misread can't be trusted."""
    for sl in slices:
        if sl.measure in measures and sl.pitches:
            sl.confidence = "low"
            sl.reason = _SUSPECT_REASON + (f"; {sl.reason}" if sl.reason else "")
            sl.doubtful = frozenset(sl.pitches)


# --------------------------------------------------------------------------
# Time slicing
# --------------------------------------------------------------------------

@dataclass
class _Seg:
    start: float
    end: float
    pitch: m21pitch.Pitch
    index: int = 0


def _segments(part: stream.Part) -> list[_Seg]:
    """Sounding notes of a monophonic part, with tie chains merged."""
    segs: list[_Seg] = []
    for n in part.flatten().notes:
        if isinstance(n, m21harmony.Harmony) or n.duration.isGrace:
            continue
        p = max(n.pitches, key=lambda x: x.ps) if isinstance(n, m21chord.Chord) else n.pitch
        start = round(float(n.offset), 6)
        end = round(start + float(n.quarterLength), 6)
        tied = n.tie is not None and n.tie.type in ("stop", "continue")
        if tied and segs and abs(segs[-1].end - start) < _EPS and segs[-1].pitch.ps == p.ps:
            segs[-1].end = end
            continue
        segs.append(_Seg(start, end, p, len(segs)))
    return segs


def _sounding_at(segs: list[_Seg], t: float) -> _Seg | None:
    starts = [s.start for s in segs]
    i = bisect.bisect_right(starts, t + _EPS) - 1
    if i >= 0 and segs[i].start <= t + _EPS < segs[i].end:
        return segs[i]
    return None


class _Locator:
    """Maps an offset to (measure number, beat, key in force)."""

    def __init__(self, part: stream.Part, key_hint: m21key.Key | None):
        self.rows = []
        ts = ks = None
        for m in part.getElementsByClass(stream.Measure):
            ts = m.timeSignature or ts
            ks = m.keySignature or ks
            beat_len = float(ts.beatDuration.quarterLength) if ts else 1.0
            k = ks.asKey() if ks is not None else key_hint
            self.rows.append((float(m.offset), m.number, float(m.paddingLeft), beat_len, k))
        self.starts = [r[0] for r in self.rows]
        self.key_hint = key_hint

    def bar_index(self, t: float) -> int:
        return bisect.bisect_right(self.starts, t + _EPS) - 1

    def locate(self, t: float):
        i = self.bar_index(t)
        if i < 0:
            return None, 1.0, self.key_hint
        start, number, pad, beat_len, k = self.rows[i]
        return number, 1 + (t - start + pad) / beat_len, k


# --------------------------------------------------------------------------
# Chord scoring
# --------------------------------------------------------------------------

@dataclass
class _Option:
    score: float
    root_pc: int
    chord_type: ChordType
    ncts: dict[str, str] = field(default_factory=dict)  # voice -> kind of non-chord tone
    source: str = "analysis"
    explained: bool = False  # the notes that follow confirm the non-chord tones

    @property
    def key(self) -> tuple[int, str]:
        return self.root_pc, self.chord_type.name

    def is_complete(self, pcs: set[int]) -> bool:
        """Whether every note is a chord tone and no chord tone is missing."""
        return {(pc - self.root_pc) % 12 for pc in pcs} == set(self.chord_type.tones)


def _fit(root: int, ct: ChordType, pcs: set[int], bass_pc: int | None,
         key_ctx: m21key.Key | None, prev_key: tuple | None, strict: bool = True) -> float | None:
    rel = {(pc - root) % 12 for pc in pcs}
    if not rel <= ct.tones.keys():
        return None
    if strict and not ct.required <= rel:
        return None
    if not strict and 0 not in rel and len(rel) < 2:
        return None
    score = ct.prior - _MISSING_TONE_PENALTY * len(set(ct.tones) - rel)
    if bass_pc is not None:
        score += _BASS_BONUS.get(ct.tones[(bass_pc - root) % 12], 0.0)
    if key_ctx is not None:
        diatonic = {p.pitchClass for p in key_ctx.pitches}
        if root in diatonic:
            score += 0.1
        if ct.dominant and root in {(d + 7) % 12 for d in diatonic}:
            score += 0.1
    if prev_key == (root, ct.name):
        score += _CONTINUITY_BONUS
    return score


def _preference(bass_pc: int | None):
    """Best score first; ties go to the root nearest above the bass.

    Without a rule of its own a tie falls to whichever pitch class has the
    lower number, and the same chord reads differently after transposing.
    """
    return lambda o: (-round(o.score, 6), (o.root_pc - (bass_pc or 0)) % 12)


def _candidates(pcs: set[int], bass_pc: int | None, key_ctx, prev_key) -> list[_Option]:
    out = []
    for root in pcs:  # every template includes its root
        for ct in CHORD_TYPES:
            s = _fit(root, ct, pcs, bass_pc, key_ctx, prev_key)
            if s is not None:
                out.append(_Option(s, root, ct))
    out.sort(key=_preference(bass_pc))
    return out


def _carry(prev: HarmonySlice | None, pcs: set[int], bass_pc, key_ctx) -> _Option | None:
    """Keep the previous chord if it explains these notes (a voice dropped out)."""
    if prev is None or prev.root is None or prev.chord_type is None:
        return None
    root = prev.root.pitchClass
    s = _fit(root, prev.chord_type, pcs, bass_pc, key_ctx, prev.chord_key, strict=False)
    if s is None:
        return None
    return _Option(s, root, prev.chord_type, source="held")


def _bass_pc(pitches: dict[str, m21pitch.Pitch]) -> int | None:
    if "Bass" in pitches:
        return pitches["Bass"].pitchClass
    if not pitches:
        return None
    return min(pitches.values(), key=lambda p: p.ps).pitchClass


def _nct_kind(segs: list[_Seg], seg: _Seg) -> str | None:
    """Classify a note by its melodic shape: 'p', 'n', 'x', or None if leapt both ways."""
    before = segs[seg.index - 1] if seg.index > 0 else None
    after = segs[seg.index + 1] if seg.index + 1 < len(segs) else None
    approach = seg.pitch.ps - before.pitch.ps if before and abs(before.end - seg.start) < _EPS else None
    depart = after.pitch.ps - seg.pitch.ps if after and abs(after.start - seg.end) < _EPS else None
    step_in = approach is not None and 0 < abs(approach) <= 2
    step_out = depart is not None and 0 < abs(depart) <= 2
    if step_in and step_out:
        return "p" if (approach > 0) == (depart > 0) else "n"
    if step_in or step_out or depart == 0:
        return "x"
    return None


def _analyze_slice(t0, t1, measure, beat, key_ctx, sounding: dict[str, _Seg],
                   segments: dict[str, list[_Seg]], prev: HarmonySlice | None,
                   prev_count: int) -> tuple[HarmonySlice, bool]:
    pitches = {v: seg.pitch for v, seg in sounding.items()}
    pcs = {p.pitchClass for p in pitches.values()}
    prev_key = prev.chord_key if prev else None

    def make(opt: _Option | None, confidence="high", reason="", doubtful=None) -> HarmonySlice:
        if opt is None:
            return HarmonySlice(t0, t1 - t0, measure, beat, None, None, "high", "", "none", pitches, {})
        if doubtful is None:
            doubtful = frozenset(pitches) if confidence == "low" else frozenset()
        root = _spell_root(opt.root_pc, pitches, key_ctx)
        return HarmonySlice(t0, t1 - t0, measure, beat, root, opt.chord_type, confidence,
                            reason, opt.source, pitches, _roles_for(opt, pitches), doubtful)

    # A single voice, or everyone on one pitch class: there is no chord.
    if len(sounding) == 1 or len(pcs) == 1:
        return make(None), False

    bass = _bass_pc(pitches)
    if len(pcs) == 2:
        held = _carry(prev, pcs, bass, key_ctx)
        if held:
            return make(held), False
        options = _candidates(pcs, bass, key_ctx, prev_key)
        best = options[0] if options else None
        return make(best, "low", "only two different notes sounding"), True

    options = _candidates(pcs, bass, key_ctx, prev_key)
    if prev_count > len(sounding) or not options:
        held = _carry(prev, pcs, bass, key_ctx)
        if held and all(o.key != held.key for o in options):
            options.append(held)

    stands = any(o.is_complete(pcs) and o.chord_type.name not in _PASSING_CHORDS for o in options)

    # Try reading one moving voice as a passing/neighbor tone over the others.
    for v, seg in sounding.items():
        others = {u: s for u, s in sounding.items() if u != v}
        if not others or (seg.end - seg.start) >= min(s.end - s.start for s in others.values()) - _EPS:
            continue
        kind = _nct_kind(segments[v], seg)
        if kind is None:
            continue
        rem_pitches = {u: s.pitch for u, s in others.items()}
        rem_pcs = {p.pitchClass for p in rem_pitches.values()}
        if len(rem_pcs) < 2:
            continue
        rem_bass = _bass_pc(rem_pitches)
        rem = _candidates(rem_pcs, rem_bass, key_ctx, prev_key)
        held = _carry(prev, rem_pcs, rem_bass, key_ctx)
        if held:
            rem.append(held)
        if not rem:
            continue
        best_rem = max(rem, key=lambda o: o.score)
        score = best_rem.score - _NCT_PENALTY + (_NCT_SHAPE_BONUS if kind in ("p", "n") else 0.0)
        if stands and not best_rem.is_complete(rem_pcs):
            # The four notes are a whole chord; without this one they are not.
            score -= _NCT_BREAKS_CHORD_PENALTY
        if any(o.root_pc == best_rem.root_pc and o.chord_type.dominant and o.is_complete(pcs) for o in options):
            continue  # a 7th that passes by is still the chord's 7th
        options.append(_Option(score, best_rem.root_pc, best_rem.chord_type, {v: kind}, best_rem.source))

    if not options or max(options, key=lambda o: o.score).chord_type.name in _PASSING_CHORDS:
        options += _resolving(sounding, segments, bass, key_ctx, prev, prev_key)

    if not options:
        return _fallback_slice(t0, t1, measure, beat, pitches, key_ctx), False

    options.sort(key=_preference(bass))
    best = options[0]
    rival = next((o for o in options[1:] if o.key != best.key), None)

    if rival is not None and best.score - rival.score < _AMBIGUITY_MARGIN:
        # Only a problem for singers if someone's role differs between readings.
        best_roles, rival_roles = _roles_for(best, pitches), _roles_for(rival, pitches)
        doubtful = frozenset(v for v in pitches if best_roles[v] != rival_roles[v])
        if doubtful:
            rival_root = _spell_root(rival.root_pc, pitches, key_ctx)
            reason = f"could also be {_display_name(rival_root)}{rival.chord_type.suffix}"
            return make(best, "low", reason, doubtful), False
    if best.score < _UNUSUAL_SCORE:
        return make(best, "low", f"unusual chord ({best.chord_type.name})"), False
    if best.ncts and not best.explained and best.key != prev_key:
        [(voice, kind)] = best.ncts.items()
        reason = f"guessed {voice}'s note is a {NCT_LABELS[kind]}"
        return make(best, "low", reason), False
    return make(best), False


def _resolving(sounding: dict[str, _Seg], segments: dict[str, list[_Seg]], bass, key_ctx,
               prev: HarmonySlice | None, prev_key) -> list[_Option]:
    """Readings in which one or two voices are on their way to a chord tone.

    Two patterns, each confirmed by the notes that follow:

    * a suspension: one voice falls by step into the chord the others sing
      (a 4th to the 3rd, a 9th to the root);
    * two voices passing together through a chord the others keep.
    """
    out = []
    for v, seg in sounding.items():
        after = _next_note(segments[v], seg)
        if after is None or not 0 < seg.pitch.ps - after.pitch.ps <= 2:
            continue
        others = {u: s for u, s in sounding.items() if u != v}
        later = {u: x for u, segs in segments.items() if u in others for x in [_sounding_at(segs, seg.end)] if x}
        goal = {s.pitch.pitchClass for s in others.values()} | {after.pitch.pitchClass}
        then = {s.pitch.pitchClass for s in later.values()} | {after.pitch.pitchClass}
        resolved_bass = after.pitch.pitchClass if v == "Bass" else bass
        for o in _candidates(goal, resolved_bass, key_ctx, prev_key):
            tones = {(o.root_pc + r) % 12 for r in o.chord_type.tones}
            if o.chord_type.name in _PASSING_CHORDS or seg.pitch.pitchClass in tones or not then <= tones:
                continue
            out.append(_Option(o.score - _NCT_SHAPE_BONUS, o.root_pc, o.chord_type,
                               {v: _nct_kind(segments[v], seg) or "x"}, explained=True))

    if prev is not None and prev.chord_type is not None and len(sounding) == 4:
        tones = {(prev.root.pitchClass + r) % 12 for r in prev.chord_type.tones}
        movers = {v: _nct_kind(segments[v], seg) for v, seg in sounding.items()
                  if seg.pitch.pitchClass not in tones}
        if len(movers) == 2 and set(movers.values()) <= {"p", "n"}:
            arrivals = [_next_note(segments[v], sounding[v]) for v in movers]
            if all(a.pitch.pitchClass in tones for a in arrivals):
                stay = {s.pitch.pitchClass for v, s in sounding.items() if v not in movers}
                held = _carry(prev, stay, None, key_ctx)
                if held:
                    out.append(_Option(held.score, held.root_pc, held.chord_type, movers, "held", explained=True))
    return out


def _next_note(segs: list[_Seg], seg: _Seg) -> _Seg | None:
    """The note a voice moves to with no rest in between."""
    after = segs[seg.index + 1] if seg.index + 1 < len(segs) else None
    return after if after and abs(after.start - seg.end) < _EPS else None


def _roles_for(opt: _Option, pitches: dict[str, m21pitch.Pitch]) -> dict[str, str]:
    roles = {}
    for v, p in pitches.items():
        if v in opt.ncts:
            roles[v] = opt.ncts[v]
        else:
            rel = (p.pitchClass - opt.root_pc) % 12
            roles[v] = opt.chord_type.tones.get(rel, _GENERIC_ROLE[rel])
    return roles


def _fallback_slice(t0, t1, measure, beat, pitches, key_ctx) -> HarmonySlice:
    """Nothing in the barbershop vocabulary fits: best effort from music21."""
    c = m21chord.Chord(list(pitches.values()))
    root = c.root()
    roles = {v: _GENERIC_ROLE[(p.pitchClass - root.pitchClass) % 12] for v, p in pitches.items()}
    names = " ".join(sorted({_display_name(p) for p in pitches.values()}))
    return HarmonySlice(t0, t1 - t0, measure, beat, root, None, "low",
                        f"unrecognized chord ({names}); check for wrong notes",
                        "analysis", pitches, roles, frozenset(pitches))


def _resolve_from_next(slices: list[HarmonySlice], pending: list[int]) -> None:
    """Two-note moments with no chord before them (pickups): borrow the next chord."""
    for i in pending:
        sl = slices[i]
        nxt = next((s for s in slices[i + 1:] if s.chord_type is not None), None)
        if nxt is None:
            continue
        root = nxt.root.pitchClass
        rels = {v: (p.pitchClass - root) % 12 for v, p in sl.pitches.items()}
        if all(r in nxt.chord_type.tones for r in rels.values()):
            sl.root, sl.chord_type, sl.source = nxt.root, nxt.chord_type, "held"
            sl.confidence, sl.reason, sl.doubtful = "high", "", frozenset()
            sl.roles = {v: nxt.chord_type.tones[r] for v, r in rels.items()}


# --------------------------------------------------------------------------
# Chord symbols already in the score
# --------------------------------------------------------------------------

def _symbol_at(offsets: list[float], t: float) -> int:
    """Index of the last symbol written at or before ``t``, -1 if there is none."""
    return bisect.bisect_right(offsets, t + _EPS) - 1


def _has_moved_on(cs: m21harmony.ChordSymbol, pitches, locator: _Locator,
                  written_at: float, t: float) -> bool:
    """Whether the harmony has left a chord that was written in an earlier bar.

    A symbol rules its own bar whatever the notes say: that is how a singer
    corrects a label.  After that it holds only while the notes still belong
    to it, so a few symbols in an otherwise unmarked score (one correction,
    say) don't rename everything up to the next one.
    """
    if locator.bar_index(written_at) == locator.bar_index(t):
        return False
    if isinstance(cs, m21harmony.NoChord) or cs.root() is None:
        return len({p.pitchClass for p in pitches.values()}) > 1
    tones = {p.pitchClass for p in cs.pitches}
    return not {p.pitchClass for p in pitches.values()} <= tones


def _slice_from_symbol(cs: m21harmony.ChordSymbol, t0, t1, measure, beat, pitches) -> HarmonySlice:
    if isinstance(cs, m21harmony.NoChord) or cs.root() is None:
        return HarmonySlice(t0, t1 - t0, measure, beat, None, None, "high", "", "score symbol", pitches, {})
    root = cs.root()
    # Match on the symbol's actual pitches first: "Cm7b5" reports kind
    # "minor-seventh" plus a modification, so the kind alone can mislead.
    rel = frozenset((p.pitchClass - root.pitchClass) % 12 for p in cs.pitches)
    ct = next((t for t in CHORD_TYPES if frozenset(t.tones) == rel), None)
    if ct is None:
        ct = _TYPES_BY_NAME.get(_KIND_TO_TYPE.get(cs.chordKind, ""))
    roles = {}
    for v, p in pitches.items():
        r = (p.pitchClass - root.pitchClass) % 12
        roles[v] = ct.tones.get(r, "x") if ct else _GENERIC_ROLE[r]
    written = "" if ct else _written_suffix(cs)
    return HarmonySlice(t0, t1 - t0, measure, beat, root, ct, "high", "", "score symbol", pitches,
                        roles, written=written)


def _written_suffix(cs: m21harmony.ChordSymbol) -> str:
    """The arranger's own text after the root, e.g. "maj9"."""
    figure = (cs.figure or "").split("/")[0]
    return cs.chordKindStr or figure.removeprefix(cs.root().name)


# --------------------------------------------------------------------------
# Labels per note
# --------------------------------------------------------------------------

def _note_labels(slices: list[HarmonySlice], segments: dict[str, list[_Seg]]) -> dict[str, dict[float, str]]:
    """One label per sung note; a held note whose role changes reads '5→7'."""
    labels: dict[str, dict[float, str]] = {}
    offsets = [sl.offset for sl in slices]
    for v, segs in segments.items():
        out = {}
        for seg in segs:
            runs: list[list] = []  # [role, doubtful]
            lo = bisect.bisect_left(offsets, seg.start - _EPS)
            hi = bisect.bisect_left(offsets, seg.end - _EPS)
            for sl in slices[lo:hi]:
                role = sl.roles.get(v)
                if not role:
                    continue
                if runs and runs[-1][0] == role:
                    runs[-1][1] |= v in sl.doubtful
                else:
                    runs.append([role, v in sl.doubtful])
            if runs:
                out[seg.start] = "→".join(r + ("?" if d else "") for r, d in runs)
        labels[v] = out
    return labels


# --------------------------------------------------------------------------
# Spelling
# --------------------------------------------------------------------------

_FLAT_NAMES = ["C", "D-", "D", "E-", "E", "F", "G-", "G", "A-", "A", "B-", "B"]
_SHARP_NAMES = ["C", "C#", "D", "E-", "E", "F", "F#", "G", "G#", "A", "B-", "B"]


def _spell_root(pc: int, pitches: dict[str, m21pitch.Pitch], key_ctx) -> m21pitch.Pitch:
    """Spell the root the way the score spells it, else by the key."""
    for p in pitches.values():
        if p.pitchClass == pc:
            return m21pitch.Pitch(p.name)
    flats = key_ctx is not None and key_ctx.sharps < 0
    return m21pitch.Pitch((_FLAT_NAMES if flats else _SHARP_NAMES)[pc])


def _display_name(p: m21pitch.Pitch) -> str:
    return p.name.replace("-", "b")
