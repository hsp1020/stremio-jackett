"""Bounded, shared anime crosswalks; provider coordinates stay independent."""
import re
import time
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
import requests
from utils.logger import setup_logger
from utils.diagnostics import trace

logger = setup_logger(__name__)

_KITSU = 'https://anime-kitsu.strem.fun/meta/series'
_cache = OrderedDict()
_flights = {}
_lock = Lock()
_TTL = 3600
_KITSU_FAILURE_TTL = 30
_LIMIT = 128

def integer(v, minimum=0):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v >= minimum else None
    if isinstance(v, str) and v.isdigit():
        n = int(v)
        return n if n >= minimum else None
    return None

def imdb_id(v):
    return v if isinstance(v, str) and re.fullmatch(r'tt\d+', v) else None

def _shared(key, fetch):
    with _lock:
        item = _cache.get(key)
        if item and item[0] > time.monotonic():
            _cache.move_to_end(key)
            return item[1]
        _cache.pop(key, None)
        flight = _flights.get(key)
        owner = flight is None
        if owner:
            flight = _flights[key] = Future()
    if not owner:
        return flight.result()
    value = None
    try:
        value = fetch()
        return value
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
        response = getattr(exc, 'response', None)
        logger.warning('[ANIME_MAPPING] %s %s failed: %s HTTP=%s', key[0], key[-1],
                       type(exc).__name__, getattr(response, 'status_code', None))
        return None
    finally:
        with _lock:
            if value is not None or key[0] == 'kitsu':
                ttl = _TTL if value is not None else _KITSU_FAILURE_TTL
                _cache[key] = (time.monotonic() + ttl, value)
                while len(_cache) > _LIMIT:
                    _cache.popitem(last=False)
            _flights.pop(key, None)
            flight.set_result(value)

def aio_mapping(key, value, hosts):
    def fetch():
        deadline = time.monotonic() + 12
        for host in hosts:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                r = requests.get(f'https://{host}/api/v1/anime',
                                 params={'idType': key, 'idValue': value},
                                 timeout=(min(1.5, remaining), min(2.5, remaining)))
                r.raise_for_status()
                root = r.json()
                data = root.get('data') or {}
                ids = data.get('mappings') or {}
                if root.get('success') is not True or str(ids.get(key)) != str(value):
                    continue
                return {k: data.get(k) for k in
                        ('mappings', 'imdb', 'tmdb', 'tvdb', 'episodeMappings', 'title', 'type')}
            except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
                response = getattr(exc, 'response', None)
                logger.debug('[ANIME_MAPPING] AIO %s %s host=%s failed: %s HTTP=%s',
                             key, value, host, type(exc).__name__,
                             getattr(response, 'status_code', None))
                continue
        return None
    return _shared(('aio', key, str(value)), fetch)

def kitsu_mapping(key):
    """Compact only documented per-video mapping fields. No full metadata cache."""
    def fetch():
        source = key if key.startswith('tt') else 'kitsu:' + key
        # Use the JSON client identity verified against the Kitsu addon.
        r = requests.get(f'{_KITSU}/{source}.json',
                         headers={'User-Agent': 'AnimeMappingDiagnostic/1.0',
                                  'Accept': 'application/json'},
                         timeout=(2, 8))
        r.raise_for_status()
        meta = r.json().get('meta') or {}
        if key.startswith('tt'):
            if meta.get('id') != key and meta.get('imdb_id') != key:
                return None
        elif str(meta.get('kitsu_id')) != key and meta.get('id') != source:
            return None
        videos = meta.get('videos')
        if not isinstance(videos, list):
            return None
        rows = []
        for v in videos:
            if not isinstance(v, dict):
                continue
            if key.startswith('tt'):
                kid = integer(v.get('kitsu_id'), 1)
                local = integer(v.get('kitsuEpisode'), 1)
                s = integer(v.get('season'))
                e = integer(v.get('episode', v.get('number')), 1)
                iid = key
            else:
                kid = int(key)
                local = integer(v.get('episode', v.get('number')), 1)
                s = integer(v.get('imdbSeason'))
                e = integer(v.get('imdbEpisode'), 1)
                iid = imdb_id(v.get('imdb_id'))
            if kid is not None and local is not None:
                rows.append((kid, local, iid, s, e, integer(v.get('absoluteEpisode'), 1)))
        if not rows:
            return None
        return {'name': meta.get('name'), 'rows': tuple(rows)}
    return _shared(('kitsu', key), fetch)

def _unique(rows):
    values = set(rows)
    return next(iter(values)) if len(values) == 1 else None

