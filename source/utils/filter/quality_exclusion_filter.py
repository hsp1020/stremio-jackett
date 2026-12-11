from utils.filter.base_filter import BaseFilter
from utils.logger import setup_logger
from utils.diagnostics import trace

logger = setup_logger(__name__)


class QualityExclusionFilter(BaseFilter):
    def __init__(self, config):
        super().__init__(config)

    RIPS = ["HDRIP", "BRRIP", "BDRIP", "WEBRIP", "TVRIP", "VODRIP", "HDRIP"]
    CAMS = ["CAM", "TS", "TC", "R5", "DVDSCR", "HDTV", "PDTV", "DSR", "WORKPRINT", "VHSRIP", "HDCAM"]

    def filter(self, data):
        filtered_items = []
        excluded_qualities = [quality.upper() for quality in self.config['exclusion']]
        rips = "RIPS" in excluded_qualities
        cams = "CAM" in excluded_qualities

        for stream in data:
            if stream.parsed_data.quality:
                if stream.parsed_data.quality.upper() in excluded_qualities:
                    trace("REJECT_QUALITY", stream, quality=stream.parsed_data.quality, reason="EXPLICIT")
                    continue
                if rips and stream.parsed_data.quality.upper() in self.RIPS:
                    trace("REJECT_QUALITY", stream, quality=stream.parsed_data.quality, reason="RIPS")
                    continue
                if cams and stream.parsed_data.quality.upper() in self.CAMS:
                    trace("REJECT_QUALITY", stream, quality=stream.parsed_data.quality, reason="CAM")
                    continue
                filtered_items.append(stream)
            else:
                if "UNKNOWN" not in excluded_qualities:
                    filtered_items.append(stream)
                else:
                    trace("REJECT_QUALITY", stream, reason="UNKNOWN")
        return filtered_items

    def can_filter(self):
        return self.config['exclusion'] is not None and len(self.config['exclusion']) > 0
