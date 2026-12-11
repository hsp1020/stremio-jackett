from utils.filter.base_filter import BaseFilter
from utils.logger import setup_logger
from utils.diagnostics import trace

logger = setup_logger(__name__)

class ResultsPerQualityFilter(BaseFilter):
    def __init__(self, config):
        super().__init__(config)

    def filter(self, data):
        filtered_items = []
        resolution_count = {}
        for item in data:
            if item.parsed_data.resolution not in resolution_count:
                resolution_count[item.parsed_data.resolution] = 1
                filtered_items.append(item)
            else:
                if resolution_count[item.parsed_data.resolution] < int(self.config['resultsPerQuality']):
                    resolution_count[item.parsed_data.resolution] += 1
                    filtered_items.append(item)
                else:
                    trace("REJECT_LIMIT", item, reason="PER_RESOLUTION", resolution=item.parsed_data.resolution,
                          limit=self.config["resultsPerQuality"], kept=resolution_count[item.parsed_data.resolution])
        return filtered_items

    def can_filter(self):
        return self.config['resultsPerQuality'] is not None and int(self.config['resultsPerQuality']) > 0
