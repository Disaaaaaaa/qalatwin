from datetime import datetime, timezone
import json
from pathlib import Path

import folium
from branca.element import Element
import networkx as nx
import pandas as pd
import requests
import streamlit as st
from streamlit_folium import st_folium

from city_view import climate_scene

from engine import (BOUNDS, CATALOG, CENTER, FEATURES, city, fetch_osm, index_score,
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
                       amounts=[10, 10, 2, 0, 0], endpoints={}, real=False,
                       size=12, weather=39, weights=[40, 25, 20], inspector_open=True,
                       route_sensitivity=3.0, opt_budget=1_500_000, opt_water=200,
                       opt_target=5, opt_types=list(range(5))).items():
    st.session_state.setdefault(key, value)
S = st.session_state

for widget_key in ("route_endpoint", "route_mode", "route_view", "scenario_name", "scenario_state"):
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
    persistent(st.toggle, "real", label=t("Загрузить объекты OSM", "OSM нысандарын жүктеу", "Load OSM features"))
    persistent(st.slider, "size", label=t("Ячеек по каждой оси", "Әр осьтегі ұяшық", "Cells along each axis"),
               min_value=6, max_value=22)
    persistent(st.slider, "weather", label=t("Температурный сценарий, °C", "Температура сценарийі, °C", "Temperature scenario, °C"),
               min_value=25, max_value=45)


@st.cache_resource
def get_model():
    return model_bundle()


@st.cache_data(ttl=86400, show_spinner=False)
def get_osm():
    return fetch_osm()


@st.cache_data(max_entries=16, show_spinner=False)
def dataset(size, weather, osm, _model):
    return city(size, weather, _model, osm)


@st.cache_data(max_entries=24, show_spinner=False)
def cached_route(frame, _graph, start, stop, mode, sensitivity, real_network=False):
    return route(frame, _graph, start, stop, mode, sensitivity)


model, metrics = get_model()
osm = None
if S.real:
    try:
        with st.spinner(t("Загрузка OpenStreetMap…", "OpenStreetMap жүктелуде…", "Loading OpenStreetMap…")):
            osm = get_osm()
    except (requests.RequestException, ValueError):
        st.warning(t("Overpass недоступен. Включены демонстрационные данные.",
                     "Overpass қолжетімсіз. Демонстрациялық деректер қосылды.",
                     "Overpass is unavailable. Demonstration data is active."))
frame, graph, social, stops = dataset(S.size, S.weather, osm, model)
frame["priority"] = index_score(frame, S.weights).round(1)
if S.zone not in frame.index:
    S.zone = frame.heat.idxmax()

