"""Title block and verse numbers of the plain score PDF (``score_to_pdf``).

music21 makes up header text: the file name as the movement title when a
file has none, "Music21 Fragment" when a score has no title, and the composer
"Music21".  musicxml2ly prints all of it, and puts "1." before the first
lyric line of every voice.  These tests read the LilyPond source to check
that none of that reaches the page, while real titles, composers and verse
numbers do.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from music21 import converter, key

from src.annotate import annotate_score, study_engraving
from src.chord_analysis import analyze_harmony
from src.score_processor import (_without_lone_verse_number, _without_placeholder_header,
                                 load_score, score_title, score_to_pdf)
from src.voices import split_voices
from tests.helpers import DEMO_LYRICS, build_score, demo_progression

needs_lilypond = pytest.mark.skipif(not (shutil.which("lilypond") and shutil.which("musicxml2ly")),
                                    reason="LilyPond not installed")

VERSE_TWO = ["Sing", "it", "a", "gain", "my", "dear", "old", "friends", "now"]


def _lilypond_source(score, tmp_path, monkeypatch, **engraving) -> str:
    """Engrave ``score`` with ``score_to_pdf`` and return the LilyPond source it used.

    ``score_to_pdf`` deletes its intermediates, so the .ly is read on its way
    into LilyPond.
    """
    sources = []
    run = subprocess.run

    def keep_lilypond_source(cmd, *args, **kwargs):
        if "--pdf" in cmd:  # the LilyPond call
            sources.append(Path(cmd[-1]).read_text())
        return run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", keep_lilypond_source)
    pdf, error = score_to_pdf(score, tmp_path / "out.pdf", **engraving)
    assert pdf is not None, error
    assert pdf.read_bytes().startswith(b"%PDF")
    return sources[0]


# A header field: musicxml2ly quotes a value unless it is all letters, and puts
# a long one on the line after the "=".
_HEADER_FIELD = re.compile(r'^\s*(\w+) =\s*("(?:[^"\\]|\\.)*"|\S+)', re.M)


def _header(ly: str) -> dict[str, str]:
    """The ``\\header`` fields of musicxml2ly output, without their quotes."""
    block = re.search(r"\\header \{(.*?)\n\s*\}", ly, re.S)
    if block is None:
        return {}
    return {k: v[1:-1] if v.startswith('"') else v
            for k, v in _HEADER_FIELD.findall(block.group(1))}


def _musescore_style(path: Path, title: str | None = "Chord First", movement: str | None = None,
                     composer: str | None = None) -> Path:
    """Write the demo (one verse of lyrics, on the Lead) with a MuseScore export's header.

    MuseScore writes the score's title as <work-title>, a <movement-title>
    only if one was set, and a composer only if there is one.  The file must
    not be called score.musicxml: musicxml2ly names its input file (the
    engraving copy, score.musicxml) in a comment at the top of the .ly.
    """
    score = build_score(demo_progression(), lyrics=DEMO_LYRICS)
    score.metadata.title = title
    score.metadata.composer = composer
    score.write("musicxml", fp=str(path))
    xml = path.read_text()
    xml = re.sub(r"[ \t]*<movement-title>[^<]*</movement-title>\n", "", xml)
    xml = re.sub(r'[ \t]*<creator type="composer">Music21</creator>\n', "", xml)
    if movement:
        xml = xml.replace("<identification>",
                          f"<movement-title>{movement}</movement-title>\n  <identification>", 1)
    path.write_text(xml)
    return path


# --------------------------------------------------------------------------
# The LilyPond source of the PDF
# --------------------------------------------------------------------------

@needs_lilypond
def test_single_verse_score_without_movement_title_has_no_placeholders(tmp_path, monkeypatch):
    """A MuseScore export usually has no <movement-title>: music21 used the file
    name instead, which was printed as the subtitle, under the real title."""
    path = _musescore_style(tmp_path / "chord_first.musicxml")
    ly = _lilypond_source(load_score(str(path)), tmp_path, monkeypatch)
    header = _header(ly)
    assert header.get("title") == "Chord First"
    assert "subtitle" not in header
    assert "chord_first.musicxml" not in ly
    assert "Music21" not in ly  # no "Music21 Fragment", no composer "Music21"
    assert "\\set stanza" not in ly  # one verse: no "1." before "Oh"
    # The lyrics themselves are all still there.
    lyrics = re.search(r"\\lyricmode \{(.*?)\}", ly, re.S).group(1)
    assert re.sub(r"\\set \w+ = ##[tf]|\\skip\d+", " ", lyrics).split() == DEMO_LYRICS["Lead"]


@needs_lilypond
@pytest.mark.parametrize("via_file", [True, False], ids=["loaded-file", "in-memory"])
def test_score_written_by_music21_has_no_music21_fragment(tmp_path, monkeypatch, via_file):
    """With no title or movement name, music21 writes "Music21 Fragment" as the
    movement title, which musicxml2ly printed as the title."""
    score = build_score(demo_progression(), lyrics=DEMO_LYRICS)
    if via_file:
        path = tmp_path / "demo.musicxml"
        score.write("musicxml", fp=str(path))
        assert "<movement-title>Music21 Fragment</movement-title>" in path.read_text()
        score = load_score(str(path))
    ly = _lilypond_source(score, tmp_path, monkeypatch)
    assert "Music21" not in ly
    assert "title" not in _header(ly)
    assert "\\set stanza" not in ly


@needs_lilypond
@pytest.mark.parametrize("title, movement, composer, printed", [
    ("Chord First", "Tag Ending", "Ann Arranger",
     {"title": "Chord First", "subtitle": "Tag Ending", "composer": "Ann Arranger"}),
    (None, "Tag Ending", None,  # the movement title is the only title
     {"title": "Tag Ending", "subtitle": None, "composer": None}),
], ids=["work-and-movement-title", "movement-title-only"])
def test_real_titles_and_composer_are_kept(tmp_path, monkeypatch, title, movement, composer,
                                           printed):
    path = _musescore_style(tmp_path / "chord_first.musicxml", title, movement, composer)
    header = _header(_lilypond_source(load_score(str(path)), tmp_path, monkeypatch))
    assert {field: header.get(field) for field in printed} == printed


@needs_lilypond
def test_multi_verse_numbers_are_kept(tmp_path, monkeypatch):
    score = build_score(demo_progression(), "4-staff", lyrics=DEMO_LYRICS)
    lead = next(p for p in score.parts if p.partName == "Lead")
    for n, word in zip(lead.recurse().notes, VERSE_TWO):
        n.addLyric(word, lyricNumber=2)
    ly = _lilypond_source(score, tmp_path, monkeypatch)
    assert '\\set stanza = "1."' in ly and '\\set stanza = "2."' in ly


@needs_lilypond
def test_study_score_keeps_its_legend_and_has_no_verse_numbers(tmp_path, monkeypatch):
    """The study score's movement title is its label legend; its extra lyric
    lines are labels, not verses (``_study_layout`` drops their numbers)."""
    score = build_score(demo_progression(), lyrics=DEMO_LYRICS)
    split = split_voices(score)
    analysis = analyze_harmony(split, key.Key("C"))
    ly = _lilypond_source(annotate_score(split, analysis, "Tenor", score.metadata), tmp_path,
                          monkeypatch, **study_engraving(split, analysis, "Tenor"))
    assert _header(ly)["subtitle"].startswith("Chord roles, Tenor:")
    assert "\\set stanza" not in ly


# --------------------------------------------------------------------------
# The steps, without LilyPond
# --------------------------------------------------------------------------

_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<score-partwise version="4.0">
{work}{movement}  <identification>
    <creator type="composer">{composer}</creator>
    <encoding>
      <software>music21 v.10.5.2</software>
    </encoding>
  </identification>
  <part-list>
    <score-part id="P1">
      <part-name>Lead</part-name>
    </score-part>
  </part-list>
</score-partwise>
"""


