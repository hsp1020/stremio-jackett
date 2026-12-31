import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from metdata.metadata_provider_base import MetadataProvider
from metdata.anime_mapping import resolve_anime, resolve_imdb
from models.media import Media
from models.movie import Movie
from models.series import Series
from utils.logger import setup_logger
import os
import re
import time
from collections import OrderedDict
from threading import Lock

# Public TMDB detail fields only; no credentials or per-request episode state.
_DETAIL_TTL = 86400
_DETAIL_LIMIT = 128
_detail_cache = OrderedDict()
_detail_lock = Lock()


def _cached_detail(key):
    with _detail_lock:
        entry = _detail_cache.get(key)
        if entry is None:
            return None
        expires, detail = entry
        if expires <= time.monotonic():
            _detail_cache.pop(key, None)
            return None
        _detail_cache.move_to_end(key)
        return detail


def _store_detail(key, detail):
    with _detail_lock:
        _detail_cache[key] = (time.monotonic() + _DETAIL_TTL, detail)
        _detail_cache.move_to_end(key)
        while len(_detail_cache) > _DETAIL_LIMIT:
            _detail_cache.popitem(last=False)


def _season_dates(data):
    # Store compact ISO dates alongside existing season counts. Validation
    # of completeness/ordering is request-local in ReleaseIdentity.
    return tuple((s['season_number'], s['air_date']) for s in data.get('seasons', []) or []
                 if isinstance(s, dict) and isinstance(s.get('season_number'), int)
                 and s['season_number'] > 0 and isinstance(s.get('air_date'), str)
                 and s['air_date'])


def _detail_fields(data, media_type):
    if not isinstance(data, dict):
        return None
    alternatives = data.get('alternative_titles')
    field = 'titles' if media_type == 'movie' else 'results'
    if not isinstance(alternatives, dict) or not isinstance(alternatives.get(field), list):
        return None
    aliases = tuple((a.get('iso_3166_1'), a['title']) for a in alternatives[field]
                    if isinstance(a, dict) and isinstance(a.get('title'), str) and a['title'].strip())
    seasons = tuple((s['season_number'], s['episode_count']) for s in data.get('seasons', []) or []
                    if isinstance(s, dict) and isinstance(s.get('season_number'), int)
                    and isinstance(s.get('episode_count'), int))
    count = data.get('number_of_seasons')
    if not isinstance(count, int):
        count = len({n for n, _ in seasons if n > 0}) if seasons else None
    return aliases, seasons, count, _season_dates(data) if media_type != 'movie' else ()

