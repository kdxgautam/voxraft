# Real-speech audio corpus

**Status: 30 local recordings with verified reference fields and a valid prepared manifest (20 December 2026).**
The user-recorded originals total 118.33 seconds. Evaluation copies total 148.33 seconds after
peak normalization and 0.5 seconds of digital silence on each side. Originals are retained in
ignored `audio/original/`, with private original/prepared hashes in `audio-preparation.json`.
The padding is synthetic silence, not captured room tone. All clips are from one speaker with
unknown microphone and noise metadata. No full-corpus provider recognition or accuracy score exists.

Why it exists: the 2026-11-15 evaluation measured speech recognition only with synthetic speech and a
handful of single-speaker trials (see `docs/evaluation-2026-11-15.md`, "Remaining measurements"). Real
speakers, accents, microphones and noise are the largest unmeasured risk to command accuracy.

## Files

| File | Purpose |
| --- | --- |
| `manifest.json` | The currently validated 30-recording index; hashes refer to prepared WAVs. |
| `manifest.schema.json` | JSON Schema for the manifest (subset checked by `eval_baseline.py audio-check`). |
| `manifest.template.json` | One clearly marked placeholder row (`status: "template"`) showing every required field. Not a real recording. |
| `wer.py` | Word error rate (word-level Levenshtein) with documented normalisation. `--selftest` runs on tiny synthetic text only. |
| `.gitignore` | Keeps raw audio out of git. Store audio in private, access-controlled storage; the manifest holds relative path and SHA-256. |
| `recording-plan.json` | Thirty development recording slots across 17 categories, one utterance per slot. `spokenSegments` marks a pause within one instruction. No audio or reference transcripts. |
| `compare.py` | Offline paired legacy/LiveKit WER comparison after two approved recognition runs. |
| `recorder.py`, `recorder.html` | Localhost recording, replay and metadata interface for all 30 frozen slots. |
| `manifest_builder.py` | Offline format, quality, consent, timing and hash verification; builds `manifest.json`. |
| `prepare_audio.py` | One-time reversible preparation of verified WAVs; writes an ignored original backup and provenance record. |
| `smoke.py` | Five recording paired smoke preflight and capped provider runner, separately gated by approval. |

## Record and verify locally

Run `python3 evals/audio-corpus/recorder.py --port 8765` from the repository root, then open `http://127.0.0.1:8765/` on this computer. The server binds only to loopback. The page lists the 30 frozen prompts. Confirm consent, record one utterance with room tone, stop, replay and save. A replacement requires an explicit confirmation and clears its earlier transcript verification. Keep the recorder running through the pause in `rec-0010`; record repeated “Add Redis” prompts as separate takes. Replay the saved file completely, type the words actually spoken, mark speech start and end within the WAV, confirm consent for the saved record and save verified metadata. The prompt is never copied automatically into the human reference. The page prefills today's local dates and marks missing speaker and device details as unknown; replace these with measured details when available. Unknown fields cannot establish accent, microphone or noise coverage.

WAV files are stored in ignored `audio/`; pseudonymous metadata is stored in ignored `local-recordings.json`. Back them up in restricted storage if needed. The recorder makes no provider call. To check the completed files and print full WAV durations, quality diagnostics and issues without exposing transcripts, run:

```sh
python3 evals/audio-corpus/manifest_builder.py --slots rec-0002 rec-0006 rec-0010 rec-0008 rec-0025 --require-count 5
python3 evals/audio-corpus/manifest_builder.py --slots rec-0002 rec-0006 rec-0010 rec-0008 rec-0025 --require-count 5 --write
backend/.venv/bin/python backend/eval_baseline.py audio-check
python3 evals/audio-corpus/smoke.py
```

`--write` atomically generates the manifest from all verified recordings. For the full local corpus run `python3 evals/audio-corpus/manifest_builder.py --require-count 30` and `backend/.venv/bin/python backend/eval_baseline.py audio-check`. Do not rerun `prepare_audio.py --write` on already prepared audio; it refuses to pad twice. The manifest contains human transcripts and pseudonymous metadata, so review it before sharing it. External recognition still needs a separate approved budget and explicit execution gate.

## Audio format (hard requirements)

- Container WAV, **16 kHz, mono, PCM signed 16-bit little endian**. Anything else is rejected by `audio-check`.
- Record at the device's native rate if you must, then resample once with a high-quality resampler; keep no lossy intermediate (no MP3/Opus/WebM re-encodes).
- One command per file, with 0.3 to 0.5 s of room tone before and after the speech. No trimming of breaths.
- Record repeated intentional commands as separate takes in separate files. A correction or clarification answer is its own file; supply the prior context to the evaluator separately.
- Peak level between -12 and -3 dBFS, no clipping. Reject clips with more than 0.1 percent clipped samples.
- File name `audio/rec-NNNN.wav`, manifest id `rec-NNNN` (4 digits).

