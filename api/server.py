"""ASGI entrypoint for Vercel's Python runtime."""

import os
from pathlib import Path

import streamlit as st
from starlette.responses import Response
from starlette.routing import Route

from map_geometry import LAYERS, geometry_version, layer_response

os.environ["QALATWIN_REMOTE_GEOMETRY"] = "1"


async def geometry(request):
    name = request.path_params["name"]
    if name not in LAYERS or request.path_params["version"] != geometry_version():
        return Response(status_code=404)
    raw, packed = layer_response(name)
    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "Vary": "Accept-Encoding",
    }
    if "gzip" in request.headers.get("accept-encoding", "").lower():
        headers["Content-Encoding"] = "gzip"
        raw = packed
    return Response(raw, media_type="application/json", headers=headers)


app = st.App(Path(__file__).resolve().parents[1] / "app.py",
             routes=[Route("/map-data/{version}/{name}.json", geometry)])