def _part_scope(reverse, kid, season, episode):
    """Only label a part when all groups in this IMDb season start at local
    one and make a contiguous non-overlapping sequence."""
    if not reverse or season == 0:
        return {}
    groups = {}
    for k, local, _, s, e, _ in reverse['rows']:
        if s == season and e is not None:
            groups.setdefault(k, []).append((e, local))
    if len(groups) < 2:
        return {}
    ordered = []
    for k, pairs in groups.items():
        pairs = sorted(set(pairs))
        start, end = pairs[0][0], pairs[-1][0]
        if pairs != [(start+i, i+1) for i in range(end-start+1)]:
            return {}
        ordered.append((start, end, k))
    ordered.sort()
    if ordered[0][0] != 1 or any(a[1]+1 != b[0] for a,b in zip(ordered,ordered[1:])):
        return {}
    for i, (start, end, k) in enumerate(ordered, 1):
        if k == kid and start <= episode <= end:
            return {'part': i, 'part_start': start, 'part_end': end, 'part_count': len(ordered)}
    return {}

def provider_coordinate(data, axis, local):
    info = data.get(axis) or {}
    season = integer(info.get('seasonNumber'))
    start = integer(info.get('fromEpisode'), 1)
    # AIO AniDB -> provider ranges are authoritative only on the
    # source's regular local axis. Special rows on AniDB season 0
    # are never applied to an ordinary Kitsu episode.
    matches = []
    relevant = []
    for row in data.get('episodeMappings') or ():
        if not isinstance(row, dict) or row.get('anidbSeason') != 1:
            continue
        target = integer(row.get(axis + 'Season'))
        if target is None:
            continue
        relevant.append(row)
        pairs = row.get('episodes')
        if isinstance(pairs, str):
            for a,b in re.findall(r'(?:^|;)(\d+)-(\d+)(?=;|$)', pairs):
                if int(a) == local and int(b) > 0:
                    matches.append((target, int(b)))
        else:
            first = integer(row.get('start'), 1)
            last = integer(row.get('end'), 1)
            offset = row.get('offset', 0)
            if (first is not None and first <= local and
                (row.get('end') is None or last is not None and local <= last) and
                isinstance(offset, int) and not isinstance(offset, bool) and local+offset > 0):
                matches.append((target, local+offset))
    if relevant:
        return _unique(matches)
    if season is None or info.get('absoluteOrder') is True:
        return None
    # A concrete season with null fromEpisode conventionally denotes
    # its beginning; do not synthesize an offset on an absolute axis.
    return (season, (start or 1)+local-1)

def _aio_imdb_offset(data, local):
    """Use only the explicit IMDb axis when the available mapping is linear.
    Other provider coordinates are guards, not substitutes for IMDb."""
    imdb = data.get('imdb') or {}
    iid = imdb_id(imdb.get('id'))
    season = integer(imdb.get('seasonNumber'), 1)
    tvdb = data.get('tvdb') or {}
    if (not iid or season is None or data.get('episodeMappings')
            or imdb.get('nonImdbEpisodes')
            or tvdb.get('absoluteOrder') is not False):
        return None
    start = integer(imdb.get('fromEpisode'), 1)
    if start is None:
        # Missing start is not universally episode one. Only infer it for
        # a regular TV work whose explicit TVDB starting coordinate agrees.
        if (imdb.get('fromEpisode') is not None or data.get('type') != 'TV'
                or integer(tvdb.get('seasonNumber'), 1) != season
                or integer(tvdb.get('fromEpisode'), 1) != 1):
            return None
        start = 1
    return (iid, season, start + local - 1)

