import asyncio
import logging
import os
import re
import shutil
import time
import zipfile

import requests
import starlette.status as status
from aiocron import crontab
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from debrid.get_debrid_service import get_debrid_service
from prowlarr.prowlarr_result import ProwlarrResult
from prowlarr.prowlarr_service import ProwlarrService
from metdata.cinemeta import Cinemeta
from metdata.tmdb import TMDB
from torrent.torrent_service import TorrentService
from torrent.torrent_smart_container import TorrentSmartContainer
from utils.cache import search_cache
from utils.filter_results import (
    filter_items,
    start_rtn_prewarm,
    shutdown_rtn_prewarm,
    sort_items,
)
from utils.filter.results_per_quality_filter import ResultsPerQualityFilter
from utils.logger import setup_logger
from utils.diagnostics import diagnostic_request, current_diagnostics, trace
from utils.parse_config import parse_config
from utils.stremio_parser import parse_to_stremio_streams
from utils.string_encoding import decodeb64

print("[main.py] Loading environment variables...")
load_dotenv()

root_path = os.environ.get("ROOT_PATH", None)
if root_path and not root_path.startswith("/"):
    root_path = "/" + root_path

app = FastAPI(root_path=root_path)

VERSION = "4.3.0"
isDev = os.getenv("NODE_ENV") == "development"
COMMUNITY_VERSION = True if os.getenv("IS_COMMUNITY_VERSION") == "true" else False
SPONSOR_MESSAGE = os.getenv("SPONSOR_MESSAGE")
ADDON_ID = os.getenv("ADDON_ID") if os.getenv("ADDON_ID") is not None else "community.aymene69.jackett"

class LogFilterMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            request = Request(scope, receive)
            path = request.url.path

            safe_path = re.sub(r"^/[^/]+(?=/(?:configure|stream/|manifest\.json))", "/<CONFIG>", path)
            safe_path = re.sub(r"^/playback/[^/]+/[^/]+", "/playback/<CONFIG>/<QUERY>", safe_path)
            logger.info(f"{request.method} - {safe_path}")
        return await self.app(scope, receive, send)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if not isDev:
    app.add_middleware(LogFilterMiddleware)

templates = Jinja2Templates(directory="templates")

logger = setup_logger(__name__)

@app.get("/")
async def root():
    return RedirectResponse(url="/configure")

@app.get("/configure")
@app.get("/{config}/configure")
async def configure(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"isCommunityVersion": COMMUNITY_VERSION, "sponsorMessage": SPONSOR_MESSAGE, "version": VERSION},
        headers={"Cache-Control": "no-store"}
    )

@app.get("/static/{file_path:path}")
async def function(file_path: str):
    response = FileResponse(f"templates/{file_path}", headers={"Cache-Control": "no-store"} if file_path == "config.js" else None)
    return response

@app.get("/manifest.json")
@app.get("/{params}/manifest.json")
async def get_manifest():
    return {
        "id": ADDON_ID,
        "icon": "https://raw.githubusercontent.com/Prowlarr/Prowlarr/master/Logo/256.png",
        "version": VERSION,
        "catalogs": [],
        "resources": ["stream"],
        "types": ["movie", "series"],
        "name": "Prowlarr" + (" Community" if COMMUNITY_VERSION else "") + (" (Dev)" if isDev else ""),
        "description": "Elevate your Stremio experience with seamless access to Prowlarr torrent links, effortlessly "
                       "fetching torrents for your selected movies within the Stremio interface.",
        "behaviorHints": {
            "configurable": True,

        }
    }

formatter = logging.Formatter('[%(asctime)s] p%(process)s {%(pathname)s:%(lineno)d} %(levelname)s - %(message)s',
                              '%m-%d %H:%M:%S')

logger.info("Started Prowlarr Addon")

# Limit the number of simultaneous heavy searches without consuming
# threadpool workers while other requests are queued. Playback stays free.
_search_slots = asyncio.Semaphore(3)

@app.get("/{config}/stream/{stream_type}/{stream_id}")
async def get_results(config: str, stream_type: str, stream_id: str, request: Request):
    async with _search_slots:
        return await run_in_threadpool(
            _get_results_sync, config, stream_type, stream_id, request
        )


def _get_results_sync(config: str, stream_type: str, stream_id: str, request: Request):
    with diagnostic_request(stream_type, stream_id):
        return _get_results_impl(config, stream_type, stream_id, request)


