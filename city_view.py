"""WebGL layers for the Kyzylorda climate twin."""

import gzip
import json
from functools import lru_cache
from pathlib import Path

import pydeck as pdk
from math import isfinite

from engine import CENTER


@lru_cache(maxsize=1)
def context():
    path = Path(__file__).with_name("data") / "kyzylorda-context.json.gz"
    if not path.exists():
        return {"buildings": [], "streets": [], "parks": [], "water": [], "rivers": []}
    with gzip.open(path, "rt", encoding="utf-8") as source:
        return json.load(source)


def climate_scene(rows, layer, color, selected, show_buildings=True, show_heat=True,
                  show_streets=True, perspective=True, focus=None, routes=()):
    features = []
    for identifier, cell in rows.iterrows():
        ring = [[cell.west, cell.south], [cell.east, cell.south], [cell.east, cell.north],
                [cell.west, cell.north], [cell.west, cell.south]]
        hex_color = color(cell[layer], layer).lstrip("#")
        rgb = [int(hex_color[i:i+2], 16) for i in (0, 2, 4)]
        features.append({"polygon": ring, "zone": identifier, "value": round(float(cell[layer]), 2) if isfinite(cell[layer]) else None,
                         "fill": [*rgb, 100],
                         "outline": [225,255,244,235] if identifier == selected else [224,241,232,125],
                         "border": 2.4 if identifier == selected else 1})

    geography = context()
    layers = [
        pdk.Layer("PolygonLayer", geography["parks"], id="parks", get_polygon="polygon",
                  get_fill_color=[24, 116, 92, 110], stroked=False),
    ]
    if show_heat:
        layers.append(pdk.Layer("PolygonLayer", features, id="zones", get_polygon="polygon",
                                get_fill_color="fill", get_line_color="outline", get_line_width="border",
                                line_width_units="'pixels'", line_width_min_pixels=1, transitions={"getFillColor": 650},
                                pickable=True, auto_highlight=True,
                                highlight_color=[224,255,237,130]))
    layers.extend([
        pdk.Layer("PathLayer", geography.get("rivers", []), id="river-centerline", get_path="path",
                  get_color=[32,100,121,190], get_width=5.2, width_units="'pixels'", joint_rounded=True),
        pdk.Layer("PolygonLayer", geography.get("water", []), id="water", get_polygon="polygon",
                  get_fill_color=[25,76,97,240], stroked=False),
    ])
    if show_streets:
        layers.append(pdk.Layer("PathLayer", geography["streets"], id="streets", get_path="path",
                                get_color=[140,176,177,136], get_width=1.1,
                                width_units="'pixels'", width_min_pixels=.7))
    if show_buildings:
        layers.append(pdk.Layer("PolygonLayer", geography["buildings"], id="buildings",
                                get_polygon="polygon", get_elevation="height", elevation_scale=2.8,
                                get_fill_color=[156,198,191,245], extruded=True, stroked=False,
                                material={"ambient":.45,"diffuse":.65,"shininess":22,"specularColor":[65,80,80]}))
    if routes:
        layers.append(pdk.Layer("PathLayer", list(routes), id="routes", get_path="path", get_color="color",
                                get_width="width", width_units="'pixels'", joint_rounded=True,
                                cap_rounded=True))
    latitude, longitude = focus or CENTER
    return pdk.Deck(
        map_provider="carto", map_style=pdk.map_styles.DARK, layers=layers,
        initial_view_state=pdk.ViewState(latitude=latitude, longitude=longitude,
            zoom=12.95 if focus is None else 15.1, pitch=52 if perspective else 0,
            bearing=-19 if perspective else 0, max_pitch=74, min_zoom=9),
        tooltip={"html":"<b>{zone}</b><br/>{value}",
                 "style":{"backgroundColor":"#102a29","color":"#e1fff1","borderRadius":"8px"}},
    )
