"""Opt-in request diagnostics; no network calls or additional parsing."""
import json
import os
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from utils.logger import setup_logger

_FLAG = "/tmp/prowlarr-diagnostics"
_current = ContextVar("prowlarr_diagnostics", default=None)
logger = setup_logger(__name__)


class Diagnostics:
    def __init__(self):
        self.request_id = uuid.uuid4().hex

    def emit(self, event, item=None, **fields):
        try:
            if item is not None:
                fields.update(item_id=id(item), title=getattr(item, "raw_title", None),
                              indexer=getattr(item, "indexer", None),
                              info_hash=getattr(item, "info_hash", None))
            logger.info("[PR_%s] rid=%s %s", event, self.request_id,
                        json.dumps(fields, ensure_ascii=False, default=str))
        except Exception:
            # Diagnostic formatting must never affect a search result.
            pass


def current_diagnostics():
    return _current.get()


def trace(event, item=None, **fields):
    diag = _current.get()
    if diag is not None:
        diag.emit(event, item, **fields)


@contextmanager
def diagnostic_request(stream_type, stream_id):
    diag = Diagnostics() if os.path.isfile(_FLAG) else None
    token = _current.set(diag)
    try:
        if diag is not None:
            diag.emit("REQUEST", media_type=stream_type, stream_id=stream_id)
        yield diag
    except Exception as exc:
        if diag is not None:
            diag.emit("REQUEST_ERROR", error=type(exc).__name__)
        raise
    finally:
        if diag is not None:
            diag.emit("REQUEST_END")
        _current.reset(token)
