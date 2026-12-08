#!/usr/bin/env python3
"""Bounded captions and isolated per-run media downloads through yt-dlp."""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from runtime import configure_stdio, diagnostic, run_text

VIDEO_EXTS = {'.mp4', '.mkv', '.webm', '.mov', '.m4v', '.avi', '.flv', '.wmv'}


def is_url(source: str) -> bool:
    parsed = urlparse(source)
    return not source.startswith('-') and parsed.scheme in ('http', 'https') and bool(parsed.netloc)


def resolve_local(path: str) -> dict:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise SystemExit(f'File not found: {p}')
    return {'video_path': str(p), 'subtitle_path': None, 'info': {'title': p.name, 'url': str(p)}, 'downloaded': False}


def auth_args(cookies_file=None, cookies_from_browser=None) -> list[str]:
    if cookies_file and cookies_from_browser:
        raise SystemExit('Choose either --cookies or --cookies-from-browser, not both.')
    if cookies_from_browser:
        return ['--no-cookies', '--cookies-from-browser', cookies_from_browser]
    if cookies_file:
        return ['--no-cookies-from-browser', '--cookies', str(Path(cookies_file).expanduser().resolve())]
    return []


def _common(directory: Path, auth: list[str]) -> list[str]:
    # Escape literal percent signs in the directory, while retaining template fields.
    prefix = str(directory.resolve()).replace('%', '%%')
    return ['yt-dlp', '--no-playlist', '--no-simulate', *auth,
            '-o', f'{prefix}/video.%(ext)s',
            '-o', f'subtitle:{prefix}/video.%(ext)s',
            '-o', f'infojson:{prefix}/video.%(ext)s']


def network_diagnostic(stderr: str) -> str:
    detail = diagnostic(stderr)
    lower = detail.lower()
    if any(s in lower for s in ('javascript runtime', 'js runtime', 'ejs', 'challenge solver')):
        hint = 'Update yt-dlp with its owning package manager and check Deno/EJS using setup.py --json.'
    elif any(s in lower for s in ('sign in', 'login required', 'authentication required', 'confirm you’re not a bot', "confirm you're not a bot")):
        hint = 'This source requires authentication; supply an explicit cookie option if you have access.'
    elif '429' in lower or 'too many requests' in lower:
        hint = 'The service is rate limiting requests; wait before trying again.'
    elif re.search(r'\b403\b', lower) or 'forbidden' in lower:
        # Only the latest yt-dlp is supported; sites routinely break older releases with 403s.
        hint = 'No generic fix for a 403; update yt-dlp to its latest release and retry once.'
    elif any(s in lower for s in ('egress denied', 'not in the allowlist', 'blocked by network policy')):
        hint = 'This environment blocks the destination; check its network settings or use an accessible local file.'
    elif any(s in lower for s in ('certificate_verify_failed', 'certificate verify failed', 'unable to get local issuer certificate')):
        hint = 'Check your trusted CA configuration; keep TLS verification enabled.'
    else:
        hint = 'Check the original error and update the owning yt-dlp package if needed.'
    return f'{detail}\n{hint}'


def _run(cmd: list[str]):
    result = run_text(cmd)
    if result.returncode != 0:
        raise SystemExit(f'yt-dlp failed (exit {result.returncode}): {network_diagnostic(result.stderr)}')
    return result


def _new_run(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix='run-', dir=out_dir)).resolve()


def _read_metadata(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict) or raw.get('_type') in ('playlist', 'multi_video') or 'entries' in raw:
            raise ValueError('expected one video, not a playlist')
        return raw
    except (OSError, ValueError) as exc:
        raise SystemExit(f'yt-dlp metadata unavailable or invalid: {type(exc).__name__}') from None


def _summary(raw: dict, url: str) -> dict:
    return {'title': raw.get('title'), 'uploader': raw.get('uploader') or raw.get('channel'),
            'duration': raw.get('duration'), 'url': raw.get('webpage_url') or url}


# Bilibili (local patch bilibili-subs.diff): yt-dlp only fills `subtitles` lazily, and files
# AI captions (ai-zh, ai-en, ...) plus the danmaku XML in that same container.
BILIBILI_EXTRACTORS = {'bilibili'}
BILIBILI_HOSTS = ('bilibili.com', 'b23.tv')
BILIBILI_SKIP = {'danmaku', 'live_chat'}
# An inherited `--all-subs` forces --write-subs unless --write-auto-subs is given (yt-dlp
# __init__.py:603-605) and then beats --sub-langs. Bilibili has no automatic_captions, so this
# set writes no subtitle file and does not make the extractor fetch the lazy subtitle list.
BILIBILI_NO_SUBS = ['--no-write-subs', '--write-auto-subs', '--sub-langs', '-all']
LOGIN_SUBS_RE = re.compile(r'subtitles are only available when logged in', re.I)


