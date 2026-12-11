from unittest.mock import patch
from queue import Queue
from threading import Lock
from requests.exceptions import ConnectionError
from types import SimpleNamespace

from jackett.jackett_indexer import JackettIndexer
from jackett.jackett_result import JackettResult
from jackett.jackett_service import JackettService
from metdata.tmdb import TMDB
from models.movie import Movie
from models.series import Series
from torrent.torrent_smart_container import TorrentSmartContainer
from utils.filter_results import remove_non_matching_title, filter_out_non_matching
from utils.filter.language_filter import LanguageFilter
from utils.filter.quality_exclusion_filter import QualityExclusionFilter


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def mapping(imdb_season=None, tvdb_season=None, imdb_id="tt36034547",
            trakt_season=None, tmdb_season=None):
    return {
        "success": True,
        "data": {
            "mappings": {"imdbId": imdb_id, "kitsuId": 50634, "malId": 12345, "themoviedbId": 278043},
            "imdb": {"seasonNumber": imdb_season} if imdb_season is not None else None,
            "tvdb": {"seasonNumber": tvdb_season},
            "trakt": {"seasonNumber": trakt_season},
            "tmdb": {"seasonNumber": tmdb_season, "fromEpisode": 13},
        },
    }


tmdb = TMDB({"tmdbApi": "test", "languages": ["en"]})
with patch("metdata.tmdb.requests.get", return_value=FakeResponse(mapping(tvdb_season=2))):
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "1"], "series") == [
        "tt36034547", "2", "1"
    ]
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634"], "movie") == ["tt36034547"]

# MAL input follows the same IMDb conversion with MAL-specific request and identity check.
with patch("metdata.tmdb.requests.get", return_value=FakeResponse(mapping(tvdb_season=2))) as network:
    assert tmdb._TMDB__convert_anime_to_imdb(["mal", "12345", "5"], "series") == [
        "tt36034547", "2", "5"
    ]
    assert network.call_args.kwargs["params"] == {"idType": "malId", "idValue": 12345}
    assert tmdb._TMDB__convert_anime_to_imdb(["mal", "12345"], "movie") == ["tt36034547"]


# Public series routing now uses the real shared resolver, not the private
# legacy converter. Mock both services at the HTTP boundary, and return
# a real Series from TMDB so that metadata attachment is exercised too.
from metdata.anime_mapping import _cache as anime_cache, _lock as anime_lock

def anime_response():
    payload = mapping(imdb_season=1, tvdb_season=3, tmdb_season=2)
    data = payload["data"]
    data["mappings"]["anilistId"] = 23456
    data["imdb"].update(id="tt36034547", fromEpisode=13, title="Example")
    data["tvdb"]["fromEpisode"] = 13
    return payload

def reverse_rows():
    return [
        {"kitsu_id": kid, "kitsuEpisode": local, "season": 1,
         "episode": offset + local, "absoluteEpisode": offset + local}
        for kid, offset, count in ((50633, 0, 12), (50634, 12, 13))
        for local in range(1, count + 1)
    ]

def mock_anime_http(url, **kwargs):
    if url.endswith("/api/v1/anime"):
        key = kwargs["params"]["idType"]
        assert kwargs["params"]["idValue"] == {
            "kitsuId": 50634, "malId": 12345, "anilistId": 23456,
        }[key]
        return FakeResponse(anime_response())
    if url.endswith("/kitsu:50634.json"):
        assert kwargs["headers"]["User-Agent"] == "AnimeMappingDiagnostic/1.0"
        assert kwargs["headers"]["Accept"] == "application/json"
        return FakeResponse({"meta": {"id": "kitsu:50634", "name": "Example Part 2",
            "videos": [
                {"episode": n, "imdb_id": "tt36034547", "imdbSeason": 1,
                 "imdbEpisode": n + 12, "absoluteEpisode": n + 12}
                for n in range(1, 14)
            ]}})
    if url.endswith("/tt36034547.json"):
        assert kwargs["headers"]["User-Agent"] == "AnimeMappingDiagnostic/1.0"
        assert kwargs["headers"]["Accept"] == "application/json"
        return FakeResponse({"meta": {"id": "tt36034547", "name": "Example",
                                       "videos": reverse_rows()}})
    raise AssertionError(f"Unexpected anime request: {url}")

def fake_series_details(i, parts, kind):
    assert kind == "series"
    assert parts[0] == "tt36034547"
    return Series(i, ["Example"], f"S{int(parts[1]):02d}",
                  f"E{int(parts[2]):02d}", ["en"], "2026")

with anime_lock:
    anime_cache.clear()
try:
    with patch("metdata.anime_mapping.requests.get", side_effect=mock_anime_http) as network, \
         patch.object(tmdb, "_TMDB__get_tmdb_metadata", side_effect=fake_series_details) as details:
        for source, local in (("kitsu:50634", 5), ("mal:12345", 7), ("anilist:23456", 2)):
            episode = local + 12
            result = tmdb.get_metadata(f"{source}:{local}", "series")
            assert isinstance(result, Series)
            assert result.id == f"tt36034547:1:{episode}"
            assert (result.season, result.episode) == ("S01", f"E{episode:02d}")
            crosswalk = result.anime_mapping
            assert crosswalk["imdb"] == ("tt36034547", 1, episode)
            assert crosswalk["tmdb"] == (2, episode)
            assert crosswalk["tvdb"] == (3, episode)
            assert crosswalk["tmdb_id"] == 278043
            assert crosswalk["local"] == local and crosswalk["absolute"] == episode
            assert crosswalk["part"] == 2 and crosswalk["part_count"] == 2
            assert crosswalk["local_scoped"] is True
            assert crosswalk["local_continuous"] is False
            assert (crosswalk["part_start"], crosswalk["part_end"]) == (13, 25)
            details.assert_called_with(result.id, ["tt36034547", "1", str(episode)], "series")
        calls = network.call_count
        assert calls == 5  # three AIO namespaces, shared forward and reverse Kitsu
        assert tmdb.get_metadata("kitsu:50634:6", "series").episode == "E18"
        assert network.call_count == calls
finally:
    with anime_lock:
        anime_cache.clear()

# A TVDB coordinate by itself is not proof of an IMDb coordinate. An
# explicitly excluded local episode may still be searched by its local title.
def excluded_http(url, **kwargs):
    if url.endswith("/api/v1/anime"):
        payload = anime_response()
        payload["data"]["imdb"]["nonImdbEpisodes"] = [5]
        return FakeResponse(payload)
    if url.endswith("/kitsu:50634.json"):
        return FakeResponse({"meta": {"id": "kitsu:50634", "name": "Example Part 2",
                                       "videos": [{"episode": 5}]}})
    if url.endswith("/tt36034547.json"):
        return FakeResponse({"meta": {"id": "tt36034547", "name": "Example",
                                       "videos": []}})
    raise AssertionError(f"Unexpected anime request: {url}")

