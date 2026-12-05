"""Compare map predictions with synchronized, independent field observations."""
from io import BytesIO
from math import exp

import numpy as np
import pandas as pd

from engine import BOUNDS, nearest_zone

COLUMNS = ["timestamp", "latitude", "longitude", "air_c", "rh_pct", "shade_pct"]


def validate_measurements(raw, frame):
    if len(raw) > 256*1024:
        raise ValueError("CSV exceeds 256 KiB")
    table = pd.read_csv(BytesIO(raw), encoding="utf-8-sig")
    if list(table) != COLUMNS or not 3 <= len(table) <= 2000:
        raise ValueError("Unexpected columns or row count")
    values = table[COLUMNS[1:]].apply(pd.to_numeric, errors="raise")
    s,w,n,e = BOUNDS
    limits = [(s,n),(w,e),(-40,60),(0,100),(0,100)]
    if not all(values[column].between(*bounds).all() for column,bounds in zip(values,limits)):
        raise ValueError("Coordinates or measurements are out of range")
    if not table.timestamp.astype(str).str.contains(r"(?:Z|[+-]\d\d:\d\d)$", regex=True).all():
        raise ValueError("Timestamps must include their time zone")
    timestamp = pd.to_datetime(table.timestamp, utc=True, format="ISO8601", errors="raise")
    # A time window is shared by every site in a campaign. Use a single snapshot per comparison.
    if timestamp.max() - timestamp.min() > pd.Timedelta(minutes=30):
        raise ValueError("Measurements must be within 30 minutes")
    values["zone"] = [nearest_zone(frame, lat, lon) for lat,lon in zip(values.latitude,values.longitude)]
    values["humidex"] = [
        temp + 5/9*(6.112 * exp(17.67*temp/(temp+243.5))*rh/100 - 10)
        for temp,rh in zip(values.air_c,values.rh_pct)
    ]
    reference = values.groupby("zone")[["humidex","shade_pct"]].mean()
    if len(reference) < 3:
        raise ValueError("At least three distinct grid cells are required")
    paired = reference.join(frame[["heat","shade"]])
    rank = paired["heat"].rank().corr(paired.humidex.rank()) if paired.heat.nunique() > 1 and paired.humidex.nunique() > 1 else np.nan
    shade_mae = (paired.shade-paired.shade_pct).abs().mean()
    return paired, float(rank), float(shade_mae)