def is_bilibili(info: dict) -> bool:
    return str(info.get('extractor_key') or info.get('extractor') or '').lower() in BILIBILI_EXTRACTORS


def is_bilibili_url(url: str) -> bool:
    host = (urlparse(url).hostname or '').lower()
    return any(host == h or host.endswith('.' + h) for h in BILIBILI_HOSTS)


YOUTUBE_HOSTS = ('youtube.com', 'youtu.be', 'youtube-nocookie.com')
# First probe for every host that is not known YouTube: the extractor (Bilibili or not) is only
# known after it, so it runs in simulate mode (-J). `--simulate` after _common's `--no-simulate`
# wins, and yt-dlp writes no subtitle, danmaku or info file in simulate mode even when an inherited
# config says --all-subs / --no-simulate / --write-info-json. The info JSON comes from stdout.
FIRST_PROBE_SAFE = ['--dump-single-json', '--simulate', *BILIBILI_NO_SUBS]


def is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or '').lower()
    return any(host == h or host.endswith('.' + h) for h in YOUTUBE_HOSTS)


def _warnings(stderr: str) -> list[str]:
    return [line.strip()[:300] for line in (stderr or '').splitlines() if line.startswith('WARNING:')][:10]


def _bilibili_caption(info: dict, language: str = 'auto') -> dict | None:
    """One Bilibili track; danmaku/XML never.

    Known source language (info.language): its human track -> its AI track first. Otherwise
    human zh-* -> ai-zh -> other human -> other AI. Tracks keep their physical container in
    `src` (always `subtitles` on Bilibili) so the write step enables the right yt-dlp switch;
    `kind` is only the semantic report label. An explicit --sub-lang is a pure exact key match
    (no zh -> zh-CN prefix, no zh -> ai-zh alias); a miss returns None.
    """
    tracks = {}
    for key, formats in (info.get('subtitles') or {}).items():
        formats = [f for f in (formats or []) if isinstance(f, dict) and f.get('ext') != 'xml']
        if formats and key not in BILIBILI_SKIP:
            tracks[key] = formats
    orig = str(info.get('language') or '').split('-')[0].lower() or None
    def describe(key):
        ai = key.startswith('ai-')
        base = key[3:] if ai else key
        prov = f'bilibili AI {key}' if ai else 'original' if orig and base.split('-')[0].lower() == orig else 'unknown'
        return {'key': key, 'language': base, 'kind': 'automatic' if ai else 'manual',
                'provenance': prov, 'src': 'subtitles'}
    if language != 'auto':
        return describe(language) if language in tracks else None
    def rank(key):
        ai = key.startswith('ai-')
        base = key[3:] if ai else key
        prefix = base.split('-')[0].lower()
        zh = prefix == 'zh'
        group = 0 if zh and not ai else 1 if base == 'zh' else 2 if zh else 3 if not ai else 4
        in_orig = bool(orig) and prefix == orig
        return (bool(orig) and not in_orig, in_orig and ai, group, prefix != 'en',
                base not in ('zh-CN', 'zh-Hans'), key)
    return describe(min(tracks, key=rank)) if tracks else None


def select_caption(info: dict, language: str = 'auto') -> dict | None:
    """Select at most one track and keep provenance separate from yt-dlp's clean JSON."""
    if is_bilibili(info):
        return _bilibili_caption(info, language)
    manual = {k: v for k, v in (info.get('subtitles') or {}).items() if v and k != 'live_chat'}
    automatic = {k: v for k, v in (info.get('automatic_captions') or {}).items() if v and k != 'live_chat'}
    youtube = str(info.get('extractor_key') or info.get('extractor') or '').lower().startswith('youtube')
    originals = sorted(k for k in automatic if youtube and k.endswith('-orig'))
    original = originals[0][:-5] if len(originals) == 1 else None
    target = language if language != 'auto' else original or info.get('language')
    def matches(key):
        base = key.removesuffix('-orig')
        if language != 'auto':
            return key == target or base == target or ('-' not in language and base.split('-')[0] == target)
        return target and (base == target or base.split('-')[0] == str(target).split('-')[0])
    def english_first(key):  # Unknown source language: prefer English over alphabetical order.
        return key.removesuffix('-orig').split('-')[0] != 'en', key
    for kind, tracks in (('manual', manual), ('automatic', automatic)):
        keys = sorted(tracks, key=english_first)
        if target:
            keys = sorted((k for k in keys if matches(k)), key=lambda k: (k != target, k != f'{target}-orig', k))
        if keys:
            key = keys[0]
            # Auto mode must prefer original ASR to translated/dubbed metadata.
            if kind == 'automatic' and language == 'auto' and originals:
                key = originals[0]
            base = key.removesuffix('-orig')
            provenance = 'original' if original and base.split('-')[0] == original.split('-')[0] else 'unknown'
            if language != 'auto' and original and base.split('-')[0] != original.split('-')[0]:
                provenance = 'requested translation'
            return {'key': key, 'language': base, 'kind': kind, 'provenance': provenance}
    # Unknown language evidence: select one available track, visibly labeled unknown.
    if language == 'auto':
        for kind, tracks in (('manual', manual), ('automatic', automatic)):
            if tracks:
                key = min(tracks, key=english_first)
                return {'key': key, 'language': key.removesuffix('-orig'), 'kind': kind, 'provenance': 'unknown'}
    return None


