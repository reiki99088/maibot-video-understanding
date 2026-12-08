---
name: watch-long
description: Use when a video is longer than ~10 minutes or needs full visual coverage. Density-adaptive frame sampling (no total frame cap), contact sheets and drill-down on top of the `watch` skill.
version: 0.3.0
license: MIT
platforms: [windows, linux, macos]
metadata:
  tags: [video, bilibili, youtube, frames, contact-sheet, long-video]
  related_skills: [watch, video-understanding]
  tested_on: "Windows 11, Python 3.12 / 3.14, FFmpeg 8.1, yt-dlp 2026.10.26"
---

# watch-long: adaptive frames, contact sheets and drill-down for long videos

Upstream `watch` caps frames per detail level (efficient 50, balanced 100), so an hour-long video gets
about one frame per minute. `scripts/watch_adaptive.py` (stdlib + ffmpeg/ffprobe only) wraps `watch`
for download and captions, then samples frames by information density with **no total cap**. It
protects detail frames (small local changes such as a new arrow or text line, and moments where the
speaker points at the picture), checks the final frames on real PTS, and publishes atomically.

A strong model should do the watching and writing itself: read the whole transcript, look at every
contact sheet, open single frames where detail matters, then write. A cheaper vision model is at most
an optional per-image describer.

## Status and safe-use rules (read first)

