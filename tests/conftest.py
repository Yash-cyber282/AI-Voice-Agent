"""Shared pytest fixtures.

Database tests run against REAL PostgreSQL and MongoDB.

* If ``TEST_POSTGRES_DSN`` / ``TEST_MONGO_URI`` are exported, they are used.
* Otherwise the fixtures start private throwaway instances: PostgreSQL through
  the optional ``pgserver`` package and MongoDB through a local ``mongod``
  binary (``TEST_MONGOD_PATH`` or ``PATH``).  ``pytest.importorskip``-style
  skips with a clear reason happen only when neither option exists.
* The standard setup is ``docker compose up -d`` plus the two variables from
  ``.env.example``; see README.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")
# Tests stay offline even when the developer's .env has live tracing keys.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGSMITH_API_KEY"] = ""

from app.db.mongo import MongoStore  # noqa: E402
from app.db.postgres import PostgresStore  # noqa: E402
from scripts.seed import seed_day  # noqa: E402

#: Fixed visit date used by tests so assertions are deterministic.
TEST_DAY = date(2026, 12, 28)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _find_mongod() -> str | None:
    candidates = [os.environ.get("TEST_MONGOD_PATH") or "", shutil.which("mongod") or ""]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


@pytest.fixture(scope="session")
def _postgres_server() -> Iterator[str]:
    env_dsn = os.environ.get("TEST_POSTGRES_DSN")
    if env_dsn:
        yield env_dsn
        return
    try:
        import pgserver
    except ImportError:
        pytest.skip(
            "PostgreSQL not available: run `docker compose up -d postgres` and export "
            "TEST_POSTGRES_DSN, or `pip install pgserver` for a private local instance"
        )
    pgdata = Path(tempfile.mkdtemp(prefix="shramii_pg_"))
    server = pgserver.get_server(pgdata, cleanup_mode="delete")
    yield server.get_uri()


@pytest.fixture(scope="session")
def _mongo_server() -> Iterator[str]:
    env_uri = os.environ.get("TEST_MONGO_URI")
    if env_uri:
        yield env_uri
        return
    mongod = _find_mongod()
    if not mongod:
        pytest.skip(
            "MongoDB not available: run `docker compose up -d mongo` and export TEST_MONGO_URI, "
            "or set TEST_MONGOD_PATH to a local mongod binary"
        )
    from pymongo import MongoClient

    port = _free_port()
    dbpath = tempfile.mkdtemp(prefix="shramii_mongo_")
    proc = subprocess.Popen(
        [mongod, "--dbpath", dbpath, "--port", str(port), "--bind_ip", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    uri = f"mongodb://127.0.0.1:{port}/"
    deadline = time.time() + 60
    try:
        while True:
            try:
                MongoClient(uri, serverSelectionTimeoutMS=500).admin.command("ping")
                break
            except Exception:
                if time.time() > deadline or proc.poll() is not None:
                    raise RuntimeError("mongod did not start") from None
                time.sleep(0.5)
        yield uri
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover
            proc.kill()
        shutil.rmtree(dbpath, ignore_errors=True)


@pytest.fixture
def store(_postgres_server: str) -> Iterator[PostgresStore]:
    """A clean, migrated PostgreSQL store for one test."""
    pg = PostgresStore(_postgres_server, max_pool_size=10)
    pg.reset_schema()
    pg.migrate()
    try:
        yield pg
    finally:
        pg.close()


@pytest.fixture
def seeded(store: PostgresStore) -> date:
    """The store with one full seeded demo day (TEST_DAY)."""
    seed_day(store, TEST_DAY)
    return TEST_DAY


@pytest.fixture
def mongo(_mongo_server: str) -> Iterator[MongoStore]:
    """A MongoStore bound to a fresh, uniquely named database."""
    client = MongoStore(_mongo_server, f"shramii_test_{uuid.uuid4().hex[:10]}", timeout_ms=500)
    client.ensure_indexes()
    try:
        yield client
    finally:
        client._client.drop_database(client.db_name)  # noqa: SLF001 - test cleanup
        client.close()
