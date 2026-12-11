"""Request-local release identity checks, independent of search query generation."""
import re
import unicodedata
from datetime import date

_YEAR = re.compile(r'(?<![A-Za-z0-9])((?:18|19|20)\d{2})(?![A-Za-z0-9])')
_YEAR_UNIT = re.compile(r'\s*[년年]')
_GROUP = re.compile(r'\[([^\[\]]+)\]|\(([^()]+)\)|\{([^{}]+)\}|【([^】]+)】|《([^》]+)》')
_RELEASE = re.compile(
    r'(?i)(?<![A-Za-z0-9])(?:S\d{1,2}(?:[ ._-]*E\d{1,3})?|E(?:P)?\d{1,3}'
    r'|\d{3,4}p|4k|8k|WEB[ ._-]?(?:DL|RIP)|HDTV|Blu[ ._-]?Ray|BDRip|BRRip'
    r'|DVD(?:Rip)?|REMUX|[xh][ ._-]?26[45]|HEVC|AVC|AV1)(?![A-Za-z0-9])')
_EXT = re.compile(r'(?i)\.(?:mkv|mp4|avi|rmvb|wmv|mov|ts|tp|m4v|flv|webm|mpg|mpeg)$')
_BARE = re.compile(r'(?:\s+|[._-])(\d{2,3})\s*$')
_DASH_EP = re.compile(r'\s*[-–—]\s*(\d{1,3})\s*$')
_KO_EP = re.compile(r'(?<!\d)\d{1,3}\s*(?:회|화|부)(?!작)')
_CONTENT = re.compile(r'(?i)(?<![A-Za-z0-9])(?:O[ ._-]*S[ ._-]*T|soundtrack)(?![A-Za-z0-9])')
_COMPLETE = re.compile(r'(?i)(?:[\s._-]+(?:complete|batch|pack)|完|완)$')
_WEB = re.compile(r'(?i)^\s*www\.[\w.-]+\.[a-z]{2,}\s*')
_NUMBERED = re.compile(r'(\d+)\s*$')
_SEASON_SUFFIX = re.compile(
    r'(?:season|시즌|シーズン)?([0-9]{1,2})'
    r'|第([0-9]{1,2}|[一二三四五六七八九十]{1,3})季'
)
_DATE_TOKEN = re.compile(
    r'(?<![A-Za-z0-9])(?:(?P<year>(?:19|20)\d{2})[._-]?'
    r'(?P<month>0[1-9]|1[0-2])[._-]?(?P<day>0[1-9]|[12]\d|3[01])'
    r'|(?P<yy>\d{2})(?P<mm>0[1-9]|1[0-2])(?P<dd>0[1-9]|[12]\d|3[01]))'
    r'(?![A-Za-z0-9])'
)



# Do not infer a whole season from an explicitly scoped extra or dated release.
_UNSCOPED_EXTRA = re.compile(
    r'(?i)(?<![A-Za-z0-9])(?:specials?|extras?|bonus|ova|oad|ona|trailer|teaser|'
    r'preview|recap|highlights?|interview|behind[ ._-]*the[ ._-]*scenes|'
    r'clips?|sample|ncop|nced|(?:part|vol(?:ume)?|disc|disk|cd)[ ._-]*\d+)'
    r'(?![A-Za-z0-9])|특별편|특집|스페셜|스폐셜|예고편|하이라이트|메이킹|'
    r'인터뷰|비하인드|번외|외전|特别篇|特別篇|番外|花絮|预告|預告|特典|総集編|特別編'
)
_UNSCOPED_DATE = re.compile(
    r'(?<!\d)(?:(?:19|20)\d{2}[ ._-]?(?:0[1-9]|1[0-2])[ ._-]?(?:0[1-9]|[12]\d|3[01])'
    r'|\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))(?!\d)'
)
_UNSCOPED_EPISODE = re.compile(
    r'[\[(]\s*\d{1,3}(?:v\d+)?\s*[\])]|'
    r'第\s*\d{1,4}\s*(?:集|话|話)|'
    r'(?i:episode|ep|시즌|에피소드)\s*[ ._-]*\d+'
)


def normalize(value):
    return unicodedata.normalize('NFKC', value)


def title_key(value):
    return re.sub(r'[\W_]+', '', normalize(value).casefold())


def _title_pattern(title):
    chars = [re.escape(c) for c in normalize(title) if c.isalnum()]
    return re.compile(r'(?<![A-Za-z0-9])' + r'[\W_]*'.join(chars) + r'(?![A-Za-z0-9])', re.I)


