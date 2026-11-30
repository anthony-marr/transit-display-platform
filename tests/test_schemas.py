"""Tests for the boundary schemas: bounds, defaults, and verbatim fields."""
import datetime as dt

import pytest
from pydantic import ValidationError

from transit_platform.schemas import (
    FeedEvent,
    RailPrediction,
    StationInfo,
    StationStatus,
    utcnow_iso,
)


def test_utcnow_iso_is_timezone_aware_utc():
    parsed = dt.datetime.fromisoformat(utcnow_iso())
    assert parsed.utcoffset() == dt.timedelta(0)


def test_station_info_accepts_coordinate_bounds():
    for lat, lon in ((90, 180), (-90, -180)):
        s = StationInfo(station_id="1", name="A", lat=lat, lon=lon)
        assert (s.lat, s.lon) == (lat, lon)


def test_station_info_rejects_out_of_range_coordinates():
    for lat, lon in ((90.1, 0), (-90.1, 0), (0, 180.1), (0, -180.1)):
        with pytest.raises(ValidationError):
            StationInfo(station_id="1", name="A", lat=lat, lon=lon)


def test_station_info_optional_fields_default_to_none():
    s = StationInfo(station_id="1", name="A", lat=38.9, lon=-77.0)
    assert s.short_name is None
    assert s.capacity is None
    assert s.region_id is None


def test_station_status_defaults():
    s = StationStatus(
        station_id="1", fetched_at="t", num_bikes_available=3,
        num_docks_available=5,
    )
    assert s.num_ebikes_available == 0
    assert (s.is_installed, s.is_renting, s.is_returning) == (1, 1, 1)
    assert s.last_reported is None


def test_station_status_rejects_negative_counts():
    with pytest.raises(ValidationError):
        StationStatus(station_id="1", fetched_at="t",
                      num_bikes_available=-1, num_docks_available=0)
    with pytest.raises(ValidationError):
        StationStatus(station_id="1", fetched_at="t",
                      num_bikes_available=0, num_docks_available=-1)


def test_rail_prediction_keeps_minutes_verbatim():
    for minutes in ("3", "BRD", "ARR", "---"):
        p = RailPrediction(
            station_code="K01", station_name="Metro Center", line="RD",
            destination="Glenmont", minutes=minutes, fetched_at="t",
        )
        assert p.minutes == minutes


def test_feed_event_defaults_are_not_shared_between_instances():
    a = FeedEvent(type="hello", ts="t")
    b = FeedEvent(type="hello", ts="t")
    assert a.source == "transit-platform"
    assert a.data == {}
    a.data["x"] = 1
    assert b.data == {}