Limited trial. An independent review (the bundle's `docs/provenance.md`) left four open issues for
unattended use: contact-sheet overwrite has no rollback; a failed decode probe can be counted as a
"source gap"; the caption preflight can report the wrong error class; and a cached job can be reused
across sites for the same BV id. **All four are avoided by these rules**, which every caller
(interactive agent or automated integration) must follow:

- Always write to a **fresh** output dir (pass a new, non-existent `--out`), and delete it when done.
- Never pass `--reuse`, `--reuse-from`, `--replace`, `--accept-source-gaps` or `--allow-drift`.
- Never re-render with `contact --overwrite`; use a new `--label` instead.
- Treat exit 3 (and 1, 2, 5) as "no usable result" and fall back to plain `watch`.
- Treat exit 4 only as "no captions": frames are still published and usable. Do not conclude that the
  cookie expired unless `caption_kind` is `login`, and verify before saying so.
- Before using frames, check that every frame listed in `manifest.json` exists inside the job dir and
  that their count equals `stats.frames` (an ffmpeg flush error can lose a trailing frame silently).
- Run one instance at a time.

## Prerequisites

- The `watch` skill from this bundle (with its two local patches) installed as a **sibling** directory
  (`<skills>/watch/scripts/watch.py`), or `WATCH_SCRIPTS` pointing at its `scripts/` dir.
  `watch_adaptive.py` pins the SHA-256 of three patched upstream files and refuses on drift (exit 2).
- ffmpeg and ffprobe on PATH (yt-dlp and deno too, for `watch`).
- Python 3.10+. Below, `PY` is that interpreter and `W` is the absolute path of
  `scripts/watch_adaptive.py`.
- Bilibili AI captions need a logged-in cookie jar (`WATCH_COOKIES_FILE`, see the `watch` skill). The
  wrapper always hands yt-dlp a private copy; the original jar is never rewritten.
- Default job root: `WATCH_ADAPTIVE_CACHE`, else `%LOCALAPPDATA%/watch-adaptive` on Windows, else
  `~/.cache/watch-adaptive`. With the safe-use rules you always pass `--out` anyway.

## Exit codes (`run`/`drill`/`contact`/`captions` print one JSON object on stdout; `selftest` prints unittest text)

| code | meaning | what to do |
|---|---|---|
| 0 | ok | continue |
| 1 | error (ffmpeg, I/O, unexpected exception) | read the `error` field; fall back to `watch` or report |
| 2 | refused: `--out` not new/ours, bad args or label, identity mismatch, drill over its requested rate, **upstream watch drift** (pinned SHA-256 differs; the message says so) | fix the arguments; on drift re-apply the bundle patches (`patches/README.md`) - it is **not** a cookie problem. Never delete dirs by hand to get past it |
| 3 | final check failed: `run` gap/rate/head/tail after repair (JSON has `problems`, `failed_dir`, `source_gaps`; nothing published), or `drill` frames over `--max-per-min` on actual PTS (nothing kept) | report the problems; fall back to `watch` |
| 4 | **captions unavailable, cloud ASR not used** (`--asr-fallback deny`, the default): no track, zero cues, or `need_login_subtitle`. `run` still publishes the frames | use the frames. `caption_kind`: `login` -> the Bilibili cookie needs refreshing; `no_tracks`/`unknown` -> the video has no usable track. Pass `--asr-fallback allow` to let `watch` transcribe instead (its configured backend; cloud backends cost money and upload the audio) |
| 5 | upstream failure: `watch.py` exited non-zero, caption fetch error, or no caption-status line (format drift) | report it; do not treat it as a cookie problem |

For a quick check without downloading media, run `$PY $W captions '<url>'`. It never downloads media,
never runs ASR, and returns 0, 2, 4 or 5.

## Procedure

1. **Pick the profile explicitly** and say which: `review` (default: reviews, explainers, slides),
   `interview`, `tutorial` (screen recordings), `game`, `market` (charts).
2. **Run the wrapper** into a new dir (about 3–6 min for 1 h of 720p; run it in the background if your
   tool has a short foreground limit):
   `$PY $W run '<url>' --profile review --out <new-dir> --asr-fallback allow`
   Quote the URL; strip share-tracking parameters. Done when the JSON says `final_check.passed: true`
   and the exit code is 0 (or 4, handled as above). Exit 0 means the frames passed the coverage
   contract, not that you can write without reading them.
3. **Contact sheets.** `$PY $W contact <job>` (5×5 tiles, 320 px, labelled `#index time [P]`). Its JSON
   lists `sheets` and `index` (`contact/<label>/index.md`, index -> frame path). Read every sheet in
   order (about 4 sheets per 100 frames), then open single frames by index. A sub-range:
   `$PY $W contact <job> --range 12:00-20:00 --label part2`; drilled frames: `$PY $W contact <job> --set drill:<label>`.
4. **Read everything that is text**: the whole transcript (`segment_NN.md`, or the VTT), the chapter
   list and `manifest.json` (`transcript.source`, `stats`, `final_check`). Decide the key ranges
   yourself: claims with numbers, diagrams, comparisons, `[P]` frames, and places where the speech
   refers to something the sheet shows unclearly.
5. **Drill the key ranges and look yourself**:
   `$PY $W drill <job> --range 31:10-31:40 --every 2 --reason "die shot labels" --label dieshot`
   (or `--at 1:02:03,1:05:00`, or `--range A-B --fps 1`). Frames come from the downloaded source
   (≤720p), so drilling helps you read a moment exactly, not add sharpness. The guard is 60 frames per
   minute, checked on the requested times (exit 2) and again on actual PTS (exit 3, nothing kept);
   raise it with `--max-per-min` only for a short range. On slide-style videos denser sampling mostly
   returns duplicates; the gain comes from reading one key frame closely.
6. **Write.** Read the whole transcript once (1 h ≈ 15k Chinese chars fits in one read) and write in
   one pass. Do **not** summarise per segment and then merge the summaries: that compresses twice and
   leaves a timestamped table of contents with the arguments missing. Split only the image reading,
   never the writing. For a "reading it ≈ watching it" note, see `references/note-standard.md`.
7. **Report provenance**: transcript source, frames per minute (`stats.per_minute`), any exit-4 or
   degraded status, and which ranges were drilled.

## Pitfalls

- AI captions and ASR mishear product names and numbers (EXPEED7 -> "EXPEAT7"). Prefer the frames.
- Frames are ≤720p (upstream download format). Say so when small text is unreadable.
- The wrapper builds in `.<job>.staging-*` and swaps it in only after `final_check` passes; it never
  deletes a dir without its owner marker. A failed run leaves evidence in `.<job>.failed-*`.
- A weak pointing cue ("这个/这里/可以看到") on an unchanged picture is not a new image: its time and
  caption line are listed under the kept frame (`merged_cues`, and "also pointed at …" in `segment_NN.md`).
- Media is about 150–200 MB per hour; delete the job dir when done.

## Verification

- `$PY $W selftest` → `OK` (74 tests, including the reviewers' counter-examples, the drift gate, exit-code
  mapping and this file's exit codes and flags checked against the CLI).
- `manifest.json`: `final_check.passed == true`, `stats.max_gap_sec <= params.max_gap`,
  `stats.max_frames_per_bucket <= params.r_cap`, and the segment frame counts sum to `stats.frames`.
