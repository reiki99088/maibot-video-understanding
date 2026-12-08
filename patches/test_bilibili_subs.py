#!/usr/bin/env python3
"""Offline fixture tests for patches/bilibili-subs.diff (no network, no yt-dlp).

Run:  python ~/.config/watch/patches/test_bilibili_subs.py [-v]
Env WATCH_SCRIPTS overrides the scripts dir (default ~/.agents/skills/watch/scripts).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS = Path(os.environ.get('WATCH_SCRIPTS') or Path.home() / '.agents/skills/watch/scripts')
sys.path.insert(0, str(SCRIPTS))
import download  # noqa: E402

DANMAKU = [{'ext': 'xml', 'url': 'https://comment.bilibili.com/1'}]
SRT = lambda: [{'ext': 'srt', 'data': '1\n00:00:00,000 --> 00:00:01,000\nhi\n'}]  # noqa: E731
VTT = lambda: [{'ext': 'vtt', 'url': 'https://x/y.vtt'}]  # noqa: E731


def bili(subs: dict) -> dict:
    return {'id': 'BV1x', 'extractor_key': 'BiliBili', 'extractor': 'BiliBili', 'title': 't',
            'duration': 10, 'webpage_url': 'https://www.bilibili.com/video/BV1x/', 'subtitles': subs}


def yt(subs=None, auto=None, language=None) -> dict:
    return {'id': 'abc', 'extractor_key': 'Youtube', 'extractor': 'youtube', 'title': 't', 'duration': 10,
            'language': language, 'subtitles': subs or {}, 'automatic_captions': auto or {}}


class SelectBilibili(unittest.TestCase):
    def test_manual_plus_ai_prefers_manual_zh(self):
        t = download.select_caption(bili({'danmaku': DANMAKU, 'ai-zh': SRT(), 'zh-CN': SRT(), 'en-US': SRT()}))
        self.assertEqual((t['key'], t['kind'], t['src']), ('zh-CN', 'manual', 'subtitles'))

    def test_ai_zh_beats_english_manual(self):
        t = download.select_caption(bili({'danmaku': DANMAKU, 'ai-zh': SRT(), 'en-US': SRT()}))
        self.assertEqual((t['key'], t['kind']), ('ai-zh', 'automatic'))

    def test_only_ai_keeps_subtitles_source(self):
        t = download.select_caption(bili({'danmaku': DANMAKU, 'ai-zh': SRT()}))
        self.assertEqual(t, {'key': 'ai-zh', 'language': 'zh', 'kind': 'automatic',
                             'provenance': 'bilibili AI ai-zh', 'src': 'subtitles'})

    def test_only_danmaku_selects_nothing(self):
        self.assertIsNone(download.select_caption(bili({'danmaku': DANMAKU})))

    def test_no_subtitles(self):
        self.assertIsNone(download.select_caption(bili({})))
        self.assertIsNone(download.select_caption({'extractor_key': 'BiliBili'}))

    def test_other_languages_after_chinese(self):
        t = download.select_caption(bili({'ai-en': SRT(), 'ja': SRT(), 'en-US': SRT()}))
        self.assertEqual(t['key'], 'en-US')  # human before AI; English first among unknowns
        t = download.select_caption(bili({'ai-en': SRT(), 'ai-zh': SRT(), 'zh-Hant': SRT()}))
        self.assertEqual(t['key'], 'zh-Hant')

    def test_xml_only_track_is_skipped(self):
        self.assertIsNone(download.select_caption(bili({'zh-CN': [{'ext': 'xml', 'url': 'u'}]})))

    def test_explicit_lang_is_exact(self):
        info = bili({'danmaku': DANMAKU, 'ai-zh': SRT(), 'zh-CN': SRT()})
        self.assertEqual(download.select_caption(info, 'ai-zh')['key'], 'ai-zh')
        self.assertEqual(download.select_caption(info, 'zh-CN')['key'], 'zh-CN')
        self.assertIsNone(download.select_caption(info, 'zh'))  # pure exact: no zh -> zh-CN prefix
        self.assertIsNone(download.select_caption(bili({'ai-zh': SRT()}), 'zh-CN'))  # no zh -> ai-zh alias
        self.assertIsNone(download.select_caption(info, 'danmaku'))

    def test_known_source_language_wins(self):
        info = dict(bili({'zh-CN': SRT(), 'ai-zh': SRT(), 'ja': SRT(), 'ai-ja': SRT()}), language='ja')
        t = download.select_caption(info)
        self.assertEqual((t['key'], t['provenance']), ('ja', 'original'))
        info = dict(bili({'zh-CN': SRT(), 'ai-ja': SRT()}), language='ja')
        self.assertEqual(download.select_caption(info)['key'], 'ai-ja')  # original-language AI beats zh human
        info = dict(bili({'en-US': SRT(), 'ai-zh': SRT()}), language='zh')
        self.assertEqual(download.select_caption(info)['key'], 'ai-zh')

    def test_bilibili_url_detection(self):
        for u in ('https://www.bilibili.com/video/BV1x', 'https://m.bilibili.com/video/BV1x', 'https://b23.tv/abc'):
            self.assertTrue(download.is_bilibili_url(u), u)
        for u in ('https://www.youtube.com/watch?v=x', 'https://notbilibili.com/x', 'https://bilibili.com.evil.io/'):
            self.assertFalse(download.is_bilibili_url(u), u)


class SelectYouTubeUnchanged(unittest.TestCase):
    """Same expectations as the unpatched upstream select_caption."""
    def test_manual(self):
        t = download.select_caption(yt(subs={'en': VTT(), 'de': VTT()}, auto={'en-orig': VTT(), 'en': VTT()}))
        self.assertEqual((t['key'], t['kind']), ('en', 'manual'))
        self.assertNotIn('src', t)

    def test_automatic_orig(self):
        t = download.select_caption(yt(auto={'ja-orig': VTT(), 'ja': VTT(), 'en': VTT()}))
        self.assertEqual((t['key'], t['kind'], t['provenance']), ('ja-orig', 'automatic', 'original'))

    def test_empty(self):
        self.assertIsNone(download.select_caption(yt()))
        self.assertIsNone(download.select_caption(yt(subs={'live_chat': VTT()})))


class FetchFlow(unittest.TestCase):
    """fetch_captions with a fake yt-dlp: which probes run and which switches are used."""
    def run_fetch(self, first: dict, probed: dict | None, write_ok=True, sub_lang='auto', url='https://example/v',
                  probe_stderr=''):
        calls = []
        def fake_run(cmd):
            calls.append(cmd)
            prefix = Path(cmd[cmd.index('-o') + 1]).parent
            if '--load-info-json' in cmd:
                if write_ok:
                    key = cmd[cmd.index('--sub-langs') + 1].split('^')[1].rstrip('$').replace('\\', '')
                    (prefix / f'video.{key}.vtt').write_text('WEBVTT\n\n00:00.000 --> 00:01.000\nhi\n', encoding='utf-8')
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            data = probed if '--list-subs' in cmd else first
            if '--dump-single-json' in cmd:  # simulate-mode first probe: JSON on stdout, no files
                return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr='')
            (prefix / 'video.info.json').write_text(json.dumps(data), encoding='utf-8')
            if '--list-subs' in cmd:  # simulate a stray file written by an old --all-subs config
                (prefix / 'video.danmaku.xml').write_text('<i/>', encoding='utf-8')
            return SimpleNamespace(returncode=0, stdout='', stderr=probe_stderr if '--list-subs' in cmd else '')
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(download, '_run', fake_run), \
                contextlib.redirect_stderr(err):
            res = download.fetch_captions(url, Path(tmp), sub_lang=sub_lang)
            run = Path(res['run_dir'])
            loaded = None
            if calls and '--load-info-json' in calls[-1]:
                loaded = json.loads(Path(calls[-1][calls[-1].index('--load-info-json') + 1]).read_text(encoding='utf-8'))
            files = sorted(p.name for p in run.iterdir())
            media_info = json.loads(Path(res['media_info_path']).read_text(encoding='utf-8')) \
                if res.get('media_info_path') else None
        self.stderr = err.getvalue()
        self.media_info = media_info
        return res, calls, loaded, files

    def test_bilibili_ai_only(self):
        first = bili({})
        probed = bili({'danmaku': DANMAKU, 'ai-zh': SRT()})
        res, calls, loaded, files = self.run_fetch(first, probed)
        self.assertEqual(len(calls), 3)
        self.assertIn('--no-write-subs', calls[0])
        probe = calls[1]
        self.assertIn('--list-subs', probe)
        self.assertEqual(probe[probe.index('--sub-langs') + 1], '-all')
        self.assertIn('--write-auto-subs', probe)  # neutralises a legacy --all-subs config
        write = calls[2]
        self.assertIn('--write-subs', write)        # ai-* lives in `subtitles`
        self.assertIn('--no-write-auto-subs', write)
        self.assertEqual(list(loaded['subtitles']), ['ai-zh'])  # danmaku hidden from --all-subs
        self.assertEqual(loaded['automatic_captions'], {})
        self.assertEqual(res['caption_track']['key'], 'ai-zh')
        self.assertTrue(res['subtitle_path'].endswith('video.ai-zh.vtt'))
        self.assertNotIn('video.danmaku.xml', files)
        self.assertEqual(res['errors'], [])

    def test_bilibili_manual_plus_ai(self):
        res, calls, loaded, _ = self.run_fetch(bili({}), bili({'danmaku': DANMAKU, 'ai-zh': SRT(), 'zh-CN': SRT()}))
        self.assertEqual(res['caption_track']['key'], 'zh-CN')
        self.assertEqual(list(loaded['subtitles']), ['zh-CN'])

    def test_bilibili_danmaku_only_no_write(self):
        res, calls, _, files = self.run_fetch(bili({}), bili({'danmaku': DANMAKU}))
        self.assertEqual(len(calls), 2)
        self.assertIsNone(res['caption_track'])
        self.assertIsNone(res['subtitle_path'])
        self.assertNotIn('video.danmaku.xml', files)

    def test_bilibili_none(self):
        res, calls, _, _ = self.run_fetch(bili({}), bili({}))
        self.assertEqual(len(calls), 2)
        self.assertIsNone(res['subtitle_path'])

    def test_bilibili_probe_mismatch_is_error(self):
        other = dict(bili({'ai-zh': SRT()}), id='BV2y')
        res, _, _, _ = self.run_fetch(bili({}), other)
        self.assertIsNone(res['subtitle_path'])
        self.assertTrue(res['errors'])

    def test_youtube_manual_single_probe(self):
        res, calls, loaded, _ = self.run_fetch(yt(subs={'en': VTT()}), None)
        self.assertEqual(len(calls), 2)
        self.assertFalse(any('--list-subs' in c for c in calls))
        self.assertIn('--write-subs', calls[1])
        self.assertEqual(Path(calls[1][calls[1].index('--load-info-json') + 1]).name, 'video.info.json')
        self.assertEqual(res['caption_track']['key'], 'en')

    def test_youtube_automatic(self):
        res, calls, _, _ = self.run_fetch(yt(auto={'en-orig': VTT(), 'fr': VTT()}), None)
        self.assertIn('--write-auto-subs', calls[1])
        self.assertIn('--no-write-subs', calls[1])
        self.assertEqual(res['caption_track']['key'], 'en-orig')

    def test_youtube_empty(self):
        res, calls, _, _ = self.run_fetch(yt(), None)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(res['subtitle_path'])

    def test_bilibili_url_first_probe_neutralises_all_subs(self):
        """First probe of a known Bilibili host must not let --all-subs write danmaku."""
        res, calls, _, _ = self.run_fetch(bili({}), bili({'ai-zh': SRT()}), url='https://www.bilibili.com/video/BV1x/')
        first = calls[0]
        self.assertIn('--write-auto-subs', first)
        self.assertEqual(first[first.index('--sub-langs') + 1], '-all')
        self.assertNotIn('--list-subs', first)
        # YouTube first probe unchanged from upstream
        _, ycalls, _, _ = self.run_fetch(yt(subs={'en': VTT()}), None, url='https://www.youtube.com/watch?v=abcdefghijk')
        self.assertIn('--no-write-subs', ycalls[0])
        self.assertIn('--no-write-auto-subs', ycalls[0])
        self.assertNotIn('--sub-langs', ycalls[0])

    def test_unknown_host_redirecting_to_bilibili_first_probe_writes_nothing(self):
        """Sol E: a short link / mirror host that resolves to Bilibili used the leaky upstream switches
        in the first probe (files were only deleted afterwards). Before the probe the extractor is
        unknown, so every host that is not a known YouTube host is probed in simulate mode (-J):
        yt-dlp then neither fetches nor writes any subtitle, whatever an inherited config says."""
        for url in ('https://short.example/abc', 'https://m.example.org/v/BV1x', 'https://b23.tv/x',
                    'https://www.bilibili.com/video/BV1x/'):
            res, calls, _, files = self.run_fetch(bili({}), bili({'ai-zh': SRT()}), url=url)
            first = calls[0]
            self.assertIn('--dump-single-json', first, url)
            self.assertGreater(first.index('--simulate'), first.index('--no-simulate'), url)  # later wins
            self.assertNotIn('--write-info-json', first, url)
            self.assertTrue(res['bilibili'])
            self.assertEqual(res['caption_track']['key'], 'ai-zh')
            self.assertIn('video.info.json', files)  # written by download.py from the -J output
        for url in ('https://youtu.be/abcdefghijk', 'https://m.youtube.com/watch?v=abcdefghijk',
                    'https://www.youtube.com/watch?v=abcdefghijk'):
            _, ycalls, _, _ = self.run_fetch(yt(subs={'en': VTT()}), None, url=url)
            self.assertNotIn('--dump-single-json', ycalls[0], url)  # YouTube: upstream probe unchanged
            self.assertIn('--no-write-auto-subs', ycalls[0], url)
        self.assertTrue(download.is_youtube_url('https://www.youtube.com/watch?v=x'))
        self.assertFalse(download.is_youtube_url('https://youtube.com.evil.example/x'))

    def test_bilibili_media_info_has_no_subtitles(self):
        res, _, _, _ = self.run_fetch(bili({}), bili({'danmaku': DANMAKU, 'ai-zh': SRT(), 'zh-CN': SRT()}))
        self.assertTrue(res['bilibili'])
        self.assertNotIn('subtitles', self.media_info)
        self.assertNotIn('automatic_captions', self.media_info)
        self.assertNotIn('requested_subtitles', self.media_info)

    def test_media_download_uses_media_only_info(self):
        calls = []
        def fake_run(cmd):
            calls.append(cmd)
            run = Path(cmd[cmd.index('--print-to-file') + 2])
            video = run.parent / 'video.mp4'
            video.write_bytes(b'x')
            run.write_text(json.dumps(str(video)) + '\n', encoding='utf-8')
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(download, '_run', fake_run):
            run_dir = Path(tmp) / 'run-x'
            run_dir.mkdir()
            ctx = {'run_dir': str(run_dir), 'info_path': str(run_dir / 'video.info.json'),
                   'media_info_path': str(run_dir / 'video.media.info.json'), 'bilibili': True, 'info': {'title': 't'}}
            download.download_url('https://www.bilibili.com/video/BV1x/', Path(tmp), context=ctx)
            yctx = {'run_dir': str(run_dir), 'info_path': str(run_dir / 'video.info.json'), 'info': {'title': 't'}}
            download.download_url('https://www.youtube.com/watch?v=abcdefghijk', Path(tmp), context=yctx)
        bcmd, ycmd = calls
        self.assertEqual(bcmd[bcmd.index('--load-info-json') + 1], ctx['media_info_path'])
        self.assertIn('--write-auto-subs', bcmd)          # disarms an inherited --all-subs
        self.assertEqual(bcmd[bcmd.index('--sub-langs') + 1], '-all')
        self.assertEqual(ycmd[ycmd.index('--load-info-json') + 1], yctx['info_path'])
        self.assertIn('--no-write-auto-subs', ycmd)      # YouTube: upstream switches unchanged
        self.assertNotIn('--sub-langs', ycmd)

    def test_need_login_subtitle_is_reported(self):
        warn = 'WARNING: [BiliBili] 1: Subtitles are only available when logged in. Use --cookies ...\n'
        res, _, _, _ = self.run_fetch(bili({}), bili({'danmaku': DANMAKU}), probe_stderr=warn)
        st = res['caption_status']
        self.assertEqual(st['state'], 'error')
        self.assertTrue(st['need_login_subtitle'])
        self.assertTrue(any('need_login_subtitle' in e for e in res['errors']))
        self.assertIn('[watch] caption-status: ', self.stderr)
        line = [l for l in self.stderr.splitlines() if l.startswith('[watch] caption-status: ')][-1]
        self.assertTrue(json.loads(line.split(': ', 1)[1])['need_login_subtitle'])
        # tracks listed although login is needed: still selected, warning kept visible
        res, _, _, _ = self.run_fetch(bili({}), bili({'zh-CN': SRT()}), probe_stderr=warn)
        self.assertEqual(res['caption_status']['state'], 'selected')
        self.assertTrue(res['caption_status']['need_login_subtitle'])
        self.assertEqual(res['caption_status']['tracks'], ['zh-CN'])

    def test_no_tracks_status(self):
        res, _, _, _ = self.run_fetch(bili({}), bili({'danmaku': DANMAKU}))
        self.assertEqual(res['caption_status']['state'], 'no_tracks')
        self.assertFalse(res['caption_status']['need_login_subtitle'])


YTDLP = os.environ.get('YTDLP') or 'yt-dlp'


@unittest.skipUnless(subprocess.run(['where' if os.name == 'nt' else 'which', YTDLP], capture_output=True).returncode == 0,
                     'yt-dlp not installed')
class RealYtDlpAllSubs(unittest.TestCase):
    """Real yt-dlp, offline (--load-info-json, --skip-download): a config with --all-subs must not
    write danmaku or extra tracks with the switches the patch uses for Bilibili."""
    def run_ytdlp(self, tmp: Path, info: dict, switches: list[str]) -> list[str]:
        conf = tmp / 'all-subs.conf'
        conf.write_text('--all-subs\n', encoding='utf-8')
        out = tmp / 'out'
        out.mkdir()
        ij = tmp / 'in.info.json'
        ij.write_text(json.dumps(info), encoding='utf-8')
        r = subprocess.run([YTDLP, '--ignore-config', '--config-locations', str(conf), '--no-simulate', '--skip-download',
                            '-o', str(out / 'video.%(ext)s'), '-o', f'subtitle:{out}/video.%(ext)s',
                            '--load-info-json', str(ij), *switches], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        return sorted(p.name for p in out.iterdir())

    def info(self):
        subs = {'danmaku': [{'ext': 'xml', 'data': '<i/>'}], 'ai-zh': SRT(), 'zh-CN': SRT()}
        return {'id': 'BV1x', 'title': 't', 'extractor': 'BiliBili', 'extractor_key': 'BiliBili',
                'webpage_url': 'https://www.bilibili.com/video/BV1x/', 'ext': 'mp4', 'subtitles': subs,
                'formats': [{'format_id': 'f', 'url': 'https://example.invalid/v.mp4', 'ext': 'mp4'}]}

    def test_upstream_switches_leak_with_all_subs(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = self.run_ytdlp(Path(tmp), self.info(), ['--no-write-subs', '--no-write-auto-subs'])
        self.assertIn('video.danmaku.xml', files)  # the Sol counter-example: why the patch is needed

    def test_patch_switches_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = self.run_ytdlp(Path(tmp), self.info(), download.BILIBILI_NO_SUBS)
        self.assertEqual(files, [])

    def test_media_only_info_writes_nothing_even_with_upstream_switches(self):
        info = {k: v for k, v in self.info().items() if k != 'subtitles'}
        with tempfile.TemporaryDirectory() as tmp:
            files = self.run_ytdlp(Path(tmp), info, ['--no-write-subs', '--no-write-auto-subs'])
        self.assertEqual(files, [])

    def test_simulate_probe_writes_nothing_with_all_subs_config(self):
        """The unknown-host first probe (-J --simulate after the upstream --no-simulate) writes no
        file even with --all-subs AND --no-simulate in an inherited config, for manual, danmaku and
        automatic tracks; the JSON on stdout still lists them (selection works as before)."""
        info = dict(self.info(), automatic_captions={'en': [{'ext': 'vtt', 'data': 'WEBVTT\n\n00:00.000 --> 00:01.000\nhi\n'}]})
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            conf = tmp / 'all-subs.conf'
            conf.write_text('--all-subs\n--no-simulate\n--write-info-json\n', encoding='utf-8')
            out = tmp / 'out'
            out.mkdir()
            ij = tmp / 'in.info.json'
            ij.write_text(json.dumps(info), encoding='utf-8')
            r = subprocess.run([YTDLP, '--ignore-config', '--config-locations', str(conf), '--no-simulate',
                                '-o', str(out / 'video.%(ext)s'), '-o', f'subtitle:{out}/video.%(ext)s',
                                '--load-info-json', str(ij), *download.FIRST_PROBE_SAFE],
                               capture_output=True, text=True, encoding='utf-8', timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            self.assertEqual(sorted(p.name for p in out.iterdir()), [])
            data = json.loads(r.stdout)
            self.assertEqual(set(data['subtitles']), {'danmaku', 'ai-zh', 'zh-CN'})

if __name__ == '__main__':
    unittest.main()
