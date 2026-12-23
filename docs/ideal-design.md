# Ideal design, and where the app differs

What the app is for: a singer gets their own part right, in the right key, alone at home. Everything
else (chord names, PDFs, transposing) supports that. Three requirements follow.

1. **The part must be theirs.** A wrong note in a learning track gets memorised, so it is worse than
   no track. Where the app guesses who sings what, it should show the guess.
2. **Every output must be the same music.** Tracks, study score and exported score go to four people
   who then sing together.
3. **The singer should practise, not operate software.** The path from score to playing should be
   short, and a correction should be made where the mistake is seen.

## What real scores showed

Eight barbershop arrangements were run through the app. All eight exist as PDFs
only, and none as MusicXML. PDF input is the main road, not an extra.

Six are exports from a notation program with the music font inside, so every notehead's exact place on the
staff can be read from the file. Compared with those noteheads (pitch only; rhythm was not measured):

| Score | Bars | Bars where OMR has every pitch | Bars where the four parts do |
| --- | --- | --- | --- |
| A (chorus version with three-note chords) | 48 | 38 | 20 |
| B | 19 | 18 | 16 |
| C | 68 | 59 | 58 |
| D | 48 | 36 | 30 |
| E | 90 | 79 | 66 |
| F | 80 | 74 | 74 |

Between 1 and 17 of the wrong bars per score carry no warning. So:

- **Read such PDFs directly**, and use OMR only for scans and "print to PDF" files. Reading pitches this way
  works on all six; reading rhythm (stems, beams, dots, rests) is not proven yet.
- **Until then, check OMR against the noteheads** and mark the exact bars that differ. This turns "check
  everything" into a list of bars.
- **Take D.S., D.C. and coda from the PDF's text.** OMR lost them; the text still had them.
- **Let the quartet choose who takes which note** where a staff has three or more. Highest and lowest is a guess.

## One model instead of repeated guessing

Ideal: read the file once into a single quartet model holding four voices, bars, the order they are sung in,
keys, tempo and chord symbols. The singer confirms it, and every output is made from it.

Today `split_voices` runs separately for the score information, the analysis and the tracks, and the
plain PDF is engraved from the original file. They agree because they share code, not because they
share data. Bar order now lives in one place (`src/playback.py`); the split should follow.

## Gaps, most valuable first

| Ideal | Today |
| --- | --- |
| Singer sees and corrects who sings what (swap two parts for a bar range, pick the staves) before anything is generated | Guesses are listed as notes; fixing one means editing in MuseScore and uploading again |
| Practice player in the page: loop a phrase, slow down without changing pitch, mute or solo a part | One finished file per part; tempo is fixed |
| Part missing or part-predominant mixes, own part on one stereo side | Featured part louder, the rest at a fixed lower level |
| Fix a chord label or a misread note on the page and have it stick | Same round trip through MuseScore |
| One line in the app means one line on paper: the PDF is engraved from the model directly to LilyPond | Model to MusicXML to `musicxml2ly` to regex edits; most PDF bugs so far came from this chain |
| Tag, swipe and echo passages understood as such | Treated as ordinary chords; two parts moving together are read as a new chord |

| Notes read from the PDF's own music font, OMR only for scans | OMR for every PDF |
| Bars where OMR and the PDF differ are marked | Only bars that don't add up or chords that look odd are marked |

## Known limits left as they are

- A grace note on the first beat makes LilyPond print the lower staff's clef twice.
- A staff with a single line and no rests for the other part is read as unison, with a note saying so.
- After a D.S. or D.C., repeats are not taken again and the last ending is sung. That is the usual
  convention, but some arrangements say otherwise.
- Staves outside the quartet (solo, piano) are left out of the tracks, the full mix included.
- Chords outside the known vocabulary are named from their spelling, so they may be named differently
  after transposing. They are always marked `?`.