def _xml(work=None, movement=None, composer="Music21") -> str:
    return _HEADER.format(
        work=f"  <work>\n    <work-title>{work}</work-title>\n  </work>\n" if work else "",
        movement=f"  <movement-title>{movement}</movement-title>\n" if movement else "",
        composer=composer)


@pytest.mark.parametrize("work, movement, kept", [
    (None, "Music21 Fragment", False),      # music21's default title
    ("Chord First", "Chord First", False),  # music21's copy of the title: printed twice
    ("Chord First", "Tag Ending", True),    # a real movement title
    (None, "Tag Ending", True),             # the only title there is
])
def test_placeholder_movement_titles_are_dropped(work, movement, kept):
    out = _without_placeholder_header(_xml(work, movement))
    assert ("<movement-title>" in out) == kept
    if work:
        assert f"<work-title>{work}</work-title>" in out


def test_placeholder_composer_is_dropped_and_a_real_one_kept():
    assert "<creator" not in _without_placeholder_header(_xml("Chord First"))
    real = _without_placeholder_header(_xml("Chord First", composer="Ann Arranger"))
    assert '<creator type="composer">Ann Arranger</creator>' in real


def _lyrics(*lines) -> str:
    """musicxml2ly's \\new Lyrics lines for (voice, stanza number, lyric line) triples."""
    return "\n".join(f'\\new Lyrics \\lyricsto "{v}" {{ \\set stanza = "{n}." \\{v}Lyrics{w} }}'
                     for v, n, w in lines)