try:
    with patch("metdata.anime_mapping.requests.get", side_effect=excluded_http), \
         patch.object(tmdb, "_TMDB__get_tmdb_metadata") as details:
        result = tmdb.get_metadata("kitsu:50634:5", "series")
        assert isinstance(result, Series)
        assert result.id == "kitsu:50634:5"
        assert result.anime_mapping["excluded"] is True
        assert result.anime_mapping["local_only"] is True
        assert result.anime_mapping["imdb"] is None
        details.assert_not_called()
finally:
    with anime_lock:
        anime_cache.clear()


# Kitsu can return HTTP 403 from the deployment host while AIO is healthy.
# Exercise the actual resolver and the TMDB routing, not a mocked resolver.
from requests import HTTPError, Response
from metdata.anime_mapping import _aio_imdb_offset

def forbidden_kitsu_http(url, **kwargs):
    if url.endswith("/api/v1/anime"):
        payload = anime_response()
        data = payload["data"]
        data["type"] = "TV"
        data["title"] = "Example Season 3 Part 2"
        data["imdb"]["seasonNumber"] = 3
        data["tmdb"]["seasonNumber"] = 3
        data["tvdb"]["absoluteOrder"] = False
        return FakeResponse(payload)
    response = Response()
    response.status_code = 403
    raise HTTPError("Forbidden", response=response)

try:
    with patch("metdata.anime_mapping.requests.get", side_effect=forbidden_kitsu_http) as network, \
         patch.object(tmdb, "_TMDB__get_tmdb_metadata", side_effect=fake_series_details) as details:
        for local, episode in ((1, 13), (2, 14)):
            result = tmdb.get_metadata(f"kitsu:50634:{local}", "series")
            assert isinstance(result, Series)
            assert result.id == f"tt36034547:3:{episode}"
            assert (result.season, result.episode) == ("S03", f"E{episode:02d}")
            assert result.anime_mapping["source"] == "aio_offset"
            assert result.anime_mapping["imdb"] == ("tt36034547", 3, episode)
            assert result.anime_mapping["tmdb"] == (3, episode)
            assert result.anime_mapping["tvdb"] == (3, episode)
            details.assert_called_with(result.id, ["tt36034547", "3", str(episode)], "series")
        assert network.call_count == 3  # AIO cache plus both short-lived Kitsu failures
finally:
    with anime_lock:
        anime_cache.clear()

linear = anime_response()["data"]
linear["tvdb"]["absoluteOrder"] = False
assert _aio_imdb_offset(linear, 2) == ("tt36034547", 1, 14)
for changed in (
    {"episodeMappings": [{"anidbSeason": 1, "tvdbSeason": 2, "start": 1}]},
    {"tvdb": {"absoluteOrder": True}},
    {"imdb": {**linear["imdb"], "nonImdbEpisodes": [590]}},
    {"imdb": {**linear["imdb"], "seasonNumber": 0}},
    {"imdb": {**linear["imdb"], "id": None}},
):
    assert _aio_imdb_offset({**linear, **changed}, 2) is None
# An explicit mapping is not reconstructed from another provider's season.
assert _aio_imdb_offset({**linear, "imdb": {"id": "tt36034547", "seasonNumber": 1}}, 2) is None

wrong_mal = mapping(tvdb_season=2)
wrong_mal["data"]["mappings"]["malId"] = 99999
with patch("metdata.tmdb.requests.get",
           side_effect=[FakeResponse(wrong_mal), FakeResponse(mapping(trakt_season=3))]) as network:
    assert tmdb._TMDB__convert_anime_to_imdb(["mal", "12345", "8"], "series") == [
        "tt36034547", "3", "8"
    ]
    assert network.call_count == 2

with patch("metdata.tmdb.requests.get") as network:
    assert tmdb.get_metadata("mal:invalid:1", "series") is None
    assert tmdb._TMDB__convert_anime_to_imdb(["mal", "12345", "0"], "series") is None
    network.assert_not_called()

with patch("metdata.tmdb.requests.get", return_value=FakeResponse(mapping(imdb_season=1, tvdb_season=3))):
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "1"], "series") == [
        "tt36034547", "1", "1"
    ]
with patch("metdata.tmdb.requests.get", return_value=FakeResponse(mapping())):
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "1"], "series") is None

# Use existing AIOStreams JSON season values, without calling the Trakt API.
for data, expected in (
    (mapping(imdb_season=1, tvdb_season=2, trakt_season=3, tmdb_season=4), 1),
    (mapping(imdb_season=0, tvdb_season=2, trakt_season=3, tmdb_season=4), 2),
    (mapping(trakt_season=3, tmdb_season=4), 3),
    (mapping(tmdb_season=4), 4),
):
    with patch("metdata.tmdb.requests.get", return_value=FakeResponse(data)) as network:
        assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "8"], "series") == [
            "tt36034547", str(expected), "8"
        ]
        network.assert_called_once()

with patch("metdata.tmdb.requests.get") as network:
    assert tmdb.get_metadata("trakt:1234", "movie") is None
    network.assert_not_called()

service = JackettService({"jackettApiKey": "test", "jackettHost": "http://localhost"})
indexer = JackettIndexer()
indexer.id = "regular"
indexer.title = "Regular"
indexer.language = "ko"
indexer.movie_search_capatabilities = ["q", "imdbid", "year"]
indexer.tv_search_capatabilities = ["q", "imdbid", "season", "ep"]
captured = []
service._JackettService__execute_search_tasks = (
    lambda _indexer, tasks, *_rest: captured.extend(tasks)
)
service._JackettService__search_movie_indexer(
    Movie(id="tt26743760", titles=["한국어 영화"], year="2026", languages=["ko"]),
    indexer, None, None, None, None, None,
)
assert len(captured) == 1 and captured[0][0]["imdbid"] == "tt26743760"
assert "q" not in captured[0][0] and "year" not in captured[0][0]
captured.clear()
service._JackettService__search_series_indexer(
    Series(id="tt26743760:3:1", titles=["한국어 드라마"],
           season="S03", episode="E01", languages=["ko"]),
    indexer, None, None, None, None, None,
)
assert len(captured) == 1
assert captured[0][0]["imdbid"] == "tt26743760"
assert captured[0][0]["season"] == 3 and captured[0][0]["ep"] == 1
assert "q" not in captured[0][0]
captured.clear()
service._JackettService__search_movie_indexer(
    Movie(id="tt26743760", titles=["English Movie"], year="2026", languages=["en"]),
    indexer, None, None, None, None, None,
)
assert captured and captured[0][0]["q"] == "English Movie"
assert captured[0][0]["imdbid"] == "tt26743760"
captured.clear()
service._JackettService__search_movie_indexer(
    Movie(id="tmdb:42", titles=["Movie"], year="2026", languages=["en"]),
    indexer, None, None, None, None, None,
)
assert captured and all("imdbid" not in task[0] for task in captured)
assert service._get_indexer_policy(indexer)["search_all_languages"] is False
indexer.id = "btdigg3"
assert service._get_indexer_policy(indexer)["search_all_languages"] is True
indexer.id = "bt4g"
assert service._get_indexer_policy(indexer)["search_all_languages"] is False
assert not hasattr(service, "BT4G_MIN_INTERVAL")


