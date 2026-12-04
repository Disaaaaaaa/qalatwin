"""Build the small, offline observation snapshot. Install Rasterio locally before running."""
import gzip
import json
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import rasterio
import requests
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject

AOI = (65.47, 44.815, 65.56, 44.875)
RESOLUTION = 330
DEST = from_bounds(*AOI, RESOLUTION, RESOLUTION)
PC = "https://planetarycomputer.microsoft.com"
SENTINEL = "https://earth-search.aws.element84.com/v1"
ROOT = Path(__file__).resolve().parents[1]


def get(url, **params):
    response = requests.get(url, params=params, timeout=35)
    response.raise_for_status()
    return response.json()


def scene(api, collection, item):
    return get(f"{api}/collections/{collection}/items/{item}")


def raster(item, key, token=""):
    asset = item["assets"][key]
    raw = np.full((RESOLUTION, RESOLUTION), np.nan, dtype=np.float32)
    with rasterio.open(asset["href"] + token) as source:
        reproject(rasterio.band(source, 1), raw, dst_transform=DEST, dst_crs="EPSG:4326",
                  dst_nodata=np.nan, resampling=Resampling.nearest)
    return raw


def scaled(item, key, values):
    metadata = item["assets"][key]["raster:bands"][0]
    return values * metadata.get("scale", 1) + metadata.get("offset", 0)


def compact(values):
    rounded = values.round(3).astype(object)
    rounded[~np.isfinite(values)] = None
    return rounded.tolist()


def main():
    sentinel = scene(SENTINEL, "sentinel-2-l2a", "S2A_41TPK_20250720_1_L2A")
    landsat = scene(f"{PC}/api/stac/v1", "landsat-c2-l2", "LC09_L2SP_157029_20250722_02_T1")
    host = urlparse(landsat["assets"]["lwir11"]["href"])
    account, container = host.hostname.split(".")[0], host.path.split("/")[1]
    signature = "?" + get(f"{PC}/api/sas/v1/token/{account}/{container}")["token"]
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT=35):
        red_raw = raster(sentinel, "red")
        nir_raw = raster(sentinel, "nir")
        red, nir = scaled(sentinel, "red", red_raw), scaled(sentinel, "nir", nir_raw)
        scl = raster(sentinel, "scl")
        valid = np.isin(scl, [4, 5, 6]) & (red_raw > 0) & (nir_raw > 0) & (nir + red > .015)
        ndvi = np.divide(nir-red, nir+red, out=np.full_like(nir, np.nan), where=valid)
        ndvi = np.clip(ndvi, -1, 1)
        thermal = raster(landsat, "lwir11", signature)
        qa = raster(landsat, "qa_pixel", signature)
        usable = np.isfinite(qa) & ((np.nan_to_num(qa).astype(np.uint16) & 63) == 0) & (thermal > 0)
        lst = np.where(usable, scaled(landsat, "lwir11", thermal) - 273.15, np.nan)
    fields = ["temperature_2m", "relative_humidity_2m", "wind_speed_10m", "shortwave_radiation"]
    weather = get("https://archive-api.open-meteo.com/v1/archive", latitude=44.845, longitude=65.515,
                  start_date="2025-07-22", end_date="2025-07-22", hourly=",".join(fields),
                  timezone="Asia/Qyzylorda", models="era5")
    hour = 12
    result = {"bounds": AOI, "ndvi": compact(ndvi), "lst": compact(lst),
              "sentinel": {"id": sentinel["id"], "date": sentinel["properties"]["datetime"],
                           "cloud": sentinel["properties"].get("eo:cloud_cover"), "resolution": 10},
              "landsat": {"id": landsat["id"], "date": landsat["properties"]["datetime"],
                          "cloud": landsat["properties"].get("eo:cloud_cover"),
                          "resolution": 100, "product_grid": 30},
              "weather": {"time": weather["hourly"]["time"][hour],
                          **{field: weather["hourly"][field][hour] for field in fields}}}
    if np.isfinite(ndvi).mean() < .70 or np.isfinite(lst).mean() < .70:
        raise RuntimeError("Insufficient clear-pixel coverage for Kyzylorda")
    with gzip.open(ROOT / "data" / "observations.json.gz", "wt", encoding="utf-8") as output:
        json.dump(result, output, separators=(",", ":"), allow_nan=False)
    print("Clear coverage:", np.isfinite(ndvi).mean(), np.isfinite(lst).mean())


if __name__ == "__main__":
    main()
