"""History store. SQLite by default (zero setup on a laptop), Postgres via
TRANSIT_DATABASE_URL for the always-on deployment. Raw feed snapshots are
kept alongside the cleaned rows so any ingest bug can be replayed.
"""
from __future__ import annotations

from sqlalchemy import (Column, Integer, MetaData, String, Table, Text,
                        create_engine, func, select)
from sqlalchemy.pool import StaticPool

from .config import DATABASE_URL
from .schemas import (RailPrediction, StationInfo, StationStatus,
                      TripStopTime, VehiclePosition)

metadata = MetaData()

raw_snapshots = Table(
    "raw_snapshots", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("source", String(64), nullable=False),
    Column("fetched_at", String(40), nullable=False),
    Column("payload", Text, nullable=False),
)

stations = Table(
    "stations", metadata,
    Column("station_id", String(64), primary_key=True),
    Column("name", Text, nullable=False),
    Column("short_name", String(32)),
    Column("lat", String(24), nullable=False),
    Column("lon", String(24), nullable=False),
    Column("capacity", Integer),
    Column("region_id", String(32)),
    Column("updated_at", String(40), nullable=False),
)

station_status = Table(
    "station_status", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station_id", String(64), nullable=False, index=True),
    Column("fetched_at", String(40), nullable=False, index=True),
    Column("num_bikes_available", Integer, nullable=False),
    Column("num_ebikes_available", Integer, nullable=False),
    Column("num_docks_available", Integer, nullable=False),
    Column("is_installed", Integer, nullable=False),
    Column("is_renting", Integer, nullable=False),
    Column("is_returning", Integer, nullable=False),
    Column("last_reported", Integer),
)

vehicle_positions = Table(
    "vehicle_positions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("vehicle_id", String(64), nullable=False, index=True),
    Column("trip_id", String(64)),
    Column("route_id", String(32), index=True),
    Column("direction_id", Integer),
    Column("stop_id", String(32)),
    Column("timestamp", Integer),
    Column("fetched_at", String(40), nullable=False, index=True),
)

trip_stop_times = Table(
    "trip_stop_times", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("trip_id", String(64), index=True),
    Column("route_id", String(32)),
    Column("stop_id", String(32)),
    Column("arrival_time", Integer),
    Column("departure_time", Integer),
    Column("fetched_at", String(40), nullable=False, index=True),
)

rail_predictions = Table(
    "rail_predictions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station_code", String(8), nullable=False, index=True),
    Column("station_name", Text, nullable=False),
    Column("line", String(8), nullable=False),
    Column("destination", Text, nullable=False),
    Column("minutes", String(8), nullable=False),
    Column("grp", String(8)),
    Column("fetched_at", String(40), nullable=False, index=True),
)