# Verify exact query sets for the four anime coordinate layouts with the same
# all-language text-search policy. No HTTP or new metadata lookups are needed.
from utils.episode_identity import anime_episode_match
from utils.general import season_episode_in_filename

anime_indexer = JackettIndexer()
anime_indexer.id = "btdigg-test"
anime_indexer.title = "Anime text"
anime_indexer.language = "en"
anime_indexer.tv_search_capatabilities = ["q"]
anime_indexer.search_available = True

def query_set(titles, langs, crosswalk):
    captured.clear()
    s, e = crosswalk["primary"]
    media = Series("tt1234567:%s:%s" % (s,e), titles,
                   "S%02d" % s, "E%02d" % e, langs,
                   total_episodes=crosswalk.get("absolute"))
    media.anime_mapping = crosswalk
    service._JackettService__search_series_indexer(
        media, anime_indexer, None, None, None, None, None)
    assert len(captured) == len(service._deduplicate_search_tasks(captured))
    return {params["q"] for params, _ in captured}

def expected_queries(groups):
    return {("%s %s" % (name, suffix)).strip()
            for name, suffixes in groups for suffix in suffixes}

aot = dict(primary=(3,13), local=1, absolute=50, part=2,
           part_start=13, part_end=22, part_count=2, local_scoped=True,
           imdb=("tt1234567",3,13), imdb_title="Attack on Titan",
           local_title="Attack on Titan Season 3 Part 2", tvdb=(3,13), tmdb=(3,13))
assert query_set(["Attack on Titan", "Attack on Titan Season 3 Part 2",
                  "진격의 거인", "进击的巨人"], ["en","en","ko","zh"], aot) == expected_queries([
    ("Attack on Titan", ["S03E13","E50","S03",""]),
    ("Attack on Titan Season 3 Part 2", ["E01",""]),
    ("진격의 거인", ["S03E13","E50","S03",""]),
    ("进击的巨人", ["S03 第13","E50","S03",""]),
])

tybw = dict(primary=(4,1), local=1, absolute=41, local_scoped=True,
            imdb=("tt1234567",4,1), imdb_title="Bleach Thousand Year Blood War",
            local_title="BLEACH Sennen Kessen hen Kashin tan",
            alternate_parent=True, parent_titles=["Bleach","블리치","死神"],
            tvdb=(17,41), tmdb=(2,41))
tybw_actual = query_set(["Bleach Thousand Year Blood War", "BLEACH Sennen Kessen hen Kashin tan",
                  "Bleach","블리치","死神"], ["en","en","en","ko","zh"], tybw)
tybw_expected = expected_queries([
    ("Bleach Thousand Year Blood War", ["S04E01","E41","S04",""]),
    ("BLEACH Sennen Kessen hen Kashin tan", ["S04E01","S01E01","E01",""]),
    ("Bleach", ["S17E41","S17"]),
    ("블리치", ["S17E41","S17"]),
    ("死神", ["S17E41","S17"]),
])
assert tybw_actual == tybw_expected, {
    "unexpected": sorted(tybw_actual - tybw_expected),
    "missing": sorted(tybw_expected - tybw_actual),
}

for english, korean, chinese, s, e, absolute, first_end in (
    ("One Piece","원피스","航海王",23,25,1180,8),
    ("Bleach","블리치","死神",16,24,366,20),
):
    crosswalk = dict(primary=(s,e), local=absolute, absolute=absolute,
                     imdb=("tt1234567",s,e), imdb_title=english, local_title=english,
                     local_continuous=True, local_first_end=first_end, tvdb=(s,e))
    assert query_set([english,korean,chinese], ["en","ko","zh"], crosswalk) == expected_queries([
        (english, [f"S{s:02d}E{e:02d}", f"S01E{absolute}", f"E{absolute}", f"S{s:02d}", ""]),
        (korean, [f"S{s:02d}E{e:02d}", f"S01E{absolute}", f"E{absolute}", f"S{s:02d}", ""]),
        (chinese, [f"S{s:02d} 第{e:02d}", f"S01E{absolute}", f"E{absolute}", f"S{s:02d}", ""]),
    ])
    for suffix, expected in (
        (f"S{s:02d}E{e:02d}", True), (f"S01E{absolute}", True),
        (f"E{absolute}", True), (f"E{e:02d}", False),
        (f"S01E{e:02d}", False), (f"S{s:02d}E{absolute}", False),
    ):
        assert anime_episode_match(f"{english} {suffix}", (), (), crosswalk) is expected
    assert season_episode_in_filename(f"{english}.S01E{absolute}.mkv", s, e, crosswalk)
    assert season_episode_in_filename(f"E{absolute}.mkv", s, e, crosswalk, f"{english} S{s:02d}")
    assert season_episode_in_filename(f"E{e:02d}.mkv", s, e, crosswalk, f"{english} S{s:02d}")
    assert not season_episode_in_filename(f"E{e:02d}.mkv", s, e, crosswalk, english)

for raw, expected in (
    ("Attack on Titan S03E13", True), ("Attack on Titan E50", True),
    ("Attack on Titan Season 3 Part 2 E01", True),
    ("Attack on Titan Season 3 Part 2 E50", True),
    ("Attack on Titan Season 3 Part 2 S01E01", False),
    ("Attack on Titan Part 2 E01", False), ("Attack on Titan E13", False),
    ("Attack on Titan Season 3 Part 1 E01", False),
    ("Attack on Titan S01E01", False),
):
    assert anime_episode_match(raw, (), (), aot) is expected, raw
for raw, expected in (
    ("Bleach Thousand Year Blood War S04E01", True),
    ("Bleach Thousand Year Blood War E41", True),
    ("Bleach Thousand Year Blood War S17E41", False),
    ("Bleach Thousand Year Blood War S17", False),
    ("BLEACH Sennen Kessen hen Kashin tan E01", True),
    ("BLEACH Sennen Kessen hen Kashin tan S01E01", True),
    ("BLEACH Sennen Kessen hen Kashin tan S04E01", True),
    ("Bleach S17E41", True), ("Bleach S02E41", False),
    ("Bleach S04E01", False), ("Bleach E41", False),
    ("블리치 S17E41", True), ("死神 S17E41", True),
):
    assert anime_episode_match(raw, (), (), tybw) is expected, raw
assert season_episode_in_filename("01.mkv", 4, 1, tybw,
                                  "BLEACH Sennen Kessen hen Kashin tan")
assert season_episode_in_filename("41.mkv", 4, 1, tybw, "Bleach S17")
assert not season_episode_in_filename("41.mkv", 4, 1, tybw, "Bleach S02")
captured.clear()


