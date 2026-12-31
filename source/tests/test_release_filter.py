"""Regression checks for the actual filter pipeline (run from source/)."""
import unittest

from prowlarr.prowlarr_result import ProwlarrResult
from models.movie import Movie
from models.series import Series
from utils.filter_results import filter_items


CONFIG = {
    'getAllLanguages': True, 'languages': ['en', 'zh', 'ko'],
    'maxSize': 0, 'exclusionKeywords': [], 'exclusion': [],
    'resultsPerQuality': 0,
}
HK1 = ['搞笑一家人', 'High Kick', '거침없이 하이킥']
HK2 = ['搞笑一家人2', 'High Kick Through The Roof', '지붕뚫고 하이킥']
PACK = '【更多无水印蓝光原盘请访问 www.BBSDDS.com】搞笑一家人2.High.Kick.S02.2009.Amazon.WEB-DL.1080p.H264.DDP-TAG'


def series(titles, year, season, episode, absolute=None, aliases=(), count=None, dates=()):
    media = Series('test', titles, f'S{season:02d}', f'E{episode:02d}',
                   ['en'], str(year), absolute)
    media.alternative_titles = list(aliases)
    media.regular_season_count = count
    media.season_dates = dates
    return media


class ReleaseFilterTests(unittest.TestCase):
    def check(self, media, raw, expected, imdb=False):
        item = ProwlarrResult()
        item.raw_title = raw
        item.type = media.type
        item.languages = ['en']
        item.seeders = 1
        item.size = 1000
        item.imdb_id_search = imdb
        self.assertEqual(bool(filter_items([item], media, CONFIG)), expected, raw)

    def test_single_season_franchise(self):
        for episode in (1, 100):
            media = series(HK2, 2009, 1, episode, episode,
                           ['High Kick 2', '穿透屋顶的High Kick'], 1)
            self.check(media, PACK, True)
        media = series(HK2, 2009, 1, 1, 1, ['High Kick 2'], 1)
        for raw, expected in (
            ('High.Kick.2.S02.2009.1080p', True),
            ('High.Kick.2.S02E01.2009.1080p', True),
            ('High.Kick.2.S02E02.2009.1080p', False),
            ('搞笑一家人2.High.Kick.S03.2009.1080p', False),
            ('搞笑一家人2.High.Kick.S02.2015.1080p', False),
            ('搞笑一家人2.High.Kick.S02.1080p', False),
            ('High Kick 2', True),
        ):
            with self.subTest(raw=raw):
                self.check(media, raw, expected)
        self.check(series(HK1, 2006, 1, 1, 1, count=1), PACK, False)

    def test_titles_and_content(self):
        media = series(HK1, 2006, 1, 1, 1,
                       ['Unstoppable High Kick', '无法阻挡的High Kick'], 1)
        for raw, expected in (
            ('High Kick', True),
            ('High Kick 720p', True),
            ('High Kick 2', False),
            ('High Kick 3', False),
            ('High Kick Through The Roof 720p', False),
            ('high kick 短腿的逆袭', False),
            ('搞笑一家人2', False),
            ('(2006) Unstoppable High Kick', True),
            ('[AVI][国语][高清][搞笑一家人][无法阻挡的HighKick]', True),
            ('거침없이 하이킥 2006년', True),
            ('搞笑一家人 2006年', True),
            ('搞笑一家人 2011年', False),
            ('거침없이 하이킥 OST', False),
            ('High.Kick.S01E01.1080p.+OST', True),
            ('거침없이 하이킥 11.mp4', False),
            ('거침없이 하이킥 126회.avi', False),
        ):
            with self.subTest(raw=raw):
                self.check(media, raw, expected)

    def test_episode_and_cumulative(self):
        self.check(series(HK1, 2006, 1, 11, 11), '거침없이 하이킥 11.mp4', True)
        self.check(series(HK2, 2009, 1, 126, 126), '지붕뚫고 하이킥 126회.avi', True)
        self.check(series(HK1, 2006, 1, 1, 1),
                   '[韩剧]勇往直前 HIGH KICK （96-167大结局+特别篇4集）[韩语中字]', False)
        media = series(['Attack on Titan'], 2013, 2, 1, 26, count=4)
        for raw in ('Attack.on.Titan.S01E26.1080p', 'Attack.on.Titan.S02E26.1080p',
                    'Attack.on.Titan.E026.1080p', 'Attack.on.Titan.S02E01.1080p',
                    '[SubsPlease] Attack on Titan - 26 (1080p).mkv'):
            with self.subTest(raw=raw):
                self.check(media, raw, True)
        self.check(media, 'Attack.on.Titan.S02E02.1080p', False)
        first = series(['Attack on Titan'], 2013, 1, 1, 1, count=4)
        self.check(first, 'Attack.on.Titan.S02E01.1080p', False, imdb=True)
        self.check(first, 'Attack.on.Titan.S00E01.1080p', False, imdb=True)
        self.check(series(['Attack on Titan'], 2013, 0, 1),
                   'Attack.on.Titan.S00E01.1080p', True)
        for episode in (1, 2):
            self.check(series(['The Apothecary Diaries'], 2023, 1, episode),
                       f'[SubsPlease] The Apothecary Diaries - {episode:02d} (1080p).mkv', True)

    def test_unnumbered_single_season_candidates(self):
        media = series(HK2, 2009, 1, 6, 6, ['High Kick 2'], 1)
        for raw, expected in (
            ('High Kick Through The Roof 720p', True),
            ('지붕뚫고 하이킥.HDTV.XviD-Ental', True),
            ('지붕뚫고하이킥(完)', True),
            ('지붕뚫고 하이킥', True),
            ('[MBC] 지붕뚫고 하이킥', True),
            ('지붕뚫고 하이킥 (월-금)', True),
            ('High Kick 2', True),
            ('지붕뚫고 하이킥 44회.avi', False),
            ('지붕뚫고 하이킥 [1 ~ 5]', False),
            ('지붕뚫고 하이킥 [6 ~ 10]', True),
            ('지붕뚫고하이킥HDTV.X264.720p(스폐셜)', False),
            ('High Kick Through the Roof (20100315)', False),
            ('지붕뚫고 하이킥 뿌잉뿌잉.avi', False),
            ('지붕뚫고 하이킥.avi', False),
            ('지붕뚫고 하이킥 OST', False),
            ('(High kick Through The Roof) Part 2.zip', False),
            ('High Kick Through The Roof 2015', False),
            ('High Kick 3', False),
            ('High Kick Through The Roof S00E06', False),
            (PACK, True),
        ):
            with self.subTest(raw=raw):
                self.check(media, raw, expected)
        for count in (None, 2):
            self.check(series(HK2, 2009, 1, 6, 6, count=count),
                       '지붕뚫고 하이킥', False)
            self.check(series(HK2, 2009, 1, 1, 1, count=count),
                       '지붕뚫고 하이킥', True)
        self.check(series(HK2, 2009, 0, 6, count=1), '지붕뚫고 하이킥', False)
        self.check(series(HK2, 2009, 2, 6, count=1), '지붕뚫고 하이킥', False)
        self.check(media, 'Unrelated Series', False, imdb=True)
        self.check(series(HK2, 2009, 2, 6, 31, count=2),
                   'High.Kick.Through.The.Roof.S01E31.720p', True)

    def test_numbered_season_titles_and_dates(self):
        titles = ['굿파트너', 'Good Partner', '好搭档']
        aliases = ['굿파트너 2', '굿파트너2', 'Good Partner 2']
        dates = ((1, '2024-07-12'), (2, '2026-11-20'))

        def media(s, e, absolute=None, season_dates=dates):
            return series(titles, 2024, s, e, absolute, aliases, 2, season_dates)

        actual = (
            '【更多高清影视请访问 www.9BT0.com】好搭档2[第01-02集][中文字幕].Good.Partner.S02.1080p.HamiVideo.WEB-DL.AAC2.0.H.264-BlackTV',
            '【更多高清影视请访问 www.2BT0.com】好搭档2[第01集][中文字幕].Good.Partner.S02.1080p.WEB-DL.AAC2.0.H.264-BlackTV',
            '【更多高清影视请访问 www.9BT0.com】好搭档2[第01-02集][简繁英字幕].Good.Partner.S02.1080p.Viu.WEB-DL.AAC2.0.H.264-BlackTV',
        )
        numbered = actual + (
            '굿파트너2.E01.1080p', '굿파트너 2.E01.1080p',
            '굿파트너 시즌2.E01.261120.720p-NEXT',
            '굿파트너시즌2.E01.1080p', '굿파트너 2.1화.720p',
            '굿파트너2.01회.1080p', '好搭档2[第01集].1080p',
            '好搭档２[第01集].1080p', '好搭档第2季[第01集].1080p',
            '好搭档第二季[第01集].1080p',
            '好搭档2[第01-02集].Good.Partner.1080p',
            'Good.Partner.好搭档2.S02E01.1080p',
            'Good.Partner.2.E01.1080p', 'Good Partner Season 2 E01',
        )
        for raw in numbered:
            with self.subTest(raw=raw):
                self.check(media(2, 1, 17), raw, True)
                self.check(media(1, 1, 1), raw, False)
        self.check(media(0, 1), '굿파트너2.E01.1080p', False)
        for raw in ('굿파트너2.S01E01.1080p', '굿파트너2.S03E01.1080p',
                    '굿파트너3.E01.1080p', '굿파트너2.E02.1080p',
                    '好搭档3.Good.Partner.S02E01.1080p'):
            self.check(media(2, 1, 17), raw, False)
        self.check(media(1, 1, 1), '굿파트너2.S01E01.1080p', False)
        self.check(media(1, 1, 1), '굿파트너2.E01.1080p', False, imdb=True)
        self.check(media(2, 2, 18), actual[0], True)
        self.check(media(2, 2, 18), actual[1], False)
        self.check(media(2, 3, 19), actual[2], False)

        old = (
            '굿파트너.E02.240713.1080p-CJH.mp4',
            '굿파트너.E02.240713.1080p-NEXT.mp4',
            '굿파트너.E02.240713.720p-NEXT.mp4',
            '굿파트너.E02.20240713.1080p',
            '굿파트너.E02.2024-07-13.1080p',
            'Good.Partner.2024.E02.1080p',
            '好搭档.Good.Partner.2024.EP01-02.HD1080P',
            '好搭档.Good.Partner.2024.EP01-16.HD1080P',
        )
        new = (
            '굿파트너.E02.261121.1080p', '굿파트너.E02.20261121.1080p',
            '굿파트너.E02.2026-11-21.1080p', 'Good.Partner.2026.E02.1080p',
        )
        for raw in old + new:
            with self.subTest(raw=raw):
                self.check(media(1, 2, 2), raw, raw in old)
                self.check(media(2, 2, 18), raw, raw in new)
        for raw in ('굿파트너.E02.1080p', 'Good.Partner.E02.1080p',
                    '굿파트너.Good Partner.E02.1080p.NF-Sniper.mkv'):
            self.check(media(1, 2, 2), raw, True)
            self.check(media(2, 2, 18), raw, True)
        self.check(media(2, 1, 17), '굿파트너.E01.261119.1080p', True)
        self.check(media(2, 1, 17), '굿파트너.E01.261120.1080p', True)
        self.check(media(1, 1, 1), '굿파트너.E01.261120.1080p', False)
        self.check(media(2, 2, 18, ()), old[0], True)
        self.check(media(2, 2, 18, dates[:1]), old[0], True)
        self.check(media(2, 1, 17), 'Good.Partner.S02.COMPLETE.1080p', True)
        self.check(media(1, 6, 6), 'Good.Partner.S01.COMPLETE.1080p', True)
        self.check(media(2, 1, 17), '굿파트너.E17.1080p', True)
        self.check(media(2, 2, 18), '굿파트너.E18.1080p', True)
        self.check(media(2, 1, 17), 'Good.Partner.S02E17.1080p', True)
        self.check(media(2, 2, 18), 'Good.Partner.2024.S02E02.1080p', True)
        self.check(media(2, 2, 18), 'Good.Partner.E18.240713.1080p', True)

        # The same raw title can share one RTN parse across results.
        items = []
        for raw in (actual[0], actual[0], actual[1], '好搭档2[第03集].1080p'):
            item = ProwlarrResult()
            item.raw_title = raw
            item.type = 'series'
            item.languages = ['en']
            item.seeders = 1
            item.size = 1000
            items.append(item)
        self.assertEqual(len(filter_items(items, media(2, 2, 18), CONFIG)), 2)

    def test_season_date_fallbacks(self):
        from utils.release_identity import ReleaseIdentity
        dates = ((1, '2024-01-01'), (2, '2024-07-01'))
        identity = ReleaseIdentity(['Example'], regular_count=2, season_dates=dates)
        self.assertIsNone(identity.date_season('Example.2024.E01'))
        self.assertIsNone(identity.date_season('Example.E01.240230'))
        self.assertIsNone(identity.date_season('Example.E01.240101.240701'))
        self.assertIsNone(identity.date_season('Example.E01.240630'))
        self.assertEqual(identity.date_season('Example.E01.240701'), 2)
        self.assertIsNone(ReleaseIdentity(['Example'], regular_count=2,
                          season_dates=((1, '2024-01-01'),)).date_season('Example.E01.240101'))
        self.assertIsNone(ReleaseIdentity(['Example'], regular_count=2,
                          season_dates=((1, '2024-07-01'), (2, '2024-01-01'))).date_season('Example.E01.240101'))

    def test_resolution_is_not_episode_range(self):
        media = series(['Example Show'], 2022, 1, 14, count=1)
        for suffix in ('1080p', '720p', '480p', '2160P', '4K', '2k',
                       '10bit', '265HEVC'):
            self.check(media, f'Example Show - S01E01 - {suffix}.mkv', False)
            self.check(media, f'Example Show - S01E14 - {suffix}.mkv', True)
        for suffix in ('E10-25', 'E10-E25', 'E10~25', 'S01E10-25',
                       'S01E10-25v2', 'E10,14,25'):
            self.check(media, f'Example Show {suffix}.1080p', True)
        self.check(media, 'Example Show E01-13.1080p', False)
        long = series(['Example Show'], 2022, 1, 1083, count=1)
        self.check(long, 'Example Show E1080-E1085.1080p', True)
        self.check(long, 'Example Show E1080-1080p', False)

    def test_explicit_episode_tokens(self):
        from utils.episode_identity import explicit_episode_spans, episode_evidence, explicit_seasons
        for suffix in ('1080p', '720p', '480p', '2160P', '4K', '2k', '10bit', '265HEVC', 'x264'):
            raw = f'Example Show - S01E01 - {suffix}.mkv'
            self.assertEqual(explicit_episode_spans(raw), [(1, 1, 1)], raw)
            self.assertEqual(episode_evidence(raw, range(1, 109), (14,)), {1}, raw)
        for raw in ('E10-25', 'E10-E25', 'E10~25', 'S01E10-25', 'S01E10-25v2'):
            self.assertIn(14, episode_evidence(raw, (), (14,)), raw)
        self.assertEqual(explicit_seasons('Example Show S1+S3'), {1, 3})
        self.assertEqual(explicit_episode_spans('Example Show E1080-E1085'), [(None, 1080, 1085)])

    def test_verified_part_scope(self):
        from utils.episode_identity import anime_episode_match
        mapping = {'primary': (1, 14), 'local': 2, 'part': 2,
                   'part_start': 13, 'part_end': 25, 'part_count': 2, 'absolute': 14}
        for raw, expected in (
            ('Example Show S01E14', True),
            ('Example Show S01E13', False),
            ('Example Show S01E02', False),
            ('Example Show S01 Part 1', False),
            ('Example Show S01 Part 2', True),
            ('Example Show Part 2 E02', True),
            ('Example Show Part 2 E01', False),
            ('Example Show Part 2 E14', True),
            ('Example Show Part 2 E13', False),
        ):
            self.assertEqual(anime_episode_match(raw, (), (), mapping), expected, raw)
        self.assertTrue(anime_episode_match('Example Show Part 2 - 02', (), (2,), mapping))
        self.assertFalse(anime_episode_match('Example Show Part 2 - 13', (), (13,), mapping))
        self.assertTrue(anime_episode_match('02.mkv', (), (2,), mapping, 'Example Show Part 2', pack=False))
        self.assertFalse(anime_episode_match('01.mkv', (), (1,), mapping, 'Example Show Part 2', pack=False))

    def test_numeric_titles(self):
        self.check(series(['24'], 2001, 1, 1), '24.S01E01.1080p', True)
        self.check(series(['1923'], 2022, 1, 1), '1923.2022.S01E01.1080p', True)
        self.check(series(['1923'], 2022, 1, 1), '1923.2010.S01E01.1080p', False)
        self.check(series(['9-1-1'], 2018, 1, 1), '9-1-1.S01E01.1080p', True)
        movie = Movie('test', ['Blade Runner 2049'], '2017', ['en'])
        self.check(movie, 'Blade.Runner.2049.2017.2160p', True)
        self.check(movie, 'Blade.Runner.1982.1080p', False)


if __name__ == '__main__':
    unittest.main()