class TransitDB:
    """Thin repository over the store. All inserts take the pydantic models
    from schemas.py, so rows are validated before they land."""

    def __init__(self, url: str = DATABASE_URL):
        self.url = url
        if url in (":memory:", "sqlite://", "sqlite:///:memory:"):
            self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                                        poolclass=StaticPool)
        else:
            self.engine = create_engine(url)
        metadata.create_all(self.engine)

    def close(self):
        self.engine.dispose()

    # -- writes ---------------------------------------------------------

    def record_snapshot(self, source: str, fetched_at: str, payload: bytes) -> None:
        with self.engine.begin() as conn:
            conn.execute(raw_snapshots.insert().values(
                source=source, fetched_at=fetched_at,
                payload=payload.decode("utf-8", errors="replace")))

    def upsert_stations(self, rows: list[StationInfo], updated_at: str) -> None:
        with self.engine.begin() as conn:
            for r in rows:
                values = dict(station_id=r.station_id, name=r.name, short_name=r.short_name,
                              lat=str(r.lat), lon=str(r.lon), capacity=r.capacity,
                              region_id=r.region_id, updated_at=updated_at)
                existing = conn.execute(
                    select(stations.c.station_id).where(
                        stations.c.station_id == r.station_id)).first()
                if existing:
                    conn.execute(stations.update().where(
                        stations.c.station_id == r.station_id).values(**values))
                else:
                    conn.execute(stations.insert().values(**values))

    def insert_station_status(self, rows: list[StationStatus]) -> int:
        if not rows:
            return 0
        with self.engine.begin() as conn:
            conn.execute(station_status.insert(), [r.model_dump() for r in rows])
        return len(rows)

    def insert_vehicle_positions(self, rows: list[VehiclePosition]) -> int:
        if not rows:
            return 0
        with self.engine.begin() as conn:
            conn.execute(vehicle_positions.insert(), [r.model_dump() for r in rows])
        return len(rows)

    def insert_trip_stop_times(self, rows: list[TripStopTime]) -> int:
        if not rows:
            return 0
        with self.engine.begin() as conn:
            conn.execute(trip_stop_times.insert(), [r.model_dump() for r in rows])
        return len(rows)

    def insert_predictions(self, rows: list[RailPrediction]) -> int:
        if not rows:
            return 0
        # A retry of an identical station snapshot is a no-op. Compare the
        # whole batch, including multiplicity: two real trains can share every
        # prediction field, so DISTINCT on read would lose valid arrivals.
        columns = ("station_code", "station_name", "line", "destination",
                   "minutes", "grp", "fetched_at")
        from collections import Counter
        batches: dict[tuple[str, str], list[dict]] = {}
        for r in rows:
            values = {"station_code": r.station_code, "station_name": r.station_name,
                      "line": r.line, "destination": r.destination,
                      "minutes": r.minutes, "grp": r.group,
                      "fetched_at": r.fetched_at}
            batches.setdefault((r.station_code, r.fetched_at), []).append(values)
        inserted = 0
        with self.engine.begin() as conn:
            for (station, fetched), batch in batches.items():
                existing = conn.execute(select(rail_predictions).where(
                    (rail_predictions.c.station_code == station)
                    & (rail_predictions.c.fetched_at == fetched))).mappings().all()
                wanted = Counter(tuple(r[c] for c in columns) for r in batch)
                present = Counter(tuple(r[c] for c in columns) for r in existing)
                if wanted == present:
                    continue
                conn.execute(rail_predictions.insert(), batch)
                inserted += len(batch)
        return inserted

    # -- reads ----------------------------------------------------------

    def latest_station_status(self, station_id: str | None = None,
                              limit: int = 1000) -> list[dict]:
        # Replayed older snapshots should not displace fresher data. Break
        # timestamp ties by insertion ID so each station still counts once.
        latest = select(
            station_status.c.station_id,
            func.max(station_status.c.fetched_at).label("fetched_at"),
        ).group_by(station_status.c.station_id)
        if station_id:
            latest = latest.where(station_status.c.station_id == station_id)
        latest = latest.subquery()
        winners = (select(func.max(station_status.c.id).label("id"))
                   .select_from(station_status.join(
                       latest, (station_status.c.station_id == latest.c.station_id)
                       & (station_status.c.fetched_at == latest.c.fetched_at)))
                   .group_by(station_status.c.station_id).subquery())
        q = (select(station_status, stations.c.name, stations.c.lat, stations.c.lon,
                    stations.c.capacity)
             .select_from(station_status.join(
                 winners, station_status.c.id == winners.c.id)
             .join(stations, stations.c.station_id == station_status.c.station_id,
                   isouter=True)))
        q = q.limit(limit)
        with self.engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(q)]

    def latest_vehicle_positions(self, limit: int = 500) -> list[dict]:
        latest = select(func.max(vehicle_positions.c.fetched_at)).scalar_subquery()
        q = select(vehicle_positions).where(
            vehicle_positions.c.fetched_at == latest).limit(limit)
        with self.engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(q)]

    def station_history(self, station_id: str, limit: int = 200) -> list[dict]:
        q = (select(station_status)
             .where(station_status.c.station_id == station_id)
             .order_by(station_status.c.fetched_at.desc()).limit(limit))
        with self.engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(q)]

    def source_status(self) -> dict:
        out = {}
        with self.engine.connect() as conn:
            for row in conn.execute(
                    select(raw_snapshots.c.source,
                           func.max(raw_snapshots.c.fetched_at),
                           func.count()).group_by(raw_snapshots.c.source)):
                out[row[0]] = {"last_fetch": row[1], "snapshots": row[2]}
            counts = {
                "station_status_rows": conn.execute(
                    select(func.count()).select_from(station_status)).scalar(),
                "stations": conn.execute(
                    select(func.count()).select_from(stations)).scalar(),
                "vehicle_position_rows": conn.execute(
                    select(func.count()).select_from(vehicle_positions)).scalar(),
                "prediction_rows": conn.execute(
                    select(func.count()).select_from(rail_predictions)).scalar(),
            }
        return {"sources": out, "rows": counts}

    def station_status_in_window(self, since_iso: str,
                                 station_id: str | None = None) -> list[dict]:
        """Status rows fetched at or after ``since_iso``, oldest first."""
        q = (select(station_status)
             .where(station_status.c.fetched_at >= since_iso)
             .order_by(station_status.c.fetched_at.asc()))
        if station_id:
            q = q.where(station_status.c.station_id == station_id)
        with self.engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(q)]

    def predictions_in_window(self, since_iso: str,
                              station_code: str | None = None) -> list[dict]:
        """Prediction rows fetched at or after ``since_iso``, oldest first."""
        q = (select(rail_predictions)
             .where(rail_predictions.c.fetched_at >= since_iso)
             .order_by(rail_predictions.c.fetched_at.asc()))
        if station_code:
            q = q.where(rail_predictions.c.station_code == station_code)
        with self.engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(q)]

    def latest_predictions(self) -> list[dict]:
        """Each station's most recent prediction snapshot."""
        latest = select(rail_predictions.c.station_code,
                        func.max(rail_predictions.c.fetched_at).label("mf")
                        ).group_by(rail_predictions.c.station_code).subquery()
        q = rail_predictions.select().join(
            latest,
            (rail_predictions.c.station_code == latest.c.station_code)
            & (rail_predictions.c.fetched_at == latest.c.mf))
        with self.engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(q)]

    def search_stations(self, name_query: str, limit: int = 10) -> list[dict]:
        """Bikeshare stations whose name contains the query (case-insensitive).

        LIKE wildcards in the query are escaped so a search for "10%" or
        "a_b" matches those characters literally.
        """
        pattern = (name_query.replace("\\", "\\\\")
                             .replace("%", "\\%")
                             .replace("_", "\\_"))
        q = (select(stations)
             .where(stations.c.name.ilike(f"%{pattern}%", escape="\\"))
             .order_by(stations.c.name).limit(limit))
        with self.engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(q)]