class ReleaseIdentity:
    def __init__(self, titles, aliases=(), year=None, regular_count=None, season_dates=()):
        self.titles = tuple(dict.fromkeys(t for t in (*titles, *aliases) if t and title_key(t)))
        self.keys = {title_key(t) for t in self.titles}
        self.primary_keys = {title_key(t) for t in titles if t and title_key(t)}
        self.year_patterns = tuple(_title_pattern(t) for t in self.titles if _YEAR.search(normalize(t)))
        self.year = year
        self.regular_count = regular_count
        self.allow_content = any(_CONTENT.search(t) for t in self.titles)
        self.numbered = {}
        for title in self.titles:
            m = _NUMBERED.search(normalize(title))
            if m and title_key(title[:m.start()]):
                self.numbered.setdefault(int(m.group(1)), []).append(
                    (title_key(title), title_key(title[:m.start()])))
        self._inspected = {}
        self._years = {}
        self._title_seasons = {}
        self._season_bases = None
        self._date_seasons = {}
        self._season_dates = ()
        self._date_title_patterns = ()
        if isinstance(regular_count, int) and regular_count >= 2 and season_dates:
            try:
                source = season_dates.items() if isinstance(season_dates, dict) else season_dates
                dates = sorted((n, date.fromisoformat(d)) for n, d in source)
                if ([n for n, _ in dates] == list(range(1, regular_count + 1))
                        and all(a[1] < b[1] for a, b in zip(dates, dates[1:]))):
                    self._season_dates = tuple(dates)
                    self._date_title_patterns = tuple(
                        _title_pattern(t) for t in self.titles if _DATE_TOKEN.search(normalize(t)))
            except (TypeError, ValueError):
                pass

    def is_nonvideo(self, raw):
        # A video/season pack can contain a soundtrack as an extra.
        return (not self.allow_content and bool(_CONTENT.search(raw))
                and not _RELEASE.search(raw) and not _EXT.search(raw))

    def years(self, raw):
        raw = normalize(raw)
        if raw in self._years:
            return self._years[raw]
        matches = list(_YEAR.finditer(raw))
        if matches and self.year_patterns:
            protected = [m.span() for pattern in self.year_patterns for m in pattern.finditer(raw)]
            matches = [m for m in matches if not any(
                start <= m.start() and m.end() <= end for start, end in protected)]
        self._years[raw] = matches
        return matches

    def year_mismatch(self, raw):
        if not self.year:
            return False
        raw = normalize(raw)
        matches = self.years(raw)
        if not matches:
            return False
        ranges = [(int(a.group(1)), int(b.group(1))) for a, b in zip(matches, matches[1:])
                  if re.fullmatch(r'\s*[-~–—]\s*', raw[a.end():b.start()])]
        if ranges:
            return not any(a <= self.year <= b for a, b in ranges)
        years = [int(m.group(1)) for m in matches]
        return abs(self.year - years[0]) > 1 if len(years) == 1 else self.year not in years

    def inspect(self, raw):
        """Normalize once per distinct release; retain title digits and bracket identities."""
        if raw in self._inspected:
            return self._inspected[raw]
        value = normalize(raw)
        bracket_keys = set()
        for m in reversed(self.years(value)):
            end = m.end()
            unit = _YEAR_UNIT.match(value, end)
            if unit:
                end = unit.end()
            value = value[:m.start()] + ' ' + value[end:]

        # A known title may itself contain parentheses or a release-like token.
        if title_key(value) in self.keys:
            result = (title_key(value), False, None, None)
        else:
            def remove_group(match):
                content = next(g for g in match.groups() if g is not None)
                k = title_key(content)
                if k in self.keys:
                    bracket_keys.add(k)
                return ' '

            value = _WEB.sub('', _GROUP.sub(remove_group, value)).strip()
            ext = _EXT.search(value)
            value = _EXT.sub('', value).strip()
            bare = None
            # Only interpret an unlabelled number as an episode when the
            # remaining prefix is a known title and the full title is not.
            if ext and title_key(value) not in self.keys:
                match = _BARE.search(value)
                if match and title_key(value[:match.start()]) in self.keys:
                    bare = int(match.group(1))
                    value = value[:match.start()]
            value = _KO_EP.sub(' ', value)
            if title_key(value) not in self.keys:
                marker = _RELEASE.search(value)
                if marker:
                    value = value[:marker.start()]
            value = _COMPLETE.sub('', value.strip())
            dash = _DASH_EP.search(value)
            dash_episode = None
            if dash and title_key(value) not in self.keys and title_key(value[:dash.start()]) in self.keys:
                dash_episode = (int(dash.group(1)), title_key(value[:dash.start()]))
            result = (title_key(value), bool(bracket_keys), bare, dash_episode)
        self._inspected[raw] = result
        return result

    def bare_episode(self, raw):
        return self.inspect(raw)[2]

    def core(self, raw, parsed=None):
        core, bracket, _, dash = self.inspect(raw)
        if dash and parsed is not None and dash[0] in (parsed.episodes or []):
            core = dash[1]
        return core, bracket

    def matches_exact(self, core, bracket):
        if core in self.keys or (not core and bracket):
            return True
        return any(core.startswith(k) and core[len(k):] in self.keys for k in self.keys)

    def title_season(self, raw, parsed, chinese_number):
        """Infer a season from an exact known title plus an ordinal, not a fuzzy match.

        Exact primary titles remain protected; comparison aliases must not
        bypass the season check merely because they include a season suffix.
        A negative value denotes conflicting title ordinals.
        """
        if not isinstance(self.regular_count, int) or self.regular_count < 2:
            return None
        core, _ = self.core(raw, parsed)
        if core in self._title_seasons:
            return self._title_seasons[core]
        found = set()

        def suffix_number(suffix):
            match = _SEASON_SUFFIX.fullmatch(suffix)
            if not match:
                return None
            token = match.group(1) or match.group(2)
            return int(token) if token.isdigit() else chinese_number(token)

        if (core and core not in self.primary_keys
                and not any(core.startswith(k) and core[len(k):] in self.primary_keys
                            for k in self.primary_keys)):
            # Do not interpret a second suffix on an already numbered alias
            # as a new season (e.g. Base 23 via the alias Base 2).
            if self._season_bases is None:
                self._season_bases = self.primary_keys | {
                    k for k in self.keys if not any(
                        k.startswith(p) and suffix_number(k[len(p):]) is not None
                        for p in self.primary_keys if k != p)
                }
            bases = self._season_bases
            variants = {core}
            for other in self.keys:
                if core.startswith(other) and len(core) > len(other):
                    variants.add(core[len(other):])
                if core.endswith(other) and len(core) > len(other):
                    variants.add(core[:-len(other)])
            # Match complete title components, with or without a second
            # translated title in either order.
            for value in variants:
                for base in bases:
                    if value.startswith(base):
                        number = suffix_number(value[len(base):])
                        if number is not None:
                            found.add(number)
        result = next(iter(found)) if len(found) == 1 else (-1 if found else None)
        self._title_seasons[core] = result
        return result

    def date_season(self, raw):
        """Secondary evidence only, for unscoped local episode candidates."""
        if not self._season_dates:
            return None
        if raw in self._date_seasons:
            return self._date_seasons[raw]
        value = normalize(raw)
        protected = [m.span() for p in self._date_title_patterns for m in p.finditer(value)]
        matches = [m for m in _DATE_TOKEN.finditer(value) if not any(
            a <= m.start() and m.end() <= b for a, b in protected)]
        result = None
        if matches:
            dates = set()
            for m in matches:
                try:
                    if m.group('year'):
                        dates.add(date(int(m.group('year')), int(m.group('month')), int(m.group('day'))))
                    else:
                        dates.add(date(2000 + int(m.group('yy')), int(m.group('mm')), int(m.group('dd'))))
                except ValueError:
                    # An invalid or ambiguous date must not trigger year fallback.
                    dates.clear()
                    break
            if len(dates) == 1:
                aired = next(iter(dates))
                if not any((aired - start).days == -1 for _, start in self._season_dates[1:]):
                    result = next((n for n, start in reversed(self._season_dates)
                                   if aired >= start), None)
        else:
            years = {int(m.group(1)) for m in self.years(raw)}
            if len(years) == 1:
                year = next(iter(years))
                # A bare year cannot distinguish seasons beginning in that year.
                if sum(start.year == year for _, start in self._season_dates) <= 1:
                    candidates = []
                    for i, (n, start) in enumerate(self._season_dates):
                        if i + 1 < len(self._season_dates):
                            if start.year <= year < self._season_dates[i + 1][1].year:
                                candidates.append(n)
                        elif year == start.year:
                            candidates.append(n)
                    if len(candidates) == 1:
                        result = candidates[0]
        self._date_seasons[raw] = result
        return result

    def is_unnumbered_season_candidate(self, raw, parsed=None):
        # Extend only the old no-season/no-episode fallback.
        if self.regular_count != 1:
            return False
        core, bracket = self.core(raw, parsed)
        if not self.matches_exact(core, bracket):
            return False
        value = normalize(raw).strip()
        if title_key(value) in self.keys:
            return True
        return not (_EXT.search(value) or _CONTENT.search(value)
                    or _UNSCOPED_EXTRA.search(value) or _UNSCOPED_DATE.search(value)
                    or _UNSCOPED_EPISODE.search(value))

    def contradicts_title(self, core):
        # Preserve the established fuzzy fallback for unstructured releases.
        # A known full title followed by another title/ordinal is not a match.
        if not core:
            return False
        return any((core.startswith(k) and core != k)
                   or (k.startswith(core) and k != core and k[len(core):].isdigit())
                   for k in self.primary_keys if len(k) >= 2)

    def season_override(self, raw, seasons, requested):
        if self.regular_count != 1 or requested != 1 or len(seasons) != 1:
            return False
        release_season = next(iter(seasons))
        if release_season <= 1 or not self.numbered.get(release_season) or not self.year:
            return False
        if self.year not in {int(m.group(1)) for m in self.years(raw)}:
            return False
        core, _ = self.core(raw)
        pairs = self.numbered[release_season]
        return any(core == numbered for numbered, _ in pairs) or any(
            core == numbered + base or core == base + numbered
            for numbered, _ in pairs for _, base in pairs)
