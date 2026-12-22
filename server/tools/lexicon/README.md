# Town lexicon

Teaches MicroCap a town's names (officials, boards, schools, streets, projects)
so the captions spell them right. Nobody types a list: the only input is the
name of the town.

    ./tools/lexicon.sh make Chelmsford Massachusetts

`make` runs two steps, which can also be run alone:

- `build`: Claude finds the town's public pages, reads them and lists the names.
  A name is kept only if it is literally in a downloaded page or in OpenStreetMap,
  and each one records where it came from. Private residents, payroll tables and
  former officials are left out.
- `hear`: synthetic voices say a sample of the names to the speech model at several
  strengths. The one that repairs most while spoiling least goes live. If it isn't a
  clear gain, nothing does.

The result is `config/lexicons/<town>-<state>.json`. It stays on the machine and out
of git, because it holds people's names. To use it, set `asr.lexicon`
in `config/settings.yaml` or `MC_ASR_LEXICON`, and restart the server.

Another town is the same command with another name. Downloads are cached in
`logs/lexicon/<town>`; delete that folder to refresh everything, for example after
an election.

## How it works live

Each stretch of audio is decoded twice, plain and with the names favoured. The
captions are the plain version, except where the other one has a whole lexicon name
that sounds like the words it replaces (`microcaption/asr/names.py`). Ordinary words
therefore stay as they were.

## Checking it on a real meeting

    ./tools/lexicon.sh measure Chelmsford Massachusetts --recording meeting.wav

This captions the recording with and without the lexicon through the live
pipeline and has Claude judge every difference without knowing which is which.
The judgements are made from text, not by listening, so spot-check some by ear.

## Needs

The `claude` command signed in, `pdftotext`, `ffmpeg`, `uv`, a word list in
`/usr/share/dict/words` (package `wamerican`), and the GPU for
`hear` and `measure`. Don't run those two during a broadcast.
