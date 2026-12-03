"""``make verify-audit``: recompute the audit hash chain and report the result.

    python -m app.audit [--db PATH]

Exits 0 if the chain is intact, 1 if any record was altered, removed or reordered.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlmodel import Session

from app.audit.log import verify
from app.config import get_settings
from app.db import init_db, make_engine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=None, help="SQLite file (default: PG_DB_PATH)")
    args = parser.parse_args(argv)
    db_path = args.db or get_settings().db_path
    if not db_path.is_file():
        print(f"No database at {db_path}. Run: make seed", file=sys.stderr)
        return 1
    engine = make_engine(db_path)
    init_db(engine)
    with Session(engine) as session:
        result = verify(session)
    if result.ok:
        print(f"Audit chain OK: {result.records} records, head {result.head_hash}")
        return 0
    print(f"Audit chain FAILED at record {result.first_bad_seq}: {result.reason}\n"
          f"{result.records} records verified before it, last good hash {result.head_hash}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
