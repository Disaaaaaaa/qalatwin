"""Shared climate, routing and intervention calculations."""
from pathlib import Path
from math import cos, radians, hypot
import joblib
import networkx as nx
import numpy as np
import pandas as pd
import requests
from scipy.optimize import Bounds, LinearConstraint, milp
from shapely.geometry import Polygon, box
from observations import aggregate
from shapely.ops import unary_union
from shapely.strtree import STRtree
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, root_mean_squared_error, r2_score
from sklearn.model_selection import train_test_split

BOUNDS = (44.815, 65.470, 44.875, 65.560)
CENTER = (44.845, 65.515)
PRIORITY_WEIGHTS = [40, 18, 10, 8, 17, 7]
FEATURES = ["green", "buildings", "hard", "shade", "weather"]
CATALOG = np.array([
    [28000, 20, 18, 22, 100],
    [38000, 8, 15, 18, 100],
    [240000, 0, 0, 65, 20],
    [4500, 4, 1, 0.12, 3500],
    [6500, 1.5, 1, 0.17, 3500],
], dtype=float)


def train():
    rng = np.random.default_rng(321)
    x = pd.DataFrame(dict(green=rng.uniform(0, 85, 4200),
                          buildings=rng.uniform(0, 75, 4200),
                          hard=rng.uniform(0, 95, 4200),
                          shade=rng.uniform(0, 95, 4200),
                          weather=rng.uniform(25, 45, 4200)))
    y = (55 + .34*x.hard + .23*x.buildings - .47*x.green - .55*x.shade
         + 1.5*(x.weather-35) + rng.normal(0, 1, len(x))).clip(0, 100)
    a, b, c, d = train_test_split(x, y, test_size=.25, random_state=44)
    model = RandomForestRegressor(n_estimators=72, min_samples_leaf=4, random_state=44, n_jobs=2)
    model.fit(a, c)
    prediction = model.predict(b)
    metrics = {"MAE": mean_absolute_error(d, prediction),
               "RMSE": root_mean_squared_error(d, prediction), "R²": r2_score(d, prediction)}
    return model, metrics


def model_bundle():
    artifact = Path(__file__).with_name("data") / "heat-model.joblib"
    return joblib.load(artifact) if artifact.is_file() else train()


def fetch_osm():
    bbox = ",".join(map(str, BOUNDS))
    queries = ['way["highway"]', 'way["building"]', 'way["leisure"~"park|garden"]',
               'way["landuse"~"grass|forest|recreation_ground"]',
               'way["natural"~"wood|grassland"]',
               'nwr["amenity"~"school|kindergarten|hospital|clinic|university|marketplace"]',
               'node["highway"="bus_stop"]', 'nwr["public_transport"="platform"]']
    query = '[out:json][timeout:24];(' + ''.join(f'{q}({bbox});' for q in queries) + ');out geom;'
    response = requests.get("https://overpass.kumi.systems/api/interpreter",
                            params={"data": query}, timeout=(5, 29),
                            headers={"User-Agent": "QalaTwin/1.0 climate demonstration"})
    response.raise_for_status()
    payload = response.json()
    if payload.get("remark") or not payload.get("elements"):
        raise ValueError("Incomplete Overpass response")
    return payload["elements"]


def priority_components(frame):
    return [frame.heat, 100-frame.shade, 100-frame.green, frame.buildings,
            np.minimum(100, 18*frame.social + 12*frame.stop_count),
            np.minimum(100, frame.walk_m/18)]


def index_score(frame, weights=PRIORITY_WEIGHTS):
    return np.average(priority_components(frame), weights=weights, axis=0)


