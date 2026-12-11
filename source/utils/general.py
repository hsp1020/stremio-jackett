import re
from RTN import parse
from utils.episode_identity import anime_episode_match, episode_evidence, explicit_seasons

from utils.logger import setup_logger

logger = setup_logger(__name__)

video_formats = {".mkv", ".mp4", ".avi", ".mov", ".flv", ".wmv", ".webm", ".mpg", ".mpeg", ".m4v", ".3gp", ".3g2",
                 ".ogv",
                 ".ogg", ".drc", ".gif", ".gifv", ".mng", ".avi", ".mov", ".qt", ".wmv", ".yuv", ".rm", ".rmvb", ".asf",
                 ".amv", ".m4p", ".m4v", ".mpg", ".mp2", ".mpeg", ".mpe", ".mpv", ".mpg", ".mpeg", ".m2v", ".m4v",
                 ".svi", ".3gp", ".3g2", ".mxf", ".roq", ".nsv", ".flv", ".f4v", ".f4p", ".f4a", ".f4b"}

def season_episode_in_filename(filename, season, episode, mapping=None, release=None):
    if not is_video_file(filename):
        return False
    basename = filename.replace('\\', '/').rsplit('/', 1)[-1]
    parsed = parse(basename if mapping else filename)
    s = int(str(season).replace("S", ""))
    e = int(str(episode).replace("E", ""))
    targets = (e, (mapping or {}).get('local'), (mapping or {}).get('absolute'),
               ((mapping or {}).get('tvdb') or (None, None))[1])
    episodes = episode_evidence(basename, parsed.episodes, targets)
    seasons = explicit_seasons(basename) or set(parsed.seasons or ())
    if mapping:
        if not episodes:
            bare = re.fullmatch(r'(\d{1,4})(?:v\d+)?\.[A-Za-z0-9]+', basename, re.I)
            if bare:
                episodes = {int(bare[1])}
        scope = ' '.join(v for v in (release, filename.replace('\\', '/').rsplit('/', 1)[0]
                                     if '/' in filename.replace('\\', '/') else None) if v)
        decision = anime_episode_match(basename, seasons, episodes, mapping, scope, pack=False)
        return decision is True
    return s in seasons and e in episodes

def get_info_hash_from_magnet(magnet: str):
    exact_topic_index = magnet.find("xt=")
    if exact_topic_index == -1:
        logger.debug(f"No exact topic in magnet {magnet}")
        return None

    exact_topic_substring = magnet[exact_topic_index:]
    end_of_exact_topic = exact_topic_substring.find("&")
    if end_of_exact_topic != -1:
        exact_topic_substring = exact_topic_substring[:end_of_exact_topic]

    info_hash = exact_topic_substring[exact_topic_substring.rfind(":") + 1:]

    return info_hash.lower()

def is_video_file(filename):
    extension_idx = filename.rfind(".")
    if extension_idx == -1:
        return False

    return filename[extension_idx:].lower() in video_formats
