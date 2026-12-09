"""Barbershop Learning Track Generator — Streamlit App."""

import tempfile
from pathlib import Path

import streamlit as st

from music21 import metadata

from src.omr_repair import merge_split_systems
from src.pdf_parser import run_omr, pdf_to_images, check_audiveris_installed
from src.score_processor import (
    load_score,
    get_key_signature,
    transpose_score,
    transpose_to_key,
    score_to_midi,
    generate_learning_tracks,
    score_to_pdf,
    BARBERSHOP_PARTS,
)
from src.audio_generator import midi_to_audio
from src.voices import split_voices
from src.chord_analysis import analyze_harmony
from src.annotate import annotate_score, study_engraving, LEGEND

ALL_KEYS = [
    "C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B",
    "c", "c#", "d", "eb", "e", "f", "f#", "g", "ab", "a", "bb", "b",
]

MAJOR_KEYS = ALL_KEYS[:12]
MINOR_KEYS = ALL_KEYS[12:]


def main():
    st.set_page_config(
        page_title="Barbershop Learning Tracks",
        page_icon="🎶",
        layout="wide",
    )

    st.title("🎶 Barbershop Learning Track Generator")
    st.markdown(
        "Upload a score (PDF or MusicXML), generate per-part learning tracks, "
        "and optionally transpose to a new key."
    )

    st.sidebar.header("Upload Score")

    uploaded_file = st.sidebar.file_uploader(
        "Choose a score file",
        type=["pdf", "musicxml", "mxl", "xml"],
        help="Upload a PDF score or MusicXML file",
    )

    if uploaded_file is None:
        st.info(
            "👈 Upload a barbershop score (PDF or MusicXML) to get started.\n\n"
            "**Supported formats:**\n"
            "- **PDF** — requires Audiveris for optical music recognition\n"
            "- **MusicXML / MXL** — direct import (most reliable)\n\n"
            "**What you'll get:**\n"
            "- Individual learning tracks for Tenor, Lead, Baritone, and Bass\n"
            "- Full mix track\n"
            "- Transposition to any key with updated score PDF"
        )
        return

    with tempfile.TemporaryDirectory(prefix="barbershop_") as tmpdir:
        input_path = Path(tmpdir) / uploaded_file.name
        input_path.write_bytes(uploaded_file.getvalue())

        score = _load_uploaded_score(input_path, tmpdir)
        if score is None:
            return

        from_omr = input_path.suffix.lower() == ".pdf" and check_audiveris_installed()

        _display_score_info(score)
        score = _handle_transposition(score)
        _harmony_ui(score, from_omr)
        _generate_tracks_ui(score)


def _load_uploaded_score(input_path: Path, tmpdir: str):
    """Load and parse the uploaded score file."""
    suffix = input_path.suffix.lower()

    if suffix == ".pdf":
        st.subheader("📄 Score Preview")
        images = pdf_to_images(str(input_path))
        if images:
            for img in images:
                st.image(img, use_container_width=True)

        if not check_audiveris_installed():
            st.warning(
                "⚠️ Audiveris (OMR engine) is not installed in this environment. "
                "PDF-to-notation conversion requires Audiveris.\n\n"
                "**Options:**\n"
                "1. Install Audiveris locally and redeploy\n"
                "2. Convert your PDF to MusicXML using "
                "[Audiveris desktop](https://github.com/Audiveris/audiveris) "
                "and upload the MusicXML file instead"
            )
            alt_file = st.file_uploader(
                "Or upload MusicXML directly",
                type=["musicxml", "mxl", "xml"],
                key="alt_upload",
            )
            if alt_file:
                alt_path = Path(tmpdir) / alt_file.name
                alt_path.write_bytes(alt_file.getvalue())
                return _parse_score(alt_path)
            return None

        with st.spinner("Running optical music recognition..."):
            try:
                mxl, skipped = _cached_omr(input_path.read_bytes(), input_path.stem)
                if skipped:
                    pages = ", ".join(str(p) for p in skipped)
                    st.info(f"Skipped page(s) {pages}: no music found there (e.g. notes or lyrics pages).")
                mxl_path = Path(tmpdir) / f"{input_path.stem}.mxl"
                mxl_path.write_bytes(mxl)
                score = _parse_score(mxl_path)
                if score is not None:
                    for message in merge_split_systems(score):
                        st.info(message)
                return score
            except Exception as e:
                st.error(f"OMR failed: {e}")
                return None
    else:
        return _parse_score(input_path)