# Structured Torznab clients must receive the selected work's actual
# coordinates rather than an SxxExx query that may trigger an upstream redirect.
# Alternate coordinates must not inherit the canonical IMDb ID.
def structured_queries(titles, langs, crosswalk, caps, indexer_id="btdigg-test"):
    anime_indexer.id = indexer_id
    anime_indexer.tv_search_capatabilities = caps
    query_set(titles, langs, crosswalk)
    return {(p.get("q"), p.get("season"), p.get("ep"), p.get("imdbid"))
            for p, _ in captured}

for title, s, e, n, first_end in (
    ("One Piece",23,25,1180,8), ("Bleach",16,24,366,20),
):
    cw = dict(primary=(s,e), local=n, absolute=n, imdb=("tt1234567",s,e),
              imdb_title=title, local_title=title, local_continuous=True,
              local_first_end=first_end, tvdb=(s,e))
    assert structured_queries([title], ["en"], cw, ["q","season","ep"]) == {
        (title,s,e,None), (title,1,n,None), (title,s,None,None),
        (f"{title} E{n}",None,None,None), (title,None,None,None),
    }
    assert structured_queries([title], ["en"], cw, ["q","imdbid","season","ep"],
                              "regular") == {
        (title,s,e,"tt1234567"), (title,1,n,None),
        (title,s,None,"tt1234567"), (f"{title} E{n}",None,None,None),
        (title,None,None,"tt1234567"),
    }
    # Partial caps retain textual episode searches and structure only packs.
    assert structured_queries([title], ["en"], cw, ["q","season"]) == {
        (f"{title} S{s:02d}E{e:02d}",None,None,None),
        (f"{title} S01E{n}",None,None,None),
        (title,s,None,None), (f"{title} E{n}",None,None,None),
        (title,None,None,None),
    }

assert structured_queries(["Attack on Titan", "Attack on Titan Season 3 Part 2"],
                          ["en","en"], aot, ["q","season","ep"]) == {
    ("Attack on Titan",3,13,None), ("Attack on Titan",3,None,None),
    ("Attack on Titan E50",None,None,None), ("Attack on Titan",None,None,None),
    ("Attack on Titan Season 3 Part 2 E01",None,None,None),
    ("Attack on Titan Season 3 Part 2",None,None,None),
}
assert structured_queries(["Bleach Thousand Year Blood War",
                           "BLEACH Sennen Kessen hen Kashin tan","Bleach"],
                          ["en","en","en"], tybw, ["q","imdbid","season","ep"]) == {
    ("Bleach Thousand Year Blood War",4,1,"tt1234567"),
    ("Bleach Thousand Year Blood War",4,None,"tt1234567"),
    ("Bleach Thousand Year Blood War E41",None,None,None),
    ("Bleach Thousand Year Blood War",None,None,"tt1234567"),
    ("BLEACH Sennen Kessen hen Kashin tan",1,1,None),
    ("BLEACH Sennen Kessen hen Kashin tan",4,1,None),
    ("BLEACH Sennen Kessen hen Kashin tan E01",None,None,None),
    ("BLEACH Sennen Kessen hen Kashin tan",None,None,None),
    ("Bleach",17,41,None), ("Bleach",17,None,None),
}
# Same-work TVDB coordinate is also structured and drops the IMDb ID.
tvdb_case = dict(aot, tvdb=(5,13))
assert structured_queries(["Attack on Titan"], ["en"], tvdb_case,
                          ["q","imdbid","season","ep"], "regular") == {
    ("Attack on Titan",3,13,"tt1234567"), ("Attack on Titan",3,None,"tt1234567"),
    ("Attack on Titan",None,None,"tt1234567"), ("Attack on Titan E50",None,None,None),
    ("Attack on Titan",5,13,None), ("Attack on Titan",5,None,None),
}
anime_indexer.id = "btdigg-test"
anime_indexer.tv_search_capatabilities = ["q"]
for animated, expected in (
    (False, ["3 e13","e13","3",""]),
    (True, ["S03E13","S03",""]),
):
    captured.clear()
    media = Series("tt1234567:3:13", ["한국어 제목"], "S03", "E13", ["ko"])
    media._is_animation = animated
    service._JackettService__search_series_indexer(
        media, anime_indexer, None, None, None, None, None)
    assert {params["q"] for params, _ in captured} == expected_queries([
        ("한국어 제목", expected)])
captured.clear()

low = SimpleNamespace(info_hash="ABCD", link="magnet:a", raw_title="low",
                      indexer="torrentzota", seeders=2)
high = SimpleNamespace(info_hash="ABCD", link="magnet:b", raw_title="high",
                       indexer="regular", seeders=20)
container = TorrentSmartContainer([low, high], None)
assert container.get_items() == [high]

# Reject mismatched API records, and try the next AIOStreams instance.
wrong_id = mapping(tvdb_season=2)
wrong_id["data"]["mappings"]["kitsuId"] = 99999
with patch("metdata.tmdb.requests.get",
           side_effect=[FakeResponse(wrong_id), FakeResponse(mapping(tvdb_season=2))]) as network:
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "8"], "series") == [
        "tt36034547", "2", "8"
    ]
    assert network.call_count == 2

with patch("metdata.tmdb.requests.get",
           side_effect=[ConnectionError("first host down"), FakeResponse(mapping(tvdb_season=2))]) as network:
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "2"], "series") == [
        "tt36034547", "2", "2"
    ]
    assert network.call_count == 2

with patch("metdata.tmdb.requests.get", return_value=FakeResponse(mapping(imdb_season=0, tvdb_season=3))):
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "1"], "series") == [
        "tt36034547", "3", "1"
    ]
with patch("metdata.tmdb.requests.get", return_value=FakeResponse(mapping(imdb_season=2, tvdb_season=1))):
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "50634", "1"], "series") == [
        "tt36034547", "2", "1"
    ]
with patch("metdata.tmdb.requests.get") as network:
    assert tmdb._TMDB__convert_anime_to_imdb(["kitsu", "-1", "1"], "series") is None
    network.assert_not_called()

# Verify t=indexers capability parsing and mode selection, without per-indexer t=caps HTTP calls.
xml = """
<indexers>
  <indexer id="caps-example">
    <title>Caps Example</title><link>http://example.invalid</link>
    <type>public</type><language>en</language>
    <caps><searching>
      <search available="yes" supportedParams="q"/>
      <movie-search available="yes" supportedParams="q,imdbid,year"/>
      <tv-search available="no" supportedParams="q"/>
    </searching></caps>
  </indexer>
</indexers>
"""
parsed = service._JackettService__get_indexer_from_xml(xml)
assert len(parsed) == 1
assert parsed[0].search_available is True
assert parsed[0].movie_search_capatabilities == ["q", "imdbid", "year"]
assert parsed[0].tv_search_capatabilities is None

captured.clear()
generic = parsed[0]
service._JackettService__search_series_indexer(
    Series(id="tt26743760:3:1", titles=["Test Series"],
           season="S03", episode="E01", languages=["en"]),
    generic, None, None, None, None, None,
)
assert captured and all(t[0]["t"] == "search" and "imdbid" not in t[0] for t in captured)
assert any("S03E01" in t[0]["q"] for t in captured)

