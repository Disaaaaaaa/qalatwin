from datetime import datetime, timezone
import json
from html import escape
from pathlib import Path

import folium
from branca.element import Element
import networkx as nx
import pandas as pd
import requests
import streamlit as st
from streamlit_folium import st_folium

from city_view import climate_scene
from observations import observations, osm_snapshot, refreshed_observations
from scenario_io import MAX_SCENARIOS, METRICS, read_archive
from cloud_archive import enabled, restore_scenarios, store_scenarios
from field_validation import COLUMNS, validate_measurements
from vercel.blob import BlobError

from engine import (BOUNDS, CATALOG, CENTER, FEATURES, PRIORITY_WEIGHTS, city, fetch_osm, index_score,
                    priority_components,
                    model_bundle, nearest_zone, optimize, route, simulate)

st.set_page_config(page_title="QalaTwin • Kyzylorda", page_icon="🌿", layout="wide")
st.html(Path(__file__).with_name("workspace.css"))
header = st.container(key="commandbar")
brand, settings = header.columns([5,1], vertical_alignment="center")
with settings.popover("RU · KK · EN", icon=":material/tune:", width="stretch"):
    language = st.selectbox("Қазақша / Русский / English", ["Русский", "Қазақша", "English"], key="language")
    settings_slot = st.container()
lang = ["Русский", "Қазақша", "English"].index(language)

def t(ru, kk, en):
    return (ru, kk, en)[lang]


pages = [
    t("Обзор", "Шолу", "Dashboard"), t("Тепловая карта", "Жылу картасы", "Urban Heat Map"),
    "CoolRoute", t("Симулятор", "Симулятор", "City Simulator"), "Water-Smart Optimizer",
    t("Приоритетные зоны", "Басым аймақтар", "Priority Zones"), t("ИИ и данные", "ЖИ және деректер", "AI & Data Center"),
]
for key, value in dict(page=0, zone=None, layer="heat", level="all", scenarios=[],
                       amounts=[10, 10, 2, 0, 0], endpoints={}, source_mode="snapshot",
                       weather_mode="archive",
                       size=12, weather=39, weights=PRIORITY_WEIGHTS, inspector_open=True,
                       route_sensitivity=3.0, opt_budget=1_500_000, opt_water=200,
                       opt_target=5, opt_types=list(range(5))).items():
    st.session_state.setdefault(key, value)
S = st.session_state

for widget_key in ("route_endpoint", "route_mode", "route_view", "scenario_state", "archive_panel"):
    if widget_key in S:
        S[widget_key] = S[widget_key]



def open_page(page, layer="heat", level="all"):
    S.page, S.layer, S.level = page, layer, level
    S.inspector_open = True
    S.pop("layer_selector", None)
    S.pop("level_selector", None)


with brand:
    st.html(f'<div class="brand"><div class="brand-mark" aria-hidden="true"><i></i></div>'
            f'<div><strong>QalaTwin</strong><span>{t("Климатический двойник Кызылорды", "Қызылорданың климаттық егізі", "Kyzylorda climate twin")}</span></div></div>')

with st.container(key="workspace_navigation", horizontal=True, gap="xsmall"):
    for i, name in enumerate(pages):
        st.button(name, key=f"page{i}", type="primary" if i == S.page else "secondary",
                  on_click=open_page, args=(i,), width="content")

def persistent(widget, key, **options):
    temporary = f"value_{key}"
    if temporary not in S:
        S[temporary] = S[key]

    def store():
        S[key] = S[temporary]
    return widget(key=temporary, on_change=store, **options)


with settings_slot:
    source_names = {"snapshot":t("Снимок OSM и спутники","OSM және спутник кесіндісі","OSM and satellite snapshot"),
                    "live":t("Обновить OSM через Overpass","OSM-ді Overpass арқылы жаңарту","Refresh OSM via Overpass"),
                    "demo":t("Демонстрация","Демонстрация","Demonstration")}
    persistent(st.selectbox, "source_mode", label=t("Источники","Дереккөздер","Sources"),
               options=list(source_names), format_func=source_names.get)
    persistent(st.slider, "size", label=t("Ячеек по каждой оси","Әр осьтегі ұяшық","Cells along each axis"),
               min_value=6, max_value=22)
    weather_names = {"archive":t("Архив ERA5","ERA5 мұрағаты","ERA5 archive"),
                     "manual":t("Ручной сценарий","Қолмен берілген сценарий","Manual scenario")}
    persistent(st.selectbox, "weather_mode", label=t("Погода","Ауа райы","Weather"),
               options=list(weather_names), format_func=weather_names.get)
    if S.source_mode == "demo" or S.weather_mode == "manual":
        persistent(st.slider, "weather", label=t("Температурный сценарий, °C","Температура сценарийі, °C","Temperature scenario, °C"),
                   min_value=25, max_value=45)


@st.cache_resource
def get_model():
    return model_bundle()


@st.cache_data(ttl=86400, show_spinner=False)
def get_osm():
    return datetime.now(timezone.utc).isoformat(), fetch_osm()


@st.cache_resource(ttl=1200, show_spinner=False)
def current_archive():
    return refreshed_observations() if enabled() else observations()


@st.cache_resource(max_entries=8, show_spinner=False)
def dataset(size, weather, source_key, snapshot_id, _osm, _model, _archive):
    return city(size, weather, _model, _osm, _archive if _osm is not None else None)


@st.cache_data(max_entries=24, show_spinner=False)
def cached_route(frame, _graph, start, stop, mode, sensitivity, source_key="demo"):
    return route(frame, _graph, start, stop, mode, sensitivity)


model, metrics = get_model()
archive = current_archive()
osm = None if S.source_mode == "demo" else osm_snapshot()
source_key = "snapshot" if osm else "demo"
if S.source_mode == "live":
    try:
        with st.spinner(t("Загрузка OpenStreetMap…","OpenStreetMap жүктелуде…","Loading OpenStreetMap…")):
            source_key, osm = get_osm()
    except (requests.RequestException, ValueError):
        st.toast(t("Overpass недоступен. Используется резервный набор.",
                   "Overpass қолжетімсіз. Резервтік деректер пайдаланылды.",
                   "Overpass is unavailable. The fallback dataset is active."), icon="⚠️")
use_satellite = osm is not None
weather = archive["weather"]["temperature_2m"] if use_satellite and S.weather_mode == "archive" else S.weather
snapshot_id = archive["landsat"]["id"] if use_satellite else None
frame, graph, social, stops = dataset(S.size, weather, source_key, snapshot_id, osm, model, archive)
frame = frame.assign(priority=index_score(frame, S.weights).round(1))
if S.zone not in frame.index:
    S.zone = frame.heat.idxmax()

