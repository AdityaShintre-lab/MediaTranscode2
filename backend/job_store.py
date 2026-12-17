import json
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock, Timeout
from sqlalchemy import Column, Float, MetaData, String, Table, Text, create_engine, delete, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError


class JobStoreError(RuntimeError):
    pass


metadata = MetaData()
job_records = Table(
    "mediatranscode_jobs", metadata,
    Column("job_id", String(64), primary_key=True),
    Column("created_at", Float, nullable=False),
    Column("payload", Text, nullable=False),
    Column("retry", Text),
)


class JobStore:
    """Transactional job ledger for the current single-processor architecture."""

    def __init__(self, database_url):
        url = make_url(database_url)
        self.file_lock = None
        self.connection = None
        self.engine = None
        try:
            if url.get_backend_name() == "sqlite":
                if not url.database or url.database == ":memory:":
                    raise JobStoreError("The job database must be a persistent SQLite file.")
                path = Path(url.database).resolve()
                path.parent.mkdir(parents=True, exist_ok=True)
                self.file_lock = FileLock(str(path) + ".lock")
                self.file_lock.acquire(timeout=0)
                url = url.set(database=str(path))
            elif url.get_backend_name() == "postgresql" or url.drivername == "postgres":
                url = url.set(drivername="postgresql+psycopg")
            else:
                raise JobStoreError("Use SQLite or PostgreSQL for the job database.")
            self.engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
            if url.get_backend_name() == "postgresql":
                self.connection = self.engine.connect()
                acquired = self.connection.execute(text("SELECT pg_try_advisory_lock(7465386052034971)")).scalar_one()
                self.connection.commit()
                if not acquired:
                    raise JobStoreError("Another MediaTranscode processor owns this database.")
            with self.transaction() as connection:
                metadata.create_all(connection)
        except (SQLAlchemyError, OSError, Timeout, JobStoreError) as error:
            self.close()
            raise JobStoreError("Could not open the job database exclusively.") from error

    @contextmanager
    def transaction(self):
        if self.connection is not None:
            if self.connection.invalidated or self.connection.closed:
                raise JobStoreError("The PostgreSQL processor lock was lost; restart the service.")
            with self.connection.begin():
                yield self.connection
        else:
            with self.engine.begin() as connection:
                yield connection

    def read(self):
        try:
            with self.transaction() as connection:
                rows = connection.execute(select(job_records).order_by(job_records.c.created_at, job_records.c.job_id)).mappings()
                return [{
                    "job": json.loads(row["payload"]), "created_at": row["created_at"],
                    "retry": json.loads(row["retry"]) if row["retry"] else None,
                } for row in rows]
        except (SQLAlchemyError, ValueError) as error:
            raise JobStoreError("Could not read the job database.") from error

    def write(self, records=(), *, deleted=()):
        try:
            entries = [{
                "job_id": record["job"]["id"],
                "created_at": record["created_at"],
                "payload": json.dumps(record["job"], allow_nan=False),
                "retry": json.dumps(record["retry"], allow_nan=False) if record.get("retry") else None,
            } for record in records]
            ids = {*deleted, *(entry["job_id"] for entry in entries)}
            if not ids:
                return
            with self.transaction() as connection:
                connection.execute(delete(job_records).where(job_records.c.job_id.in_(ids)))
                if entries:
                    connection.execute(insert(job_records), entries)
        except (SQLAlchemyError, ValueError, TypeError) as error:
            raise JobStoreError("Could not save job state.") from error

    def close(self):
        if self.connection is not None:
            try:
                if not self.connection.invalidated and not self.connection.closed:
                    self.connection.execute(text("SELECT pg_advisory_unlock(7465386052034971)"))
                    self.connection.commit()
            except SQLAlchemyError:
                self.connection.invalidate()
            finally:
                self.connection.close()
                self.connection = None
        if self.engine is not None:
            self.engine.dispose()
            self.engine = None
        if self.file_lock is not None:
            self.file_lock.release()
            self.file_lock = None