SUBTITLE_EXTS = {'.vtt', '.srt', '.ass', '.ssa', '.xml', '.json', '.json3', '.srv1', '.srv2', '.srv3', '.ttml', '.lrc'}


def _remove_stray_subs(run: Path) -> list[str]:
    """Fresh per-run dir: no subtitle-like file here predates the probes. Report what was removed."""
    removed = []
    for stray in run.glob('video.*'):
        if stray.suffix.lower() in SUBTITLE_EXTS and not stray.name.endswith('.info.json'):
            stray.unlink()
            removed.append(stray.name)
    return removed


def _probe_bilibili(run: Path, auth: list[str], info: dict, url: str) -> tuple[dict, str]:
    """Targeted second probe so yt-dlp's Bilibili extractor resolves its lazy subtitle list.

    Runs only after the first probe confirmed the Bilibili extractor. --list-subs makes the
    extractor fetch captions without writing them; --write-auto-subs (Bilibili has no
    automatic_captions) stops a legacy `--all-subs` config from forcing --write-subs.
    Returns the probed info and the probe's stderr (login warnings live there).
    """
    info_path = run / 'video.info.json'
    info_path.unlink(missing_ok=True)  # survive an inherited --no-overwrites
    r = _run([*_common(run, auth), '--skip-download', '--write-info-json', '--list-subs',
              *BILIBILI_NO_SUBS, '--', info.get('webpage_url') or url])
    probed = _read_metadata(info_path)
    if not is_bilibili(probed) or probed.get('id') != info.get('id'):
        raise SystemExit('Bilibili caption probe returned a different video.')
    _remove_stray_subs(run)
    return probed, getattr(r, 'stderr', '') or ''


def _media_only_info(run: Path, info: dict) -> Path:
    """Bilibili media stage: info JSON without any subtitle container, so an inherited
    `--all-subs` has nothing to write (danmaku, extra CC/AI tracks)."""
    path = run / 'video.media.info.json'
    data = {k: v for k, v in info.items() if k not in ('subtitles', 'automatic_captions', 'requested_subtitles')}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def _caption_status(result: dict, info: dict | None, track: dict | None, stderr: str, bilibili: bool) -> dict:
    keys = sorted(k for k, v in ((info or {}).get('subtitles') or {}).items()
                  if v and k not in BILIBILI_SKIP) if bilibili else None
    need_login = bool(LOGIN_SUBS_RE.search(stderr or ''))
    if result.get('subtitle_path'):
        state = 'selected'
    elif result.get('errors'):
        state = 'error'
    else:
        state = 'login_required' if need_login else 'no_tracks'
    return {'state': state, 'bilibili': bilibili, 'track': (track or {}).get('key'), 'tracks': keys,
            'need_login_subtitle': need_login, 'warnings': _warnings(stderr), 'errors': list(result.get('errors') or [])}