names = {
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


def color(value, layer):
    if layer == "priority":
        return priority_colors[bucket(value, priority_edges)]
    if layer in ("green", "shade"):
        return list(reversed(heat_colors))[bucket(value, heat_edges)]
    return heat_colors[bucket(value, heat_edges)]


def legend(layer):
    colors = [color(i, layer) for i in ([0,40,60,75] if layer == "priority" else [0,25,45,60,75])]
    labels = categories if layer == "priority" else ["0–24", "25–44", "45–59", "60–74", "75–100"]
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
                         "properties":{"zone":zone, "value":round(r[layer], 1),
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
    details.extend([(names["social"], str(int(row.social))),
                    (t("Площадь","Аудан","Area"), f"{row.area:,.0f} m²")])
    lines = "".join(f"<div><dt>{name}</dt><dd>{value}</dd></div>" for name, value in details)
    st.html(f'<section class="zone-readout"><strong>{row.name}</strong>'
            f'<div class="index"><b>{row.heat:g}</b><small>/ 100 · {names["heat"]}</small></div>'
            f'<small>{names["priority"]} · {category(row.priority)} ({row.priority:g})</small>'
            f'<dl class="zone-details">{lines}</dl></section>')


ranked = frame.sort_values("priority", ascending=False)
source = "REAL DATA · OSM" if osm else "SYNTHETIC DATA"
with st.container(key="map_heading"):
    st.html(f'<section class="scene-head"><h1>{t("Кызылорда","Қызылорда","Kyzylorda")}</h1>'
            f'<p>{t("Тепловая нагрузка города","Қаланың жылу жүктемесі","Urban heat load")} · {S.weather} °C '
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
                labels = [names["heat"], t("Дефицит тени", "Көлеңке тапшылығы", "Shade deficit"), names["social"]]
                values = [c.slider(label, 0, 100, S.weights[i], key=f"weight{i}")
                          for i,(c,label) in enumerate(zip(st.columns(3), labels))]
                if sum(values) and values != S.weights:
                    S.weights = values
                    st.rerun()
                st.caption(t("Данные о населении отсутствуют. Социальный балл: 18 за объект, максимум 100.",
                             "Тұрғындар дерегі жоқ. Әлеуметтік ұпай: нысанға 18, шегі 100.",
                             "Population data is unavailable. Social score is 18 per facility, capped at 100."))
            layer = "priority"
        else:
            options = ["heat","green","buildings","shade","priority"]
            layer = st.selectbox(t("Слой", "Қабат", "Layer"), options, index=options.index(S.layer),
                                 format_func=names.get, key="layer_selector")
            S.layer = layer
        levels = {"all":t("Все", "Барлығы", "All"), "high":t("От высокого", "Жоғарыдан", "High or critical"),
                  "critical":categories[3], "medium":categories[1], "low":categories[0]}
        level = st.selectbox(names["priority"], list(levels), index=list(levels).index(S.level),
                             format_func=levels.get, key="level_selector")
        S.level = level
        lo, hi = st.slider(names[layer], 0, 100, (0,100), key=f"range_{layer}")
        priority_cut = {"all":(0,101),"high":(60,101),"critical":(75,101),"medium":(40,60),"low":(0,40)}
        a,b = priority_cut[level]
        rows = ranked[ranked[layer].between(lo, hi) & (ranked.priority>=a) & (ranked.priority<b)]
        map_rows, map_layer = rows, layer
        row = pick_zone()
        summary(row)
        st.caption(advice(row))
        if S.page == 5:
            components = [row.heat, 100-row.shade, min(100,18*row.social)]
            st.bar_chart(pd.Series(components, index=labels))
        st.button(t("Моделировать участок", "Аймақты модельдеу", "Simulate this zone"),
                  on_click=open_page, args=(3,))
        st.dataframe(rows[["heat","green","shade","buildings","hard","social","priority"]].rename(columns=names),
                     width="stretch")
        download(rows, "qala-zones")

    elif S.page == 2:
        caption = t("Выберите точку A или B и нажмите на карту.", "A не B нүктесін таңдап, картаны басыңыз.",
                    "Select endpoint A or B, then click the map.")
        st.caption(caption)
        a,b,c = st.columns(3)
        endpoint = a.radio(t("Точка", "Нүкте", "Endpoint"), ["A","B"], horizontal=True, key="route_endpoint")
        mode = b.radio(t("Передвижение", "Қозғалыс", "Travel mode"), ["walk","bike"],
                       format_func=lambda v: t("Пешком","Жаяу","Walking") if v=="walk" else t("Велосипед","Велосипед","Cycling"),
                       horizontal=True, key="route_mode")
        sensitivity = persistent(c.slider, "route_sensitivity",
            label=t("Чувствительность к жаре","Жылуға сезімталдық","Heat sensitivity"),
            min_value=0.0, max_value=8.0)
        s,w,n,e = BOUNDS
        start = S.endpoints.get("A",(s+.007,w+.012))
        stop = S.endpoints.get("B",(n-.007,e-.012))
        m = base_map()
        draw_cells(m, frame, "heat")
        for label, point in [("A",start),("B",stop)]:
            folium.Marker(point, tooltip=label, icon=folium.DivIcon(html=
                f'<div style="background:#123B36;color:white;border-radius:50%;text-align:center;width:25px;line-height:25px">{label}</div>')).add_to(m)
        results = None
        if st.button(t("Рассчитать маршруты", "Бағыттарды есептеу", "Calculate routes"), type="primary"):
            S.route_request = (start, stop, mode, sensitivity, S.size, S.weather, bool(osm))
        label_a = t("Кратчайший", "Ең қысқа", "Shortest")
        label_b = t("Прохладный", "Салқын", "Coolest")
        if S.get("route_request") == (start, stop, mode, sensitivity, S.size, S.weather, bool(osm)):
            try:
                results = cached_route(frame, graph, start, stop, mode, sensitivity, bool(osm))
            except nx.NetworkXNoPath:
                st.warning(t("Между выбранными точками нет связного пути для этого режима.",
                             "Бұл режимде нүктелер арасында жол жоқ.", "No connected path for this travel mode."))
        if results:
            for result, label, stroke, width in zip(results,[label_a,label_b],["#e6813e","#087F6D"],[9,5]):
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
                st.rerun()
            st.warning(t("Выберите точку внутри сетки.", "Тор ішіндегі нүктені таңдаңыз.", "Choose a point inside the grid."))
        if results:
            fields = ["km","minutes","heat","shade","exposure"]
            table = pd.DataFrame({label_a:{names[k]:results[0][k] for k in fields},
                                  label_b:{names[k]:results[1][k] for k in fields}})
            table[t("Разница","Айырма","Difference")] = table[label_b]-table[label_a]
            st.dataframe(table.round(2), width="stretch")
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
            def reset():
                S.amounts = [0] * len(labels)
                for i in range(len(labels)):
                    S.pop(f"quantity{i}", None)

            st.button(t("Сбросить", "Тазалау", "Reset"), on_click=reset)
            S.amounts = [st.number_input(label, 0, int(catalog[i,4]), int(S.amounts[i]), key=f"quantity{i}")
                         for i, label in enumerate(labels)]
            after,cost,water = simulate(zone, S.amounts, catalog, model)
            after["priority"] = round(float(index_score(after, S.weights)),1)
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
            comparison(after,cost,water,"qala-before-after")
            name = st.text_input(t("Название сценария","Сценарий атауы","Scenario name"), max_chars=80, key="scenario_name")
            if st.button(t("Сохранить сценарий","Сценарийді сақтау","Save scenario"), disabled=not name.strip()):
                S.scenarios.append(dict(name=name.strip(), zone=zone.name,
                    date=datetime.now(timezone.utc).isoformat(), amounts=dict(zip(labels,S.amounts)),
                    before=zone.to_dict(), after=after.to_dict(), cost=float(cost), water=float(water),
                    source=source))
                st.success(t("Сценарий сохранён в этой сессии.", "Сценарий осы сессияда сақталды.",
                             "Scenario saved for this session."))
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
                      tuple(map(tuple, catalog)), S.size, S.weather, bool(osm))
            if st.button(t("Оптимизировать","Оңтайландыру","Optimize"),type="primary"):
                S.optimization_request = inputs
            if S.get("optimization_request") == inputs:
                try:
                    counts,after,cost,water,optimal = optimize(zone,catalog,budget,water_limit,
                                                            [i in enabled for i in range(len(labels))],model)
                except ValueError:
                    st.error(t("Решение недоступно.","Шешім қолжетімсіз.","No solution is available."))
                else:
                    after["priority"] = round(float(index_score(after,S.weights)),1)
                    reduction = zone.heat-after.heat
                    st.metric(t("Снижение индекса","Индекстің төмендеуі","Index reduction"), f"{reduction:g}")
                    if reduction < target:
                        st.warning(t("Расчётное снижение ниже заданной цели.", "Есептік төмендеу мақсаттан аз.",
                                     "Predicted reduction falls below the target."))
                    if not optimal:
                        st.info(t("Показана допустимая комбинация.", "Жарамды комбинация көрсетілген.",
                                  "A feasible combination is shown."))
                    quantity = t("Количество","Саны","Quantity")
                    report = pd.DataFrame({quantity:counts,names["cost"]:counts*catalog[:,0],
                                           names["water"]:counts*catalog[:,1]},index=labels)
                    st.dataframe(report, width="stretch")
                    download(report,"qala-interventions")
                    comparison(after,cost,water,"qala-optimization")

    else:
        st.subheader("Random Forest Regressor")
        st.write(t("Модель обучена на 4200 синтетических записях. Метрики рассчитаны по отложенной выборке (25%).",
                   "Модель 4200 синтетикалық жазбада оқытылды. Метрикалар бөлек 25% жиында есептелді.",
                   "The model was trained on a synthetic dataset of 4,200 rows. Metrics use a held-out 25% test split."))
        for col,(name,value) in zip(st.columns(3),metrics.items()):
            col.metric(name,f"{value:.3f}")
        st.warning(t("Для оценки реального микроклимата нужны независимые полевые измерения. "
                     "Спутниковые продукты Sentinel-2 и Landsat и фактическая метеорология в этой версии отсутствуют.",
                     "Нақты микроклиматты бағалау үшін тәуелсіз далалық өлшеулер қажет. Бұл нұсқада Sentinel-2, Landsat және нақты метеодеректер жоқ.",
                     "Real-world performance requires independent field measurements. Sentinel-2, Landsat and observed weather are unavailable in this version."))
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