captured.clear()
generic.movie_search_capatabilities = None
service._JackettService__search_movie_indexer(
    Movie(id="tt26743760", titles=["Test Movie"], year="2026", languages=["en"]),
    generic, None, None, None, None, None,
)
assert len(captured) == 1 and captured[0][0]["t"] == "search"
assert "imdbid" not in captured[0][0] and "year" not in captured[0][0]

captured.clear()
generic.search_available = False
service._JackettService__search_movie_indexer(
    Movie(id="tt26743760", titles=["Test Movie"], year="2026", languages=["en"]),
    generic, None, None, None, None, None,
)
assert not captured

captured.clear()
indexer.movie_search_capatabilities = ["imdbid"]
service._JackettService__search_movie_indexer(
    Movie(id="tt26743760", titles=["English Movie"], year="2026", languages=["en"]),
    indexer, None, None, None, None, None,
)
assert len(captured) == 1 and captured[0][0]["t"] == "movie"
assert captured[0][0]["imdbid"] == "tt26743760" and "q" not in captured[0][0]

# Tag results by the actual Torznab search parameters, not by indexer capability.
source_service = JackettService({"jackettApiKey": "test", "jackettHost": "http://localhost"})
source_queue = Queue()

def stub_search(params, task_name):
    result = JackettResult()
    result.raw_title = "Unrelated Movie S02E03"
    result.info_hash = "hash-" + task_name
    result.parsed_data = SimpleNamespace(
        raw_title=result.raw_title, type="series", seasons=[2], episodes=[3]
    )
    return [result]

source_service._JackettService__execute_search_tasks(
    indexer,
    [
        ({"t": "tvsearch", "imdbid": "tt26743760", "q": "Different"}, "id"),
        ({"t": "search", "q": "Different"}, "title"),
    ],
    stub_search,
    source_queue,
    [0],
    Lock(),
    set(),
    Lock(),
)
results = []
while not source_queue.empty():
    results.extend(source_queue.get_nowait())
assert len(results) == 2
imdb_hit = next(result for result in results if result.imdb_id_search)
title_hit = next(result for result in results if not result.imdb_id_search)
assert imdb_hit.imdb_id_search is True and title_hit.imdb_id_search is False
assert JackettResult().imdb_id_search is False
with patch("utils.filter_results._matches_standard_title", return_value=False):
    assert remove_non_matching_title([imdb_hit, title_hit], ["Desired Series"]) == [imdb_hit]
assert filter_out_non_matching([imdb_hit], "S02", "E03") == [imdb_hit]
assert filter_out_non_matching([imdb_hit], "S02", "E04") == []

# Filtering one excluded item must not truncate subsequent results.
quality_items = [
    SimpleNamespace(parsed_data=SimpleNamespace(quality=q))
    for q in ("WEB-DL", "CAM", "BluRay")
]
assert QualityExclusionFilter({"exclusion": ["CAM"]})(quality_items) == [
    quality_items[0], quality_items[2]
]
unknown_item = SimpleNamespace(parsed_data=SimpleNamespace(quality=None))
assert QualityExclusionFilter({"exclusion": ["Unknown"]})([unknown_item]) == []

# Multi-language and 'multi' tags cannot occupy multiple result slots.
multi_item = SimpleNamespace(languages=["ko", "en", "multi"])
single_item = SimpleNamespace(languages=["ko"])
assert LanguageFilter({"languages": ["ko", "en"], "getAllLanguages": False})(
    [multi_item, single_item]
) == [multi_item, single_item]

print("Kitsu/MAL anime normalization, season fallback, search provenance and filter tests passed")

# Phase 1+2 regression checks: malformed feeds, filtering, priorities and order.
from utils.filter.title_exclusion_filter import TitleExclusionFilter
from utils.filter.max_size_filter import MaxSizeFilter
from utils.filter.results_per_quality_filter import ResultsPerQualityFilter
from utils.filter_results import sort_items
from utils.stremio_parser import parse_to_stremio_streams

excluded = SimpleNamespace(raw_title="Movie.2026.CAM.WEB", size="1024")
kept = SimpleNamespace(raw_title="Movie.2026.WEB", size="1024")
assert TitleExclusionFilter({"exclusionKeywords": ["cam"]})([excluded, kept]) == [kept]

gib = 1024 ** 3
size_items = [
    SimpleNamespace(size=str(gib)),
    SimpleNamespace(size=str(2 * gib)),
    SimpleNamespace(size="0"),
]
assert MaxSizeFilter({"maxSize": "1.5"}, "movie")(size_items) == [
    size_items[0], size_items[2]
]
assert MaxSizeFilter({"maxSize": "1.5"}, "series")(size_items) == size_items

broken_indexers = """
<indexers>
  <indexer id="broken"><title>Missing language</title></indexer>
  <indexer id="ok"><title>Working</title><language>en</language>
    <caps><searching><search available="yes" supportedParams="q"/></searching></caps>
  </indexer>
</indexers>"""
parsed_indexers = service._JackettService__get_indexer_from_xml(broken_indexers)
assert len(parsed_indexers) == 1 and parsed_indexers[0].id == "ok"
broken_feed = """
<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
  <item><title>Bad seeds</title><size>99</size>
    <torznab:attr name="seeders" value="not-a-number" /></item>
  <item><title>Negative seeds</title><size>99</size>
    <torznab:attr name="seeders" value="-1" /></item>
  <item><title>Good</title><size>1000</size>
    <torznab:attr name="seeders" value="40" /></item>
</channel></rss>"""
feed = service._JackettService__get_torrent_links_from_xml(broken_feed)
assert [item.raw_title for item in feed] == ["Bad seeds", "Good"]
assert [item.seeders for item in feed] == ["0", "40"]

def ranked(title, resolution, size, seeders):
    return SimpleNamespace(
        raw_title=title, size=str(size), seeders=str(seeders),
        parsed_data=SimpleNamespace(resolution=resolution),
    )

candidates = [
    ranked("small-low", "1080p", 100, 1),
    ranked("large-high", "1080p", 400, 40),
    ranked("medium-mid", "1080p", 200, 20),
    ranked("other", "720p", 150, 5),
]
limiter = ResultsPerQualityFilter({"resultsPerQuality": "2"})
assert [i.raw_title for i in limiter(sort_items(candidates, {
    "sort": "sizedesc", "resultsPerQuality": "2"
}))] == ["large-high", "medium-mid", "other"]
assert [i.raw_title for i in limiter(sort_items(candidates, {
    "sort": "seedsdesc", "resultsPerQuality": "2"
}))] == ["large-high", "medium-mid", "other"]
assert [i.raw_title for i in limiter(sort_items(candidates, {
    "sort": "sizeasc", "resultsPerQuality": "2"
}))] == ["small-low", "other", "medium-mid"]
assert [i.raw_title for i in limiter(sort_items(candidates, {
    "sort": None, "resultsPerQuality": "2"
}))] == ["large-high", "medium-mid", "other"]
assert [i.raw_title for i in sort_items(candidates, {
    "sort": "quality", "resultsPerQuality": "0"
})] == ["small-low", "large-high", "medium-mid", "other"]
assert [i.raw_title for i in sort_items(candidates, {
    "sort": "qualitythensize", "resultsPerQuality": "0"
})] == ["large-high", "medium-mid", "small-low", "other"]

