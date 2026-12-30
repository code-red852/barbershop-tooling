# Barbershop Learning Track Generator

A web tool for barbershop quartets to generate per-part learning tracks from sheet music scores.

## Features

- **PDF Score Import** — Upload PDF scores with automatic optical music recognition (via Audiveris). If the machine has no Audiveris, the app downloads it on first use (64-bit Debian/Ubuntu only, which includes Streamlit Community Cloud). Reading a score took 20 seconds to 2.5 minutes in tests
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

Generic chord detection (e.g. `music21`'s `Chord.root()`, or MuseScore's Chord Identifier plugins) stacks thirds and ignores the bass, so C-E-G-A is always "Am7". This tool scores each candidate chord against barbershop conventions instead: the bass usually sings the root or 5th, the barbershop 7th is the most common chord, the key, and continuity with the previous chord. That separates C6 from Am7 and Fm6 from Dø7. A short note moving by step over held notes is labeled as a passing or neighbor tone instead of creating a new chord. So is a note that is held over and then falls into the chord (a suspension), and so are two parts passing together through a chord that the others keep. Chord symbols already in the score are trusted, which is also how you correct a wrong label: add or fix the symbol in MuseScore and re-upload. A symbol counts for its whole bar, and after that for as long as the notes fit it.

### How accurate is it?

`python tools/chord_accuracy.py` compares the labels with known answers, counted in beats:

| Test music | Chord name right | Part label right | Chord name right where nothing is flagged |
|---|---|---|---|
| 19 Bach chorales, chords named by published analysts | 85% | 87% | 88% |
| 20 made-up barbershop songs, chords chosen by the program | 94% | 97% | 97% |

Neither is a real barbershop chart: no free collection of those with named chords was found. Bach uses more plain triads and passing notes, and the made-up songs are tidier than real ones, so use the figures to compare versions of the code. Both start from clean notation, so misread PDFs are not counted. Part of the gap is a matter of naming: with the bass on F, the notes F-A-C-D are called F6 here and Dm7 by the Bach analysts.

Known limitations:

- **OMR errors give confidently wrong labels.** If Audiveris misreads a note so that it still forms a believable chord (a missed flat turning C7 into Cmaj7), nothing gets flagged. Only chords that look odd are flagged. Check results from PDF input against the sheet music.
- **OMR rhythm and layout errors are caught, not fixed.** On real barbershop PDFs, Audiveris often misreads rhythms so a bar no longer fills its time signature, and it sometimes loses a clef and mixes up staves, which shifts every measure number after it. The tool checks for both:
  - It removes the one safe-to-undo pattern, a stray rest at the start of a bar.
  - It flags chords in bars that don't add up with `?`.
  - It shows a warning when the staves look mixed up.

  In the study score, every bar is engraved at its time-signature length: overfull bars are trimmed and short ones padded with rests, so the parts and chord names stay lined up. Dynamics, ornaments and articulations are dropped from PDF input, because OMR mostly invents them; fermatas, breath marks and ties are kept. One structural misread is repaired: Audiveris sometimes reads the two staves of the first system (where the part names sit next to the bracket) as two separate one-staff systems, which puts the melody on the bass staff and shifts every bar number after it; the tool detects this and merges the staves back. It can't reconstruct the music: a garbled bar still looks garbled. Pages without music (performance notes, lyrics) are skipped automatically.
- **Lyrics need Audiveris OCR languages.** Without Tesseract language data, Audiveris reads no lyrics and may turn lyric letters into stray dynamics ("p", "f").
- **OMR loses D.S., D.C. and coda signs.** If the PDF's text has one that the result lacks, the app says so; the tracks then don't make the jump until the sign is added to the MusicXML.
- **More than two notes on a staff.** Each part takes the highest or lowest note, and the bars are listed.
- **A misread key signature shifts every chord name.** The key used is shown at the top of the results.
- The "bass sings the root" convention will sometimes disagree with what the arranger meant. Truly ambiguous chords are flagged with `?`.
- Swipes and echoes are only partly handled.
- A 9th chord sung without its root is named from the notes that are there.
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
- **PDF input on Community Cloud.** Audiveris (the OMR engine) isn't an apt package, so on the first PDF the app downloads the project's own release from GitHub (65 MB, pinned version, checksum verified, Java included), unpacks it into the cache folder and runs it. `packages.txt` holds the libraries it needs. A restart of the app downloads it again. Tested in a Debian 13 container limited to Community Cloud's 2.7 GB of memory, not on Community Cloud itself.
- **LilyPond version.** LilyPond comes from the platform's apt packages and can't be pinned. The PDF layout (labels above the staff, chord-name spacing) was tested with LilyPond 2.24.

## Architecture

```
app.py                  # Streamlit UI
src/
  pdf_parser.py         # PDF → MusicXML (Audiveris OMR)
  omr_install.py        # Downloads Audiveris when the machine has none
  omr_repair.py         # Undoes structural OMR misreads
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
