"""Verify combined TMDB requests and the bounded detail cache without network."""
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from metdata.tmdb import TMDB, _detail_cache, _detail_lock


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class MetadataTests(unittest.TestCase):
    def setUp(self):
        with _detail_lock:
            _detail_cache.clear()
        self.calls = []
        self.config = {'tmdbApi': 'test', 'languages': ['en', 'zh', 'ko']}

    def tearDown(self):
        with _detail_lock:
            _detail_cache.clear()

    def session(self):
        calls = self.calls

        class Session:
            def get(self, url, timeout=None):
                parts = urlsplit(url)
                params = parse_qs(parts.query)
                calls.append((parts.path, params))
                language = params.get('language', ['en'])[0]
                title = {'en': 'Example Series', 'zh': 'Example Series', 'ko': '예시 시리즈'}[language]
                item = {'id': 123, 'name': title, 'origin_country': ['KR'],
                        'first_air_date': '2009-01-01'}
                if '/find/' in parts.path:
                    return FakeResponse({'tv_results': [item]})
                item.update(number_of_seasons=2, seasons=[
                    {'season_number': 0, 'episode_count': 5, 'air_date': '2008-12-01'},
                    {'season_number': 1, 'episode_count': 25, 'air_date': '2009-01-01'},
                    {'season_number': 2, 'episode_count': 25, 'air_date': '2011-01-01'},
                ])
                if params.get('append_to_response') == ['alternative_titles']:
                    item['alternative_titles'] = {'results': [
                        {'iso_3166_1': 'CN', 'title': '示例剧集'},
                        {'iso_3166_1': 'US', 'title': 'Example Series 2'},
                    ]}
                return FakeResponse(item)

            def close(self):
                pass

        return Session()

    def check_media(self, media):
        self.assertIsNotNone(media)
        self.assertEqual(media.total_episodes, 26)
        self.assertEqual(media.regular_season_count, 2)
        self.assertEqual(media.season_dates, ((1, '2009-01-01'), (2, '2011-01-01')))
        self.assertIn('示例剧集', media.titles)
        self.assertIn('Example Series 2', media.alternative_titles)
        self.assertNotIn('Example Series 2', media.titles)
        self.assertEqual(len(media.titles), len(media.languages))

    def test_direct_details_once(self):
        with patch('metdata.tmdb.requests.Session', side_effect=self.session):
            self.check_media(TMDB(self.config).get_metadata('tmdb:123:2:1', 'series'))
            self.assertEqual(len(self.calls), 3)
            self.assertEqual(sum('append_to_response' in q for _, q in self.calls), 1)
            self.check_media(TMDB(self.config).get_metadata('tmdb:123:2:1', 'series'))
            self.assertEqual(len(self.calls), 6)
            self.assertEqual(sum('append_to_response' in q for _, q in self.calls), 1)

    def test_imdb_find_and_combined_detail(self):
        with patch('metdata.tmdb.requests.Session', side_effect=self.session):
            self.check_media(TMDB(self.config).get_metadata('tt123:2:1', 'series'))
            self.assertEqual(len(self.calls), 4)
            self.assertEqual(sum('/tv/123' in path for path, _ in self.calls), 1)
            self.check_media(TMDB(self.config).get_metadata('tt123:2:1', 'series'))
            self.assertEqual(len(self.calls), 7)
            self.assertEqual(sum('/tv/123' in path for path, _ in self.calls), 1)


if __name__ == '__main__':
    unittest.main()
