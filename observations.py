"""Offline inputs for reproducible map analysis."""
from functools import lru_cache
import gzip
import json
from pathlib import Path

import numpy as np

DIRECTORY = Path(__file__).with_name("data")


@lru_cache(maxsize=1)
def observations():
    with gzip.open(DIRECTORY / "observations.json.gz", "rt", encoding="utf-8") as file:
        data = json.load(file)
    for measurement in ("ndvi", "lst"):
        # Raster rows start at the north. Analytical rows start at the south.
        data[measurement] = np.array(data[measurement], dtype=float)[::-1]
    station = DIRECTORY / "station.json"
    data["station"] = json.loads(station.read_text()) if station.is_file() else None
    return data


@lru_cache(maxsize=1)
def osm_snapshot():
    path = DIRECTORY / "osm-analysis.json.gz"
    if not path.is_file():
        return None
    with gzip.open(path, "rt", encoding="utf-8") as file:
        return json.load(file)


def aggregate(rasters, size):
    split = np.rint(np.linspace(0, len(rasters["ndvi"]), size+1)).astype(int)
    result = []
    for south,north in zip(split,split[1:]):
        for west,east in zip(split,split[1:]):
            ndvi = rasters["ndvi"][south:north, west:east]
            lst = rasters["lst"][south:north, west:east]
            ndvi = ndvi[np.isfinite(ndvi)]
            lst = lst[np.isfinite(lst)]
            result.append(dict(
                ndvi=float(ndvi.mean()) if len(ndvi) else np.nan,
                vegetation=float(100*(ndvi >= .30).mean()) if len(ndvi) else np.nan,
                ndvi_valid=len(ndvi)/((north-south)*(east-west)),
                lst=float(lst.mean()) if len(lst) else np.nan,
                lst_valid=len(lst)/((north-south)*(east-west)),
            ))
    return result
