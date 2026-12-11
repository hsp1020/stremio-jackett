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

def anime_episode_match(raw, seasons, episodes, mapping, release=None, pack=True, spans=None):
    """Return True/False for evidence we can resolve, None for unknown.
    IMDb, TMDB and TVDB coordinates are never mixed as independent sets.
    A bare local number is only accepted with a verified part/title scope."""
    if not mapping:
        return None
    scope = raw if not release else release + ' ' + raw
    spans = explicit_episode_spans(raw) if spans is None else spans
    raw_seasons = {s for s, _, _ in spans if s is not None}
    raw_seasons.update(explicit_seasons(raw))
    ss = raw_seasons or set(seasons or ())
    ee = set(episodes or ())
    primary = mapping.get('primary')
    if not primary or len(primary) != 2:
        return None
    season, episode = primary
    part = mapping.get('part')
    count = mapping.get('part_count') or 99
    parts = _parts(raw, count)
    release_parts = _parts(release, count) if release else set()
    if not parts and len(release_parts) == 1:
        parts = release_parts
    # Treat a part marker as a split only when reverse mapping established
    # the actual ordinal, range and local numbering.
    if part and parts and (part not in parts or (ss and season not in ss)):
        return False
    scoped = bool(part and len(parts) == 1)
    local = mapping.get('local')
    start, end = mapping.get('part_start'), mapping.get('part_end')
    local_title = mapping.get('local_title')
    if (not scoped and part and local_title and
            _contains_title(scope, [local_title]) and
            mapping.get('imdb_title') and
            title_key(local_title) != title_key(mapping['imdb_title'])):
        scoped = True
    if scoped and start is not None and end is not None and local is not None:
        if not spans and not ee:
            return True if pack else None
        # The numeric ranges can overlap. If both interpretations are
        # possible, accept only when both identify the requested episode.
        bounds = [(a, b) for _, a, b in spans] or [(n, n) for n in ee]
        length = end - start + 1
        possible = []
        if all(1 <= a <= b <= length for a, b in bounds):
            possible.append(any(a <= local <= b for a, b in bounds))
        if all(start <= a <= b <= end for a, b in bounds):
            possible.append(any(a <= episode <= b for a, b in bounds))
        return bool(possible and all(possible))

    coords = [(season, episode)]
    # Unknown IMDb mapping: match only the independently established local
    # work title and number, never the parent series' episode coordinate.
    if not mapping.get('imdb') and mapping.get('local_only'):
        if not _contains_title(scope, [mapping.get('local_title')]):
            return False
        coords = [(1, local)]
    # A parent-series title may use different provider numbering. Do not
    # reinterpret a distinct IMDb series' numbered release on that axis.
    alternate = mapping.get('alternate_parent')
    parent = alternate and not _contains_title(scope, [mapping.get('imdb_title')])
    if parent:
        if not _contains_title(scope, mapping.get('parent_titles') or ()):
            return False if spans or ss or ee else None
        coords = [tuple(c) for c in (mapping.get('tmdb'), mapping.get('tvdb')) if c]
        if not coords:
            return False if spans or ss or ee else None
    # Only use other provider axes with explicit provider evidence, except
    # the separately identified parent title above.
    if not alternate:
        for axis in ('tmdb', 'tvdb'):
            if re.search(r'(?i)(?<![A-Za-z0-9])' + axis + r'(?![A-Za-z0-9])', scope):
                c = mapping.get(axis)
                if c:
                    coords = [tuple(c)]
                    break
    if spans:
        for s, a, b in spans:
            if any((s == cs if s is not None else not ss or cs in ss)
                   and a <= ce <= b for cs, ce in coords):
                return True
        if not ss and not raw_seasons and mapping.get('absolute') is not None:
            return any(s is None and a <= mapping['absolute'] <= b for s, a, b in spans)
        return False
    if ss:
        if not ee:
            return (True if pack else None) if any(cs in ss for cs, _ in coords) else False
        return any(cs in ss and ce in ee for cs, ce in coords)
    if ee:
        return any(ce in ee for _, ce in coords) or mapping.get('absolute') in ee
    return None