@st.cache_data(show_spinner=False, max_entries=8)
def _cached_omr(pdf_bytes: bytes, stem: str) -> tuple[bytes, list[int]]:
    """OMR result (MXL bytes, skipped pages) for a PDF, computed once per file.

    Streamlit re-runs the script on every click; without this, each click
    re-ran Audiveris, which takes minutes. Failures raise and aren't cached.
    """
    with tempfile.TemporaryDirectory(prefix="barbershop_") as tmpdir:
        pdf_path = Path(tmpdir) / f"{stem}.pdf"
        pdf_path.write_bytes(pdf_bytes)
        omr = run_omr(str(pdf_path), tmpdir)
        return omr.path.read_bytes(), list(omr.skipped_pages)


def _parse_score(path: Path):
    """Parse a MusicXML file into a music21 Score."""
    with st.spinner("Parsing score..."):
        try:
            score = load_score(str(path))
            # OMR output has no title; the file name beats "Untitled" on exports.
            if score.metadata is None:
                score.insert(0, metadata.Metadata())
            if not score.metadata.title or score.metadata.title.startswith("Music21"):
                score.metadata.title = Path(path).stem.replace("_", " ")
            st.success("Score loaded successfully!")
            return score
        except Exception as e:
            st.error(f"Failed to parse score: {e}")
            return None


def _display_score_info(score):
    """Show score metadata and detected parts."""
    st.subheader("🎵 Score Information")

    split = split_voices(score)
    parts = split.parts
    current_key = get_key_signature(score)

    col1, col2 = st.columns(2)
    with col1:
        st.metric("Key", str(current_key))
        st.metric("Parts Detected", len(parts))
    with col2:
        measures = len(score.parts[0].getElementsByClass("Measure")) if score.parts else 0
        st.metric("Measures", measures)

    st.markdown(f"**Detected parts** ({split.layout} layout):")
    for name, part in parts.items():
        note_count = len(part.flatten().notes)
        st.markdown(f"- **{name}**: {note_count} notes")
    for alert in split.alerts:
        st.warning(alert)
    if split.warnings:
        with st.expander(f"⚠️ {len(split.warnings)} note(s) about how the parts were separated"):
            for w in split.warnings:
                st.markdown(f"- {w}")


def _handle_transposition(score):
    """UI for transposing the score."""
    st.subheader("🔄 Transposition")

    col1, col2 = st.columns(2)

    with col1:
        method = st.radio(
            "Transpose by",
            ["Key", "Semitones"],
            horizontal=True,
        )

    with col2:
        if method == "Key":
            current_key = get_key_signature(score)
            is_minor = current_key.mode == "minor"
            keys = MINOR_KEYS if is_minor else MAJOR_KEYS
            labels = [f"{k} {'minor' if k.islower() else 'major'}" for k in keys]
            current_idx = 0
            for i, k in enumerate(keys):
                if k.lower() == str(current_key.tonic).lower():
                    current_idx = i
                    break

            target = st.selectbox("Target key", keys, index=current_idx, format_func=lambda k: f"{k} {'minor' if k.islower() else 'major'}")

            if target != keys[current_idx]:
                with st.spinner("Transposing..."):
                    score = transpose_to_key(score, target)
                    st.success(f"Transposed to {target}")
        else:
            semitones = st.slider("Semitones", -12, 12, 0)
            if semitones != 0:
                with st.spinner("Transposing..."):
                    score = transpose_score(score, semitones)
                    st.success(f"Transposed by {semitones} semitones")

    return score


HARMONY_PARTS = ["Lead", "Tenor", "Baritone", "Bass", "All"]


