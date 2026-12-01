"""Load the cleaned vacancy export into SQLite."""

import argparse
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from .cleaner import (
    CLEANED_COLUMNS, CLEANED_PATH, DATA_DIR, EXPERIENCE, PERIODS, SALARY_COLUMNS,
    SQLITE_INTEGER_MAX, normalize_id, normalize_text, normalize_timestamp,
    normalize_url, read_records,
)

LOGGER = logging.getLogger(__name__)
DATABASE_PATH = DATA_DIR / "jobs.db"

CREATE_VACANCIES = """
CREATE TABLE IF NOT EXISTS vacancies (
    vacancy_id TEXT NOT NULL PRIMARY KEY,
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    company TEXT,
    salary_raw TEXT,
    city TEXT,
    city_raw TEXT,
    experience TEXT,
    experience_normalized TEXT NOT NULL CHECK (experience_normalized IN (
        'no_experience', '1-3_years', '3-6_years', '6_plus_years', 'unknown'
    )),
    salary_from INTEGER CHECK (typeof(salary_from) = 'null' OR (
        typeof(salary_from) = 'integer' AND salary_from > 0
    )),
    salary_to INTEGER CHECK (typeof(salary_to) = 'null' OR (
        typeof(salary_to) = 'integer' AND salary_to > 0
    )),
    currency TEXT,
    salary_period TEXT,
    salary_tax_status TEXT CHECK (salary_tax_status IN ('net', 'gross')),
    url TEXT NOT NULL,
    scraped_at TEXT NOT NULL,
    CHECK (salary_from <= salary_to)
)
"""

UPSERT_VACANCY = f"""
INSERT INTO vacancies ({', '.join(CLEANED_COLUMNS)})
VALUES ({', '.join(':' + column for column in CLEANED_COLUMNS)})
ON CONFLICT(vacancy_id) DO UPDATE SET
    {', '.join(f'{column} = excluded.{column}' for column in CLEANED_COLUMNS[1:])}
WHERE excluded.scraped_at > vacancies.scraped_at
"""


def validate_cleaned_records(path: Path) -> list[dict]:
    records = read_records(path, CLEANED_COLUMNS)
    if not records:
        raise ValueError(f"{path}: cleaned JSON must contain at least one vacancy")

    seen_ids = set()
    for number, row in enumerate(records, start=1):
        location = f"{path}: record {number}"
        vacancy_id = row["vacancy_id"]
        if not isinstance(vacancy_id, str) or normalize_id(vacancy_id) != vacancy_id:
            raise ValueError(f"{location}: invalid vacancy_id")
        if vacancy_id in seen_ids:
            raise ValueError(f"{location}: duplicate vacancy_id {vacancy_id}")
        seen_ids.add(vacancy_id)

        for column in CLEANED_COLUMNS:
            if column in ("salary_from", "salary_to"):
                continue
            value = row[column]
            if value is not None and not normalize_text(value):
                raise ValueError(f"{location}: {column} must be a nonblank string or null")
        if not row["title"] or not row["url"] or not row["scraped_at"]:
            raise ValueError(f"{location}: title, url and scraped_at are required")
        if normalize_url(row["url"], vacancy_id) != row["url"]:
            raise ValueError(f"{location}: invalid URL for vacancy {vacancy_id}")
        if normalize_timestamp(row["scraped_at"]) != row["scraped_at"]:
            raise ValueError(f"{location}: scraped_at must use fixed-width UTC ISO 8601")
        if row["experience_normalized"] not in (*EXPERIENCE.values(), "unknown"):
            raise ValueError(f"{location}: invalid experience_normalized")
        if row["salary_period"] is not None and row["salary_period"] not in PERIODS.values():
            raise ValueError(f"{location}: invalid salary_period")
        if row["salary_tax_status"] not in (None, "gross", "net"):
            raise ValueError(f"{location}: invalid salary_tax_status")

        lower, upper = row["salary_from"], row["salary_to"]
        for column, value in (("salary_from", lower), ("salary_to", upper)):
            if value is not None and (type(value) is not int or not 0 < value <= SQLITE_INTEGER_MAX):
                raise ValueError(f"{location}: {column} must be a positive SQLite integer or null")
        if lower is not None and upper is not None and lower > upper:
            raise ValueError(f"{location}: salary_from exceeds salary_to")
        if row["salary_raw"] is None and any(row[field] is not None for field in SALARY_COLUMNS):
            raise ValueError(f"{location}: derived salary fields require salary_raw")
    return records


def load_to_sqlite(
    cleaned_path: str | Path = CLEANED_PATH,
    database_path: str | Path = DATABASE_PATH,
) -> dict:
    """Load the latest known state of each vacancy in one transaction."""
    source, database = Path(cleaned_path), Path(database_path)
    if source.resolve() == database.resolve():
        raise ValueError("Cleaned input and SQLite database must be different paths")
    records = validate_cleaned_records(source)
    database.parent.mkdir(parents=True, exist_ok=True)
    counts = dict(inserted=0, updated=0, skipped=0)
    try:
        with closing(sqlite3.connect(database, timeout=30, isolation_level=None)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(CREATE_VACANCIES)
                for row in records:
                    exists = connection.execute(
                        "SELECT 1 FROM vacancies WHERE vacancy_id = ?", (row["vacancy_id"],),
                    ).fetchone()
                    cursor = connection.execute(UPSERT_VACANCY, row)
                    if cursor.rowcount == 0:
                        counts["skipped"] += 1
                    elif exists:
                        counts["updated"] += 1
                    else:
                        counts["inserted"] += 1
                total_rows = connection.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0]
    except sqlite3.Error as error:
        LOGGER.error("SQLite load failed for %s: %s", database, error)
        raise

    stats = {
        "input_rows": len(records), **counts, "total_rows": total_rows,
        "database_path": str(database.resolve()),
    }
    LOGGER.info("SQLite load summary: %s", stats)
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=CLEANED_PATH)
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        load_to_sqlite(args.input, args.database)
    except (OSError, ValueError) as error:
        LOGGER.error("Loading failed: %s", error)
        return 1
    except sqlite3.Error:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
