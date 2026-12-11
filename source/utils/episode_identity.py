"""Shared release episode evidence, without network calls or RTN reparsing."""
import re
from utils.release_identity import normalize, title_key

# A number cannot be a prefix of a resolution/codec/bit-depth token.
# Version suffixes are part of the release's episode token.
_NUMBER = r'(\d{1,4})(?:v\d+)?(?![A-Za-z0-9])'
_EP = r'(?:EPISODES?|EP|E)[ ._-]*'
_EXPLICIT = re.compile(
    r'(?<![A-Za-z0-9])(?:S(\d{1,2})[ ._-]*)?' + _EP + _NUMBER
    + r'(?:\s*[-~–—]\s*(?:' + _EP + r')?' + _NUMBER + r')?'
    + r'((?:\s*,\s*(?:' + _EP + r')?\d{1,4}(?:v\d+)?(?![A-Za-z0-9]))*)',
    re.I,
)
_LIST = re.compile(_NUMBER, re.I)
_SEASON = re.compile(r'(?i)(?<![A-Za-z0-9])(?:S(?:EASON)?[ ._-]*)(\d{1,2})(?!\d)')
_PART = re.compile(
    r'(?i)(?<![A-Za-z0-9])(?:S\d{1,2}[ ._-]*)?'
    r'(?:part(?:ie)?|cour|pt|p)[ ._-]*(\d{1,2})(?![A-Za-z0-9])'
    r'(?:(?:\s*[-~+]\s*(?:part(?:ie)?|cour|pt|p)[ ._-]*|[-~+])(\d{1,2})(?![A-Za-z0-9]))?'
)

_SEASON_RANGE = re.compile(r'(?i)(?<![A-Za-z0-9])S(\d{1,2})\s*([-~–—+])\s*S?(\d{1,2})(?![A-Za-z0-9])')

def explicit_seasons(raw):
    raw = normalize(raw)
    values = {int(m[1]) for m in _SEASON.finditer(raw)}
    for m in _SEASON_RANGE.finditer(raw):
        first, last = int(m[1]), int(m[3])
        if 0 <= first <= last <= 99:
            values.update((first, last) if m[2] == '+' else range(first, last+1))
    return values

def explicit_episode_spans(raw):
    """(season or None, first, last); keep ranges compact and scoped."""
    spans = []
    for m in _EXPLICIT.finditer(normalize(raw)):
        season, first, last, tail = m.groups()
        season = int(season) if season is not None else None
        first = int(first)
        last = int(last) if last is not None else first
        if first > 0 and first <= last:
            spans.append((season, first, last))
        elif first > 0:
            spans.append((season, first, first))
        for n in _LIST.findall(tail):
            n = int(n)
            if n > 0:
                spans.append((season, n, n))
    return spans

def episode_evidence(raw, parsed_episodes, targets, spans=None):
    """Explicit E tokens outrank a parser's invented range. Keep bare/other
    formats on the existing RTN path. No expansion of long English ranges."""
    spans = explicit_episode_spans(raw) if spans is None else spans
    if not spans:
        return set(parsed_episodes or ())
    values = {n for _, a, b in spans for n in (a, b)}
    values.update(n for n in targets if n is not None
                  and any(a <= n <= b for _, a, b in spans))
    return values

def _parts(raw, count=99):
    parts = set()
    for m in _PART.finditer(normalize(raw)):
        first = int(m[1])
        last = int(m[2] or m[1])
        if 1 <= first <= last <= count:
            parts.update(range(first, last+1))
        elif 1 <= first <= 99:
            parts.add(first)
    return parts

def _contains_title(raw, titles):
    key = title_key(raw)
    return any(t and title_key(t) and title_key(t) in key for t in titles)

def anime_title_role(title, mapping, release=False):
    """Classify names by their work identity, not the requested season number."""
    if mapping.get('local_only'):
        return 'local'
    key = title_key(title)
    def matches(value):
        k = title_key(value) if value else ''
        return bool(k and (k in key if release else k == key))
    local = mapping.get('local_title')
    main = mapping.get('imdb_title')
    if (mapping.get('local_scoped') or mapping.get('part') or mapping.get('alternate_parent')) and matches(local) and (
            not main or title_key(local) != title_key(main)):
        return 'local'
    if mapping.get('alternate_parent'):
        if matches(main):
            return 'main'
        if any(matches(t) for t in mapping.get('parent_titles') or ()):
            return 'parent'
        return 'unknown' if release else 'main'
    return 'main'


def anime_local_s01(title, mapping, role=None):
    """S01 is a work-local axis, not a replacement for an explicit season."""
    role = role or anime_title_role(title, mapping)
    if explicit_seasons(title):
        return False
    if role == 'local':
        return True
    if role != 'main' or not mapping.get('local_continuous'):
        return False
    end = mapping.get('local_first_end')
    return end is not None and mapping.get('local', 0) > end


