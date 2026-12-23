# Barbershop Learning Track Generator

A web tool for barbershop quartets to generate per-part learning tracks from sheet music scores.

## Features

- **PDF Score Import** — Upload PDF scores with automatic optical music recognition (via Audiveris). Needs Audiveris installed on the machine running the app, so it isn't available on Streamlit Community Cloud; upload MusicXML there instead
- **MusicXML Support** — Direct import of MusicXML/MXL files for maximum accuracy
- **Per-Part Learning Tracks** — Generates individual tracks for Tenor, Lead, Baritone, and Bass with the featured part prominent and others softened
- **Full Mix** — Combined track with all four parts (solo and piano staves are left out)
- **Repeats** — Repeats, 1st/2nd endings and D.S./D.C. jumps are sung out, the same way in every track
- **Transposition** — Transpose to any key by name (the shortest way, up or down) or by semitones
- **Audio Export** — Download as MIDI, WAV, or MP3
- **Score Export** — Export transposed scores as PDF (via LilyPond) or MusicXML
- **Your Part in the Chord** — Names the chord at every change and labels each note of your part with its chord member (R, 3, 5, 7, 6, 9; `p`/`n`/`x` for passing/neighbor/other non-chord tones; `5→7` when a held note changes role). Downloads as an annotated study score (MusicXML or PDF) in the original 2-staff layout: Tenor/Lead on top, Bari/Bass below, chord names above the top staff, and labels above the staff for Tenor and Bari and below it for Lead and Bass. Notes are never split or retied to place a chord name. It lists the spots it's unsure about
- **2-staff and 4-staff scores** — Standard barbershop layout (Tenor/Lead on one staff, Baritone/Bass on the other) is split into four parts for both learning tracks and chord analysis

## How the chord labeling works (and where it goes wrong)

Generic chord detection (e.g. `music21`'s `Chord.root()`, or MuseScore's Chord Identifier plugins) stacks thirds and ignores the bass, so C-E-G-A is always "Am7". This tool scores each candidate chord against barbershop conventions instead: the bass usually sings the root or 5th, the barbershop 7th is the most common chord, the key, and continuity with the previous chord. That separates C6 from Am7 and Fm6 from Dø7. A short note moving by step over held notes is labeled as a passing or neighbor tone instead of creating a new chord. Chord symbols already in the score are trusted, which is also how you correct a wrong label: add or fix the symbol in MuseScore and re-upload. A symbol counts for its whole bar, and after that for as long as the notes fit it.

Known limitations:

- **OMR errors give confidently wrong labels.** If Audiveris misreads a note so that it still forms a believable chord (a missed flat turning C7 into Cmaj7), nothing gets flagged. Only chords that look odd are flagged. Check results from PDF input against the sheet music.
- **OMR rhythm and layout errors are caught, not fixed.** On real barbershop PDFs, Audiveris often misreads rhythms so a bar no longer fills its time signature, and it sometimes loses a clef and mixes up staves, which shifts every measure number after it. The tool checks for both:
  - It removes the one safe-to-undo pattern, a stray rest at the start of a bar.
  - It flags chords in bars that don't add up with `?`.
  - It shows a warning when the staves look mixed up.

  In the study score, every bar is engraved at its time-signature length: overfull bars are trimmed and short ones padded with rests, so the parts and chord names stay lined up. Dynamics, ornaments and articulations are dropped from PDF input, because OMR mostly invents them; fermatas, breath marks and ties are kept. One structural misread is repaired: Audiveris sometimes reads the two staves of the first system (where the part names sit next to the bracket) as two separate one-staff systems, which puts the melody on the bass staff and shifts every bar number after it; the tool detects this and merges the staves back. It can't reconstruct the music: a garbled bar still looks garbled. Pages without music (performance notes, lyrics) are skipped automatically.
- **Lyrics need Audiveris OCR languages.** Without Tesseract language data, Audiveris reads no lyrics and may turn lyric letters into stray dynamics ("p", "f").
- **A misread key signature shifts every chord name.** The key used is shown at the top of the results.
- The "bass sings the root" convention will sometimes disagree with what the arranger meant. Truly ambiguous chords are flagged with `?`.
- Swipes, echoes, and two parts moving in parallel passing tones are only partly handled.
- Key changes are taken from key signatures; implied modulations without one are not detected.

## Quick Start

```bash
pip install -r requirements.txt
streamlit run app.py
```

## Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest
```

The PDF tests are skipped if LilyPond isn't installed.

## Deploy to Streamlit Cloud (Free)

1. Push this repo to GitHub
2. Go to [share.streamlit.io](https://share.streamlit.io)
3. Connect your repo, choose the `main` branch and point to `app.py`
4. Under **Advanced settings**, choose Python 3.11 or newer (3.13 is what the app is tested on). Streamlit only lets you pick the Python version when deploying; to change it later, delete and redeploy the app
5. The `packages.txt` file installs the system dependencies (LilyPond, FluidSynth, ffmpeg, poppler)

Notes:

- **Pinned versions.** `requirements.txt` pins the library versions the app was tested with, so a rebuild doesn't pull an untested release. Update the pins deliberately, after running the tests.
- **No PDF input on Community Cloud.** Audiveris (the OMR engine) needs Java 21+ and a source build, which Community Cloud can't install. PDF uploads show a notice there; MusicXML uploads work fully, including the annotated study score PDF.
- **LilyPond version.** LilyPond comes from the platform's apt packages and can't be pinned. The PDF layout (labels above the staff, chord-name spacing) was tested with LilyPond 2.24.

## Architecture

```
app.py                  # Streamlit UI
src/
  pdf_parser.py         # PDF → MusicXML (Audiveris OMR)
  score_processor.py    # Score parsing, transposition, MIDI generation (music21)
  voices.py             # Split 2-/4-staff scores into Tenor/Lead/Baritone/Bass
  playback.py           # Order the bars are sung in (repeats, endings, D.S./D.C.)
  chord_analysis.py     # Barbershop-aware chord ID + chord-member label per voice
  annotate.py           # Chord symbols + role labels into a study score
  audio_generator.py    # MIDI → WAV/MP3 (FluidSynth or sine synthesis fallback)
```

See [docs/ideal-design.md](docs/ideal-design.md) for where this should go, and known limits.

## Dependencies

- **music21** — Music theory and score manipulation
- **mido** — MIDI file parsing for audio synthesis
- **Audiveris** — Optical music recognition (optional, for PDF input)
- **FluidSynth** — MIDI-to-audio synthesis (optional, falls back to sine waves)
- **LilyPond** — Score-to-PDF rendering (optional)