def _score_signature(score) -> int:
    """Cheap fingerprint so stale analysis results aren't shown for a changed score."""
    return hash(tuple(p.nameWithOctave for p in score.pitches))


def _harmony_ui(score, from_omr: bool):
    """Chord analysis: which chord member each part sings."""
    st.subheader("🎯 Your Part in the Chord")
    st.caption(
        "Names the chord at every change and labels each of your notes with its "
        "chord member: root, 3rd, 5th, 7th, 6th or 9th."
    )
    if from_omr:
        st.warning(
            "⚠️ This score was read from a PDF by optical music recognition, which often "
            "misreads notes and accidentals. A misread note gives a wrong label, and only "
            "chords that *look* odd get flagged, so a believable mistake (say, a missed flat "
            "turning C7 into Cmaj7) won't be. Check the flagged spots against your sheet "
            "music. To fix errors: **Export as MusicXML** below, correct the notes in "
            "MuseScore, and upload the corrected file."
        )

    col1, col2 = st.columns(2)
    with col1:
        part = st.selectbox(
            "Label which part?",
            HARMONY_PARTS,
            format_func=lambda p: "All parts" if p == "All" else p,
        )
    with col2:
        use_symbols = st.checkbox(
            "Trust chord symbols already in the score",
            value=True,
            help=(
                "If the arranger wrote chord symbols, use them instead of guessing. "
                "To correct a wrong label, add or fix the symbol in MuseScore and re-upload."
            ),
        )

    signature = (_score_signature(score), part, use_symbols, from_omr)
    if st.button("🎯 Analyze harmony", use_container_width=True):
        with st.spinner("Analyzing chords..."):
            try:
                split = split_voices(score)
                analysis = analyze_harmony(
                    split, get_key_signature(score), use_score_symbols=use_symbols
                )
                annotated = annotate_score(split, analysis, part, score.metadata,
                                           clean_markings=from_omr)
                engraving = study_engraving(split, analysis, part)
                mxml_path = Path(tempfile.mktemp(suffix=".musicxml", prefix="chord_roles_"))
                annotated.write("musicxml", fp=str(mxml_path))
            except Exception as e:
                st.error(f"Harmony analysis failed: {e}")
                return
        st.session_state["harmony"] = {
            "signature": signature,
            "split": split,
            "analysis": analysis,
            "annotated": annotated,
            "engraving": engraving,
            "mxml": mxml_path.read_bytes(),
            "pdf": None,
        }

    state = st.session_state.get("harmony")
    if not state:
        return
    if state["signature"] != signature:
        st.info("The score or settings changed. Click **Analyze harmony** again.")
        return
    _show_harmony_results(state, part, score)


def _show_harmony_results(state, part, score):
    analysis = state["analysis"]
    flagged = analysis.flagged()

    col1, col2, col3 = st.columns(3)
    col1.metric("Key used", str(get_key_signature(score)))
    col2.metric("Chord changes", len(analysis.changes()))
    col3.metric("Spots to check", len(flagged))
    st.caption(
        "If the key is wrong (OMR often misreads key signatures), chord names will be "
        "off too. Correct it in the score and re-upload."
    )

    if flagged:
        with st.expander(f"🔍 {len(flagged)} spot(s) to check", expanded=True):
            rows = []
            for sl in flagged:
                notes = " / ".join(
                    sl.pitches[v].nameWithOctave.replace("-", "b") if v in sl.pitches else "–"
                    for v in ("Tenor", "Lead", "Baritone", "Bass")
                )
                row = {"Where": sl.where, "Best guess": sl.symbol, "Why": sl.reason,
                       "Notes (T / L / Br / Bs)": notes}
                if part != "All":
                    row[f"{part} label"] = sl.roles.get(part, "–") + ("?" if part in sl.doubtful else "")
                rows.append(row)
            st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.success("No doubtful chords found.")

    with st.expander("What the labels mean"):
        st.markdown("\n".join(f"- {item}" for item in LEGEND.split(" · ")))
        st.markdown(
            "The study score keeps the usual layout (Tenor/Lead on the top staff, "
            "Bari/Bass below). Labels go on an extra lyric line: above the staff for "
            "Tenor and Bari, below it for Lead and Bass. Chord names sit above the top staff."
        )

    stem = "all_parts" if part == "All" else part.lower()
    col1, col2 = st.columns(2)
    with col1:
        st.download_button(
            "Download annotated MusicXML",
            data=state["mxml"],
            file_name=f"{stem}_chord_roles.musicxml",
            mime="application/xml",
            use_container_width=True,
            key="dl_harmony_mxml",
        )
    with col2:
        if state["pdf"] is None and st.button("Render annotated PDF", use_container_width=True):
            with st.spinner("Rendering PDF (this may take a moment)..."):
                try:
                    pdf_path, error_detail = score_to_pdf(state["annotated"], **state["engraving"])
                except Exception as e:
                    pdf_path, error_detail = None, str(e)
            if pdf_path:
                state["pdf"] = pdf_path.read_bytes()
            else:
                st.error(f"PDF export failed: {error_detail}")
        if state["pdf"] is not None:
            st.download_button(
                "Download annotated PDF",
                data=state["pdf"],
                file_name=f"{stem}_chord_roles.pdf",
                mime="application/pdf",
                use_container_width=True,
                key="dl_harmony_pdf",
            )


