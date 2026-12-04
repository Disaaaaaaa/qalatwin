"""Portable, bounded archives for saved scenarios."""
import json
from datetime import datetime
from math import isfinite

MAX_SCENARIOS = 100
MAX_BYTES = 512 * 1024
METRICS = ("heat", "shade", "green", "priority")


def read_archive(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Archive exceeds size limit")
    rows = json.loads(raw)
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SCENARIOS:
        raise ValueError("Unsupported scenario archive")

    def number(value, upper):
        if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= upper:
            raise ValueError("Invalid scenario value")
        return value

    clean = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid scenario")
        name, zone, date = (row.get(k) for k in ("name", "zone", "date"))
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
                or not isinstance(zone, str) or len(zone) != 7
                or not zone.startswith("QT-") or not zone[3:].isascii() or not zone[3:].isdigit()
                or not isinstance(date, str) or len(date) > 40):
            raise ValueError("Invalid scenario metadata")
        datetime.fromisoformat(date)
        normalized = dict(name=name.strip(), zone=zone, date=date,
                          cost=number(row.get("cost"), 1e12), water=number(row.get("water"), 1e12))
        for state in ("before", "after"):
            if not isinstance(row.get(state), dict):
                raise ValueError("Invalid scenario measurements")
            normalized[state] = {key: number(row[state].get(key), 100) for key in METRICS}
        amounts = row.get("amounts")
        if not isinstance(amounts, dict) or len(amounts) > 5:
            raise ValueError("Invalid scenario interventions")
        if any(not isinstance(key,str) or len(key) > 80 or type(value) is not int
               or not 0 <= value <= 3500 for key,value in amounts.items()):
            raise ValueError("Invalid scenario quantities")
        normalized["amounts"] = amounts
        source = row.get("source", "")
        if not isinstance(source, str) or len(source) > 80:
            raise ValueError("Invalid scenario source")
        normalized["source"] = source
        clean.append(normalized)
    return clean