names = {
    "ndvi": "NDVI",
    "lst": t("Температура поверхности, °C","Беткі температура, °C","Land surface temperature, °C"),
    "stop_count": t("Остановки","Аялдамалар","Stops"),
    "walk_m": t("Пешеходная сеть, м","Жаяу жүргінші желісі, м","Walkable network, m"),
    "heat": t("Тепловой индекс", "Жылу индексі", "Heat load index"),
    "green": t("Озеленение", "Көгалдандыру", "Green coverage"),
    "shade": t("Затенение", "Көлеңке", "Shade coverage"),
    "buildings": t("Застройка", "Құрылыс тығыздығы", "Building density"),
    "hard": t("Твёрдые покрытия", "Қатты жабын", "Impervious surfaces"),
    "social": t("Социальные объекты", "Әлеуметтік нысандар", "Social facilities"),
    "priority": t("Приоритет", "Басымдық", "Priority"),
    "weather": t("Температурный сценарий", "Температура сценарийі", "Temperature scenario"),
    "km": t("Расстояние, км", "Қашықтық, км", "Distance, km"),
    "minutes": t("Время, мин", "Уақыт, мин", "Time, min"),
    "exposure": t("Экспозиция, индекс × км / 100", "Экспозиция, индекс × км / 100", "Exposure, index × km / 100"),
    "cost": t("Стоимость, ₸", "Құны, ₸", "Cost, ₸"),
    "water": t("Вода, л/сутки", "Су, л/күн", "Water, L/day"),
}
heat_colors = ["#359880", "#b0c975", "#f2c75c", "#ef8c49", "#cf4c49"]
heat_edges = [25, 45, 60, 75]
priority_edges = [40, 60, 75]
categories = [t("Низкий", "Төмен", "Low"), t("Средний", "Орташа", "Medium"),
              t("Высокий", "Жоғары", "High"), t("Критический", "Сындарлы", "Critical")]
priority_colors = [heat_colors[i] for i in (0, 2, 3, 4)]


def bucket(value, edges):
    return sum(value >= edge for edge in edges)


def layer_edges(layer):
    return {"priority": priority_edges, "ndvi": [0,.15,.30,.50],
            "lst": [28,35,42,49]}.get(layer, heat_edges)


def color(value, layer):
    if pd.isna(value):
        return "#667a81"
    palette = priority_colors if layer == "priority" else heat_colors
    if layer in ("green", "shade", "ndvi"):
        palette = list(reversed(palette))
    return palette[bucket(value, layer_edges(layer))]


def legend(layer):
    edges = layer_edges(layer)
    colors = [color(edges[0]-1, layer), *(color(i, layer) for i in edges)]
    labels = {
        "priority": categories, "ndvi": ["<0", "0–0.14", "0.15–0.29", "0.30–0.49", "≥0.50"],
        "lst": ["<28°C", "28–34.9", "35–41.9", "42–48.9", "≥49°C"],
    }.get(layer, ["0–24", "25–44", "45–59", "60–74", "75–100"])
    chips = "".join(f'<span><i style="background:{c}"></i>{label}</span>' for c, label in zip(colors, labels))
    st.html(f'<div class="legend-scale" aria-label="{names[layer]}">{chips}</div>')


def base_map(center=CENTER, zoom=13):
    map_ = folium.Map(location=center, zoom_start=zoom, tiles="OpenStreetMap",
                      control_scale=True, prefer_canvas=True, zoom_control=False)
    map_.get_root().header.add_child(Element(
        "<style>.leaflet-top.leaflet-right{top:155px}.leaflet-bottom.leaflet-left{bottom:165px}</style>"
    ))
    return map_


def draw_cells(map_, rows, layer, selected=None):
    features = []
    for zone, r in rows.iterrows():
        ring = [[r.west,r.south],[r.east,r.south],[r.east,r.north],[r.west,r.north],[r.west,r.south]]
        features.append({"type":"Feature", "geometry":{"type":"Polygon", "coordinates":[ring]},
                         "properties":{"zone":zone, "value":round(r[layer], 2) if pd.notna(r[layer]) else None,
                                       "fill":color(r[layer],layer), "selected":zone==selected}})
    if features:
        folium.GeoJson({"type":"FeatureCollection","features":features}, name=names[layer],
            style_function=lambda f: {"color":"#123B36" if f["properties"]["selected"] else "#fff",
                "weight":2 if f["properties"]["selected"] else .65,
                "fillColor":f["properties"]["fill"], "fillOpacity":.61},
            highlight_function=lambda f: {"weight":2,"fillOpacity":.82},
            tooltip=folium.GeoJsonTooltip(fields=["zone","value"], aliases=["ID",names[layer]])).add_to(map_)


def osm_layers(map_):
    if not osm:
        return
    layers = {
        "roads": (t("Дороги", "Жолдар", "Roads"), "#617971", []),
        "buildings": (names["buildings"], "#546961", []),
        "green": (names["green"], "#087F6D", []),
    }
    for element in osm:
        tags = element.get("tags", {})
        coords = [[p["lon"], p["lat"]] for p in element.get("geometry", [])]
        if len(coords) < 2:
            continue
        if "highway" in tags:
            kind, geometry = "roads", {"type":"LineString", "coordinates":coords}
        elif len(coords) >= 4 and coords[0] == coords[-1]:
            if "building" in tags:
                kind = "buildings"
            elif any(k in tags for k in ("natural","landuse","leisure")):
                kind = "green"
            else:
                continue
            geometry = {"type":"Polygon", "coordinates":[coords]}
        else:
            continue
        layers[kind][2].append({"type":"Feature","geometry":geometry})
    for name, stroke, features in layers.values():
        if features:
            folium.GeoJson({"type":"FeatureCollection","features":features}, name=name, show=False,
                           style_function=lambda f, color=stroke: {"color":color, "weight":1.4,
                                                "fillOpacity":.45}).add_to(map_)


def flat_map_view(rows, layer, key, height=460):
    m = base_map()
    draw_cells(m, rows, layer, S.zone)
    osm_layers(m)
    for label, locations in [(names["social"], social), (t("Остановки", "Аялдамалар", "Stops"), stops)]:
        if locations:
            group = folium.FeatureGroup(name=label, show=False).add_to(m)
            for point in locations:
                folium.CircleMarker(point, radius=3, color="#123B36", fill=True).add_to(group)
    folium.LayerControl().add_to(m)
    result = st_folium(m, key=key, height=height, use_container_width=True,
                       returned_objects=["last_object_clicked"])
    clicked = result.get("last_object_clicked")
    if clicked and not rows.empty and S.get(f"click_{key}") != clicked:
        S[f"click_{key}"] = clicked
        S.zone = nearest_zone(rows, clicked["lat"], clicked["lng"])