def city(size, weather, model, osm=None, satellite=None):
    s, w, n, e = BOUNDS
    xs = np.linspace(w, e, size+1)
    ys = np.linspace(s, n, size+1)
    area = distance((s, w), (s, xs[1])) * distance((s, w), (ys[1], w))
    vegetation, buildings, points, stops = [], [], [], []
    graph = nx.Graph()
    for element in osm or []:
        tags = element.get("tags", {})
        geometry = element.get("geometry") or []
        coords = [(p["lon"], p["lat"]) for p in geometry]
        highway = tags.get("highway")
        if highway and len(coords) > 1 and highway not in {
            "motorway", "motorway_link", "trunk", "trunk_link", "construction", "proposed"
        }:
            access = tags.get("access") not in {"no", "private"}
            walk = tags.get("foot") in {"yes", "designated"} or (access and tags.get("foot") not in {"no", "private"} and highway != "cycleway")
            bike = tags.get("bicycle") in {"yes", "designated"} or (access and tags.get("bicycle") not in {"no", "private", "dismount"} and highway not in {"footway", "steps", "pedestrian"})
            nodes = element.get("nodes") or []
            for i, (a, b) in enumerate(zip(coords, coords[1:])):
                if a == b or not (walk or bike):
                    continue
                start, end = (nodes[i:i+2] if len(nodes) == len(coords) else (a, b))
                graph.add_node(start, pos=a[::-1])
                graph.add_node(end, pos=b[::-1])
                graph.add_edge(start, end, walk=walk, bike=bike,
                               bike_direction=0 if tags.get("oneway:bicycle") == "no" else
                               (-1 if tags.get("oneway") == "-1" else int(tags.get("oneway") == "yes" or tags.get("junction") == "roundabout")),
                               forward=start)
        if len(coords) >= 4 and coords[0] == coords[-1]:
            polygon = Polygon(coords).buffer(0)
            if "building" in tags:
                buildings.append(polygon)
            if any(k in tags for k in ("leisure", "landuse", "natural")):
                vegetation.append(polygon)
        if "lat" in element:
            point = (element["lat"], element["lon"])
        elif coords:
            point = (np.mean([p[1] for p in coords]), np.mean([p[0] for p in coords]))
        else:
            continue
        if "amenity" in tags:
            points.append(point)
        if highway == "bus_stop" or tags.get("public_transport") == "platform":
            stops.append(point)
    green_index, building_index = STRtree(vegetation), STRtree(buildings)

    def fraction(shape, database, index):
        candidates = index.query(shape, predicate="intersects")
        clipped = (database[i].intersection(shape) for i in candidates)
        return min(100, 100*unary_union(list(clipped)).area/shape.area)

    satellite_cells = aggregate(satellite, size) if satellite is not None else None
    walk_lengths = np.zeros((size, size))
    if osm:
        for a, b, attributes in graph.edges(data=True):
            if attributes["walk"]:
                start, end = graph.nodes[a]["pos"], graph.nodes[b]["pos"]
                lat, lon = (np.asarray(start) + np.asarray(end)) / 2
                i = int(np.searchsorted(ys, lat, side="right")) - 1
                j = int(np.searchsorted(xs, lon, side="right")) - 1
                if 0 <= i < size and 0 <= j < size:
                    walk_lengths[i, j] += distance(start, end)
    rows = []
    rng = np.random.default_rng(49)
    for i in range(size):
        for j in range(size):
            south, west, north, east = ys[i], xs[j], ys[i+1], xs[j+1]
            river = abs(j/size - (.17 + .43*i/size))
            if osm:
                shape = box(west, south, east, north)
                green = fraction(shape, vegetation, green_index)
                built = fraction(shape, buildings, building_index)
                social = sum(south <= lat < north and west <= lon < east for lat, lon in points)
            else:
                green = np.clip(14 + 42*np.exp(-river*15) + rng.normal(0, 9), 3, 74)
                built = np.clip(55 - green*.65 + rng.normal(0, 11), 4, 65)
                social = rng.poisson(2)
            measurements = (satellite_cells[i*size+j] if satellite_cells is not None else
                            dict(ndvi=np.nan, lst=np.nan, vegetation=np.nan, ndvi_valid=0, lst_valid=0))
            if measurements["ndvi_valid"] >= .5:
                green = measurements["vegetation"]
            stop_count = sum(south <= lat < north and west <= lon < east for lat, lon in stops)
            walk_m = walk_lengths[i,j] if osm else 2*(distance((south,west),(south,east))
                                                       +distance((south,west),(north,west)))
            shade = min(95, 2 + .58*green + .16*built)
            hard = min(100, (100-green)*.43 + .48*built)
            rows.append(dict(zone=f"QT-{i+1:02d}{j+1:02d}", south=south, west=west, north=north,
                             east=east, lat=(south+north)/2, lon=(west+east)/2, area=round(area),
                             green=green, buildings=built, hard=hard, shade=shade, social=social, weather=weather,
                             stop_count=stop_count, walk_m=walk_m, **measurements))
    frame = pd.DataFrame(rows).set_index("zone")
    frame["heat"] = model.predict(frame[FEATURES]).round().astype(int)
    frame["priority"] = index_score(frame).round(1)
    if not osm:
        coordinates = np.stack(np.meshgrid(ys, xs, indexing="ij"), axis=-1)
        for i in range(size+1):
            for j in range(size+1):
                graph.add_node((i,j), pos=tuple(coordinates[i,j]))
                for di, dj in ((-1,0),(0,-1),(-1,-1)):
                    if i+di >= 0 and j+dj >= 0 and (di*dj == 0 or (i+2*j)%5 == 0):
                        graph.add_edge((i+di,j+dj), (i,j), walk=True, bike=True, bike_direction=0)
    return frame, graph, points, stops


def distance(a, b):
    return hypot((a[0]-b[0])*111195,
                 (a[1]-b[1])*111195*cos(radians((a[0]+b[0])/2)))


def nearest_zone(frame, lat, lon):
    return ((frame.lat-lat)**2 + ((frame.lon-lon)*cos(radians(lat)))**2).idxmin()


