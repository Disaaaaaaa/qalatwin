import gzip
import json
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine import BOUNDS
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

south, west, north, east = BOUNDS
def load(bounds):
    for host in ("https://api.openstreetmap.org", "https://www.openstreetmap.org"):
        try:
            response = requests.get(host+"/api/0.6/map.json",params={"bbox":",".join(map(str,bounds))},
                                    timeout=(6,24),headers={"User-Agent":"QalaTwin/1.1 OSM city visualization"})
            response.raise_for_status()
            return response.json()["elements"]
        except (requests.RequestException,ValueError,KeyError) as error:
            problem = error
    raise problem
slices = 4
tiles = [(west+(east-west)*j/slices,south+(north-south)*i/slices,
          west+(east-west)*(j+1)/slices,south+(north-south)*(i+1)/slices)
         for i in range(slices) for j in range(slices)]
elements = {}
with ThreadPoolExecutor(max_workers=3) as pool:
    pending = [pool.submit(load, tile) for tile in tiles]
    for task in as_completed(pending):
        try:
            for record in task.result():
                elements[(record["type"],record["id"])] = record
        except (requests.RequestException,ValueError) as error:
            print(error,flush=True)
if not elements:
    raise SystemExit("No OpenStreetMap response")
data = []
for (kind,_), item in elements.items():
    if kind == "way" and item.get("tags"):
        item["geometry"] = [elements[("node", k)] for k in item["nodes"] if ("node",k) in elements]
        data.append(item)
shapes = []
for record in elements.values():
    tags = record.get("tags", {})
    wanted = ("highway" in tags or "building" in tags or tags.get("leisure") in {"park","garden"}
              or tags.get("landuse") in {"grass","forest","recreation_ground"}
              or tags.get("natural") in {"wood","grassland"}
              or tags.get("amenity") in {"school","kindergarten","hospital","clinic","university","marketplace"}
              or tags.get("public_transport") == "platform")
    if not wanted:
        continue
    shape = {k: record[k] for k in ("type","id","lat","lon","nodes","tags") if k in record}
    if record["type"] == "way":
        if len(record.get("geometry", [])) != len(record.get("nodes", [])):
            continue
        shape["geometry"] = [{k: point[k] for k in ("lat","lon")} for point in record["geometry"]]
    shapes.append(shape)
temporary = ROOT / "data" / "osm-analysis.tmp"
with gzip.open(temporary, "wt", encoding="utf-8") as output:
    json.dump(shapes, output, separators=(",", ":"))
temporary.replace(ROOT / "data" / "osm-analysis.json.gz")
print(len(shapes))
