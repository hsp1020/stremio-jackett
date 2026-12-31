import json
import os
import hmac

from utils.string_encoding import decodeb64


def parse_config(b64config):
    config = json.loads(decodeb64(b64config))

    # For backwards compatibility
    if "languages" not in config:
        config["languages"] = [config["language"]]

    # Existing manifests retain their URL. Translate only this VPS's valid
    # legacy credential; never accept an arbitrary old key for managed access.
    legacy = "prowlarr" not in config
    if legacy:
        config["prowlarr"] = bool(config.get("jackett", False))
    supplied_key = config.get("jackettApiKey") if legacy else config.get("legacyJackettApiKey")
    if config["prowlarr"] and (legacy or supplied_key is not None):
        expected_key = os.getenv("LEGACY_JACKETT_API_KEY", "")
        host = os.getenv("MANAGED_PROWLARR_HOST")
        key = os.getenv("MANAGED_PROWLARR_API_KEY")
        if expected_key and host and key and isinstance(supplied_key, str) and hmac.compare_digest(expected_key, supplied_key):
            config["prowlarrHost"] = host
            config["prowlarrApiKey"] = key
        else:
            config["prowlarr_migration_failed"] = True
            config["prowlarr"] = False
    return config
