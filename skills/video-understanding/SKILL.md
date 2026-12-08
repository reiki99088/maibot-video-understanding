---
name: video-understanding
description: Use when given a video link (Bilibili / YouTube / any yt-dlp site) or a local video and asked what is in it. Routes to `watch` (short clips, one range) or `watch-long` (long videos, full coverage), and carries the workflow and pitfalls.
license: MIT
metadata:
  related_skills: [watch, watch-long]
---

# Video understanding (router + workflow)

The engines are two sibling skills in this bundle:

| Situation | Use | Why |
|---|---|---|
| Video ≤ ~10 min, or only one moment / range | `watch` (`scripts/watch.py`) | fast; frames capped (efficient 50, balanced 100) |
| Video > ~10 min and the user wants it "watched" or a note that replaces watching | `watch-long` (`scripts/watch_adaptive.py`) | density-adaptive frames with no total cap, contact sheets, drill-down |
| `watch-long` exits 1/2/3/5, or the job cannot wait | fall back to `watch` | say that visual coverage is sparse |

Understand the video, not just its subtitles: use frames for on-screen facts and the transcript for
speech. Prefer the platform's captions, then ASR. A platform's own "AI summary" is not a source.

Frame budget should follow length and information density, not a fixed total. Be honest when asked
whether a long video was "fully watched" with plain `watch`: speech is covered fully, visuals sparsely
(about one frame per minute for an hour-long video).

## Procedure

1. **Preflight** (first use in a session): `python <watch>/scripts/setup.py --json` — expect
   `can_proceed: true`. If yt-dlp/ffmpeg are "missing" right after installing them, the process PATH is
   stale; restart or prepend their directories.
2. **Short video / one range** — run `watch` with the report going to a file, not into the chat:
   ```bash
   python <watch>/scripts/watch.py "<URL without share params>" --engine local --detail efficient \
     --out-dir <new-tmp-dir> > report.md 2> err.log
   grep -E '^- \*\*(Title|Uploader|Duration|Frames|Transcript)' report.md
   ```
   Use `--start/--end` to zoom into a range. Pass `--engine local` explicitly so a configured Gemini key
   never uploads the video by surprise. Then read the frames listed under `## Frames` and the transcript.
3. **Check the transcript source** (`- **Transcript:** N segments (via …)`): for Bilibili with a cookie
   configured, a video that has CC or `ai-zh` subtitles should show a `captions (…)` source, not
   `whisper (…)`. If it shows ASR, check the cookie with
   `yt-dlp --cookies <file> --skip-download --list-subs <url>`.
4. **Many frames → contact sheets**: do not open 50 frames one by one if your vision tool is costly;
   tile them (the `watch-long` `contact` subcommand does this for its jobs; for `watch` output, copy
   frames to numbered names and run `ffmpeg -i seq_%03d.jpg -vf "scale=400:-1,tile=5x5" sheet_%d.jpg`).
   Ask for on-screen text (charts, prices, specs, menus, headlines) and zoom where small text matters.
5. **Long video** — follow the `watch-long` skill exactly, including its safe-use rules (fresh output
   dir, no reuse/replace/overwrite flags, fall back on exit 1/2/3/5). A strong model leads: it reads the
   full transcript, all contact sheets and the key frames itself, then writes in one pass. Do not split a
   transcript under ~30k chars into per-segment summaries and stitch them. If you use a cheaper vision
   model for bulk image descriptions, call it **serially** with backoff (5 s / 15 s / 45 s) on 429 or
   broken streams, and verify anything it reports before using it.
6. **Fact-check** news or commentary claims before relaying them; separate confirmed facts from the
   creator's speculation.
7. **Clean up** the work dir (media is ~150–200 MB per hour).

## Output shape

Chat answer for a short video: title / uploader / duration line → short conclusion → sections by
segment with timestamps (claims, numbers, complaints) → what the video did *not* cover (e.g. price) and
skipped sponsor reads → fact-check notes → short processing notes (time, transcript source, ASR
quality, cleanup).

Note that should replace watching: see `watch-long/references/note-standard.md`.

## Pitfalls

- **Bilibili subtitles need a logged-in cookie**; without it yt-dlp lists only `danmaku`. Export the
  cookie jar to a file (Netscape format); never paste cookies into a chat. `--cookies-from-browser`
  fails on Chromium app-bound encryption. yt-dlp rewrites the jar it is given — `watch-long` and the
  bundle's integrations always pass a private copy.
- Upstream `watch` missed Bilibili subtitles (its first metadata probe disabled subtitle writing, and the
  Bilibili extractor fetches subtitles lazily). The bundle's `bilibili-subs.diff` fixes only the Bilibili
  path; the YouTube path is unchanged. Re-apply the patches after upgrading upstream (`patches/README.md`).
- **Burned-in subtitles** (e.g. bilingual reposts) are not a caption track; rely on ASR or frames.
- **Chinese ASR and Bilibili AI subtitles mangle names** (黄仁勋→华仁勋, EXPEED→EXPEAT7, Z6III→Z63);
  correct them from on-screen text, list the corrections, and never quote AI subtitles verbatim as
  "original text".
- **Vision models misattribute inserted b-roll** (e.g. a predecessor product's menu); cross-check frame
  claims against the narration timing.
- ffmpeg on Windows has no `-pattern_type glob`; use the numbered-copy trick above.
- Strip `share_source` / `vd_source` / `si` parameters; the plain video URL is enough.

Design notes for adaptive sampling and the Bilibili subtitle fix: `references/long-video-adaptive-sampling.md`.
