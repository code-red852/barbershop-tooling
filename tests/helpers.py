"""Build small barbershop scores in code for tests.

Scores are written to MusicXML and parsed back, so tests exercise the same
parsing path as an uploaded file.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from music21 import clef, converter, harmony, key, layout, meter, note, stream, tempo

VOICES = ["Tenor", "Lead", "Baritone", "Bass"]

# A voice line: [(pitch name or None for a rest, quarterLength), ...]
Line = list[tuple[str | None, float]]


def homophonic(rows: list[tuple[str | None, str | None, str | None, str | None, float]]) -> dict[str, Line]:
    """Rows of (tenor, lead, bari, bass, quarterLength) -> per-voice lines."""
    lines: dict[str, Line] = {v: [] for v in VOICES}
    for *pitches, ql in rows:
        for v, p in zip(VOICES, pitches):
            lines[v].append((p, ql))
    return lines


def _line_part(line: Line, clf, ts: str, key_sharps: int, bpm: int | None,
               lyrics: list[str] | None = None) -> stream.Part:
    p = stream.Part()
    p.append(clf)
    p.append(key.KeySignature(key_sharps))
    p.append(meter.TimeSignature(ts))
    if bpm:
        p.append(tempo.MetronomeMark(number=bpm))
    words = iter(lyrics or [])
    for name, ql in line:
        if name is None:
            p.append(note.Rest(quarterLength=ql))
            continue
        n = note.Note(name, quarterLength=ql)
        word = next(words, None)
        if word:
            n.addLyric(word)
        p.append(n)
    return p.makeNotation()


def build_score(lines: dict[str, Line], layout_kind: str = "2-staff", key_sharps: int = 0,
                ts: str = "4/4", bpm: int | None = None, names: dict[str, str] | None = None,
                chord_symbols: list[tuple[float, str]] | None = None,
                lyrics: dict[str, list[str]] | None = None,
                roundtrip: bool = True) -> stream.Score:
    """Build a 2-staff (T/L, Br/Bs with two voices each) or 4-staff score."""
    clefs = {"Tenor": clef.Treble8vbClef, "Lead": clef.Treble8vbClef,
             "Baritone": clef.BassClef, "Bass": clef.BassClef}
    parts = {v: _line_part(lines[v], clefs[v](), ts, key_sharps, bpm, (lyrics or {}).get(v))
             for v in VOICES}
    score = stream.Score()

    if layout_kind == "4-staff":
        for v in VOICES:
            parts[v].partName = (names or {}).get(v, v)
            score.insert(0, parts[v])
    else:
        staves = []
        for upper, lower, label in [("Tenor", "Lead", "Tenor/Lead"), ("Baritone", "Bass", "Bari/Bass")]:
            staff = stream.PartStaff()
            staff.partName = (names or {}).get(label, label)
            for mu, ml in zip(parts[upper].getElementsByClass(stream.Measure),
                              parts[lower].getElementsByClass(stream.Measure)):
                m = stream.Measure(number=mu.number)
                for e in mu.getElementsNotOfClass(note.GeneralNote):
                    m.insert(e.offset, e)
                for vid, src in (("1", mu), ("2", ml)):
                    voice = stream.Voice(id=vid)
                    for n in src.notesAndRests:
                        voice.insert(n.offset, n)
                    m.insert(0, voice)
                staff.append(m)
            staves.append(staff)
            score.insert(0, staff)
        score.insert(0, layout.StaffGroup(staves, symbol="brace"))

    if chord_symbols:
        top = score.parts[0]
        for offset, figure in chord_symbols:
            m = top.getElementAtOrBefore(offset, [stream.Measure])
            m.insert(offset - m.offset, harmony.ChordSymbol(figure))

    return roundtrip_score(score) if roundtrip else score


def roundtrip_score(score: stream.Score) -> stream.Score:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "score.musicxml"
        score.write("musicxml", fp=str(path))
        return converter.parse(str(path))


def demo_progression() -> dict[str, Line]:
    """An original 5-bar barbershop-style progression in C (sounding pitches).

    m.1 C -> A7 under a held lead G (5 -> 7), m.2 D7 -> G7, m.3 C with a lead
    passing tone, m.4 Fm6 -> C, m.5 final C.
    """
    return {
        "Tenor": [("C4", 2), ("C#4", 2), ("C4", 2), ("B3", 2), ("E4", 4),
                  ("D4", 2), ("C4", 2), ("E4", 4)],
        "Lead": [("G3", 4), ("A3", 2), ("F3", 2), ("E3", 1), ("F3", 1), ("G3", 2),
                 ("A-3", 2), ("G3", 2), ("C4", 4)],
        "Baritone": [("E3", 2), ("E3", 2), ("F#3", 2), ("D3", 2), ("G3", 4),
                     ("C3", 2), ("E3", 2), ("G3", 4)],
        "Bass": [("C3", 2), ("A2", 2), ("D3", 2), ("G2", 2), ("C3", 4),
                 ("F2", 2), ("C3", 2), ("C3", 4)],
    }


DEMO_LYRICS = {"Lead": ["Oh", "my", "sweet", "har", "mo", "ny", "ring", "on", "home"]}