class TMDB(MetadataProvider):
    def __init__(self, config):
        super().__init__(config)
        self._indexers = None

    @property
    def indexers(self):
        return self._indexers

    @indexers.setter
    def indexers(self, indexers_):
        self._indexers = indexers_

    def get_metadata(self, id, media_type):
        """
        메타데이터 조회 메인 진입점
        ID 접두사에 따라 적절한 처리 로직으로 분기합니다.
        """
        self.logger.info(f"[TMDB] 메타데이터 조회 요청: Type={media_type}, ID={id}")
        perf_metadata_start = time.perf_counter()

        full_id = id.split(":")
        self.logger.debug(f"[TMDB] 파싱된 ID 리스트: {full_id}")

        try:
            prefix = full_id[0]

            if prefix == "tvdb":
                full_id = self.__convert_tvdb_to_tmdb(full_id, media_type)

                if full_id: prefix = full_id[0]

            if prefix in ("kitsu", "mal", "anilist"):
                if media_type == "series":
                    if (len(full_id) != 3 or not all(v.isdigit() and int(v) > 0 for v in full_id[1:])):
                        return None
                    mapping = resolve_anime(prefix, int(full_id[1]), int(full_id[2]),
                                            self.ANIME_MAPPING_HOSTS)
                    if not mapping:
                        return None
                    coords = mapping['primary']
                    imdb = mapping.get('imdb')
                    canonical_id = ':'.join(map(str, imdb)) if imdb else id
                    # TMDB detail/title data must be requested in its own axis.
                    tmdb_id = mapping.get('tmdb_id')
                    tmdb_coords = coords  # title lookup only; never adopt TMDB's anime axis
                    result = None
                    if imdb and not mapping.get('alternate_parent'):
                        result = self.__get_tmdb_metadata(canonical_id, list(map(str, imdb)), media_type)
                    if result is None and tmdb_id:
                        result = self.__get_tmdb_metadata(canonical_id, ['tmdb', str(tmdb_id),
                            *map(str, tmdb_coords)], media_type)
                    if result is None and imdb and mapping.get('alternate_parent'):
                        result = self.__get_tmdb_metadata(canonical_id, list(map(str, imdb)), media_type)
                    if result is None and imdb:
                        fallback_id = self.__get_aiometadata_tmdb_id(imdb[0], media_type)
                        if fallback_id:
                            result = self.__get_tmdb_metadata(canonical_id, ['tmdb', fallback_id,
                                *map(str, tmdb_coords)], media_type)
                    if result is None and mapping.get('local_title'):
                        result = Series(id=canonical_id, titles=[self.replace_weird_characters(
                            mapping['local_title'])], season=f'S{coords[0]:02d}',
                            episode=f'E{coords[1]:02d}', languages=['en'])
                    return self.__attach_anime(result, mapping)

                full_id = self.__convert_anime_to_imdb(full_id, media_type)
                if not full_id:
                    return None
                id = ":".join(full_id)

            if full_id[0] != "tmdb" and not re.fullmatch(r"tt\d+", full_id[0]):
                self.logger.warning("Unsupported metadata ID: %s", id)
                return None

            result = self.__get_tmdb_metadata(id, full_id, media_type)
            if result is None and re.fullmatch(r"tt\d+", full_id[0]):
                tmdb_id = self.__get_aiometadata_tmdb_id(full_id[0], media_type)
                if tmdb_id:
                    result = self.__get_tmdb_metadata(
                        id, ["tmdb", tmdb_id, *full_id[1:]], media_type
                    )

            if (isinstance(result, Series) and re.fullmatch(r'tt\d+', full_id[0])
                    and getattr(result, '_is_animation', False) and len(full_id) == 3):
                try:
                    mapping = resolve_imdb(full_id[0], int(full_id[1]), int(full_id[2]),
                                           self.ANIME_MAPPING_HOSTS)
                except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
                    self.logger.warning("Optional anime mapping unavailable: %s", type(exc).__name__)
                    mapping = None
                if mapping:
                    result = self.__attach_anime(result, mapping)
            # Retain the existing genre flag for search formatting when
            # no anime crosswalk is available (e.g. an unmapped IMDb/TMDB ID).
            self.logger.info(
                f"[PERF][TMDB] get_metadata TOTAL: "
                f"{time.perf_counter() - perf_metadata_start:.3f}s / "
                f"type={media_type} / id={id}"
            )
            return result

        except Exception as e:
            self.logger.error(f"[TMDB] 메타데이터 조회 중 치명적 오류: {str(e)}", exc_info=True)
            return None

    def __get_aiometadata_tmdb_id(self, imdb_id, media_type):
        base_url = os.getenv("AIOMETADATA_BASE_URL", "").strip().rstrip("/")
        if not base_url:
            self.logger.warning("[TMDB] AIOMETADATA_BASE_URL is not configured")
            return None

        try:
            response = requests.get(
                f"{base_url}/meta/{media_type}/{imdb_id}.json",
                timeout=(1.5, 2.5),
            )
            response.raise_for_status()
            meta = response.json().get("meta")
            if not isinstance(meta, dict) or meta.get("type") != media_type:
                return None
            if (meta.get("imdb_id") or meta.get("_imdbId") or meta.get("id")) != imdb_id:
                return None
            tmdb_id = str(meta.get("_tmdbId") or "")
            if not tmdb_id.isdigit() or int(tmdb_id) <= 0:
                return None
            self.logger.info("[ID변환] AIOMetadata IMDb(%s) -> TMDB(%s)", imdb_id, tmdb_id)
            return tmdb_id
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            self.logger.warning(
                "[TMDB] AIOMetadata mapping failed for %s: %s", imdb_id, exc
            )
            return None

    def __convert_tvdb_to_tmdb(self, full_id, media_type):
        """TVDB ID를 TMDB ID로 변환"""
        tvdb_id = full_id[1]
        self.logger.info(f"[ID변환] TVDB({tvdb_id}) -> TMDB 변환 시도")

        try:
            find_url = f"https://api.themoviedb.org/3/find/{tvdb_id}?api_key={self.config['tmdbApi']}&external_source=tvdb_id"
            response = requests.get(find_url, timeout=(3, 10))
            response.raise_for_status()
            find_data = response.json()

            tmdb_id = None
            if find_data.get("tv_results"):
                tmdb_id = find_data["tv_results"][0].get("id")
            elif find_data.get("movie_results"):
                tmdb_id = find_data["movie_results"][0].get("id")

            if not tmdb_id:
                raise ValueError(f"TVDB ID({tvdb_id})에 해당하는 TMDB ID를 찾지 못했습니다.")

            self.logger.info(f"[ID변환] 성공: TVDB({tvdb_id}) -> TMDB({tmdb_id})")

            new_full_id = ['tmdb', str(tmdb_id)]
            if len(full_id) > 2: new_full_id.append(full_id[2])
            if len(full_id) > 3: new_full_id.append(full_id[3])

            return new_full_id

        except Exception as e:
            self.logger.error(f"[ID변환] TVDB 변환 실패: {str(e)}")
            return full_id

    ANIME_MAPPING_HOSTS = (
        "aiostreams.elfhosted.com",
        "aiostreams.fortheweak.cloud",
        "aiostreamsfortheweebsstable.midnightignite.me",
        "aio.atbphosting.com",
        "aiostreams.stremio.ru",
        "aiostreams.viren070.me",
    )

    def __convert_anime_to_imdb(self, full_id, media_type):
        if len(full_id) < 2 or not full_id[1].isdigit() or int(full_id[1]) <= 0:
            return None
        if media_type == "movie":
            if len(full_id) != 2:
                return None
            episode = None
        elif media_type == "series":
            if len(full_id) != 3 or not full_id[2].isdigit() or int(full_id[2]) < 1:
                return None
            episode = full_id[2]
        else:
            return None

        anime_type = full_id[0]
        anime_id = int(full_id[1])
        mapping_key = {"kitsu": "kitsuId", "mal": "malId", "anilist": "anilistId"}[anime_type]
        mapping_deadline = time.monotonic() + 12
        for host in self.ANIME_MAPPING_HOSTS:
            remaining = mapping_deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = requests.get(
                    f"https://{host}/api/v1/anime",
                    params={"idType": mapping_key, "idValue": anime_id},
                    timeout=(min(1.5, remaining), min(2.5, remaining)),
                )
                response.raise_for_status()
                payload = response.json()
                if payload.get("success") is not True:
                    continue
                data = payload.get("data") or {}
                ids = data.get("mappings") or {}
                if str(ids.get(mapping_key)) != str(anime_id):
                    continue
                imdb_id = ids.get("imdbId")
                if not isinstance(imdb_id, str) or not re.fullmatch(r"tt\d+", imdb_id):
                    continue
                if media_type == "movie":
                    self.logger.info("[ID변환] %s(%s) -> IMDb(%s)", anime_type.upper(), anime_id, imdb_id)
                    return [imdb_id]

                def valid_season(value):
                    return isinstance(value, int) and not isinstance(value, bool) and value > 0

                seasons = (
                    (data.get(source) or {}).get("seasonNumber")
                    for source in ("imdb", "tvdb", "trakt", "tmdb")
                )
                season = next((value for value in seasons if valid_season(value)), None)
                if season is None:
                    continue
                self.logger.info(
                    "[ID변환] %s(%s) -> IMDb(%s:%s:%s) via %s",
                    anime_type.upper(), anime_id, imdb_id, season, episode, host,
                )
                return [imdb_id, str(season), episode]
            except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
                self.logger.debug("[ID변환] Anime mapping host %s failed: %s", host, exc)

        self.logger.warning("[ID변환] %s(%s) -> IMDb mapping unavailable", anime_type.upper(), anime_id)
        return None

    def __attach_anime(self, media, mapping):
        if media is None:
            return None
        season, episode = mapping['primary']
        media.season, media.episode = f'S{season:02d}', f'E{episode:02d}'
        # TMDB supplies names only; never reuse its inferred season dates,
        # count or cumulative numbering for a mapped anime.
        media.total_episodes = mapping.get('absolute')
        media.regular_season_count = None
        media.season_dates = ()
        if season > 1 or mapping.get('part'):
            media.year = None
        if mapping.get('alternate_parent'):
            mapping['parent_titles'] = list(media.titles)
            # The parent work's release year is not evidence for the split work.
            media.year = None
        media.anime_mapping = mapping
        if hasattr(media, '_is_animation'):
            del media._is_animation
        names = list(zip(media.titles, media.languages))
        if mapping.get('alternate_parent') and mapping.get('imdb_title'):
            names.insert(0, (self.replace_weird_characters(mapping['imdb_title']), 'en'))
        if mapping.get('local_title'):
            names.append((self.replace_weird_characters(mapping['local_title']), 'en'))
        names_by_key = {}
        for title, language in names:
            if title:
                names_by_key.setdefault(title.casefold(), (title, language))
        media.titles = [t for t, _ in names_by_key.values()]
        media.languages = [l for _, l in names_by_key.values()]
        # Retain comparison-only aliases for correctly scoped split releases,
        # without adding another Part/Cour to the actual local title.
        if mapping.get('part'):
            from utils.episode_identity import anime_title_role
            aliases = list(getattr(media, 'alternative_titles', ()))
            part = mapping['part']
            for title in media.titles:
                if anime_title_role(title, mapping) != 'main':
                    continue
                aliases.extend(f'{title} {marker} {part}' for marker in ('Part', 'Cour', 'Pt'))
                aliases.extend(f'{title} Season {season} {marker} {part}' for marker in ('Part', 'Cour'))
            media.alternative_titles = list(dict.fromkeys(aliases))
        return media

    def __get_tmdb_metadata(self, original_id, full_id, media_type):
        if self.config.get('getAllLanguages', None) and self._indexers and len(self._indexers) > 0:
            target_languages = list({indexer.language for indexer in self._indexers})
        else:
            target_languages = self.config['languages']
        target_languages = list(dict.fromkeys(target_languages))
        if not target_languages:
            return None

        direct = full_id[0] == "tmdb"
        endpoint = "movie" if media_type == "movie" else "tv"
        result_key = "movie_results" if media_type == "movie" else "tv_results"
        title_key = "title" if media_type == "movie" else "name"
        detail_key = (media_type, str(full_id[1])) if direct else None
        detail = _cached_detail(detail_key) if direct else None
        append_language = ('en' if 'en' in target_languages else target_languages[0]) if direct and detail is None else None

        def metadata_item(data):
            if not isinstance(data, dict):
                return None
            if direct:
                return data if data.get("id") else None
            results = data.get(result_key) or []
            return results[0] if results and isinstance(results[0], dict) else None

        def fetch_tmdb_data(lang):
            started = time.perf_counter()
            session = requests.Session()
            try:
                if direct:
                    url = f"https://api.themoviedb.org/3/{endpoint}/{full_id[1]}?api_key={self.config['tmdbApi']}&language={lang}"
                    if lang == append_language:
                        url += "&append_to_response=alternative_titles"
                else:
                    url = f"https://api.themoviedb.org/3/find/{full_id[0]}?api_key={self.config['tmdbApi']}&external_source=imdb_id&language={lang}"

                response = session.get(url, timeout=(3, 10))
                self.logger.info("[PERF][TMDB][%s] primary request: %.3fs / status=%s",
                                 lang, time.perf_counter() - started, response.status_code)
                return lang, response.json(), session
            except Exception as e:
                self.logger.error("Failed to fetch TMDB data for language %s: %s", lang, str(e))
                return lang, None, session

        def fetch_detail(tmdb_id, session):
            started = time.perf_counter()
            key = (media_type, str(tmdb_id))
            cached = _cached_detail(key)
            if cached is not None:
                return cached, None
            try:
                url = f"https://api.themoviedb.org/3/{endpoint}/{tmdb_id}?api_key={self.config['tmdbApi']}&append_to_response=alternative_titles"
                response = session.get(url, timeout=(3, 10))
                self.logger.info("[PERF][TMDB] combined detail request: %.3fs / status=%s",
                                 time.perf_counter() - started, response.status_code)
                if response.status_code == 200:
                    info = response.json()
                    fields = _detail_fields(info, media_type)
                    if fields is not None:
                        _store_detail(key, fields)
                    return fields, info
            except Exception as e:
                self.logger.warning("TMDB combined detail lookup failed: %s", type(e).__name__)
            return None, None

        pool_started = time.perf_counter()
        early_detail = None
        early_id = None
        early_future = None
        with ThreadPoolExecutor(max_workers=len(target_languages) + (0 if direct else 1)) as executor:
            futures = [executor.submit(fetch_tmdb_data, lang) for lang in target_languages]
            if not direct:
                # Begin the one combined detail request as soon as the first
                # usable /find response supplies a TMDB ID, not after all languages.
                for future in as_completed(futures):
                    _, response_data, worker_session = future.result()
                    item = metadata_item(response_data)
                    if item and item.get(title_key) and item.get("id"):
                        early_id = str(item["id"])
                        early_detail = _cached_detail((media_type, early_id))
                        if early_detail is None:
                            early_future = executor.submit(fetch_detail, item["id"], worker_session)
                        break
            tmdb_results = [future.result() for future in futures]
            early_info = None
            if early_future is not None:
                early_detail, early_info = early_future.result()

        self.logger.info("[PERF][TMDB] language pool WALL: %.3fs / languages=%s",
                         time.perf_counter() - pool_started, target_languages)

        try:
            valid = [(lang, item, session) for lang, data, session in tmdb_results
                     if (item := metadata_item(data)) and item.get(title_key)]
            if not valid:
                self.logger.warning("No valid metadata found for %s", original_id)
                return None
            _, data, session = next((v for v in valid if v[0] == 'en'), valid[0])
            tmdb_id = data.get("id")
            if tmdb_id:
                detail_key = (media_type, str(tmdb_id))
                if detail is None:
                    detail = _cached_detail(detail_key)
                if direct:
                    # A single language response carries the appended data.
                    if detail is None:
                        for _, response_data, _ in tmdb_results:
                            item = metadata_item(response_data)
                            if not item or str(item.get("id")) != str(tmdb_id):
                                continue
                            detail = _detail_fields(item, media_type)
                            if detail is not None:
                                _store_detail(detail_key, detail)
                                break
                elif detail is None:
                    # Use the completed early request; only an inconsistent
                    # /find ID requires a separate lookup for the selected ID.
                    if early_id == str(tmdb_id):
                        detail, info = early_detail, early_info
                    else:
                        detail, info = fetch_detail(tmdb_id, session)
                    if detail is None and media_type != "movie" and isinstance(info, dict):
                        data = dict(data, seasons=info.get("seasons", []),
                                    number_of_seasons=info.get("number_of_seasons"))

            aliases, seasons, regular_count, season_dates = detail if detail is not None else ((), (), None, ())
            if media_type != 'movie' and (direct or not season_dates):
                season_dates = _season_dates(data) or season_dates
            if media_type != "movie" and (direct or not seasons):
                seasons = tuple((s['season_number'], s['episode_count'])
                                for s in data.get("seasons", []) or []
                                if isinstance(s, dict) and isinstance(s.get('season_number'), int)
                                and isinstance(s.get('episode_count'), int))
            if regular_count is None or direct:
                count = data.get("number_of_seasons")
                regular_count = count if isinstance(count, int) else (
                    len({n for n, _ in seasons if n > 0}) if seasons else None)

            title_lang_map = {}
            for lang, item, _ in valid:
                raw_title = item[title_key]
                # Preserve the established Chinese search-title fallback.
                if lang == 'zh' and not re.search(r'[\u3400-\u9fff]', raw_title):
                    found = next((title for country in ('CN', 'TW', 'HK')
                                  for region, title in aliases if region == country), None)
                    if found:
                        self.logger.info("[ZH] 별칭 발견: %s -> %s", raw_title, found)
                        raw_title = found
                clean = self.replace_weird_characters(raw_title)
                if clean not in title_lang_map or lang == 'en':
                    title_lang_map[clean] = lang

            final_titles = list(title_lang_map)
            final_languages = list(title_lang_map.values())
            if media_type == "movie":
                media = Movie(id=original_id, titles=final_titles,
                              year=(data.get("release_date") or "")[:4], languages=final_languages)
            else:
                current_season = int(full_id[2] if direct else full_id[1])
                current_episode = int(full_id[3] if direct else full_id[2])
                total_episodes = None
                if "KR" in data.get("origin_country", []) and current_season >= 1 and tmdb_id:
                    if current_season == 1 or seasons:
                        total_episodes = current_episode + sum(
                            count for n, count in seasons if 0 < n < current_season)
                    self.logger.debug("[TotalEpisodes] 누적 계산: %s (KR=True)", total_episodes)
                media = Series(id=original_id, titles=final_titles,
                               year=(data.get("first_air_date") or "")[:4],
                               season=f"S{current_season:02d}", episode=f"E{current_episode:02d}",
                               languages=final_languages, total_episodes=total_episodes)
                media._is_animation = (16 in (data.get('genre_ids') or []) or
                    any(isinstance(g, dict) and g.get('id') == 16 for g in data.get('genres') or []))
                media.regular_season_count = regular_count
                media.season_dates = season_dates

            # Comparison-only: do not expand Prowlarr search titles/languages.
            seen = {title.casefold().strip() for title in final_titles}
            alternatives = []
            for _, title in aliases:
                # Unlike search titles, preserve all meaningful bracket/number content.
                clean = title.strip()
                k = clean.casefold()
                if clean and k not in seen:
                    seen.add(k)
                    alternatives.append(clean)
            media.alternative_titles = alternatives
            self.logger.info("[PERF][TMDB] titles=%s / alternatives=%s / seasons=%s",
                             final_titles, len(alternatives), regular_count)
            return media
        finally:
            for _, _, session in tmdb_results:
                session.close()