def _build(data, kid, local, row, reverse, name=None, requested=None, allow_offset=False, forward=None):
    ids = data.get('mappings') or {}
    imdb = data.get('imdb') or {}
    expected = imdb_id(imdb.get('id'))
    excluded_values = imdb.get('nonImdbEpisodes')
    excluded = isinstance(excluded_values, list) and local in {integer(v, 1) for v in excluded_values}
    exact = None
    absolute = None
    if row:
        _, _, iid, s, e, absolute = row
        if imdb_id(iid) and s is not None and e is not None and (not expected or iid == expected):
            exact = (iid,s,e)
    if requested:
        exact = requested
        excluded = False
    if excluded and exact:
        # Exact per-episode mapping takes precedence over a conflicting hint.
        excluded = False
    source = 'imdb_request' if requested else 'kitsu_exact' if exact else None
    if not exact and not excluded and allow_offset and row is None:
        exact = _aio_imdb_offset(data, local)
        if exact:
            source = 'aio_offset'
    title = data.get('title')
    aio_title = title.strip() if isinstance(title, str) and title.strip() else None
    if not exact and not name:
        name = aio_title
    tmdb = provider_coordinate(data, 'tmdb', local)
    tvdb = provider_coordinate(data, 'tvdb', local)
    # If a video exists without an IMDb coordinate, never invent a
    # parent-series mapping from a single offset. Keep local search only.
    if not exact and not name:
        return None
    primary = exact[1:] if exact else (1, local)
    parent_id = imdb_id(ids.get('imdbId'))
    result = {'local': local, 'kitsu': kid, 'absolute': absolute,
              'imdb': exact, 'tmdb': tmdb if exact else None,
              'tvdb': tvdb if exact else None, 'primary': primary,
              'tmdb_id': (integer(ids.get('tmdbId'), 1) or
                          integer(ids.get('themoviedbId'), 1)) if exact else None,
              'imdb_title': (reverse or {}).get('name') or imdb.get('title'),
              'local_title': name, 'excluded': excluded, 'local_only': not bool(exact),
              'source': source or 'local_only',
              'alternate_parent': bool(exact and parent_id and parent_id != exact[0])}
    if exact:
        result.update(_part_scope(reverse, kid, exact[1], exact[2]))
        # Derive work scope from the already fetched per-episode crosswalk.
        # No episode-count threshold or franchise-specific rules.
        rows = (*((reverse or {}).get('rows', ())), *((forward or {}).get('rows', ())))
        same_work = [r for r in rows if r[2] == exact[0] and r[3] is not None and r[3] > 0 and r[4] is not None]
        own = [r for r in same_work if r[0] == kid]
        seasons = {r[3] for r in own}
        first_end = max((r[4] for r in same_work if r[3] == 1), default=None)
        result['local_continuous'] = len(seasons) > 1
        result['local_first_end'] = first_end
        result['local_scoped'] = bool(result.get('part') or
            (own and any(r[0] != kid for r in same_work)) or
            (source == 'aio_offset' and (name or aio_title) and exact[1:] != (1, local)))
        if not name and result['local_scoped']:
            result['local_title'] = aio_title
        # A single provider offset cannot describe a multi-season local work.
        # Keep TVDB only when a range or the IMDb coordinate corroborates it.
        if result['local_continuous'] and tvdb != exact[1:] and not any(
                isinstance(r, dict) and r.get('anidbSeason') == 1 and
                r.get('tvdbSeason') is not None for r in data.get('episodeMappings') or ()):
            result['tvdb'] = None
    return result

def resolve_anime(prefix, value, local, hosts):
    key = {'kitsu':'kitsuId', 'mal':'malId', 'anilist':'anilistId'}[prefix]
    forward = None
    if prefix == 'kitsu':
        # These independent lookups need not block one another.
        with ThreadPoolExecutor(max_workers=2) as executor:
            aio_future = executor.submit(aio_mapping, key, value, hosts)
            kitsu_future = executor.submit(kitsu_mapping, str(value))
            data = aio_future.result() or {}
            forward = kitsu_future.result()
    else:
        data = aio_mapping(key, value, hosts) or {}
    ids = data.get('mappings') or {}
    kid = integer(ids.get('kitsuId'), 1) or (value if prefix == 'kitsu' else None)
    if kid is None or (prefix == 'kitsu' and kid != value):
        return None
    if prefix != 'kitsu':
        forward = kitsu_mapping(str(kid))
    row = _unique(r for r in (forward or {}).get('rows', ()) if r[:2] == (kid,local))
    iid = (row[2] if row else None) or imdb_id((data.get('imdb') or {}).get('id'))
    reverse = kitsu_mapping(iid) if iid else None
    reverse_row = _unique(r for r in (reverse or {}).get('rows', ()) if r[:2] == (kid,local))
    if row is None:
        row = reverse_row
    elif reverse_row and row[2:5] != reverse_row[2:5]:
        # Conflicting verified coordinates: use local-only evidence.
        row = (kid, local, None, None, None, row[5])
        reverse = None
    if row and row[2] and imdb_id((data.get('imdb') or {}).get('id')) not in (None, row[2]):
        data = {}
    result = _build(data, kid, local, row, reverse, (forward or {}).get('name'),
                    allow_offset=forward is None and reverse is None, forward=forward)
    trace('ANIME_MAPPING', kitsu_id=kid, local_episode=local,
          aio_available=bool(data), kitsu_forward=forward is not None,
          kitsu_reverse=reverse is not None,
          source=(result or {}).get('source'), imdb=(result or {}).get('imdb'),
          tmdb=(result or {}).get('tmdb'), tvdb=(result or {}).get('tvdb'),
          excluded=(result or {}).get('excluded'))
    if result and result.get('source') == 'aio_offset':
        logger.info('[ANIME_MAPPING] Kitsu unavailable; AIO IMDb fallback kitsu:%s:%s -> %s',
                    kid, local, ':'.join(map(str, result['imdb'])))
    elif not result:
        logger.warning('[ANIME_MAPPING] No usable mapping for kitsu:%s:%s', kid, local)
    return result

def resolve_imdb(iid, season, episode, hosts):
    reverse = kitsu_mapping(iid)
    row = _unique(r for r in (reverse or {}).get('rows', ())
                  if r[2:5] == (iid,season,episode))
    if row is None:
        return None
    kid, local = row[:2]
    data = aio_mapping('kitsuId', kid, hosts) or {}
    # IMDb is the requested axis, not the AIO representative ID.
    if imdb_id((data.get('imdb') or {}).get('id')) not in (None, iid):
        data = {}
    return _build(data, kid, local, row, reverse, requested=(iid,season,episode))
