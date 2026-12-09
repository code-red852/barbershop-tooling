"""Write chord-member labels into a study score.

The output is a 4-staff score (one staff per part, whatever the original
layout was), with:

* the chord symbol above the top staff wherever the chord changes, and
* each chosen part's role (R/3/5/7/6/9, p/n/x for non-chord tones, "5→7"
  when a held note's role changes, "?" where the call is doubtful) as an
  extra lyric line under its notes.  Existing lyrics are kept.
"""

from __future__ import annotations

import copy

from music21 import expressions, harmony, metadata, stream

from src.chord_analysis import HarmonyAnalysis
from src.voices import VoiceSplit

LEGEND = (
    "R root · 3 third · 5 fifth · 7 seventh · 6 sixth · 9 ninth · "
    "p passing · n neighbor · x non-chord tone · 5→7 role changes on a held note · "
    "? check this one"
)
SHORT_LEGEND = "R 3 5 7 6 9 = chord member · p n x = non-chord tone · ? = check"

# Chord types that LilyPond's musicxml2ly drops or misnames ("C5", "C7sus4"
# vanish; "Cadd9" prints as "C9"): write these as plain text instead.
_TEXT_ONLY_TYPES = {"open 5th", "7sus4", "add9"}

# Placeholder metadata music21 adds to scores that had none.
_PLACEHOLDERS = {"Music21 Fragment", "Music21"}


def annotate_score(split: VoiceSplit, analysis: HarmonyAnalysis, which: str = "Lead",
                   source_metadata: metadata.Metadata | None = None) -> stream.Score:
    """Return a new 4-staff score with chord symbols and role labels.

    ``which`` is a part name ("Tenor", "Lead", "Baritone", "Bass") or "All".
    """
    targets = list(split.parts) if which == "All" else [which]
    out = stream.Score()
    out.insert(0, _metadata(source_metadata, which))

    for name, part in split.parts.items():
        p = copy.deepcopy(part)
        if name in targets:
            _add_labels(p, analysis.labels.get(name, {}))
        out.insert(0, p)

    if out.parts:
        _add_chord_symbols(out.parts[0], analysis)
    return out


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


def _add_labels(part: stream.Part, labels: dict[float, str]) -> None:
    notes = [n for n in part.flatten().notes if not isinstance(n, harmony.Harmony)]
    used = [lyr.number for n in notes for lyr in n.lyrics if lyr.number]
    line = max(used, default=0) + 1
    for n in notes:
        if n.tie is not None and n.tie.type in ("stop", "continue"):
            continue
        text = labels.get(round(float(n.offset), 6))
        if text:
            n.addLyric(text, lyricNumber=line)


def _add_chord_symbols(top: stream.Part, analysis: HarmonyAnalysis) -> None:
    measures = list(top.getElementsByClass(stream.Measure))
    if not measures:
        return
    first = True
    for sl in analysis.changes():
        m = top.getElementAtOrBefore(sl.offset, [stream.Measure]) or measures[0]
        local = sl.offset - float(m.offset)
        if sl.root is None:
            if first:  # no "N.C." before the first chord; pickups are obviously unaccompanied
                continue
            symbol = harmony.NoChord()
        elif sl.chord_type is None or sl.chord_type.name in _TEXT_ONLY_TYPES:
            # Unrecognized (best guess + "?") or not renderable as a chord symbol.
            symbol = expressions.TextExpression(sl.symbol + ("?" if sl.chord_type is None else ""))
            symbol.placement = "above"
        else:
            symbol = harmony.ChordSymbol(sl.root.name + sl.chord_type.figure_suffix)
        m.insert(local, symbol)
        first = False