def test_lone_verse_number_is_dropped():
    one = _without_lone_verse_number(_lyrics(("PVoiceTwo", 1, "One")))
    assert "stanza" not in one and "\\PVoiceTwoLyricsOne }" in one
    # Tenor and Lead on one staff, each with a line of its own: not two verses.
    two_voices = _lyrics(("PVoiceOne", 1, "One"), ("PVoiceTwo", 1, "Two"))
    assert "stanza" not in _without_lone_verse_number(two_voices)


def test_second_verse_keeps_every_number():
    verses = _lyrics(("PLeadVoiceOne", 1, "One"), ("PLeadVoiceOne", 2, "Two"),
                     ("PBassVoiceOne", 1, "One"))
    assert _without_lone_verse_number(verses) == verses


def test_load_score_drops_the_file_name_music21_sets_as_movement_title(tmp_path):
    path = _musescore_style(tmp_path / "chord_first.musicxml")
    assert converter.parse(str(path)).metadata.movementName == "chord_first.musicxml"
    score = load_score(str(path))
    assert score.metadata.movementName is None
    assert score.metadata.title == "Chord First"
    exported = tmp_path / "exported.musicxml"  # what Export as MusicXML writes
    score.write("musicxml", fp=str(exported))
    assert "chord_first.musicxml" not in exported.read_text()


@pytest.mark.parametrize("saved", ["bwv10.7.mxl", "my score.MusicXML", "Music21 Fragment"])
def test_load_score_drops_junk_saved_as_movement_title(tmp_path, saved):
    """Files exported by music21 before can carry a file name, or music21's
    default title, as their <movement-title> (music21's corpus has
    bwv10.7.mxl with <movement-title>bwv10.7.mxl</movement-title>)."""
    path = _musescore_style(tmp_path / "renamed.musicxml", movement=saved)
    assert load_score(str(path)).metadata.movementName is None


def test_load_score_keeps_a_real_movement_title(tmp_path):
    path = _musescore_style(tmp_path / "chord_first.musicxml", movement="Tag Ending")
    assert load_score(str(path)).metadata.movementName == "Tag Ending"


# --------------------------------------------------------------------------
# The title the app gives an uploaded score (``score_title``)
# --------------------------------------------------------------------------

def _uploaded(path: Path):
    """Load a file the way ``app._parse_score`` does."""
    score = load_score(str(path))
    score.metadata.title = score_title(score, path)
    return score


@pytest.mark.parametrize("title, movement, expected", [
    ("Chord First", "Tag Ending", "Chord First"),  # its own title wins
    (None, "Tag Ending", "Tag Ending"),            # the movement title is the only title
    (None, None, "chord first"),                   # no title at all: the file name
    (None, "chord_first", "chord first"),          # a movement named after the file
    (None, "chord first", "chord first"),
])
def test_score_title(tmp_path, title, movement, expected):
    path = _musescore_style(tmp_path / "chord_first.musicxml", title, movement)
    assert score_title(load_score(str(path)), path) == expected


def test_score_title_replaces_a_music21_placeholder_title(tmp_path):
    path = _musescore_style(tmp_path / "chord_first.musicxml", "Music21 Fragment", "Tag Ending")
    assert score_title(load_score(str(path)), path) == "Tag Ending"


@needs_lilypond
def test_movement_title_only_upload_prints_it_as_the_title(tmp_path, monkeypatch):
    """The app used to set the file name as the title, so the PDF printed
    "chord first" with the real title under it as the subtitle."""
    path = _musescore_style(tmp_path / "chord_first.musicxml", None, "Tag Ending")
    header = _header(_lilypond_source(_uploaded(path), tmp_path, monkeypatch))
    assert header.get("title") == "Tag Ending"
    assert "subtitle" not in header


@needs_lilypond
def test_movement_title_only_upload_titles_the_study_score(tmp_path, monkeypatch):
    path = _musescore_style(tmp_path / "chord_first.musicxml", None, "Tag Ending")
    score = _uploaded(path)
    split = split_voices(score)
    analysis = analyze_harmony(split, key.Key("C"))
    ly = _lilypond_source(annotate_score(split, analysis, "Tenor", score.metadata), tmp_path,
                          monkeypatch, **study_engraving(split, analysis, "Tenor"))
    header = _header(ly)
    assert header.get("title") == "Tag Ending"
    assert header["subtitle"].startswith("Chord roles, Tenor:")