## Recording protocol

1. **Consent first.** Each speaker reads and signs a consent form before any recording. The form states
   what is recorded, who can listen, how long it is kept, which uses are allowed (`internal_evaluation`,
   `model_training`, `public_release`, chosen separately), and that consent can be withdrawn. Record
   `consent.speakerConsentGiven`, `consentVersion`, `consentDate` and `allowedUses` per recording. If
   consent is withdrawn, set `consent.withdrawn=true`, delete the audio file, and drop the row from analyses.
2. **Pseudonymise.** `speakerId` is `spk-NNN`. Never store names, e-mail addresses, phone numbers or
   government ids in the manifest, file names or notes. Keep the id-to-person key in a separate, restricted system.
3. **Speaker metadata** (self-reported, optional where marked): `accentGroup` (free text, for example "Indian English (Hindi L1)"),
   `nativeLanguages`, `ageBand`, `selfDescribedGender` (optional). Use these only to find accuracy gaps, never to filter speakers out.
4. **Cover the matrix.** Target at least 12 speakers across at least 4 accent groups relevant to users
   (for example Indian English, US English, UK English, one non-native-English group), at least 3 microphone types
   (`headset`, `laptop_builtin`, `phone`; add `usb_condenser` and `bluetooth_earbuds` when available), and at least 3 noise
   conditions (`quiet_room`, `office_background`, `cafe_babble`; add `street_traffic`, `fan_or_keyboard`). Each speaker records
   the same prompt set in at least two conditions. Record `snrDb` when it can be measured (for example from a noise-only segment), otherwise `null`.
5. **Prompts come from the command dataset.** Each recording is a spoken instance of one case in
   `evals/command-eval/v1/cases/*.json`; put its id in `caseId` and the exact text shown to the speaker in `promptText`.
   Choose cases with `channel: "text"` (single utterance) plus the `voice` fragment cases. Show the prompt, let the
   speaker say it in their own natural phrasing when they prefer (then set `freeSpeech: true` and keep `promptText` as the prompt shown).
   Include natural pauses for fragment cases; do not ask speakers to read punctuation aloud.
6. **Keep the split.** A recording inherits the `split` of its case. Recordings of `heldout` cases are never used to tune
   recognition settings, key terms, prompts or parsers. Prefer speaker-disjoint development and final-evaluation sets when
   there are enough speakers (for example, 3 speakers reserved for final evaluation).
7. **Reference transcripts.** A human types what was actually said, verbatim (words only; no punctuation or casing needed because
   `wer.py` normalises both sides). Two annotators transcribe the first 10 percent of clips; resolve disagreements before release.
   Do not copy the prompt text into `referenceTranscript` without listening: speakers deviate.
8. **Integrity.** Compute SHA-256 of every file and store it in the manifest. Never edit a released clip; add a new id instead.

## Running the tools

```bash
cd backend
./.venv/bin/python eval_baseline.py audio-check          # validate manifest (and WAV format/hash when recordings exist)
./.venv/bin/python eval_baseline.py wer                  # today: prints "no audio available"
./.venv/bin/python eval_baseline.py wer --hypotheses hyps.json   # after collection
python3 ../evals/audio-corpus/wer.py --selftest          # synthetic-text self-test, no audio
```

`hyps.json` has the form `{"hypotheses": {"rec-0001": "add redis", "rec-0002": "connect front end to gateway"}}`: one
transcript per recording id, produced by whichever recogniser is being evaluated. Producing those hypotheses means calling a
speech provider, which is outside this offline tooling and needs explicit approval and budget.

## WER definition and normalisation

`WER = (substitutions + deletions + insertions) / reference words`, minimum-cost word alignment, all edit costs 1.
Corpus WER is the micro-average (total errors over total reference words). `wer.py` also reports it per
`noiseCondition`, `speaker.accentGroup` and `microphone.type`. Normalisation applied to both texts: Unicode NFKC, case-fold,
hyphens/underscores/slashes to spaces, remove other punctuation, strip apostrophes at word edges (keep inner ones), collapse whitespace.
Numbers are not converted ("2" differs from "two") and there is no synonym handling, so the reported WER is strict.

## What to report once data exists

- Corpus WER and per-condition WER with the number of clips and speakers behind each cell. Cells with fewer than about 30 clips or 3 speakers are indicative only.
- Confidence intervals from a speaker-level bootstrap (resample speakers, not clips), because clips from one speaker are not independent.
- Command-level success: run the hypothesis transcripts through the command pipeline and compare actions with the case's `expectedActions`.
  Report it separately from WER; a transcript with errors can still produce the right action, and the reverse.
- Never mix synthetic text-to-speech clips into real-speaker numbers. If they are added, mark them `notes: "synthetic"` and report separately.