def map_view(rows, layer, key, height=530, scenario_labels=None):
    with st.container(key="map_toolbar", horizontal=True, vertical_alignment="center", gap="medium"):
        mode = st.radio(t("Вид","Көрініс","View"), ["3D","2D"], horizontal=True,
                        label_visibility="collapsed", key=f"view_{key}")
        if mode == "3D":
            buildings = st.toggle(t("Здания","Ғимараттар","Buildings"), value=True, key=f"buildings_{key}")
            streets = st.toggle(t("Дороги","Жолдар","Streets"), value=True, key=f"streets_{key}")
            heat = st.toggle(t("Анализ","Талдау","Analysis"), value=True, key=f"grid_{key}")
        if scenario_labels:
            st.radio(t("Состояние","Күй","State"), [0, 1], horizontal=True, key="scenario_state",
                     format_func=scenario_labels.__getitem__, label_visibility="collapsed")
        with st.popover(t("Управление","Басқару","Controls"), type="tertiary"):
            st.write(t("Перетащите карту для перемещения, правой кнопкой — для наклона и поворота.",
                       "Картаны жылжыту үшін сүйреңіз, бұру мен еңкейту үшін оң батырманы қолданыңыз.",
                       "Drag to pan; right-drag to tilt and rotate."))
            st.caption(t("Контуры © OpenStreetMap contributors, высоты частично оценочные.",
                         "Контурлар © OpenStreetMap contributors, биіктіктер ішінара бағаланған.",
                         "Footprints © OpenStreetMap contributors; some building heights are estimated."))
    if mode == "2D":
        previous = S.zone
        flat_map_view(rows, layer, key, height)
        if S.zone != previous:
            st.rerun()
        return

    chart_key = f"webgl_{key}"

    def select_zone():
        selected = S[chart_key].selection.objects.get("zones", [])
        if selected and selected[0]["zone"] in rows.index:
            S.zone = selected[0]["zone"]

    scene = climate_scene(rows, layer, color, S.zone, buildings, heat, streets)
    st.pydeck_chart(scene, height=height, on_select=select_zone, key=chart_key)


def pick_zone():
    selected = st.selectbox(t("Участок", "Аймақ", "Zone"), frame.index,
                            index=int(frame.index.get_loc(S.zone)), key=f"pick_{S.page}_{S.zone}")
    S.zone = selected
    return frame.loc[selected]


def download(df, filename):
    st.download_button(t("Скачать CSV", "CSV жүктеу", "Download CSV"),
                       df.to_csv().encode("utf-8-sig"), f"{filename}.csv", "text/csv", key=filename)


def category(value):
    return categories[bucket(value, priority_edges)]


def advice(row):
    if row.shade < 25 and row.social >= 2:
        return t("Установить навесы у социальных объектов", "Әлеуметтік нысандарға қалқа орнату", "Add shade near social facilities")
    if row.green < 25:
        return t("Добавить засухоустойчивые деревья", "Қуаңшылыққа төзімді ағаштар отырғызу", "Plant drought-tolerant trees")
    return t("Соединить затенённые пешеходные участки", "Көлеңкелі жаяу жолдарды жалғау", "Connect shaded walking segments")


def summary(row):
    details = [(names[x], f"{row[x]:.1f}%") for x in ("green","shade","buildings","hard")]
    if pd.notna(row.ndvi):
        details.append((names["ndvi"], f"{row.ndvi:.2f}"))
    if pd.notna(row.lst):
        details.append((names["lst"], f"{row.lst:.1f}"))
    details.extend([(names["social"], str(int(row.social))),
                    (t("Площадь","Аудан","Area"), f"{row.area:,.0f} m²")])
    lines = "".join(f"<div><dt>{name}</dt><dd>{value}</dd></div>" for name, value in details)
    st.html(f'<section class="zone-readout"><strong>{row.name}</strong>'
            f'<div class="index"><b>{row.heat:g}</b><small>/ 100 · {names["heat"]}</small></div>'
            f'<small>{names["priority"]} · {category(row.priority)} ({row.priority:g})</small>'
            f'<dl class="zone-details">{lines}</dl></section>')


ranked = frame.sort_values("priority", ascending=False)
source = "REAL DATA · OSM + SATELLITE" if use_satellite else "SYNTHETIC DATA"
with st.container(key="map_heading"):
    st.html(f'<section class="scene-head"><h1>{t("Кызылорда","Қызылорда","Kyzylorda")}</h1>'
            f'<p>{t("Тепловая нагрузка города","Қаланың жылу жүктемесі","Urban heat load")} · {weather:g} °C '
            f'{t("сценарий","сценарий","scenario")}</p><span class="data-status">{source} · MODELLED DATA</span></section>')

map_slot = st.container(key="map_workspace")
with st.container(key="inspector_toggle"):
    st.button(t("Скрыть панель","Панельді жасыру","Hide panel") if S.inspector_open
              else t("Показать панель","Панельді көрсету","Show panel"),
              key="toggle_inspector", icon=":material/side_navigation:",
              on_click=lambda: S.update(inspector_open=not S.inspector_open))
panel = st.container(key="inspector" if S.inspector_open else "inspector_hidden")
labels_overview = [t("Участки", "Аймақтар", "Analyzed zones"), names["heat"], names["green"], names["shade"],
                   t("Высокий приоритет", "Жоғары басымдық", "High priority zones")]
values_overview = [len(frame), f"{frame.heat.mean():.1f}", f"{frame.green.mean():.1f}%",
                   f"{frame.shade.mean():.1f}%", int((frame.priority>=60).sum())]
map_rows, map_layer = frame, "heat"
map_height = 850
scenario_labels = None

