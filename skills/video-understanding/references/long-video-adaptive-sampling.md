# Long-video adaptive frame sampling (watch wrapper design)

Background for `watch-long`: why it is built this way. Read when changing the sampler, or when a reviewer asks why frames are too sparse or too dense.

## Where to build it
- Put the logic in a wrapper script outside the watch skill (here: `watch-long/scripts/watch_adaptive.py`). Reuse upstream watch only for download, captions and ASR. Do not patch `frames.py`: watch is a third-party upstream, and every local patch must be re-applied on each upstream update. The only justified upstream patch is the B站 subtitle fix in `download.py`, which should also be offered upstream.
- Pass `--engine local` explicitly in wrapper calls. Otherwise a later switch of the saved engine to Gemini silently ignores cue frames and uploads the video.

## Density analysis (one cheap ffmpeg pass)
- Command shape: `ffmpeg -i v -an -vf "fps=2,scale=160:-2,select=gte(scene\,0),metadata=print:key=lavfi.scene_score:file=-" -f null -`.
- The `select=gte(scene\,0)` step is mandatory. Without a filter that references `scene`, ffmpeg never computes the score, and the command exits 0 with zero records. Validate the record count against duration×fps and fail loudly when it is empty. Never treat "no data" as "static video".
- Run audio analysis (`silencedetect`) with `-vn`, or map both outputs from the same run, so the video is not decoded twice.
- `scene_score` measures pixel difference, not motion or text change. Steady fast game footage can score low, while flashes and scrolling score high. 160px loses small UI text, and lowering the threshold to catch UI changes also counts cursor and compression noise. Use per-type profiles (interview, gear review, screen tutorial, gameplay, market commentary) with an absolute noise floor rather than unvalidated auto-classification. Per-video p10/p90 normalization can divide by zero and erases the absolute difference between calm and busy videos.
- Speech density from SiliconFlow ASR is chunk-level (~30 s, cut at pauses), so weight chunks by overlap rather than crediting the start window. Silence detection does not distinguish speech from music or game audio.

## Allocation
- Rate per minute is a function of density, for example 1–8 frames/min, with a per-minute safety ceiling (~20/min). Do not set a fixed total.
- Do not round per 30 s window. A static hour at 1/3 frame per window rounds to 0 frames for the whole video. Allocate cumulatively (largest remainder) over the whole video, keep head/tail anchors, and after dedupe refill the largest time gaps so dedupe cannot collapse coverage to one frame.
- Put cue frames (transcript keywords like 看这里/对比/左边右边), OCR-change frames and coverage anchors under one explicit time-bucket rule, so extras cannot silently exceed the intended rate.
- Measured on a 51-min slide lecture: v1 (aggressive dedupe) 79 frames, ~1.5/min — enough for an overview, lost pointer positions; v2 with protection 197 frames, median 4/min, max gap 56 s, ~3 min total wall time.
- Rough expectations for one hour once corrected: static interview ~40–85 frames, screen tutorial ~115–360, gameplay ~100–210. The density pass costs about 30 s to 3 min. These are estimates to calibrate on a real long video before quoting them as measured.

## Extraction and reading
- Extract all chosen timestamps in one batched ffmpeg run. `--timestamps` launches one ffmpeg per point, about 40 s per 300 frames, and its cue frames skip dedupe.
- For dedupe, prefer pHash over watch's 16×16 mean difference, and exempt frames whose on-screen text changed (slides, code, captions).
- Map-reduce over segments is for FRAMES only (frame captioning can be split); the narrative must be written by one strong model that has read the whole transcript. Haiku per-segment summaries merged afterwards produced a thin outline that was rejected as "only a table of contents".

## Protected frames and dedupe calibration
- Protect deictic cue frames (看这里/对比/箭头) and local-change frames (a new arrow, one line of text), but split cue words into strong and weak: common weak words (这个) fire constantly in lectures and inflated one run from ~200 to 352 frames.
- On slide videos ~90% of weak-cue frames differ from the previous kept frame by <0.1% area, yet most of those are a **moving laser pointer** (small area, huge per-channel diff). Merge a weak-cue frame only when max-channel diff is also at noise level; keep its timestamp + subtitle line as an index entry in the manifest instead of a separate image.
- Thin-arrow detection needs ~1280px width, max-channel diff and dilation; 160–320px thumbnails miss it.

## Wrapper safety gates (each was a real review blocker)
- Build into a staging dir and swap only after the final check passes; delete only dirs carrying the tool's owner marker; never delete the input video (check real paths incl. hardlinks); confine `--overwrite` to `<job>/<subcmd>/<label>/` with a whitelisted label.
- Validate reuse by video ID, part, size, duration and param signature.
- Run the final check on actual PTS after dedupe/refill/protection: head, tail, max gap, per-minute bucket; handle non-zero start PTS (use `-copyts`). Repair or trim, else exit non-zero and publish nothing. Only call a gap "source has no frames" after an extraction attempt inside it actually failed. Rate beats protection: drop unprotected frames first.
- Subtitle preflight must return non-zero on upstream failure or zero cues, recheck subtitle state on cache reuse, and decide the B站 path by resolved extractor/final URL, not the input URL.
- Record an upstream-patch fingerprint; refuse by default on drift (`--allow-drift` to override). Keep SKILL.md exit codes/flags in sync with `--help` via a selftest.

## B站 subtitle fix (minimal, scoped)
- Enable a subtitle probe only when the extractor is B站 (BV/AV URLs; resolve b23 short links first). Use `--write-subs --no-write-auto-subs --sub-langs -all` so the list is populated without writing files. Leave the YouTube path unchanged, since turning subtitle writing on globally adds requests and changes the candidate set there.
- B站 `ai-zh` tracks live in the `subtitles` container. Do not move them into automatic captions: watch's second download pass reads the original info JSON by container, so a moved track is never found and watch silently falls back to ASR.
- Selection order for Chinese videos: human `zh-*` first, then `ai-zh`, then other languages. Exclude `danmaku` (XML, breaks VTT conversion) and `live_chat`.
- Before applying: run `git apply --check`, and test offline fixtures (human+AI, AI only, danmaku only, none / not logged in, YouTube manual and ASR). Do live site checks only with the operator's approval.
- Watch for an inherited `--all-subs` in yt-dlp config, which overrides `--sub-langs`.

## Review process that worked
Run market research and source-level design separately, spot-check cited source lines yourself, and get
an independent read-only review before implementation. Reproduce every blocking claim locally before
acting on it. In fix rounds, patch only the listed items and write a failing selftest per item first.
Rerun the test video into a new versioned output dir (`<id>-v2`, `-v3`) so earlier outputs stay comparable.