def route(frame, graph, start, stop, mode, sensitivity):
    paths = nx.DiGraph()
    size = int(len(frame)**.5)
    south, west, north, east = BOUNDS
    features = frame[["heat", "shade"]].to_numpy()
    for a, b, tags in graph.edges(data=True):
        if not tags[mode]:
            continue
        pa, pb = graph.nodes[a]["pos"], graph.nodes[b]["pos"]
        lat, lon = (np.array(pa)+np.array(pb))/2
        i = max(0, min(size-1, int(size*(lat-south)/(north-south))))
        j = max(0, min(size-1, int(size*(lon-west)/(east-west))))
        heat, shade = features[i*size+j]
        length = distance(pa, pb)
        data = dict(length=length, heat=heat, shade=shade,
                    cost=length*(1+sensitivity*heat/100))
        direction = tags["bike_direction"] if mode == "bike" else 0
        if direction == 0 or ((tags["forward"] == a) == (direction == 1)):
            paths.add_edge(a, b, **data)
        if direction == 0 or ((tags["forward"] == b) == (direction == 1)):
            paths.add_edge(b, a, **data)
    if not paths:
        raise nx.NetworkXNoPath
    if distance(start, stop) < 10:
        raise nx.NetworkXNoPath("Route endpoints are too close")

    # Prefer the nearby connected street network over isolated OSM stubs.
    def nearby(point, direction):
        degrees = paths.out_degree if direction == "out" else paths.in_degree
        options = sorted((distance(point, graph.nodes[node]["pos"]), str(node), node)
                         for node in paths if degrees(node))
        if not options or options[0][0] > 300:
            raise nx.NetworkXNoPath("No accessible street within 300 m")
        limit = min(300, max(65, options[0][0]+115))
        return [(node, offset) for offset, _, node in options[:14] if offset <= limit]

    entries, exits = nearby(start,"out"), nearby(stop,"in")
    entry_offsets, exit_offsets = dict(entries), dict(exits)
    begin, end = object(), object()
    for node, offset in entries:
        paths.add_edge(begin,node, length=12*offset)
    for node, offset in exits:
        paths.add_edge(node,end, length=12*offset)
    joined = nx.shortest_path(paths, begin, end, weight="length")
    a,b = joined[1],joined[-2]
    paths.remove_nodes_from([begin, end])
    if a == b:
        alternatives = [
            (entry_offsets[x]+exit_offsets[y]+distance(graph.nodes[x]["pos"],graph.nodes[y]["pos"]),x,y)
            for x in entry_offsets for y in exit_offsets if x != y and paths.has_edge(x,y)
        ]
        if not alternatives:
            raise nx.NetworkXNoPath("Both points resolve to the same street node")
        _,a,b = min(alternatives,key=lambda item:item[0])
    result = []
    for weight in ("length", "cost"):
        path = nx.shortest_path(paths, a, b, weight=weight)
        edges = [paths[x][y] for x, y in zip(path, path[1:])]
        length = sum(row["length"] for row in edges)
        heat = sum(row["length"]*row["heat"] for row in edges)
        shade = sum(row["length"]*row["shade"] for row in edges)
        result.append(dict(segments=[(graph.nodes[x]["pos"], graph.nodes[y]["pos"], data)
                                     for x,y,data in zip(path,path[1:],edges)],
                           km=length/1000, minutes=length/(4800 if mode == "walk" else 15000)*60,
                           heat=heat/length if length else 0, shade=shade/length if length else 0,
                           exposure=heat/100000,
                           anchors=(graph.nodes[a]["pos"],graph.nodes[b]["pos"]),
                           offsets=(entry_offsets[a],exit_offsets[b])))
    return result


def simulate(zone, amounts, catalog, model):
    cost, water, green, shade, _ = np.asarray(amounts) @ catalog
    after = zone.copy()
    after["green"] = min(100, zone.green+100*green/zone.area)
    after["shade"] = min(100, zone.shade+100*shade/zone.area)
    after["hard"] = max(0, zone.hard-100*green/zone.area)
    after["heat"] = round(model.predict(pd.DataFrame([after[FEATURES]]))[0])
    after["priority"] = round(float(index_score(after)), 1)
    return after, cost, water


def optimize(zone, catalog, budget, water, enabled, model):
    # Continuous physical proxy makes the integer program explainable. RF scores the result.
    green, shade = catalog[:, 2], catalog[:, 3]
    benefit = .81*green + .55*shade
    max_green = zone.area*(100-zone.green)/100
    max_shade = zone.area*(100-zone.shade)/100
    constraints = LinearConstraint([catalog[:,0], catalog[:,1], green, shade],
                                   0, [budget, water, max_green, max_shade])
    result = milp(-benefit, integrality=np.ones(len(catalog)),
                  bounds=Bounds(0, catalog[:,4]*np.asarray(enabled)), constraints=constraints,
                  options={"time_limit": 3})
    if result.x is None:
        raise ValueError(result.message)
    amounts = np.rint(result.x).astype(int)
    return amounts, *simulate(zone, amounts, catalog, model), result.success


if __name__ == "__main__":
    bundle = train()
    joblib.dump(bundle, Path(__file__).with_name("data") / "heat-model.joblib", compress=3)
    print(bundle[1])