def _generate_tracks_ui(score):
    """Generate and display learning tracks."""
    st.subheader("🎧 Learning Tracks")

    output_format = st.radio(
        "Output format",
        ["MIDI", "WAV", "MP3"],
        horizontal=True,
        help="MIDI is fastest. WAV/MP3 use synthesized audio.",
    )

    if st.button("🎼 Generate Learning Tracks", type="primary", use_container_width=True):
        with st.spinner("Generating learning tracks..."):
            try:
                tracks = generate_learning_tracks(score)
            except Exception as e:
                st.error(f"Failed to generate tracks: {e}")
                return

        st.success(f"Generated {len(tracks)} tracks!")

        for part_name, midi_path in tracks.items():
            with st.expander(f"🎤 {part_name}", expanded=True):
                if output_format == "MIDI":
                    midi_bytes = midi_path.read_bytes()
                    st.download_button(
                        f"Download {part_name} MIDI",
                        data=midi_bytes,
                        file_name=f"{part_name.lower().replace(' ', '_')}.mid",
                        mime="audio/midi",
                        key=f"dl_{part_name}",
                    )
                else:
                    fmt = output_format.lower()
                    with st.spinner(f"Synthesizing {part_name} audio..."):
                        audio_path = midi_to_audio(str(midi_path), fmt)
                    audio_bytes = audio_path.read_bytes()
                    mime = "audio/wav" if fmt == "wav" else "audio/mpeg"
                    st.audio(audio_bytes, format=mime)
                    st.download_button(
                        f"Download {part_name} {output_format}",
                        data=audio_bytes,
                        file_name=f"{part_name.lower().replace(' ', '_')}.{fmt}",
                        mime=mime,
                        key=f"dl_{part_name}",
                    )

    st.divider()
    st.subheader("📄 Export Transposed Score")

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Export as PDF", use_container_width=True):
            with st.spinner("Rendering PDF (this may take a moment)..."):
                try:
                    result = score_to_pdf(score)
                    pdf_path, error_detail = result
                except Exception as e:
                    pdf_path, error_detail = None, str(e)
            if pdf_path:
                st.download_button(
                    "Download PDF",
                    data=pdf_path.read_bytes(),
                    file_name="transposed_score.pdf",
                    mime="application/pdf",
                    key="dl_pdf",
                )
            else:
                st.error(f"PDF export failed: {error_detail}")
    with col2:
        if st.button("Export as MusicXML", use_container_width=True):
            with st.spinner("Exporting MusicXML..."):
                mxml_path = Path(tempfile.mktemp(suffix=".musicxml"))
                score.write("musicxml", fp=str(mxml_path))
            st.download_button(
                "Download MusicXML",
                data=mxml_path.read_bytes(),
                file_name="transposed_score.musicxml",
                mime="application/xml",
                key="dl_mxml",
            )


if __name__ == "__main__":
    main()