def stream_item(name, cached):
    return SimpleNamespace(
        raw_title=name, size=str(gib), seeders="10", indexer="Mock",
        info_hash=name, file_name=None, file_index=1, privacy="public",
        languages=["en"], availability=cached,
        parsed_data=SimpleNamespace(
            codec=None, audio=[], quality="WEB-DL", resolution="1080p"
        ),
        to_debrid_stream_query=lambda media: {
            "magnet": "magnet:?xt=urn:btih:ABCDEF",
            "type": media.type, "file_index": 1, "season": None,
            "episode": None, "torrent_download": None,
        },
    )

encoded_config = {
    "maxResults": "2", "addonHost": "https://example.invalid",
    "debrid": True, "torrenting": True,
}
formatted = parse_to_stremio_streams(
    [stream_item("First", False), stream_item("Second", True)],
    encoded_config, Movie("tt12345", ["Movie"], "2026", ["en"])
)
assert len(formatted) == 4
assert [row["description"].split("\n")[0] for row in formatted] == [
    "Second", "First", "First", "Second"
]
assert all(("url" in row) != ("infoHash" in row) for row in formatted)
print("Phase 1+2 filtering, Torznab, ranking, cap and formatter regressions passed")

# Exercise filter_items through its real stage sequence without network/RTN reparsing.
from utils.filter_results import filter_items

def filtered_candidate(title, resolution, seeders, size):
    item = JackettResult()
    item.raw_title = title
    item.size = str(size)
    item.seeders = str(seeders)
    item.languages = ["en"]
    item.info_hash = title
    item.imdb_id_search = True
    item.parsed_data = SimpleNamespace(
        raw_title=title, type="movie", resolution=resolution, quality="WEB-DL"
    )
    return item

phase_config = {
    "languages": ["en"], "getAllLanguages": False,
    "maxSize": "2", "exclusionKeywords": ["BLOCK"],
    "exclusion": [], "resultsPerQuality": "1", "sort": "seedsdesc",
}
phase_inputs = [
    filtered_candidate("Movie 2026 1080p low", "1080p", 1, gib),
    filtered_candidate("Movie 2026 1080p best", "1080p", 60, gib),
    filtered_candidate("Movie 2026 BLOCK", "1080p", 999, gib),
    filtered_candidate("Movie 2026 1080p oversized", "1080p", 888, 3 * gib),
    filtered_candidate("Movie 2026 720p", "720p", 5, gib),
]
phase_result = filter_items(
    phase_inputs, Movie("tt12345", ["Movie"], "2026", ["en"]), phase_config
)
assert [item.raw_title for item in phase_result] == [
    "Movie 2026 1080p best", "Movie 2026 720p"
]
print("Phase 1+2 integrated filter sequence passed")


# Phase 3+5 regression tests. All external HTTP calls remain mocked.
import inspect
import json
import bencode
from io import BytesIO
from unittest.mock import Mock
from torrent.torrent_item import TorrentItem
from torrent.torrent_service import TorrentService
from utils.detection import detect_languages, detect_subtitle_hint
from utils.stremio_parser import get_emoji
from utils.cache import search_cache
from debrid.base_debrid import BaseDebrid

assert detect_languages("A.Movie.KOR.SUB.1080p") == ["unknown"]
assert detect_subtitle_hint("A.Movie.KOR.SUB.1080p") == "KO"
assert detect_languages("A.Movie.KOR.DUB.1080p") == ["ko"]
assert detect_languages("An.Anime.JPN.1080p") == ["ja"]
assert detect_languages("A.Series.CHINESE.1080p") == ["zh"]
assert detect_languages("A.Movie.1080p") == ["unknown"]
assert get_emoji("ko") == "🇰🇷" and get_emoji("ja") == "🇯🇵"
assert get_emoji("zh") == "🇨🇳" and get_emoji("unknown") == "❔"
unknown = SimpleNamespace(languages=["unknown"])
assert LanguageFilter({"languages": ["en"], "getAllLanguages": False})([unknown]) == [unknown]
assert LanguageFilter({"languages": ["ko"], "getAllLanguages": False})([unknown]) == []

def make_torrent_item(kind):
    return TorrentItem(
        "Example", "0", "magnet:?xt=urn:btih:0123456789012345678901234567890123456789",
        None, "http://localhost/dl/test", "5", ["en"], "Indexer", "public",
        kind, SimpleNamespace(seasons=[2], episodes=[4], codec=None, audio=[],
                              quality="WEB-DL", resolution="1080p"),
    )

def torrent_bytes(file_entries=None, name="Movie.mkv"):
    info = {"name": name, "piece length": 16384, "pieces": b"x" * 20}
    if file_entries is None:
        info["length"] = 1234567
    else:
        info["files"] = [{"length": length, "path": path}
                         for length, path in file_entries]
    return bencode.bencode({"announce": "http://localhost/announce", "info": info})

movie_service = TorrentService(Movie("tt100", ["Movie"], "2026", ["en"]))
movie_torrent = movie_service._TorrentService__process_torrent(
    make_torrent_item("movie"),
    torrent_bytes([
        (5 * 1024 ** 2, ["Movie", "trailer.mp4"]),
        (100 * 1024 ** 2, ["Movie", "Movie.mkv"]),
    ])
)
assert movie_torrent.file_index is None
assert movie_torrent.direct_file_index == 1
single_file = movie_service._TorrentService__process_torrent(
    make_torrent_item("movie"), torrent_bytes()
)
assert single_file.file_index is None and single_file.direct_file_index == 0

series_media = Series("tt100:2:3", ["Show"], "S02", "E03", ["en"])
series_service = TorrentService(series_media)
series_files = [
    (120 * 1024 ** 2, ["Show", "Show.S02E04.mkv"]),
    (130 * 1024 ** 2, ["Show", "Show.S02E03.mkv"]),
]
episode_torrent = series_service._TorrentService__process_torrent(
    make_torrent_item("series"), torrent_bytes(series_files)
)
assert episode_torrent.file_index is None and episode_torrent.direct_file_index == 1
assert episode_torrent.file_name == "Show.S02E03.mkv"
missing_episode = series_service._TorrentService__process_torrent(
    make_torrent_item("series"),
    torrent_bytes([(200 * 1024 ** 2, ["Show", "Show.S02E04.mkv"])])
)
assert missing_episode.file_index is None
direct_config = {
    "maxResults": "1", "addonHost": "https://example.invalid",
    "debrid": False, "torrenting": True,
}
missing_streams = parse_to_stremio_streams([missing_episode], direct_config, series_media)
assert len(missing_streams) == 1 and "fileIdx" not in missing_streams[0]
direct_streams = parse_to_stremio_streams([episode_torrent], direct_config, series_media)
assert len(direct_streams) == 1 and direct_streams[0]["fileIdx"] == 1
single_streams = parse_to_stremio_streams(
    [single_file], direct_config, Movie("tt100", ["Movie"], "2026", ["en"])
)
assert len(single_streams) == 1 and single_streams[0]["fileIdx"] == 0
debrid_query = episode_torrent.to_debrid_stream_query(series_media)
assert debrid_query["file_index"] is None
assert debrid_query["file_name"] == "Show.S02E03.mkv"

