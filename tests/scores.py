"""MusicXML the way notation programs write it, for tests.

``tests.helpers`` builds scores through music21; these are written out by
hand, so they hold what real exports hold and music21's own output doesn't:
navigation marks on the top staff only, split bars numbered "X1", stems.
"""

from __future__ import annotations

import re

VOICES = "TLBS"
_TYPES = {4: ("whole", 0), 3: ("half", 1), 2: ("half", 0), 1: ("quarter", 0), .5: ("eighth", 0)}

C, F, G7 = "C4 G3 E3 C3", "C4 A3 F3 F2", "D4 F3 B2 G2"

FORWARD = '<barline location="left"><repeat direction="forward"/></barline>'
BACKWARD = '<barline location="right"><repeat direction="backward"/></barline>'


def bar(chord: str, beats: float = 4, **extra) -> dict:
    """One bar holding a single chord, "tenor lead bari bass"."""
    return {**{v: [(p, beats)] for v, p in zip(VOICES, chord.split())}, **extra}


def ending(number: int, kind: str = "start", repeat: bool = False) -> str:
    side = "left" if kind == "start" else "right"
    back = '<repeat direction="backward"/>' if repeat else ""
    return f'<barline location="{side}"><ending number="{number}" type="{kind}"/>{back}</barline>'


def sign(name: str) -> str:
    return f"<direction><direction-type><{name}/></direction-type></direction>"


def words(text: str) -> str:
    return f"<direction><direction-type><words>{text}</words></direction-type></direction>"


def symbol(step: str, kind: str, text: str = "") -> str:
    return f'<harmony><root><root-step>{step}</root-step></root><kind text="{text}">{kind}</kind></harmony>'


def _note(name, beats, voice, stem) -> str:
    kind, dots = _TYPES[beats]
    if name is None:
        pitch = "<rest/>"
    else:
        step, alter, octave = re.fullmatch(r"([A-G])([#b]?)(\d)", name).groups()
        alter = f"<alter>{1 if alter == '#' else -1}</alter>" if alter else ""
        pitch = f"<pitch><step>{step}</step>{alter}<octave>{octave}</octave></pitch>"
    # Whole notes and rests have no stem, in print or in the file.
    stem = f"<stem>{stem}</stem>" if name and stem and beats < 4 else ""
    return (f"<note>{pitch}<duration>{int(beats * 4)}</duration><voice>{voice}</voice>"
            f"<type>{kind}</type>{'<dot/>' * dots}{stem}</note>")


def musicxml(bars: list[dict], staves: int = 2, names: list[str] | None = None, key: int = 0,
             extra_first: str = "") -> str:
    """A score from ``bar`` dicts.

    Besides the voices T/L/B/S a bar may hold ``number``, ``left``/``right``
    (barlines), ``top``/``top_end`` (on the first staff only, before/after
    its notes) and ``key``.  ``extra_first`` names a staff added on top.
    """
    if staves == 2:
        layout = [("TL", "G"), ("BS", "F")]
        names = names or ["Tenor/Lead", "Bari/Bass"]
    else:
        layout = [("T", "G"), ("L", "G"), ("B", "F"), ("S", "F")]
        names = names or ["Tenor", "Lead", "Baritone", "Bass"]
    if extra_first:
        layout, names = [("X", "G"), *layout], [extra_first, *names]
    heads = "".join(f'<score-part id="P{i}"><part-name>{n}</part-name></score-part>'
                    for i, n in enumerate(names))
    body = "".join(f'<part id="P{i}">{_part(bars, voices, clef, i == 0, key)}</part>'
                   for i, (voices, clef) in enumerate(layout))
    return ('<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
            f"<work><work-title>Test</work-title></work><part-list>{heads}</part-list>{body}</score-partwise>")


def _part(bars, voices, clef, top, key) -> str:
    out = ""
    for i, b in enumerate(bars):
        out += f'<measure number="{b.get("number", i + 1)}">{b.get("left", "")}'
        if i == 0:
            line = 2 if clef == "G" else 4
            out += (f"<attributes><divisions>4</divisions><key><fifths>{key}</fifths></key>"
                    "<time><beats>4</beats><beat-type>4</beat-type></time>"
                    f"<clef><sign>{clef}</sign><line>{line}</line></clef></attributes>")
        elif "key" in b:
            out += f"<attributes><key><fifths>{b['key']}</fifths></key></attributes>"
        out += b.get("top", "") if top else ""
        for n, v in enumerate(voices):
            notes = b.get(v) or [("C5", sum(d for _, d in b["T"]))]
            if n:
                out += f"<backup><duration>{int(sum(d for _, d in notes) * 4)}</duration></backup>"
            stem = ("up", "down")[n] if len(voices) == 2 else ""
            out += "".join(_note(p, d, n + 1, stem) for p, d in notes)
        out += (b.get("top_end", "") if top else "") + b.get("right", "") + "</measure>"
    return out
