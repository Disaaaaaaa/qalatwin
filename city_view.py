"""WebGL layers for the Kyzylorda climate twin."""

import os
from math import isfinite

import pydeck as pdk

from engine import CENTER
from map_geometry import context, geometry_version


def geography_layer(name):
    if os.getenv("QALATWIN_REMOTE_GEOMETRY") == "1":
        return f"/map-data/{geometry_version()}/{name}.json"
    return context()[name]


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

    layers = [
        pdk.Layer("PolygonLayer", geography_layer("parks"), id="parks", get_polygon="polygon",
                  get_fill_color=[24, 116, 92, 110], stroked=False),
    ]
    if show_heat:
        layers.append(pdk.Layer("PolygonLayer", features, id="zones", get_polygon="polygon",
                                get_fill_color="fill", get_line_color="outline", get_line_width="border",
                                line_width_units="'pixels'", line_width_min_pixels=1, transitions={"getFillColor": 650},
                                pickable=True, auto_highlight=True,
                                highlight_color=[224,255,237,130]))
    layers.extend([
        pdk.Layer("PathLayer", geography_layer("rivers"), id="river-centerline", get_path="path",
                  get_color=[32,100,121,190], get_width=5.2, width_units="'pixels'", joint_rounded=True),
        pdk.Layer("PolygonLayer", geography_layer("water"), id="water", get_polygon="polygon",
                  get_fill_color=[25,76,97,240], stroked=False),
    ])
    if show_streets:
        layers.append(pdk.Layer("PathLayer", geography_layer("streets"), id="streets", get_path="path",
                                get_color=[140,176,177,136], get_width=1.1,
                                width_units="'pixels'", width_min_pixels=.7))
    if show_buildings:
        layers.append(pdk.Layer("PolygonLayer", geography_layer("buildings"), id="buildings",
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