with panel:
    st.subheader(t("Участок", "Аймақ", "Zone") if S.page == 0 else pages[S.page])
    if S.page == 0:
        summary(frame.loc[S.zone])
        st.caption(advice(frame.loc[S.zone]))
        st.button(t("Моделировать участок", "Аймақты модельдеу", "Simulate this zone"),
                  on_click=open_page, args=(3,), width="stretch")
        with st.expander(t("5 приоритетных зон", "Басым 5 аймақ", "Top 5 priority zones")):
            for identifier, row in ranked.head().iterrows():
                st.button(f"{identifier} · {row.priority:g}", key=f"top_{identifier}",
                          on_click=lambda zone=identifier: S.update(zone=zone), width="stretch")
        if S.scenarios:
            with st.expander(t("Недавние сценарии","Соңғы сценарийлер","Recent scenarios")):
                for item in S.scenarios[-3:][::-1]:
                    st.text(f'{item["name"]} · {item["zone"]}')

    elif S.page in (1, 5):
        if S.page == 5:
            with st.expander(t("Веса факторов", "Фактор салмақтары", "Factor weights")):
                labels = [names["heat"], t("Дефицит тени","Көлеңке тапшылығы","Shade deficit"),
                          t("Дефицит зелени","Жасыл желек тапшылығы","Vegetation deficit"),
                          names["buildings"], t("Объекты и остановки","Нысандар мен аялдамалар","Facilities and stops"),
                          names["walk_m"]]
                values = [st.slider(label, 0, 100, S.weights[i], key=f"weight{i}")
                          for i,label in enumerate(labels)]
                if sum(values) and values != S.weights:
                    S.weights = values
                    st.rerun()
                st.caption(t("Данные о населении отсутствуют. Балл доступности учитывает объекты, остановки и длину пешеходной сети.",
                             "Тұрғындар дерегі жоқ. Нысандар, аялдамалар және жаяу жол ұзындығы бағаланады.",
                             "Population data is unavailable. Facilities, stops and walkable network length contribute to priority."))
            layer = "priority"
        else:
            options = ["heat","green","buildings","shade","priority"]
            if use_satellite:
                options += ["ndvi", "lst"]
            layer = st.selectbox(t("Слой", "Қабат", "Layer"), options, index=options.index(S.layer) if S.layer in options else 0,
                                 format_func=names.get, key="layer_selector")
            S.layer = layer
        levels = {"all":t("Все", "Барлығы", "All"), "high":t("От высокого", "Жоғарыдан", "High or critical"),
                  "critical":categories[3], "medium":categories[1], "low":categories[0]}
        level = st.selectbox(names["priority"], list(levels), index=list(levels).index(S.level),
                             format_func=levels.get, key="level_selector")
        S.level = level
        limits = {"ndvi":(-1.0,1.0),"lst":(-20.0,80.0)}.get(layer,(0,100))
        lo, hi = st.slider(names[layer], *limits, limits, key=f"range_{layer}")
        priority_cut = {"all":(0,101),"high":(60,101),"critical":(75,101),"medium":(40,60),"low":(0,40)}
        a,b = priority_cut[level]
        rows = ranked[ranked[layer].between(lo, hi) & (ranked.priority>=a) & (ranked.priority<b)]
        map_rows, map_layer = rows, layer
        row = pick_zone()
        summary(row)
        st.caption(advice(row))
        if S.page == 5:
            components = priority_components(row)
            st.bar_chart(pd.Series(components, index=labels))
        st.button(t("Моделировать участок", "Аймақты модельдеу", "Simulate this zone"),
                  on_click=open_page, args=(3,))
        st.dataframe(rows[["heat","green","shade","buildings","hard","social","stop_count","walk_m","priority","ndvi","lst"]].rename(columns=names),
                     width="stretch")
        download(rows, "qala-zones")

    elif S.page == 2:
        caption = t("На карте 2D нажмите на место старта, затем на место финиша. Точки A и B можно изменить отдельно.",
                    "2D картадан бастау және аяқтау орнын ретімен таңдаңыз. A және B нүктелерін бөлек өзгерте аласыз.",
                    "In 2D, click the start and then the destination. You can also edit A or B individually.")
        st.caption(caption)
        if "route_next" in S:
            S.route_endpoint = S.pop("route_next")
        a,b = st.columns(2)
        endpoint = a.radio(t("Точка", "Нүкте", "Endpoint"), ["A","B"], horizontal=True, key="route_endpoint")
        mode = b.radio(t("Передвижение", "Қозғалыс", "Travel mode"), ["walk","bike"],
                       format_func=lambda v: t("Пешком","Жаяу","Walking") if v=="walk" else t("Велосипед","Велосипед","Cycling"),
                       horizontal=True, key="route_mode")
        sensitivity = persistent(st.slider, "route_sensitivity",
            label=t("Чувствительность к жаре","Жылуға сезімталдық","Heat sensitivity"),
            min_value=0.0, max_value=8.0)
        s,w,n,e = BOUNDS
        start = S.endpoints.get("A",(s+.007,w+.012))
        stop = S.endpoints.get("B",(n-.007,e-.012))
        m = base_map()
        draw_cells(m, frame, "heat")
        st.caption(f"A   {start[0]:.5f}, {start[1]:.5f}     |     B   {stop[0]:.5f}, {stop[1]:.5f}")
        for label, point, pin in [("A",start,"#086758"),("B",stop,"#a44331")]:
            folium.Marker(point, tooltip=label, icon=folium.DivIcon(html=
                f'<div style="background:{pin};color:white;border:2px solid white;border-radius:50%;text-align:center;width:27px;line-height:24px;font-weight:bold">{label}</div>')).add_to(m)
        results = None
        if st.button(t("Рассчитать маршруты", "Бағыттарды есептеу", "Calculate routes"), type="primary"):
            S.route_active = True
        label_a = t("Кратчайший", "Ең қысқа", "Shortest")
        label_b = t("Прохладный", "Салқын", "Coolest")
        if S.get("route_active") or len(S.endpoints) == 2:
            try:
                results = cached_route(frame, graph, start, stop, mode, sensitivity, source_key)
            except nx.NetworkXNoPath:
                st.warning(t("Выберите две разные точки рядом с доступными улицами или смените режим движения.",
                             "Көше бойынан екі бөлек нүкте таңдаңыз немесе қозғалыс түрін ауыстырыңыз.",
                             "Pick two different points near accessible streets or change travel mode."))
        if results:
            for position, anchor in zip((start,stop), results[0]["anchors"]):
                if position != anchor:
                    folium.PolyLine([position,anchor],color="#536467",weight=3,dash_array="6 5").add_to(m)
            m.fit_bounds([start,stop],padding=(75,75),max_zoom=16)
            for result, label, stroke, width in zip(results,[label_a,label_b],["#dc6425","#00886d"],[10,5]):
                group = folium.FeatureGroup(name=label).add_to(m)
                for pa,pb,segment in result["segments"]:
                    folium.PolyLine([pa,pb], color=stroke, weight=width,
                        tooltip=label, popup=f'{names["heat"]}: {segment["heat"]} · {names["shade"]}: {segment["shade"]:.1f}%').add_to(group)
        folium.LayerControl().add_to(m)
        with map_slot:
            with st.container(key="map_toolbar", horizontal=True):
                route_view = st.radio(t("Карта маршрутов","Бағыттар картасы","Route map"),
                    ["2D", "3D"], horizontal=True, label_visibility="collapsed", key="route_view")
            if route_view == "2D":
                event = st_folium(m, key="route_map", height=map_height, use_container_width=True,
                                   returned_objects=["last_clicked"])
            else:
                view_routes = [
                    {"path":[[pa[1],pa[0],9+i*2],[pb[1],pb[0],9+i*2]],
                     "color":stroke,"width":width}
                    for i,(result,stroke,width) in enumerate(zip(results or [],[[255,153,66],[53,241,170]],[6,4]))
                    for pa,pb,_ in result["segments"]]
                st.pydeck_chart(climate_scene(frame, "heat", color, None, routes=view_routes),
                                key="route3d", height=map_height)
                event = {}
        clicked = event.get("last_clicked")
        if clicked and clicked != S.get("route_click"):
            S.route_click = clicked
            p = (clicked["lat"], clicked["lng"])
            if s <= p[0] <= n and w <= p[1] <= e:
                S.endpoints[endpoint] = p
                if endpoint == "A":
                    S.route_next = "B"
                st.rerun()
            st.warning(t("Выберите точку внутри сетки.", "Тор ішіндегі нүктені таңдаңыз.", "Choose a point inside the grid."))
        if results:
            fields = ["km","minutes","heat","shade","exposure"]
            table = pd.DataFrame({label_a:{names[k]:results[0][k] for k in fields},
                                  label_b:{names[k]:results[1][k] for k in fields}})
            table[t("Разница","Айырма","Difference")] = table[label_b]-table[label_a]
            st.dataframe(table.round(2), width="stretch")
            snap_a,snap_b = results[0]["offsets"]
            st.caption(t("Пунктир — привязка к дороге, расстояние и время рассчитаны по графу.",
                         "Үзік сызық — жолға жалғау. Қашықтық пен уақыт жол желісі бойынша есептелді.",
                         "Dashed lines show snapping to streets. Distance and time use the street network.")
                       + f" A ≈ {snap_a:.0f} m · B ≈ {snap_b:.0f} m")
            if results[0]["segments"] == results[1]["segments"]:
                st.info(t("Оба критерия выбрали один путь.", "Екі критерий де бір бағытты таңдады.",
                          "Both criteria selected the same path."))
            download(table.round(3), "qala-routes")
        if not osm:
            st.caption(t("Демонстрационная дорожная сеть.", "Демонстрациялық жол желісі.", "Demonstration road network."))

    elif S.page in (3,4):
        labels = [t("Обычные деревья","Кәдімгі ағаштар","Standard trees"),
                  t("Засухоустойчивые деревья","Қуаңшылыққа төзімді ағаштар","Drought-tolerant trees"),
                  t("Навесы","Қалқалар","Shade structures"),
                  t("Зелёная зона, м²","Жасыл аймақ, м²","Green area, m²"),
                  t("Ксерофитная зона, м²","Ксерофитті аймақ, м²","Xeric area, m²")]
        zone = pick_zone()
        before_label = t("До","Дейін","Before")
        after_label = t("После","Кейін","After")
        catalog = CATALOG.copy()
        st.session_state.setdefault("catalog_values", catalog[:, :2].tolist())
        if S.page == 4:
            with st.expander(t("Редактируемый каталог · оценочные значения",
                               "Өңделетін каталог · есептік мәндер", "Editable catalogue · estimated values")):
                for i,label in enumerate(labels):
                    a,b,c = st.columns([2,1,1])
                    a.write(label)
                    for j,col in enumerate((b,c)):
                        catalog[i,j] = col.number_input(names[["cost","water"][j]],
                            min_value=0.0, max_value=1e7, value=S.catalog_values[i][j], key=f"catalog{i}_{j}")
                S.catalog_values = catalog[:, :2].tolist()
        else:
            catalog[:, :2] = S.catalog_values

        def comparison(after, cost, water, key):
            fields = ["heat","shade","green","priority","cost","water"]
            table = pd.DataFrame({
                before_label:[*[zone[x] for x in fields[:4]],0,0],
                after_label:[*[after[x] for x in fields[:4]],cost,water],
            }, index=[names[x] for x in fields])
            table[t("Разница","Айырма","Difference")] = table[after_label]-table[before_label]
            st.dataframe(table.round(2), width="stretch")
            download(table.round(2), key)
            return table

        if S.page == 3:
            st.caption(t("Выберите участок на карте. Затем добавьте деревья, навесы или зелёную зону.",
                         "Картадан аймақ таңдаңыз. Содан кейін ағаш, қалқа немесе жасыл аймақ қосыңыз.",
                         "Select a map zone, then add trees, shade structures or planted areas."))
            result_slot = st.container()

            def set_amounts(amounts):
                S.amounts = list(amounts)
                S.scenario_state = 1 if any(amounts) else 0
                for i, count in enumerate(amounts):
                    S[f"quantity{i}"] = count

            quick = t("Быстрые сценарии","Дайын сценарийлер","Quick scenarios")
            with st.expander(quick):
                presets = [
                    (t("20 засухоустойчивых деревьев","Қуаңшылыққа төзімді 20 ағаш","20 drought-tolerant trees"),[0,20,0,0,0]),
                    (t("6 навесов","6 қалқа","6 shade structures"),[0,0,6,0,0]),
                    (t("Сбросить","Тазалау","Reset"),[0,0,0,0,0]),
                ]
                for i,(label,amounts) in enumerate(presets):
                    st.button(label,key=f"scenario_preset{i}",on_click=set_amounts,args=(amounts,),width="stretch")
            for i,label in enumerate(labels):
                key = f"quantity{i}"
                S.setdefault(key, int(S.amounts[i]))
                S.amounts[i] = st.number_input(label, min_value=0, max_value=int(catalog[i,4]), key=key,
                    on_change=lambda: S.update(scenario_state=1))
            after,cost,water = simulate(zone, S.amounts, catalog, model)
            after["priority"] = round(float(index_score(after, S.weights)),1)
            with result_slot:
                st.caption(t("Расчёт для выбранного участка","Таңдалған аймақтың есебі","Selected zone estimate") + f" · {zone.name}")
                left,right = st.columns(2)
                left.metric(names["heat"],f"{zone.heat:g} → {after.heat:g}")
                right.metric(names["shade"],f"{after.shade:.1f}%",delta=f"{after.shade-zone.shade:+.1f} pp")
                st.caption(f'{names["cost"]} · {cost:,.0f}     |     {names["water"]} · {water:,.1f}')
                if any(S.amounts) and zone.heat == after.heat:
                    st.caption(t("Индекс округляется. Малые изменения могут сначала проявиться в доле тени.",
                                 "Индекс дөңгелектеледі. Шағын өзгерістер алдымен көлеңке үлесінен көрінуі мүмкін.",
                                 "The index is rounded. Small changes may first appear in shade coverage."))
            scenario_labels = [before_label, after_label]
            if S.get("scenario_state", 0) == 1:
                map_rows = frame.assign(heat=frame.heat.where(frame.index!=zone.name, after.heat))
            for field, fill in zip(("heat", "shade", "green"), ("#ef8c49", "#087F6D", "#5eaf8b")):
                initial, updated = float(zone[field]), float(after[field])
                st.markdown(
                    f'<div>{names[field]} · {initial:.1f} → {updated:.1f}</div>'
                    f'<div class="scenario-track" aria-hidden="true"><div class="scenario-bar" '
                    f'style="--before:{initial}%;--after:{updated}%;background:{fill}"></div></div>',
                    unsafe_allow_html=True,
                )
            report = comparison(after,cost,water,"qala-before-after")
            title = t("Отчёт до и после","Дейінгі және кейінгі есеп","Before and after report")
            quantities = "".join(f"<li>{escape(label)} · {count}</li>"
                                 for label,count in zip(labels,S.amounts) if count)
            content = (f'<!doctype html><html><meta charset="utf-8"><title>QalaTwin · {title}</title>'
                       '<style>body{font:16px/1.5 system-ui;max-width:820px;margin:4rem auto;padding:0 1rem}'
                       'table{border-collapse:collapse}th,td{padding:.5rem;border-bottom:1px solid #c2d2ce}'
                       'h1{color:#123b36}</style>'
                       f'<h1>QalaTwin · {title}</h1><p>{zone.name} · {escape(source)} · {weather:g} °C</p>'
                       f'<ul>{quantities}</ul>{report.round(2).to_html()}<p>MODELLED DATA</p></html>')
            st.download_button(f"{title} · HTML",content,"qala-before-after.html","text/html")
            with st.form("save_scenario", clear_on_submit=True):
                name = st.text_input(t("Название сценария","Сценарий атауы","Scenario name"), max_chars=80)
                save = st.form_submit_button(t("Сохранить сценарий","Сценарийді сақтау","Save scenario"),
                                             disabled=len(S.scenarios) >= MAX_SCENARIOS)
            if save and not name.strip():
                st.warning(t("Укажите название сценария.","Сценарийдің атауын енгізіңіз.","Enter a scenario name."))
            if save and name.strip():
                S.scenarios.append(dict(name=name.strip(), zone=zone.name,
                    date=datetime.now(timezone.utc).isoformat(), amounts=dict(zip(labels,S.amounts)),
                    before={key:float(zone[key]) for key in METRICS},
                    after={key:float(after[key]) for key in METRICS},
                    cost=float(cost), water=float(water),
                    source=source))
                st.success(t("Сценарий добавлен. Для доступа после перезагрузки откройте архив.",
                             "Сценарий қосылды. Қайта жүктегеннен кейін ашу үшін мұрағатты пайдаланыңыз.",
                             "Scenario added. Use the archive to recover it after reload."))
            with st.expander(t("Архив сценариев","Сценарийлер мұрағаты","Scenario archive"),
                             key="archive_panel", on_change="rerun"):
                def add_archive(extra):
                    known = {(item["name"],item["zone"],item["date"]) for item in S.scenarios}
                    new = []
                    for item in extra:
                        identity = (item["name"],item["zone"],item["date"])
                        if identity not in known:
                            new.append(item)
                            known.add(identity)
                    if len(S.scenarios) + len(new) > MAX_SCENARIOS:
                        raise ValueError("Scenario limit exceeded")
                    S.scenarios.extend(new)
                    st.success(t("Сценарии восстановлены.", "Сценарийлер қалпына келтірілді.", "Scenarios restored."))

                if enabled():
                    if st.button(t("Сохранить на сервере","Серверге сақтау","Save to cloud"),
                                 disabled=not S.scenarios or S.get("archived_count") == len(S.scenarios)):
                        try:
                            S.recovery_code = store_scenarios(S.scenarios)
                            S.archived_count = len(S.scenarios)
                        except (BlobError, ValueError):
                            st.error(t("Не удалось сохранить архив.","Мұрағат сақталмады.","Could not save the archive."))
                    if S.get("recovery_code"):
                        st.caption(t("Сохраните закрытый код восстановления. Он даёт доступ к архиву.",
                                     "Қалпына келтіру кодын сақтаңыз. Код мұрағатқа қол жеткізуге мүмкіндік береді.",
                                     "Keep this recovery code private. It grants access to the archive."))
                        st.code(S.recovery_code, language=None)
                    with st.form("cloud_recovery", clear_on_submit=True):
                        code = st.text_input(t("Код восстановления","Қалпына келтіру коды","Recovery code"),type="password",max_chars=43)
                        if st.form_submit_button(t("Открыть архив","Мұрағатты ашу","Restore archive")):
                            try:
                                add_archive(restore_scenarios(code.strip()))
                            except (BlobError, ValueError):
                                st.error(t("Архив или код недоступен.","Мұрағат не код қолжетімсіз.","Archive or code unavailable."))
                uploaded = st.file_uploader(t("Импорт JSON","JSON импорттау","Import JSON"), type=["json"],
                                            max_upload_size=1, key="scenario_import")
                if uploaded and st.button(t("Добавить сценарии","Сценарийлерді қосу","Add scenarios")):
                    try:
                        add_archive(read_archive(uploaded.getvalue()))
                    except (ValueError, OverflowError):
                        st.error(t("Архив некорректен или превышен лимит.", "Мұрағат жарамсыз немесе шектен асады.",
                                   "The archive is invalid or exceeds the limit."))
                if S.scenarios:
                    st.download_button(t("Скачать архив JSON","JSON мұрағатын жүктеу","Download JSON archive"),
                                       json.dumps(S.scenarios,ensure_ascii=False,allow_nan=False),
                                       "qala-scenarios.json","application/json")
            if S.scenarios:
                options = list(range(len(S.scenarios)))
                chosen = st.multiselect(t("Сравнить сценарии","Сценарийлерді салыстыру","Compare scenarios"),
                           options, default=options[-2:], format_func=lambda i: f'{S.scenarios[i]["name"]} · {S.scenarios[i]["zone"]} · {i+1}')
                selected = [S.scenarios[i] for i in chosen]
                if selected:
                    report = pd.DataFrame([dict(name=x["name"],zone=x["zone"],date=x["date"],cost=x["cost"],
                        water=x["water"], heat_before=x["before"]["heat"], heat_after=x["after"]["heat"],
                        shade_after=x["after"]["shade"], green_after=x["after"]["green"]) for x in selected])
                    st.dataframe(report.rename(columns=names),hide_index=True,width="stretch")
                    st.download_button(t("Скачать сценарии JSON","Сценарийлерді JSON жүктеу","Download scenarios JSON"),
                                       json.dumps(selected, ensure_ascii=False, indent=2, default=float),
                                       "qala-scenarios.json","application/json")
        else:
            a,b,c = st.columns(3)
            budget = persistent(a.number_input, "opt_budget", label=names["cost"], min_value=0, max_value=100_000_000, step=50000)
            water_limit = persistent(b.number_input, "opt_water", label=names["water"], min_value=0, max_value=100_000, step=10)
            target = persistent(c.slider, "opt_target",
                label=t("Цель снижения индекса","Индексті азайту мақсаты","Target index reduction"), min_value=0, max_value=50)
            enabled = persistent(st.multiselect, "opt_types",
                label=t("Доступные объекты","Қолжетімді нысандар","Available interventions"),
                options=list(range(len(labels))), format_func=labels.__getitem__)
            st.caption(t("Целочисленная модель максимизирует эффект озеленения и тени в пределах лимитов.",
                        "Бүтінсанды модель лимиттер аясында көгалдандыру мен көлеңке әсерін арттырады.",
                        "Integer optimization maximizes a vegetation and shade proxy within both limits."))
            inputs = (zone.name, budget, water_limit, target, tuple(enabled),
                      tuple(map(tuple, catalog)), S.size, weather, source_key)
            if st.button(t("Оптимизировать","Оңтайландыру","Optimize"),type="primary"):
                S.optimization_request = inputs
            if S.get("optimization_request") == inputs:
                policies = {
                    t("Обычное озеленение","Кәдімгі көгалдандыру","Conventional greening"): {0,3},
                    t("Водосбережение","Суды үнемдеу","Water-efficient greening"): {1,4},
                    t("Гибрид","Аралас","Hybrid"): {1,2,4},
                    t("Все объекты","Барлық нысандар","All available objects"): set(range(len(labels))),
                }
                variants, allocations = [], {}
                for label, allowed in policies.items():
                    try:
                        counts,after,cost,water,optimal = optimize(zone,catalog,budget,water_limit,
                            [i in enabled and i in allowed for i in range(len(labels))], model)
                    except ValueError:
                        continue
                    after["priority"] = round(float(index_score(after,S.weights)),1)
                    cooling = float(zone.heat-after.heat)
                    shade_area = float(counts @ catalog[:,3])
                    proxy = float(counts @ (.81*catalog[:,2]+.55*catalog[:,3]))
                    allocations[label] = (counts,after,cost,water,optimal)
                    variants.append(dict(strategy=label,cost=cost,water=water,shade_area=shade_area,
                                         cooling=cooling,cooling_per_million=cooling*1e6/cost if cost else None,
                                         proxy=proxy))
                if variants:
                    strategy = t("Вариант","Нұсқа","Strategy")
                    area_label = t("Добавленная тень, м²","Қосымша көлеңке, м²","Added shade, m²")
                    cooling_label = t("Снижение индекса","Индекстің төмендеуі","Index reduction")
                    value_label = t("Снижение / млн ₸","Төмендеу / млн ₸","Reduction per M₸")
                    report = pd.DataFrame(variants).set_index("strategy")
                    best = report.sort_values(["proxy","cooling","water"],ascending=[False,False,True]).index[0]
                    st.markdown(f'**{t("Рекомендация","Ұсыныс","Recommended")}** · {best}')
                    visible = report.drop(columns="proxy").rename(columns={**names,"shade_area":area_label,
                                                                          "cooling":cooling_label,
                                                                          "cooling_per_million":value_label})
                    st.dataframe(visible.rename_axis(strategy).round(2), width="stretch")
                    download(visible.round(3),"qala-optimization-variants")
                    chosen = st.selectbox(strategy, list(allocations), index=list(allocations).index(best),
                                          key="optimization_variant")
                    counts,after,cost,water,optimal = allocations[chosen]
                    st.metric(cooling_label, f"{zone.heat-after.heat:g}")
                    st.caption(f'{t("Остаток бюджета","Бюджет қалдығы","Budget remaining")} · {budget-cost:,.0f} ₸   |   '
                               f'{t("Остаток воды","Су лимитінің қалдығы","Water remaining")} · {water_limit-water:,.1f} L/day')
                    if zone.heat-after.heat < target:
                        st.warning(t("Расчётное снижение ниже заданной цели.", "Есептік төмендеу мақсаттан аз.",
                                     "Predicted reduction falls below the target."))
                    if not optimal:
                        st.info(t("Показана допустимая комбинация.", "Жарамды комбинация көрсетілген.",
                                  "A feasible combination is shown."))
                    quantity = t("Количество","Саны","Quantity")
                    report = pd.DataFrame({quantity:counts,names["cost"]:counts*catalog[:,0],
                                           names["water"]:counts*catalog[:,1]},index=labels)
                    st.dataframe(report,width="stretch")
                    download(report,"qala-interventions")
                    comparison(after,cost,water,"qala-optimization")
                else:
                    st.error(t("Решение недоступно.","Шешім қолжетімсіз.","No solution is available."))

    else:
        st.subheader("Random Forest Regressor")
        st.write(t("Модель обучена на 4200 синтетических записях. Метрики рассчитаны по отложенной выборке (25%).",
                   "Модель 4200 синтетикалық жазбада оқытылды. Метрикалар бөлек 25% жиында есептелді.",
                   "The model was trained on a synthetic dataset of 4,200 rows. Metrics use a held-out 25% test split."))
        for col,(name,value) in zip(st.columns(3),metrics.items()):
            col.metric(name,f"{value:.3f}")
        st.warning(t("Метрики ML относятся к синтетическому тесту. Калибровка теплового индекса требует измерений в нескольких участках города.",
                     "ML көрсеткіштері синтетикалық тестке қатысты. Жылу индексін калибрлеу үшін қаланың бірнеше аймағынан өлшемдер қажет.",
                     "ML metrics use a synthetic test. Calibrating the heat index requires measurements across multiple city zones."))
        with st.expander(t("Источники и геоданные","Дереккөздер және геодеректер","Sources and geodata")):
            for title, item in [("Sentinel-2 · NDVI", archive["sentinel"]), ("Landsat 9 · LST", archive["landsat"])]:
                st.write(f'{title} · {item["date"][:10]} · {item["resolution"]} m')
                st.caption(f'{item["id"]} · ☁ {item["cloud"]:.2f}%')
            st.caption(t("LST — температура поверхности в момент съёмки. Для Landsat тепловое разрешение 100 м, сетка продукта 30 м.",
                         "LST — түсірілім кезіндегі беткі температура. Landsat: 100 м жылулық ажыратымдылық, өнім торы 30 м.",
                         "LST is surface temperature at overpass. Landsat thermal resolution is 100 m, on a 30 m product grid."))
            samples = frame[["heat","lst"]].dropna()
            if len(samples) > 2:
                rho = samples.corr(method="spearman").iloc[0,1]
                st.metric(t("Ранговая связь индекса с LST","Индекс пен LST рангтік байланысы",
                            "Heat index–LST rank association"), f"ρ = {rho:.2f}", help=t(
                            "Сопоставление двух разных величин по ячейкам, без калибровки по LST.",
                            "Екі бөлек шаманы ұяшықтар бойынша салыстыру, LST арқылы калибрлеу жоқ.",
                            "Compares distinct quantities across cells; LST was not used for calibration."))
            st.write("ERA5 · Open-Meteo · " + archive["weather"]["time"])
            w = archive["weather"]
            st.dataframe(pd.Series({
                t("Воздух, °C","Ауа, °C","Air, °C"):w["temperature_2m"],
                t("Влажность, %","Ылғалдылық, %","Humidity, %"):w["relative_humidity_2m"],
                t("Ветер, км/ч","Жел, км/сағ","Wind, km/h"):w["wind_speed_10m"],
                t("Солнечная радиация, Вт/м²","Күн радиациясы, Вт/м²","Solar radiation, W/m²"):w["shortwave_radiation"],
            }),width="stretch")
            if archive["station"]:
                st.write("UAOO · " + archive["station"]["time"])
                st.write(f'{archive["station"]["air_c"]:.1f} °C · {archive["station"]["wind_ms"]:.1f} m/s')
                st.caption(t("Фактическое измерение NOAA на станции аэропорта за пределами сетки.",
                             "NOAA-ның тордан тыс әуежай станциясындағы нақты өлшемі.",
                             "NOAA field observation at the airport station outside the analytical grid."))
        with st.expander(t("Полевые измерения","Далалық өлшемдер","Field measurements")):
            st.caption(t("Загрузите CSV из трёх или более ячеек. Измерения воздуха, влажности и тени должны быть сделаны в пределах 30 минут. Время указывайте с часовым поясом.",
                         "Кемінде үш ұяшықтың CSV файлын жүктеңіз. Ауа, ылғалдылық және көлеңке өлшемдерінің аралығы 30 минуттан аспасын. Уақыт белдеуін көрсетіңіз.",
                         "Upload a CSV covering three or more cells within 30 minutes. Include the timezone in timestamps."))
            st.caption(t("Установите температурный сценарий на время замеров. Сравнение проверяет ранжирование индекса по Humidex, а не прогноз температуры воздуха.",
                         "Температура сценарийін өлшеу уақытына қойыңыз. Салыстыру индекс ретін Humidex бойынша тексереді.",
                         "Match the temperature scenario to the campaign. This compares index rankings with Humidex."))
            st.download_button(t("Шаблон CSV","CSV үлгісі","CSV template"),",".join(COLUMNS)+"\n","qala-field.csv","text/csv")
            measurements = st.file_uploader(t("Измерения CSV","Өлшемдер CSV","Measurement CSV"),type="csv",max_upload_size=1)
            if measurements is not None:
                try:
                    paired, rho, error = validate_measurements(measurements.getvalue(),frame)
                except (ValueError, UnicodeError, OverflowError):
                    st.error(t("Проверьте столбцы, единицы, координаты, часовой пояс и окно замеров.",
                               "Бағандарды, өлшем бірліктерін, координаттарды, уақыт белдеуін және өлшеу аралығын тексеріңіз.",
                               "Check the columns, units, coordinates, timezone and sampling window."))
                else:
                    left,right = st.columns(2)
                    left.metric("Spearman ρ",f"{rho:.2f}" if pd.notna(rho) else "—")
                    right.metric(t("MAE тени, п.п.","Көлеңке MAE, п.т.","Shade MAE, pp"),f"{error:.1f}")
                    visible = paired.rename(columns={**names,"humidex":"Humidex",
                        "shade_pct": t("Измеренная тень, %","Өлшенген көлеңке, %","Measured shade, %")})
                    st.dataframe(visible.round(2),width="stretch")
                    download(visible,"qala-field-validation")
        chart = pd.DataFrame({"feature":[names[k] for k in FEATURES],"weight":model.feature_importances_}).sort_values("weight")
        st.bar_chart(chart, x="feature", y="weight", horizontal=True, color="#087F6D",
                     x_label=t("Важность","Маңыздылық","Importance"), y_label="")
        zone = pick_zone()
        gain = st.slider(t("Дополнительная тень, п.п.","Қосымша көлеңке, п.т.","Additional shade, pp"),0,60,15)
        adjusted = zone[FEATURES].copy()
        adjusted["shade"] = min(100,adjusted.shade+gain)
        st.metric(names["heat"], f'{model.predict(pd.DataFrame([adjusted]))[0]:.1f}',
                  delta=f'{model.predict(pd.DataFrame([adjusted]))[0]-zone.heat:+.1f}',delta_color="inverse")
        table = {
            "GIS": t("Сетка, пересечения полигонов OSM и оценка покрытий", "Тор, OSM полигондары және жабынды бағалау",
                     "Grid, OSM polygon intersections and coverage estimates"),
            "Machine Learning": t("Оценка теплового индекса","Жылу индексін бағалау","Heat load prediction"),
            "Dijkstra": t("Расстояние и взвешенная по жаре стоимость пути","Қашықтық пен жылуға түзетілген жол құны",
                          "Distance and heat-weighted routing costs"),
            "MILP": t("Количество объектов при лимитах воды и бюджета","Су және бюджет лимиттеріне сай нысандар саны",
                      "Intervention counts under water and budget caps"),
        }
        st.dataframe(pd.Series(table),width="stretch")

with map_slot:
    if S.page != 2:
        map_view(map_rows, map_layer, "city", map_height, scenario_labels)
    with st.container(key="city_strip", horizontal=True, gap=None):
        for i, (name, value) in enumerate(zip(labels_overview, values_overview)):
            st.button(f"**{value}**  \n{name}", key=f"metric{i}", width="stretch", on_click=open_page,
                      args=(5 if i == 4 else 1, ["heat","heat","green","shade","priority"][i],
                            "high" if i == 4 else "all"))
    if S.page != 2:
        with st.container(key="map_legend", horizontal=True):
            legend(map_layer)
