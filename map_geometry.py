"""Serve versioned map geometry separately from Streamlit widget messages."""

import gzip
import json
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

GEOMETRY = Path(__file__).with_name("data") / "kyzylorda-context.json.gz"
LAYERS = ("buildings", "streets", "parks", "water", "rivers")


@lru_cache(maxsize=1)
def context():
    if not GEOMETRY.is_file():
        return {name: [] for name in LAYERS}
    with gzip.open(GEOMETRY, "rt", encoding="utf-8") as source:
        return json.load(source)


@lru_cache(maxsize=1)
def geometry_version():
    return sha256(GEOMETRY.read_bytes()).hexdigest()[:16]


@lru_cache(maxsize=len(LAYERS))
def layer_response(name):
    raw = json.dumps(context()[name], separators=(",", ":")).encode()
    return raw, gzip.compress(raw, compresslevel=5, mtime=0)
