"""Seed (or reset and seed) one demo day.

Usage:
    python -m scripts.seed                 # reset schema, seed tomorrow
    python -m scripts.seed --date 2026-12-28
    python -m scripts.seed --no-reset      # only if the date is empty

The data lives in data/seed.yaml and is entirely mock.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml

from app.config import DATA_DIR
from app.db.postgres import PostgresStore
from app.domain.schemas import SLOT_CODES

SEED_PATH = DATA_DIR / "seed.yaml"


class SeedError(Exception):
    pass


def load_seed(path: Path | None = None) -> dict[str, Any]:
    return yaml.safe_load((path or SEED_PATH).read_text(encoding="utf-8"))


def seed_day(
    store: PostgresStore, visit_date: date, seed: dict[str, Any] | None = None
) -> dict[str, int]:
    """Insert technicians, capacity, customers, visits, waiting list and held slots.

    The visit_date must not have any visits yet. Technicians (by name) and
    customers (by phone) already in the database are reused, so several dates
    can be seeded without duplicating them.
    """
    seed = seed or load_seed()
    day_start = datetime.combine(visit_date, time.min)

    with store._tx() as conn:  # noqa: SLF001 - single transaction for a clean seed
        existing = conn.execute(
            "SELECT COUNT(*) AS n FROM visits WHERE visit_date = %s", (visit_date,)
        ).fetchone()["n"]
        if existing:
            raise SeedError(f"{visit_date.isoformat()} already has {existing} visits; reset first")

        tech_ids: dict[str, int] = {}
        for tech in seed["technicians"]:
            # A second seeded date reuses the same technicians (no duplicate rows).
            existing_tech = conn.execute(
                "SELECT id FROM technicians WHERE name = %s ORDER BY id LIMIT 1",
                (tech["name"],),
            ).fetchone()
            if existing_tech:
                tech_id = existing_tech["id"]
            else:
                tech_id = conn.execute(
                    "INSERT INTO technicians (name) VALUES (%s) RETURNING id",
                    (tech["name"],),
                ).fetchone()["id"]
            tech_ids[tech["key"]] = tech_id
            for slot in tech["slots"]:
                if slot not in SLOT_CODES:
                    raise SeedError(f"Unknown slot code {slot!r} for technician {tech['key']}")
                conn.execute(
                    "INSERT INTO technician_slots (technician_id, visit_date, slot_code) "
                    "VALUES (%s, %s, %s)",
                    (tech_id, visit_date, slot),
                )

        customer_ids: dict[str, int] = {}
        for key, customer in seed["customers"].items():
            # Customers are identified by phone; a later seeded date reuses
            # them and refreshes the mock profile fields from seed.yaml.
            row = conn.execute(
                """
                INSERT INTO customers (name, phone, language, do_not_call)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (phone) DO UPDATE
                SET name = EXCLUDED.name,
                    language = EXCLUDED.language,
                    do_not_call = EXCLUDED.do_not_call
                RETURNING id
                """,
                (
                    customer["name"],
                    customer["phone"],
                    customer.get("language", "en"),
                    bool(customer.get("do_not_call", False)),
                ),
            ).fetchone()
            customer_ids[key] = row["id"]

        visit_count = 0
        for visit in seed["visits"]:
            row = conn.execute(
                """
                INSERT INTO visits (customer_id, visit_date, appliance, problem, landmark, status)
                VALUES (%s, %s, %s, %s, %s, 'pending') RETURNING id
                """,
                (
                    customer_ids[visit["customer"]],
                    visit_date,
                    visit["appliance"],
                    visit.get("problem"),
                    visit.get("landmark"),
                ),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO schedule
                    (technician_id, visit_date, slot_code, visit_id, status, reason)
                VALUES (%s, %s, %s, %s, 'held', %s)
                """,
                (
                    tech_ids[visit["technician"]],
                    visit_date,
                    visit["slot"],
                    row["id"],
                    "seed: reserved for tomorrow's visit, awaiting confirmation",
                ),
            )
            visit_count += 1

        waiting_count = 0
        for entry in seed["waiting_list"]:
            row = conn.execute(
                """
                INSERT INTO visits (customer_id, visit_date, appliance, status, requested_slot)
                VALUES (%s, %s, %s, 'waiting', %s) RETURNING id
                """,
                (
                    customer_ids[entry["customer"]],
                    visit_date,
                    entry["appliance"],
                    entry["requested_slot"],
                ),
            ).fetchone()
            added_at = day_start - timedelta(hours=int(entry.get("added_hours_before_day", 24)))
            conn.execute(
                """
                INSERT INTO waiting_list (visit_id, priority, added_at, status)
                VALUES (%s, %s, %s, 'waiting')
                """,
                (row["id"], int(entry["priority"]), added_at),
            )
            waiting_count += 1

        capacity = conn.execute(
            "SELECT COUNT(*) AS n FROM technician_slots WHERE visit_date = %s", (visit_date,)
        ).fetchone()["n"]

    return {
        "visit_date": visit_date,
        "technicians": len(tech_ids),
        "capacity": capacity,
        "visits": visit_count,
        "waiting_list": waiting_count,
        "customers": len(customer_ids),
    }


def reset_and_seed(store: PostgresStore, visit_date: date) -> dict[str, Any]:
    """Drop the schema, apply migrations and seed the day."""
    store.reset_schema()
    applied = store.migrate()
    summary = seed_day(store, visit_date)
    return {**summary, "migrations": applied}


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the Shramii demo day")
    parser.add_argument("--date", help="visit date (YYYY-MM-DD), default tomorrow")
    parser.add_argument("--no-reset", action="store_true", help="do not drop existing tables")
    args = parser.parse_args(argv)

    from app.config import get_settings

    visit_date = date.fromisoformat(args.date) if args.date else date.today() + timedelta(days=1)
    store = PostgresStore(get_settings().postgres_dsn)
    try:
        if args.no_reset:
            store.migrate()
            summary = seed_day(store, visit_date)
        else:
            summary = reset_and_seed(store, visit_date)
        printable = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in summary.items()}
        print(json.dumps(printable, indent=2))
    except SeedError as exc:
        print(f"seed error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
