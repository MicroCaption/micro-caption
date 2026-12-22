# Town lexicon

Teaches MicroCap a town's names (officials, boards, schools, streets, projects)
so the captions spell them right. Nobody types a list: the only input is the
name of the town.

    ./tools/lexicon.sh build Chelmsford Massachusetts

Claude finds the town's public pages, reads them and lists the names. A name is
kept only if it is literally in a downloaded page or in OpenStreetMap, and each
one records where it came from. Private residents, payroll tables and former
officials are left out.

The result is `config/lexicons/<town>-<state>.json`. It stays on the machine and
out of git, because it holds people's names. To use it, set `asr.lexicon` in
`config/settings.yaml` or `MC_ASR_LEXICON`, and restart the server once.

Another town is the same command with another name. Downloads and Claude's answers
are kept in `logs/lexicon/<town>`, so a repeated build gives the same lexicon.
Delete that folder to start afresh, for example after an election.

## Before a meeting

    ./tools/lexicon.sh agenda Chelmsford Massachusetts <web address or file of the agenda>

Names on the agenda are then preferred. The next session picks them up; no restart.

## How it works live

Just before words are shown, `microcaption/asr/names.py` replaces those that sound
like a lexicon name. It works on text, so it uses no GPU. Ordinary words are only
touched next to the rest of a name ("Biome School"). Names on the agenda, or in a
tenth of the town's documents, need less proof than the others. If anything fails,
captions carry on without the names.

## Checking it on a real meeting

    ./tools/lexicon.sh measure Chelmsford Massachusetts meeting.wav

This captions the recording through the live pipeline, lists every change the
lexicon makes and has Claude judge each one without knowing which version is which.
Check the verdicts against the meeting's papers too: the judge can be fooled by a
name that exists but wasn't said. Transcribing uses the GPU, so avoid it during a
broadcast.

## Needs

The `claude` command signed in, `pdftotext`, `ffmpeg` and a word list in
`/usr/share/dict/words` (package `wamerican`), which the server needs too.
