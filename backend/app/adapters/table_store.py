"""The one place that opens the tables of a spreadsheet to answer a question.

app.rag.table_sql checks a query before it gets here. This module does not rely on that. Whatever
the query says, SQLite itself allows only this:
- the file is opened read-only;
- an authorizer permits reading the named tables and calling the listed functions. Without it a
  read-only connection could still attach another database and read that;
- a query that runs too long is interrupted, and no single value can grow large;
- a name between double quotes is always a column. SQLite would otherwise take a misspelt column for
  a text, and answer with that text on every row.
"""

import asyncio
import logging
import sqlite3
import time
from collections.abc import Collection
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SECONDS = 2.0
# How often the clock is looked at, in steps of SQLite's own machine.
STEPS = 10_000
MAX_VALUE_BYTES = 1_000_000

FUNCTIONS = frozenset(
    "count sum total avg min max group_concat string_agg abs round ceil ceiling floor sign mod"
    " pow power sqrt length lower upper trim ltrim rtrim substr substring replace instr like glob"
    " coalesce ifnull nullif iif typeof date time datetime julianday strftime unixepoch"
    " current_date current_time current_timestamp printf format concat concat_ws"
    " row_number rank dense_rank percent_rank cume_dist ntile lag lead first_value last_value"
    " nth_value".split()
)


class QueryFailed(Exception):
    """`code`: "failed" when SQLite could not make sense of the query, with its reason in `detail`;
    "blocked" when the query asked for something it may not do; "timeout"."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Found:
    columns: tuple[str, ...]
    rows: list[tuple]
    # There are more rows than were asked for.
    more: bool = False
    # Of all rows. None: they could not be counted in time.
    total: int | None = None


async def query(
    path: Path,
    tables: Collection[str],
    sql: str,
    count_sql: str,
    most: int,
    seconds: float = SECONDS,
) -> Found:
    """`sql` asks for one row more than `most`. Only when that row is there does `count_sql` run, to
    count all of them, with a time limit of its own. Raises QueryFailed."""
    return await asyncio.to_thread(_query, path, tables, sql, count_sql, most, seconds)


def _query(
    path: Path, tables: Collection[str], sql: str, count_sql: str, most: int, seconds: float
) -> Found:
    try:
        with closing(connect(path, tables)) as db:
            _limit(db, seconds)
            cursor = db.execute(sql)
            rows = cursor.fetchmany(most + 1)
            columns = tuple(column[0] for column in cursor.description or ())
            cursor.close()
            if len(rows) <= most:
                return Found(columns, rows, total=len(rows))
            try:
                _limit(db, seconds)
                total = db.execute(count_sql).fetchone()[0]
            except sqlite3.Error as error:
                log.info("Rows not counted: %s", type(error).__name__)
                total = None
            return Found(columns, rows[:most], more=True, total=total)
    except sqlite3.OperationalError as error:
        if str(error) == "interrupted":
            raise QueryFailed("timeout") from None
        # Newer versions of SQLite add advice to an unknown column: "should this be a string
        # literal in single-quotes?". A model that takes it gets the misspelt name on every row.
        raise QueryFailed("failed", str(error).split(" - should this be ")[0]) from None
    except sqlite3.DatabaseError:
        # "not authorized", or a value over the limit.
        raise QueryFailed("blocked") from None
    except (sqlite3.Error, sqlite3.Warning):
        raise QueryFailed("failed") from None


def connect(path: Path, tables: Collection[str]) -> sqlite3.Connection:
    """Read-only, with everything else switched off."""
    db = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DDL, False)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        known = {name.casefold() for name in tables}

        def allow(action: int, first, second, _database, _inside) -> int:
            allowed = (
                action == sqlite3.SQLITE_SELECT
                or (action == sqlite3.SQLITE_READ and str(first).casefold() in known)
                or (action == sqlite3.SQLITE_FUNCTION and str(second).lower() in FUNCTIONS)
            )
            return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY

        db.set_authorizer(allow)
    except BaseException:
        db.close()
        raise
    return db


def _limit(db: sqlite3.Connection, seconds: float) -> None:
    end = time.monotonic() + seconds
    db.set_progress_handler(lambda: time.monotonic() > end, STEPS)
