"""Private, immutable scenario archives keyed by an unguessable recovery code."""
import json
import os
import re
from secrets import token_urlsafe

from vercel.blob import sync

from scenario_io import read_archive

CODE = re.compile(r"[A-Za-z0-9_-]{43}")


def enabled():
    return bool(os.getenv("BLOB_READ_WRITE_TOKEN"))


def store_scenarios(rows):
    body = json.dumps(rows, ensure_ascii=False, allow_nan=False).encode()
    read_archive(body)
    code = token_urlsafe(32)
    sync.put_blob(f"scenarios/{code}.json", body, access="private",
                  content_type="application/json", cache_control_max_age=60)
    return code


def restore_scenarios(code):
    if not CODE.fullmatch(code):
        raise ValueError("Invalid recovery code")
    return read_archive(sync.get_blob(f"scenarios/{code}.json", access="private").body)
