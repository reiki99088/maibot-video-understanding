# Provenance, versions and review status

## Components

| Component | Version | Origin | Local changes |
|---|---|---|---|
| `skills/watch` | 0.3.2 | [bradautomates/claude-video](https://github.com/bradautomates/claude-video) tag `v0.3.2`, MIT (`skills/watch/LICENSE`) | two patches, already applied (below) |
| `skills/watch-long` | SKILL 0.3.0, `watch_adaptive.py` 2.1 | written for this bundle | bundle edition: default paths resolve the sibling `watch` skill and a neutral cache dir |
| `skills/video-understanding` | — | written for this bundle | router + workflow |
| `install.py`, `docs/`, `config/` | — | written for this bundle | |

## Patches on upstream watch (`patches/`)

| Patch | Files | Purpose |
|---|---|---|
| `siliconflow.diff` | `SKILL.md`, `config.py`, `setup.py`, `watch.py`, `whisper.py` | SiliconFlow SenseVoice as a transcription backend (`--whisper siliconflow`, `WATCH_WHISPER_BACKEND=siliconflow`) |
| `bilibili-subs.diff` v3 (2026-12-02) | `scripts/download.py` (`fc8d0ff` → `9226a57`) | Bilibili AI/CC subtitles actually used (upstream always fell back to ASR); danmaku never written; machine-readable `caption-status` line |

SHA-256 of the installed (patched) files, pinned in `watch_adaptive.py` and checked by `install.py --check`:

```
watch.py    2035d89cc916272174bbc129cfc84a0465f7c3ed027190e69aada905fa207835
download.py afaff16dbb4cd0f2de175ea6586e75a1da412b92f9aa08031ca9c1741668ece2
runtime.py  0993c9f0a8b668a71411fd6d5058d2fef91e8d1c93a26797d85cf024a50301fe
```

The files are CRLF; `.gitattributes` disables line-ending conversion so the pins survive a clone.

## Review history of watch-long

`watch_adaptive.py` went through four rounds of independent read-only review (design review,
implementation review, acceptance, final acceptance) with every blocking counter-example turned into a
selftest (74 tests in this edition). Final verdict: **limited trial**. Open issues, all relevant only
when the safe-use rules in `skills/watch-long/SKILL.md` are not followed:

1. `contact --overwrite`: no rollback if the swap fails, and the lock does not coordinate with `run`.
2. Source-gap proof: a failed decode probe can be read as "no frame in source"; dangerous only with
   `--accept-source-gaps`. A related ffmpeg flush tolerance can lose a trailing frame — callers verify
   frame count and existence.
3. Caption preflight: a logged-out Bilibili probe returns exit 5 (`upstream`) instead of 4 (`login`); do
   not infer cookie state from the exit code alone.
4. Reuse identity: `--reuse` / `--reuse-from` can accept a cached job of the same BV id from another site.

Not yet validated: recall on annotated game/HUD footage and small-text ROI; unattended scheduling.

## Where it has run

- Windows 11, Python 3.12 (MaiBot) and 3.14 (standalone), FFmpeg 8.1.1, yt-dlp 2026.10.26.
- MaiBot plugin (`main` branch of this repository): `watch_video` (planner, watch + Sonnet) and `/watch`
  (watch ≤10 min / watch-long 10–120 min + Opus), tested in a live group chat.
- Linux/macOS: the scripts are stdlib + ffmpeg and contain POSIX code paths, but this edition was only
  exercised on Windows.
