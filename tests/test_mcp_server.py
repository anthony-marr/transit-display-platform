import asyncio
import datetime as dt
import json

import pytest

from transit_platform.mcp_server import create_server
from transit_platform.schemas import RailPrediction, StationInfo, StationStatus


@pytest.fixture
def mcp(db):
    now = dt.datetime.now(dt.timezone.utc)
    ts = now.isoformat()
    db.upsert_stations([StationInfo(station_id="st01", name="10th & U St NW",
                                    lat=38.9, lon=-77.0, capacity=20)], ts)
    db.insert_station_status([
        StationStatus(station_id="st01", fetched_at=ts,
                      num_bikes_available=7, num_docks_available=13)])
    db.insert_predictions([
        RailPrediction(station_code="E03", station_name="U Street", line="GR",
                       destination="Greenbelt", minutes="4", group="1",
                       fetched_at=ts),
        RailPrediction(station_code="E03", station_name="U Street", line="GR",
                       destination="Branch Av", minutes="6", group="2",
                       fetched_at=ts),
    ])
    return create_server(db=db)


def _call(mcp, name, args=None):
    content = asyncio.run(mcp.call_tool(name, args or {}))
    return json.loads(content[0].text)


def test_tools_registered(mcp):
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert names == {
        "get_train_arrivals", "get_station_headways", "get_rail_bunching",
        "get_rail_lines", "get_bikeshare_summary", "get_bikeshare_movers",
        "find_bike_stations", "get_bike_station_stats",
    }


def test_get_train_arrivals(mcp):
    out = _call(mcp, "get_train_arrivals", {"station_code": "e03"})
    assert out["station_code"] == "E03"
    assert len(out["trains"]) == 2
    assert out["as_of"] is not None
    assert out["stale"] is False


def test_arrivals_use_the_requested_stations_latest_snapshot(db):
    for station, time, destination, minutes, group in (
        ("E03", "12:00", "Greenbelt", "8", "1"),
        ("E03", "12:01", "Greenbelt", "BRD", "1"),
        ("E04", "12:02", "Branch Av", "4", "2"),
    ):
        db.insert_predictions([RailPrediction(
            station_code=station, station_name=station, line="GR",
            destination=destination, minutes=minutes, group=group,
            fetched_at=f"2026-12-21T{time}:00+00:00")])

    server = create_server(db=db)
    def trains_only(code):
        out = _call(server, "get_train_arrivals", {"station_code": code})
        return {k: out[k] for k in ("station_code", "as_of", "trains")}

    assert trains_only("e03") == {
        "station_code": "E03",
        "as_of": "2026-12-21T12:01:00+00:00",
        "trains": [{"line": "GR", "destination": "Greenbelt",
                    "minutes": "BRD", "group": "1"}],
    }
    assert trains_only("Z99") == {
        "station_code": "Z99", "as_of": None, "trains": [],
    }


def test_arrivals_flag_an_old_snapshot_as_stale(db):
    # An empty poll stores no rows, so the last trains seen stay "latest".
    old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)
    db.insert_predictions([RailPrediction(
        station_code="E03", station_name="U Street", line="GR",
        destination="Greenbelt", minutes="2", group="1",
        fetched_at=old.isoformat())])
    db.insert_predictions([])

    out = _call(create_server(db=db), "get_train_arrivals",
                {"station_code": "E03"})
    assert out["stale"] is True
    assert out["age_seconds"] >= 3 * 60 * 60


def test_headways_and_bunching(mcp):
    out = _call(mcp, "get_station_headways",
                {"station_code": "E03", "minutes": 60})
    assert out["station_code"] == "E03"
    assert out["snapshots"] == 1
    out = _call(mcp, "get_rail_bunching")
    assert "bunches" in out and "gaps" in out


def test_bike_tools(mcp):
    out = _call(mcp, "get_bikeshare_summary")
    assert out["total_bikes_available"] == 7
    out = _call(mcp, "find_bike_stations", {"name": "U St"})
    assert out["stations"][0]["station_id"] == "st01"
    out = _call(mcp, "get_bike_station_stats",
                {"station_id": "st01", "minutes": 60})
    assert out["samples"] == 1
    out = _call(mcp, "get_bikeshare_movers", {"minutes": 60})
    assert out["movers"] == []  # one sample only
