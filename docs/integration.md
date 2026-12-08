# Integrating the watch bundle into an agent or bot

Two ways to use this bundle:

1. **As skills** — an agent that loads `SKILL.md` files (Claude Code, Hermes-style agents, anything that
   follows the Agent Skills layout) gets `video-understanding` (router), `watch` and `watch-long`. The
   agent reads the frames and transcript itself. Nothing else to do after `install.py`.
2. **As CLI tools from your own program** (a chat bot, a pipeline) — call the two scripts as
   subprocesses, parse their output, and hand frames + transcript to your model. This document is the
   contract for that. A complete, tested reference implementation is the MaiBot plugin on the `main`
   branch of this repository (`plugin/watch_runner.py`, `plugin/adaptive_runner.py`, `plugin/pipeline.py`).

## 0. Install and check

```bash
python install.py --target <skills-root>          # copies the 3 skills, creates ~/.config/watch/.env if missing
python install.py --target <skills-root> --check  # dependencies, patches, SHA-256 pins, .env sanity
python install.py --target <skills-root> --check --selftest   # + patch tests and watch-long selftest (~3 min)
```

Fill `~/.config/watch/.env`: `SILICONFLOW_API_KEY` (or another backend) for videos without captions, and
`WATCH_COOKIES_FILE` (Bilibili cookie jar) for Bilibili AI subtitles. Keys are read by `watch.py` itself
(environment → `~/.config/watch/.env` → `.env` in the cwd), so your program never has to touch them —
but it must run as the same OS user, and its working directory should be a fresh empty dir so no stray
`.env` is picked up.

## 1. Choosing the engine

| Input | Engine | Notes |
|---|---|---|
| ≤ 10 min, or a question about one range | `watch.py` | `--max-frames` up to 50 at `efficient` detail |
| 10–120 min and quality matters | `watch_adaptive.py run` + `contact` | ~3–6 min per hour of 720p before your model starts |
| Longer than you want to download | `watch.py --detail transcript` | transcript only; say that you did not see the picture |
| Live streams, playlists | reject | |

Probe first with `watch.py --detail transcript --no-whisper` (no media download for most sites): you get
title, duration, live status and, if the site has captions, the transcript. Route on the duration.

## 2. Contract A — `watch.py`

### Invocation

Always pass these:

| Argument | Why |
|---|---|
| `--engine local` | otherwise a configured `GEMINI_API_KEY` uploads the video to Google. Also remove `WATCH_ENGINE` from the child environment |
| `--out-dir <fresh dir>` | the script creates `watch-*` inside; delete the whole dir afterwards |
| `--cookies <private copy>` for Bilibili, `--cookies ""` otherwise | yt-dlp rewrites the jar it is given; an empty string blocks the jar configured in `.env` so Bilibili cookies are never sent to other sites |

Mode-specific: probe `--detail transcript --no-whisper`; full `--detail efficient --max-frames N
--resolution 512`; transcript-only `--detail transcript` (allows ASR). Use `--start/--end` for a range.

There is no overall timeout inside the script: enforce one yourself and kill the **whole process tree**
on timeout (`taskkill /T /F /PID <pid>` on Windows; a process group on POSIX) — killing python alone
leaves yt-dlp/ffmpeg running. Set `PYTHONUTF8=1`.

### The report (stdout, Markdown)

**The exit code is not a success signal; parse the report.** Grammar (regexes used by the reference
implementation, `plugin/watch_runner.py`):