# HTTP redirect handling: relative URLs, unsafe protocols and bounded bodies.
class StreamResponse:
    def __init__(self, status, data=b"", content_type="text/html", location=None):
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        if location:
            self.headers["Location"] = location
        self.encoding = "utf-8"
        self.payload = data
        self.closed = False
    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self.payload), chunk_size):
            yield self.payload[i:i + chunk_size]
    def close(self):
        self.closed = True

class MockSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []
    def get(self, url, **kwargs):
        assert kwargs.get("stream") is True
        self.urls.append(url)
        return self.responses.pop(0)

redirect_a = StreamResponse(302, location="../dl/final")
redirect_b = StreamResponse(
    200, b"magnet:?xt=urn:btih:" + b"a" * 40, "text/html"
)
session = MockSession([redirect_a, redirect_b])
resolved = TorrentService()._TorrentService__process_web_url(
    make_torrent_item("movie"), session
)
assert session.urls == ["http://localhost/dl/test", "http://localhost/dl/final"]
assert resolved.info_hash == "a" * 40
assert redirect_a.closed and redirect_b.closed
unsafe = StreamResponse(302, location="file:///etc/passwd")
bad_session = MockSession([unsafe])
TorrentService()._TorrentService__process_web_url(make_torrent_item("movie"), bad_session)
assert len(bad_session.urls) == 1 and unsafe.closed
too_large = StreamResponse(200, b"z" * (16 * 1024 * 1024 + 1))
large_session = MockSession([too_large])
TorrentService()._TorrentService__process_web_url(
    make_torrent_item("movie"), large_session
)
assert too_large.closed and len(large_session.urls) == 1

# Cache reads must not mutate Movie/Series objects or fail the whole search.
cache_media = Movie("tt100", ["Movie"], "2026", ["en"])
original = dict(cache_media.__dict__)
with patch("utils.cache.requests.get", return_value=SimpleNamespace(
    status_code=200, json=lambda: [{"title": "Movie"}]
)) as cache_request:
    assert len(search_cache(cache_media)) == 1
    assert cache_request.call_args.kwargs["timeout"] == (3, 8)
assert cache_media.__dict__ == original
with patch("utils.cache.requests.get", side_effect=ConnectionError("down")):
    assert search_cache(cache_media) == []

# Same host+API key share cached indexers; different credentials do not.
jackett_xml = """
<indexers><indexer id="cached"><title>Cached</title><link>http://invalid</link>
<type>public</type><language>en</language></indexer></indexers>
"""
class IndexerResponse:
    text = jackett_xml
    def raise_for_status(self):
        pass

JackettService._indexer_cache.clear()
s1 = JackettService({"jackettApiKey": "test1", "jackettHost": "http://cache-test"})
s2 = JackettService({"jackettApiKey": "test1", "jackettHost": "http://cache-test"})
s3 = JackettService({"jackettApiKey": "test2", "jackettHost": "http://cache-test"})
with patch("jackett.jackett_service.requests.Session.get", return_value=IndexerResponse()) as network:
    assert s1.get_indexers()[0].id == "cached"
    assert s2.get_indexers()[0].id == "cached"
    assert network.call_count == 1
    assert s3.get_indexers()[0].id == "cached"
    assert network.call_count == 2
JackettService._indexer_cache.clear()

# FastAPI blocking endpoints must run via the framework's threadpool.
from main import get_results, get_playback, _get_results_sync
assert inspect.iscoroutinefunction(get_results)
assert not inspect.iscoroutinefunction(_get_results_sync)
assert not inspect.iscoroutinefunction(get_playback)
# The async gate must still deliver the original sync stream handler response.
import asyncio
with patch("main._get_results_sync", return_value={"streams": [{"name": "ok"}]}) as search:
    wrapped_result = asyncio.run(
        get_results("encoded", "movie", "tt12345", SimpleNamespace(client=SimpleNamespace(host="127.0.0.1")))
    )
    assert wrapped_result == {"streams": [{"name": "ok"}]}
    search.assert_called_once()

# A fourth concurrent search waits while playback and lightweight routes remain free.
async def check_search_limit():
    active = 0
    peak = 0
    async def fake_worker(*args):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.01)
        active -= 1
        return {"streams": []}
    with patch("main.run_in_threadpool", side_effect=fake_worker):
        await asyncio.gather(*[
            get_results("conf", "movie", f"tt{i}", SimpleNamespace(client=SimpleNamespace(host="127.0.0.1")))
            for i in range(6)
        ])
    assert peak == 3, peak

asyncio.run(check_search_limit())
with patch("main.parse_config", return_value={"service": "realdebrid"}), \
     patch("main.decodeb64", return_value='{}'), \
     patch("main.get_debrid_service", return_value=SimpleNamespace(
         get_stream_link=lambda query, ip: "https://video.invalid/temporary"
     )):
    playback = get_playback("conf", "encoded", SimpleNamespace(client=SimpleNamespace(host="127.0.0.1")))
assert playback.status_code == 302
assert playback.headers["cache-control"] == "no-store"
assert playback.headers["location"] == "https://video.invalid/temporary"
print("Phase 3+5 file selection, redirect, cache, languages, timeout and playback tests passed")

# Retain unmatched direct streams while omitting fileIdx, including movie
# torrents without a recognized video extension.
no_video = movie_service._TorrentService__process_torrent(
    make_torrent_item("movie"), torrent_bytes([(10, ["Movie", "readme.txt"])])
)
no_video_streams = parse_to_stremio_streams(
    [no_video], direct_config, Movie("tt100", ["Movie"], "2026", ["en"])
)
assert len(no_video_streams) == 1 and "fileIdx" not in no_video_streams[0]
assert single_streams[0]["fileIdx"] == 0
assert movie_torrent.file_name == "Movie.mkv"

# Keep Debrid result even if the title parser did not identify an episode.
debrid_only = {**direct_config, "debrid": True, "torrenting": False}
assert len(parse_to_stremio_streams([missing_episode], debrid_only, series_media)) == 1

from debrid.realdebrid import RealDebrid
from constants import NO_CACHE_VIDEO_URL
rd = RealDebrid({"debridKey": "test"})

