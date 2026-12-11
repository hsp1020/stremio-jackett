"""Regression checks for the actual filter pipeline (run from source/)."""
import unittest

from jackett.jackett_result import JackettResult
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


def series(titles, year, season, episode, absolute=None, aliases=(), count=None):
    media = Series('test', titles, f'S{season:02d}', f'E{episode:02d}',
                   ['en'], str(year), absolute)
    media.alternative_titles = list(aliases)
    media.regular_season_count = count
    return media


class ReleaseFilterTests(unittest.TestCase):
    def check(self, media, raw, expected, imdb=False):
        item = JackettResult()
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
