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
    legacy = config.get("prowlarr") is None
    if legacy:
        if config.get("jackett") is not None:
            config["prowlarr"] = bool(config["jackett"])
        elif config.get("jackettApiKey"):
            # Omitted toggle from a stale configuration form: validate the
            # legacy credential below before restoring access.
            config["prowlarr"] = True
        elif config.get("prowlarrHost") and config.get("prowlarrApiKey"):
            config["prowlarr"] = True
            legacy = False
        else:
            config["prowlarr"] = False
            if os.getenv("IS_COMMUNITY_VERSION") != "true" and (not config.get("cache") or not config["languages"]):
                config["prowlarr_migration_failed"] = True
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
