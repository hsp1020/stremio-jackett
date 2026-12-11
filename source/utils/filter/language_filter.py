from utils.filter.base_filter import BaseFilter
from utils.logger import setup_logger
from utils.diagnostics import trace

logger = setup_logger(__name__)


class LanguageFilter(BaseFilter):
    def __init__(self, config):
        super().__init__(config)

    def filter(self, data):

        if self.config.get('getAllLanguages', False):
            logger.info(f"Skipping language filtering because of 'getAllLanguages' setting.")
            return data

        filtered_data = []
        for torrent in data:
            if len(torrent.languages) == 0:
                trace("REJECT_LANGUAGE", torrent, detected=torrent.languages, allowed=self.config["languages"], reason="EMPTY")
                continue

            if (
                any(language in self.config['languages'] for language in torrent.languages)
                or "multi" in torrent.languages
                or ("unknown" in torrent.languages and "en" in self.config['languages'])
            ):
                filtered_data.append(torrent)
            else:
                trace("REJECT_LANGUAGE", torrent, detected=torrent.languages, allowed=self.config["languages"])
        return filtered_data

    def can_filter(self):
        return self.config['languages'] is not None