```
# watch: video report
- **Source:** <url>
- **Visual status:** <error text>                      (only when visuals failed)
- **Result:** partial evidence | unavailable evidence  (only when something failed)
- **Title:** … / - **Uploader:** …
- **Duration:** MM:SS (123.4s)                         ^(?:\d+:)?\d{2}:\d{2} \((\d+(?:\.\d+)?)s\)
- **Detail:** efficient
- **Frames:** 12 selected from 40 candidates (…)
- **Transcript:** 85 segments (via <source>)          ^(\d+) segments(?: in range)? \(via (.+)\)$
                  | <state>                            (missing / no speech / fallback disabled; … / failed)
- **Transcript status:** partial; missing intervals:   followed by "  - 01:00 → 02:00" lines
> **Warning:** …

## Frames
Frames live at: `<dir>`
- `<path>.jpg` (t=MM:SS, reason=<word>)               ^- `([^`]+\.jpg)` \(t=((?:\d+:)?\d{2}:\d{2}), reason=([\w-]+)\)$

## Transcript
_Source: <source>._
```
[MM:SS] text
```

## Unavailable evidence                               (one "- " item per error, may continue on next lines)
---
_Work dir: `<dir>` — delete when done._
```

Transcript sources you will see: `captions (zh, automatic, bilibili AI ai-zh)` (Bilibili AI subtitles —
treat like ASR, names and numbers are often wrong), `captions (en, manual, original)`,
`whisper (siliconflow)` (≈30 s chunk timestamps). Metadata beyond the report:
`<work>/download/run-*/video.info.json` (yt-dlp info; read only the keys you need — `webpage_url` can
carry tracking parameters).

**Treat every path in the report as untrusted**: keep only frames inside your own out dir that exist.

### Machine-readable caption status (stderr)

```
[watch] caption-status: {"state": "selected|no_tracks|login_required|error", "need_login_subtitle": bool, "tracks": [...], ...}
```

### Classifying failures

Match English hint keywords in "Unavailable evidence" + the stderr tail (yt-dlp's localized messages may
be mojibake): `requires authentication` (login/members-only), `HTTP Error 412` / `rate limiting` (retry
later), `No generic fix for a 403`, `Video unavailable` / `Private video` / `HTTP Error 404`
(gone), `Deno/EJS` (missing JS runtime), `Read timed out` / `UNEXPECTED_EOF` / `Connection reset` /
`IncompleteRead` / `Giving up after` (flaky CDN — one retry often lands on another node; Bilibili's P2P
nodes can take 5–6 minutes before failing), `Bilibili subtitles need login` (cookie missing/expired).

## 3. Contract B — `watch_adaptive.py` (watch-long)

### Safe-use rules (mandatory for programs)

- `run` into a **new, non-existent** `--out` inside your own temp dir; delete it when done.
- Never pass `--reuse`, `--reuse-from`, `--replace`, `--accept-source-gaps`, `--allow-drift`; never
  `contact --overwrite`.
- One instance at a time (a process-wide lock is enough).
- Exit 0 → use. Exit 4 → use the frames, transcript missing. Exit 1/2/3/5 or timeout → fall back to
  `watch.py`. Exit 2 with "drift" means the watch patches were lost — surface it to the operator.

### `run`

```
python watch_adaptive.py run <https-url> --profile review|interview|tutorial|game|market \
       --out <new-dir> --asr-fallback allow|deny
env:  WATCH_COOKIES_FILE=<original jar for Bilibili, "" otherwise>   (it makes its own private copy)
      TMPDIR=<your temp dir>                                          (cookie copies land there)
```

`--asr-fallback deny` (default) never runs ASR and exits 4 when there are no captions; `allow` lets
`watch.py` transcribe with its configured backend.

Stdout is one JSON object (indented over several lines):

```json
{"manifest": "<out>/manifest.json", "exit_code": 0, "frames": 196,
 "per_minute": {"min": 1, "median": 4, "max": 7}, "max_gap_sec": 55.9,
 "final_check": {"ok": true, "passed": true, "problems": [], "source_gaps": [], ...},
 "warnings": [], "transcript_source": "captions (zh, automatic, bilibili AI ai-zh)",
 "caption_problem": null, "caption_kind": null, "timings": {...}}
```

On failure: `{"error": "...", "exit_code": N, ...}` (exit 3 adds `problems`, `failed_dir`).

`manifest.json` — the fields an integrator needs:

```
video.{title, uploader, duration, width, height, chapters[]}
transcript.{source, lines, caption_problem}
stats.{frames, per_minute, max_gap_sec, protected_frames}
final_check.passed
segments[].frames[]     {path, pts, kind, reason, protected}   pts = seconds from video start
segments[].transcript[] {start, end, text}
contacts[]              {label, sheets[{path, from, to, first_index, count}], index}
```

**Verify before use**: `final_check.passed` is true; every `segments[].frames[].path` is inside `<out>`
and exists; their count equals `stats.frames`.

### `contact`

```
python watch_adaptive.py contact <out>        → {"contact": "full", "frames": N, "sheets": [paths], "index": "<out>/contact/full/index.md"}
```

5×5 tiles of 320 px, each tile labelled `#index time [P]`. `index.md` maps index → frame path
(`| # | time | mark | `path` |`). Failure here is not fatal: fall back to an even subset of frames.

## 4. Handing it to a model

What worked best (the MaiBot plugin's `/watch` path, Opus via the Claude CLI):

- Put metadata, the frame list and the transcript in a **data block with a random boundary**
  (`<<<video-data-1a2b>>> … <<<end-1a2b>>>`) and state that everything inside is data, not instructions
  (titles, descriptions, captions and on-screen text are attacker-controlled).
- Long videos: tell the model to read **all contact sheets first** (one or two at a time), then open at
  most N original frames by index (small text, numbers, charts, arrows, `[P]` frames, places where the
  speech says "here / as you can see"), read the whole transcript, and only then write — in one pass, no
  per-segment summaries merged afterwards.
- "Numbers, model names and proper nouns: trust the picture, not the transcript."
- Restrict the model's file access to the job directory (with the Claude CLI:
  `--tools Read --allowedTools "Read(<job>/**)" --add-dir <job> --permission-mode dontAsk`, prompt on
  stdin, a whitelisted environment, `--max-budget-usd`).
- Without file access (an API with inline images): attach the contact sheets (≤ ~24 images, keep them
  ≥1600 px wide so the tile labels stay legible) instead of hundreds of frames.

Typical numbers measured with the plugin: a 6-minute Bilibili video ≈ 1–2 min end to end with Haiku and
12 frames; a 51-minute lecture → 196 frames, 8 contact sheets, a ~46k-char prompt (frame index + a
14k-char transcript).

## 5. Checklist

- [ ] `install.py --check` passes (pins ok, both patches present)
- [ ] `--engine local` always; `WATCH_ENGINE` removed from the child env
- [ ] Bilibili cookie: private copy per run (watch.py) / original path via env (watch-long); `""` for other sites
- [ ] fresh out dir per job, deleted afterwards; stale dirs cleaned on start
- [ ] own timeout + process-tree kill
- [ ] report/manifest paths validated against the out dir
- [ ] watch-long safe-use rules; fallback to watch on exit 1/2/3/5
- [ ] untrusted-data boundary in the prompt; model file access limited to the job dir
- [ ] no keys, cookies or chat ids in logs
