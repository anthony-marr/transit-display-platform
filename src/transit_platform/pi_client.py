"""Thin display client. Subscribes to the platform feed and renders each
event as text. On the Raspberry Pi this is where the LED matrix hooks in -
the hardware stays a dumb front end, all data work happens in the service.
"""
from __future__ import annotations

import argparse
import json
import time

from websockets.exceptions import ConnectionClosed, InvalidHandshake
from websockets.sync.client import connect

MAX_RETRY_SECONDS = 30


def _minutes_text(minutes) -> str:
    """WMATA "Min" verbatim is a number, "ARR"/"BRD", or "---" (no
    estimate). Only real numbers get a " min" suffix."""
    text = str(minutes).strip().upper()
    if text in {"ARR", "BRD"}:
        return text
    if text in {"---", ""}:
        return "no estimate"
    return f"{text} min"


def render_event(event: dict) -> str:
    """One line per event. Replace with LED matrix rendering on the Pi."""
    kind = event.get("type")
    data = event.get("data", {})
    if kind == "hello":
        return (f"connected: platform v{data.get('version')} "
                f"(rail {data.get('rail')}, bikes {data.get('bike_filter')})")
    if kind == "bikeshare_status":
        stations = data.get("stations", [])
        if not stations:
            return "bikes: no followed stations reporting"
        if len(stations) <= 10:
            return " | ".join(
                f"bikes {s['station_id'][:8]}: {s['num_bikes_available']} bikes, "
                f"{s['num_docks_available']} docks" for s in stations)
        return (f"bikes: {data.get('stations_updated')} stations, "
                f"{data.get('total_bikes_available')} bikes available")
    if kind == "rail_vehicles":
        by_line: dict[str, int] = {}
        for v in data.get("vehicles", []):
            by_line[v.get("route_id") or "?"] = by_line.get(v.get("route_id") or "?", 0) + 1
        return "trains: " + ", ".join(f"{k} x{n}" for k, n in sorted(by_line.items()))
    if kind == "rail_predictions":
        lines = [f"{data.get('station_code')}: {p['line']} -> {p['destination']} "
                 f"{_minutes_text(p['minutes'])}" for p in data.get("predictions", [])]
        return " | ".join(lines) if lines else f"{data.get('station_code')}: no predictions"
    if kind == "error":
        return f"ingest warning: {data.get('poller')} poll failed (kept retrying)"
    return f"{kind}: {json.dumps(data)[:200]}"


def follow(url: str, connect=connect, sleep=time.sleep) -> None:
    """Render the feed forever. A display is left unattended, so a server
    restart or network drop means reconnect with backoff, not exit."""
    delay = 1
    while True:
        try:
            with connect(url) as ws:
                while True:
                    event = json.loads(ws.recv())
                    print(render_event(event), flush=True)
                    delay = 1
        except (OSError, InvalidHandshake, ConnectionClosed):
            print(f"feed unavailable, retrying in {delay}s", flush=True)
            sleep(delay)
            delay = min(delay * 2, MAX_RETRY_SECONDS)


def main():
    parser = argparse.ArgumentParser(description="Display client for the transit platform feed")
    parser.add_argument("--url", default="ws://localhost:8000/ws/feed",
                        help="feed URL of a running transit-server")
    parser.add_argument("--station", action="append", default=[],
                        help="bikeshare station id to follow; repeatable")
    args = parser.parse_args()
    url = args.url
    if args.station:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}stations={','.join(args.station)}"
    follow(url)


if __name__ == "__main__":
    main()