def anime_episode_match(raw, seasons, episodes, mapping, release=None, pack=True, spans=None):
    """Shared search/filter/file-selection coordinates; TMDB is not an anime axis."""
    if not mapping:
        return None
    scope = raw if not release else raw + ' ' + release
    spans = explicit_episode_spans(raw) if spans is None else spans
    raw_seasons = {s for s, _, _ in spans if s is not None}
    raw_seasons.update(explicit_seasons(raw))
    ss = raw_seasons or set(seasons or ())
    own_seasons = bool(ss)
    if not ss and release and not pack:
        inherited = explicit_seasons(release)
        if len(inherited) == 1:
            ss = inherited
    ee = set(episodes or ())
    bounds = [(a,b) for _,a,b in spans] or [(n,n) for n in ee]
    primary = mapping.get('primary')
    if not primary or len(primary) != 2:
        return None
    season, episode = primary
    local = mapping.get('local')
    absolute = mapping.get('absolute')
    role = anime_title_role(scope, mapping, release=True)
    part = mapping.get('part')
    parts = _parts(raw, mapping.get('part_count') or 99)
    if not parts and release:
        parts = _parts(release, mapping.get('part_count') or 99)
    # An actual local title may contain a season number; a bare Part marker
    # alone must not override a conflicting explicit season.
    if part and parts and (part not in parts or (ss and season not in ss
            and not (role == 'local' and ss == {1} and anime_local_s01(
                mapping.get('local_title') or '', mapping, role)))):
        return False
    if part and len(parts) == 1 and role == 'main':
        # Part 2 exists in several seasons; an unqualified marker is not
        # sufficient for a later-season local episode.
        if season != 1 and season not in ss:
            return False if bounds or ss else None
        role = 'local'

    def hits(value):
        return value is not None and any(a <= value <= b for a,b in bounds)

    if mapping.get('local_only'):
        if not _contains_title(scope, [mapping.get('local_title')]):
            return False
        if not bounds:
            return True if pack else None
        title_seasons = explicit_seasons(mapping.get('local_title') or '')
        return (not ss or ss == {1} or ss == title_seasons) and hits(local)

    if role == 'unknown':
        # A file may have only an episode number; release title supplies scope.
        return False if bounds or ss else None
    if role == 'parent':
        tvdb = mapping.get('tvdb')
        if not tvdb:
            return False if bounds or ss else None
        s,e = tvdb
        if not ss or s not in ss:
            return False
        return hits(e) if bounds else (True if pack else None)

    if role == 'local':
        title = mapping.get('local_title') or ''
        title_seasons = explicit_seasons(title)
        local_s01 = anime_local_s01(title, mapping, role)
        if ss and ss != {season} and not (local_s01 and ss == {1}):
            return False
        if not bounds:
            return True if pack else None
        if ss == {1} and season != 1 and local_s01:
            return hits(local)
        start, end = mapping.get('part_start'), mapping.get('part_end')
        if start is not None and end is not None:
            # Preserve overlapping local/combined range ambiguity checks.
            possible = []
            if all(1 <= a <= b <= end-start+1 for a,b in bounds):
                possible.append(hits(local))
            if all(start <= a <= b <= end for a,b in bounds):
                possible.append(hits(episode))
            if not ss and not possible and hits(absolute):
                return True
            # Season text in the actual title is scope, not an additional
            # numbering axis. Absolute numbering may still be used there.
            if not possible and ((title_seasons and ss == title_seasons)
                    or (not own_seasons and ss == {season})) and hits(absolute):
                return True
            return bool(possible and all(possible))
        return hits(local) or hits(episode) or ((not ss or not own_seasons) and hits(absolute))

    coords = [(season, episode)]
    tvdb = mapping.get('tvdb')
    if (not mapping.get('alternate_parent') and tvdb
            and (re.search(r'(?i)(?<![A-Za-z0-9])tvdb(?![A-Za-z0-9])', scope)
                 or (tvdb[0] != season and tvdb[0] in ss))):
        coords = [tuple(tvdb)]
    if coords == [(season, episode)] and anime_local_s01(mapping.get('imdb_title') or '', mapping, role):
        coords.append((1,local))

    if not own_seasons and ss == {season} and hits(absolute):
        return True
    if spans:
        for s,a,b in spans:
            if s is not None or ss:
                if any((s == cs if s is not None else cs in ss) and a <= ce <= b
                       for cs,ce in coords):
                    return True
            else:
                # Seasonless numbers are absolute/work-local, not an arbitrary
                # IMDb season's episode number.
                target = absolute if absolute is not None else (
                    local if mapping.get('local_continuous') else episode if season == 1 else None)
                if target is not None and a <= target <= b:
                    return True
        return False
    if ss:
        if not bounds:
            # A bare S01 pack is not evidence of a complete long-running work.
            if season in ss or (tvdb and tvdb[0] in ss and tuple(tvdb) in coords):
                return True if pack else None
            if ss == {1} and anime_local_s01(mapping.get('imdb_title') or '', mapping, role):
                # Defer until the parser can inspect non-E episode formats.
                # S01 alone is not a valid IMDb season pack for this request.
                return None if pack else False
            return False
        return any(cs in ss and hits(ce) for cs,ce in coords)
    if bounds:
        target = absolute if absolute is not None else (
            local if mapping.get('local_continuous') else episode if season == 1 else None)
        # Old serialized playback mappings may not include a local field.
        return hits(target if target is not None else episode if season == 1 else None)
    return None