# Real-Debrid file IDs may not equal torrent positions (+1), e.g. padding
# and different provider indices: use actual files[].id, not 1 or 2.
rd_files = [
    {"id": 8, "path": "/Show/sample.mp4", "bytes": 5, "selected": 0},
    {"id": 27, "path": "/Show/Show.S02E03.MKV", "bytes": 150 * gib, "selected": 1},
    {"id": 41, "path": "/Show/Show.S02E04.mkv", "bytes": 160 * gib, "selected": 1},
]
with patch.object(rd, "select_files") as selected:
    assert rd._RealDebrid__select_file(
        {"id": "RD-test", "files": rd_files},
        "series", None, "S02", "E03", "Show.S02E03.mkv"
    ) == 27
    selected.assert_called_once_with("RD-test", 27)

assert rd._RealDebrid__torrent_contains_file(
    {"files": rd_files, "links": ["ep3", "ep4"]},
    None, "S02", "E03", "Show.S02E03.mkv"
)
assert rd._RealDebrid__find_appropiate_link(
    {"files": rd_files}, ["ep3", "ep4"],
    "series", None, "S02", "E03", "Show.S02E03.mkv"
) == "ep3"
assert rd._RealDebrid__find_appropiate_link(
    {"files": rd_files}, ["ep3", "ep4"],
    "series", None, "S02", "E04", None
) == "ep4"
assert rd._RealDebrid__find_appropiate_link(
    {"files": rd_files}, ["ep3", "ep4"],
    "series", None, "S02", "E09", None
) == NO_CACHE_VIDEO_URL

unusual_names = [
    {"id": 13, "path": "/Show/episode_unknown.mkv", "bytes": 100 * gib, "selected": 1},
    {"id": 44, "path": "/Show/other.mkv", "bytes": 110 * gib, "selected": 1},
]
assert rd._RealDebrid__choose_file(
    unusual_names, "series", None, "S02", "E03", "episode_unknown.mkv"
)["id"] == 13
assert rd._RealDebrid__choose_file(
    unusual_names, "series", None, "S02", "E03", None
) is None
assert rd._RealDebrid__choose_file(
    [unusual_names[0]], "series", None, "S02", "E03", None
)["id"] == 13
assert rd._RealDebrid__choose_file(
    [{"id": 41, "path": "/Show/Show.S02E04.mkv", "bytes": 150 * gib, "selected": 1}],
    "series", None, "S02", "E03", None
) is None  # A known wrong episode must never be the single-video fallback.
assert rd._RealDebrid__choose_file(
    rd_files, "series", 27, "S02", "E03", None
)["id"] == 27

# End-to-end Real-Debrid cached playback uses the requested episode's link.
import json
playback_query = episode_torrent.to_debrid_stream_query(series_media)
cached_info = {
    "id": "RD-cached",
    "files": rd_files, "links": ["ep3", "ep4"], "progress": 100,
}
with (
    patch.object(rd, "_RealDebrid__get_cached_torrent_ids", return_value=["RD-cached"]),
    patch.object(rd, "get_torrent_info", return_value=cached_info),
    patch.object(rd, "wait_for_link", return_value=["ep3", "ep4"]),
    patch.object(rd, "unrestrict_link", return_value={"download": "https://video.test/e03"}) as unlock,
):
    assert rd.get_stream_link(json.dumps(playback_query)) == "https://video.test/e03"
    unlock.assert_called_once_with("ep3")

# Preserve playback of older links without the newly optional file_name.
old_query = dict(playback_query)
old_query.pop("file_name")
old_query["file_index"] = 27
with (
    patch.object(rd, "_RealDebrid__get_cached_torrent_ids", return_value=["RD-cached"]),
    patch.object(rd, "get_torrent_info", return_value=cached_info),
    patch.object(rd, "wait_for_link", return_value=["ep3", "ep4"]),
    patch.object(rd, "unrestrict_link", return_value={"download": "https://video.test/e03"}),
):
    assert rd.get_stream_link(json.dumps(old_query)) == "https://video.test/e03"

print("FileIdx, Real-Debrid ID, P2P fallback and cached playback tests passed")


# Request-local duplicate /dl optimization and measurement regressions.
from concurrent.futures import Future

def completed_prefetch(outcome):
    future = Future()
    future.set_result(outcome)
    return future

same_dl = "http://localhost/dl/test"
shared_service = TorrentService()
shared_service._prefetch_futures[same_dl] = completed_prefetch(
    ("magnet:?xt=urn:btih:" + "a" * 40, 302)
)
shared_session = MockSession([])
for _ in range(2):
    item = shared_service._TorrentService__process_web_url(
        make_torrent_item("movie"), shared_session
    )
    assert item.info_hash == "a" * 40
assert shared_session.urls == []  # No second GET for repeated URL.
assert shared_service._perf["prefetch_shared_consumes"] == 1

not_found_service = TorrentService()
not_found_service._prefetch_futures[same_dl] = completed_prefetch((None, 404))
not_found_session = MockSession([])
for _ in range(2):
    assert not_found_service._TorrentService__process_web_url(
        make_torrent_item("movie"), not_found_session
    ) is not None
assert not_found_session.urls == []  # 404 status also shared per request.
assert not_found_service._perf["prefetch_shared_consumes"] == 1

# HTTP 200 still falls back to the existing full GET. Instrument it first;
# do not cache a 16 MiB .torrent in all eight prefetch workers.
http200_service = TorrentService()
http200_service._prefetch_futures[same_dl] = completed_prefetch((None, 200))
http200_response = StreamResponse(200, torrent_bytes(), "application/x-bittorrent")
http200_session = MockSession([http200_response])
http200_item = http200_service._TorrentService__process_web_url(
    make_torrent_item("movie"), http200_session
)
assert http200_item.direct_file_index == 0
assert http200_session.urls == [same_dl]
assert http200_service._perf["prefetch_followup_get_200"] == 1

# Jackett metrics count requests without caching search responses or
# truncating valid result sets.
count_service = JackettService({"jackettApiKey": "measure", "jackettHost": "http://localhost"})
with patch("jackett.jackett_service.requests.Session.get",
           side_effect=[SimpleNamespace(status_code=200),
                        SimpleNamespace(status_code=404),
                        ConnectionError("unavailable")]):
    assert count_service._search_torznab_request("http://localhost/api", {}).status_code == 200
    assert count_service._search_torznab_request("http://localhost/api", {}).status_code == 404
    try:
        count_service._search_torznab_request("http://localhost/api", {})
    except ConnectionError:
        pass
    else:
        raise AssertionError("Jackett HTTP failure was suppressed")
assert count_service._metrics["search_http_requests"] == 3
assert count_service._metrics["search_http_non_2xx"] == 1
assert count_service._metrics["search_http_errors"] == 1
assert count_service._metrics["search_http_seconds"] >= 0
assert count_service._metrics["xml_documents"] == 0
xml_items = count_service._JackettService__get_torrent_links_from_xml(broken_feed)
assert len(xml_items) == 2
assert count_service._metrics["xml_documents"] == 1
assert count_service._metrics["xml_items"] == 2
assert count_service._metrics["xml_bytes"] == len(broken_feed)
assert count_service._metrics["xml_seconds"] >= 0

print("Request-local prefetch sharing and measurement counters passed")