def _single_track_info(run: Path, info: dict, track: dict) -> Path:
    """Info JSON exposing only the chosen track, so `--all-subs` cannot add danmaku/others."""
    path = run / 'video.caption.info.json'
    only = {track['key']: [f for f in info['subtitles'][track['key']] if f.get('ext') != 'xml']}
    data = {k: v for k, v in info.items() if k != 'requested_subtitles'}
    data.update(subtitles=only, automatic_captions={})
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def fetch_captions(url: str, out_dir: Path, *, sub_lang='auto', cookies_file=None, cookies_from_browser=None) -> dict:
    auth = auth_args(cookies_file, cookies_from_browser)
    run = _new_run(out_dir)
    info_path = run / 'video.info.json'
    result = {'video_path': None, 'subtitle_path': None, 'info': {'url': url}, 'downloaded': False,
              'run_dir': str(run), 'info_path': None, 'caption_track': None, 'errors': []}
    info, track, stderr, bilibili = None, None, '', False
    try:
        if is_youtube_url(url):  # known YouTube host: upstream probe unchanged
            _run([*_common(run, auth), '--skip-download', '--write-info-json',
                  '--no-write-subs', '--no-write-auto-subs', '--', url])
        else:  # Bilibili, short links, mirrors, unknown hosts: nothing may be written before we know
            r = _run([*_common(run, auth), *FIRST_PROBE_SAFE, '--', url])
            info_path.write_text(getattr(r, 'stdout', '') or '', encoding='utf-8')
        info = _read_metadata(info_path)
        bilibili = is_bilibili(info)
        if bilibili:
            _remove_stray_subs(run)  # defensive: the simulate probe writes nothing
            info, stderr = _probe_bilibili(run, auth, info, url)
            result.update(bilibili=True, media_info_path=str(_media_only_info(run, info)))
        result.update(info=_summary(info, url), info_path=str(info_path))
        track = select_caption(info, sub_lang)
        if not track:
            if bilibili and LOGIN_SUBS_RE.search(stderr):
                result['errors'].append('Bilibili subtitles need login (need_login_subtitle): '
                                        'cookie missing or expired; no caption track available.')
            return result
        result['caption_track'] = track
        src = track.get('src') or ('subtitles' if track['kind'] == 'manual' else 'automatic_captions')
        load_path = _single_track_info(run, info, track) if bilibili else info_path
        # --sub-langs accumulates across configs: explicitly clear inherited all.
        _run([*_common(run, auth), '--load-info-json', str(load_path), '--skip-download',
              '--no-write-info-json',
              '--write-subs' if src == 'subtitles' else '--no-write-subs',
              '--write-auto-subs' if src == 'automatic_captions' else '--no-write-auto-subs',
              '--sub-langs', '-all,^' + re.escape(track['key']) + '$',
              '--sub-format', 'vtt/best', '--convert-subs', 'vtt'])
        subtitle = (run / f"video.{track['key']}.vtt").resolve()
        if not subtitle.is_relative_to(run) or not subtitle.is_file() or not subtitle.stat().st_size:
            raise SystemExit('yt-dlp did not produce the selected caption track.')
        result['subtitle_path'] = str(subtitle)
    except SystemExit as exc:
        result['errors'].append(str(exc))
        print(f'[watch] captions unavailable: {exc}', file=sys.stderr)
    finally:
        status = _caption_status(result, info, track, stderr, bilibili)
        result['caption_status'] = status
        # Machine-readable line for wrappers (watch.py forwards stderr untouched).
        print('[watch] caption-status: ' + json.dumps(status, ensure_ascii=False), file=sys.stderr)
    return result


def download_url(url: str, out_dir: Path, audio_only: bool = False, *, context=None,
                 cookies_file=None, cookies_from_browser=None) -> dict:
    auth = auth_args(cookies_file, cookies_from_browser)
    context = context or {}
    run = Path(context['run_dir']) if context.get('run_dir') else _new_run(out_dir)
    record = run / 'final-path.jsonl'
    record.unlink(missing_ok=True)
    fmt = 'ba/bestaudio' if audio_only else 'bv*[height<=720]+ba/b[height<=720]/bv+ba/b'
    bilibili = context.get('bilibili') or (not context.get('info_path') and is_bilibili_url(url))
    no_subs = BILIBILI_NO_SUBS if bilibili else ['--no-write-subs', '--no-write-auto-subs']
    cmd = [*_common(run, auth), '-N', '8', '-f', fmt, '--merge-output-format', 'mp4',
           '--no-ignore-errors', *no_subs, '--write-info-json',
           '--print-to-file', 'after_move:%(filepath)j', str(record).replace('%', '%%')]
    load = context.get('media_info_path') or context.get('info_path')
    if load:
        cmd += ['--load-info-json', load]
    else:
        cmd += ['--', url]
    _run(cmd)
    try:
        lines = record.read_text(encoding='utf-8').splitlines()
        if len(lines) != 1:
            raise ValueError()
        value = json.loads(lines[0])
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError()
        video = Path(value).resolve()
        if (not video.is_relative_to(run.resolve()) or not video.is_file() or video.stat().st_size == 0
                or video.suffix in ('.part', '.ytdl', '.json', '.vtt') or re.search(r'\.f\d+\.', video.name)):
            raise ValueError()
    except (OSError, ValueError, TypeError):
        raise SystemExit('yt-dlp did not report one completed, nonempty media file inside this run directory.') from None
    info = context.get('info') or _summary(_read_metadata(run / 'video.info.json'), url)
    return {**context, 'video_path': str(video), 'subtitle_path': context.get('subtitle_path'),
            'info': info, 'downloaded': True, 'run_dir': str(run)}


def download(source: str, out_dir: Path, audio_only: bool = False, **kwargs) -> dict:
    return download_url(source, out_dir, audio_only, **kwargs) if is_url(source) else resolve_local(source)


if __name__ == '__main__':
    configure_stdio()
    if len(sys.argv) != 3:
        raise SystemExit('usage: download.py <url-or-path> <out-dir>')
    print(json.dumps(download(sys.argv[1], Path(sys.argv[2])), indent=2))
