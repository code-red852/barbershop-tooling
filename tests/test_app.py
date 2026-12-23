"""The Streamlit page itself: defaults, and results that outlive a click."""

import io
from pathlib import Path

import pytest
from streamlit.delta_generator import DeltaGenerator
from streamlit.testing.v1 import AppTest

from tests.scores import bar, musicxml

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture
def app(monkeypatch):
    def start(xml: str):
        upload = io.BytesIO(xml.encode())
        upload.name = "tune.musicxml"
        monkeypatch.setattr(DeltaGenerator, "file_uploader", lambda self, *a, **k: upload)
        return AppTest.from_file(APP, default_timeout=60).run()
    return start


def _click(at, label):
    return next(b for b in at.button if label in b.label).click().run()


def _downloads(at):
    return [d.label for d in at.get("download_button")]


def test_flat_key_score_starts_on_its_own_key(app):
    at = app(musicxml([bar("Eb4 Bb3 G3 Eb3")], key=-3))
    assert not at.exception
    assert at.selectbox[0].value == "Eb"
    at.selectbox[0].select("C").run()
    assert any("Transposed to C major, 3 semitones down" in s.value for s in at.success)


def test_tracks_stay_after_another_click(app):
    at = _click(app(musicxml([bar("C4 G3 E3 C3")])), "Generate")
    made = _downloads(at)
    assert len(made) == 5
    at = _click(at, "Export as MusicXML")
    assert _downloads(at) == made + ["Download MusicXML"]
    at.selectbox[0].select("D").run()  # a different score: nothing stale on offer
    assert _downloads(at) == [] and not at.exception


def test_score_without_notes_is_an_error_message_not_a_crash(app):
    at = app('<score-partwise version="4.0"><part-list/></score-partwise>')
    assert not at.exception
    assert "no notes" in at.error[0].value