def _get_results_impl(config: str, stream_type: str, stream_id: str, request: Request):
    diag = current_diagnostics()
    logger.info(f"==== NEW REQUEST ARRIVED: {stream_type} | ID: {stream_id} ====")
    prowlarr_service = None
    start = time.time()
    stream_id = stream_id.replace(".json", "")

    config = parse_config(config)
    if config.get("prowlarr_migration_failed"):
        return {"streams": [{"url": "#", "title": "Configure Prowlarr to update this installation"}]}
    logger.info(stream_type + " request")

    if config['metadataProvider'] == "tmdb" and config['tmdbApi']:
        metadata_provider = TMDB(config)
        if not COMMUNITY_VERSION and config['prowlarr']:
            logger.info(f"Getting indexers' languages from Prowlarr for setting up TMDB")

            perf_indexers_start = time.perf_counter()

            prowlarr_service = ProwlarrService(config)
            metadata_provider.indexers = prowlarr_service.get_indexers()

            logger.info(
                f"[PERF] Prowlarr indexer setup: "
                f"{time.perf_counter() - perf_indexers_start:.3f}s"
            )
    else:
        metadata_provider = Cinemeta(config)

    logger.info(f"Getting media from {config['metadataProvider']}")

    perf_metadata_start = time.perf_counter()

    media = metadata_provider.get_metadata(stream_id, stream_type)
    if media is None:
        trace("METADATA_UNAVAILABLE")
        logger.warning("Metadata unavailable for %s %s", stream_type, stream_id)
        return {"streams": []}

    logger.info(
        f"[PERF] Metadata provider get_metadata: "
        f"{time.perf_counter() - perf_metadata_start:.3f}s"
    )

    logger.info("Got media and properties: " + str(media.titles))
    if diag is not None:
        diag.emit("METADATA", titles=media.titles, languages=media.languages,
                  year=getattr(media, "year", None), season=getattr(media, "season", None),
                  episode=getattr(media, "episode", None), total_episode=getattr(media, "total_episodes", None),
                  anime_mapping=getattr(media, "anime_mapping", None),
                  max_results=config['maxResults'], torrenting=config['torrenting'], debrid=config['debrid'])

    debrid_service = get_debrid_service(config)

    torrent_service = TorrentService(media)

    search_results = []

    if COMMUNITY_VERSION or config['cache']:
        logger.info("Getting cached results")
        cached_results = search_cache(media)
        cached_results = [ProwlarrResult().from_cached_item(torrent, media) for torrent in cached_results]
        logger.info("Got " + str(len(cached_results)) + " cached results")
        if diag is not None:
            for item in cached_results:
                diag.emit("CACHE_RAW", item)

        if len(cached_results) > 0:
            logger.info("Filtering cached results")
            search_results = filter_items(cached_results, media, config=config)
            logger.info("Filtered cached results")

    if not COMMUNITY_VERSION and config['prowlarr'] and len(search_results) < int(config['maxResults']):
        if len(search_results) > 0 and config['cache']:
            logger.info("Not enough cached results found (results: " + str(len(search_results)) + ")")
        elif config['cache']:
            logger.info("No cached results found")

        logger.info("Searching for results on Prowlarr")
        prowlarr_service = prowlarr_service if prowlarr_service else ProwlarrService(config)

        rtn_prewarm = None

        def _start_request_rtn_prewarm(found_count):
            nonlocal rtn_prewarm

            if rtn_prewarm is None:
                rtn_prewarm = start_rtn_prewarm()

        prowlarr_search_results = prowlarr_service.search(
            media,
            prewarm_callback=_start_request_rtn_prewarm,
            prewarm_threshold=2000,
        )

        logger.info("Got " + str(len(prowlarr_search_results)) + " results from Prowlarr")

        logger.info("Filtering Prowlarr results")

        perf_filter_start = time.perf_counter()

        try:
            filtered_prowlarr_search_results = filter_items(
                prowlarr_search_results,
                media,
                config=config,
                prefetch_callback=torrent_service.start_web_prefetch,
                rtn_prewarm=rtn_prewarm,
            )
        finally:
            shutdown_rtn_prewarm(
                rtn_prewarm
            )

        logger.info(
            f"[PERF] filter_items TOTAL: "
            f"{time.perf_counter() - perf_filter_start:.3f}s / "
            f"{len(prowlarr_search_results)} -> "
            f"{len(filtered_prowlarr_search_results)}"
        )

        logger.info("Filtered Prowlarr results")

        search_results.extend(filtered_prowlarr_search_results)
    elif diag is not None:
        diag.emit("SEARCH_SKIPPED", community=COMMUNITY_VERSION,
                  jackett_enabled=bool(config['prowlarr']), cache_matches=len(search_results),
                  max_results=config['maxResults'])

    logger.debug("Converting result to TorrentItems (results: " + str(len(search_results)) + ")")

    perf_torrent_start = time.perf_counter()

    torrent_results = torrent_service.convert_and_process(search_results)

    logger.info(
        f"[PERF] TorrentService TOTAL: "
        f"{time.perf_counter() - perf_torrent_start:.3f}s / "
        f"{len(search_results)} -> {len(torrent_results)}"
    )

    logger.debug("Converted result to TorrentItems (results: " + str(len(torrent_results)) + ")")

    perf_dedup_start = time.perf_counter()

    torrent_smart_container = TorrentSmartContainer(
        torrent_results,
        media
    )

    logger.info(
        f"[PERF] SmartContainer dedup: "
        f"{time.perf_counter() - perf_dedup_start:.3f}s / "
        f"input={len(torrent_results)}"
    )

    if config['debrid']:
        if config['service'] in ["torbox", "premiumize"]:
            logger.debug("Checking availability")
            hashes = torrent_smart_container.get_hashes()
            ip = request.client.host
            result = debrid_service.get_availability_bulk(hashes, ip)
            torrent_smart_container.update_availability(result, type(debrid_service), media)
            logger.debug("Checked availability (results: " + str(len(result.items())) + ")")

    perf_getitems_start = time.perf_counter()

    results = sort_items(torrent_smart_container.get_items(), config)
    # Re-apply across cached and live results so the per-quality limit is global.
    trace("FILTER_STAGE", stage="global_results_per_quality", count=len(results))
    results = ResultsPerQualityFilter(config)(results)

    logger.info(
        f"[PERF] SmartContainer get_items: "
        f"{time.perf_counter() - perf_getitems_start:.3f}s / "
        f"results={len(results)}"
    )

    logger.debug(f"Got results (results: {len(results)})")

    logger.info("Processing results")

    perf_parser_start = time.perf_counter()

    stream_list = parse_to_stremio_streams(
        results,
        config,
        media
    )

    logger.info(
        f"[PERF] Stremio parser: "
        f"{time.perf_counter() - perf_parser_start:.3f}s / "
        f"items={len(results)} / streams={len(stream_list)}"
    )

    perf_external_start = time.perf_counter()

    for item in results:

        if not item.info_hash and not (item.magnet and "xt=urn:btih:" in item.magnet):
            target_url = getattr(item, 'detail_link', None) or item.link
            if target_url:
                trace("FINAL_EXTERNAL", item)
                stream_list.append({
                    "name": "External",
                    "description": f"{item.raw_title}\n 🔍 {item.indexer} (External)",
                    "externalUrl": target_url,
                    "behaviorHints": {
                        "notVideo": True,
                        "bingeGroup": f"jackett-ext-{item.raw_title}"
                    }
                })
            else:
                trace("EXTERNAL_UNAVAILABLE", item, reason="NO_TARGET_URL")

    logger.info(
        f"[PERF] External append: "
        f"{time.perf_counter() - perf_external_start:.3f}s"
    )

    elapsed_time = time.time() - start
    result_count = len(stream_list)
    trace("FINAL_COUNT", streams=result_count, selected_items=len(results))

    stats_item = {
        "name": "Result",
        "title": f"[ Found {result_count} items ] in {elapsed_time:.2f}s",
        "url": "https://github.com/aymene69/stremio-jackett"
    }
    stream_list.append(stats_item)

    logger.info(f"Processed results (results: {result_count})")
    logger.info(f"Total time: {elapsed_time:.2f}s")

    return {"streams": stream_list}

@app.api_route("/playback/{config}/{query}", methods=["GET", "HEAD"])
def get_playback(config: str, query: str, request: Request):
    try:
        if not query:
            raise HTTPException(status_code=400, detail="Query required.")

        logger.info("[Playback] Request received")
        config = parse_config(config)

        logger.info("Decoding query")
        query = decodeb64(query)
        logger.debug("Playback query decoded")

        ip = request.client.host
        debrid_service = get_debrid_service(config)
        link = debrid_service.get_stream_link(query, ip)

        logger.debug("Playback link resolved")
        return RedirectResponse(url=link, status_code=status.HTTP_302_FOUND,
                                headers={"Cache-Control": "no-store"})

    except Exception as e:
        logger.error(f"An error occurred in playback: {e}")
        raise HTTPException(status_code=500, detail="An error occurred while processing the request.")
