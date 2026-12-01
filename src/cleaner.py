"""Validate and clean the HeadHunter vacancy export."""

import argparse
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import pandas as pd

LOGGER = logging.getLogger(__name__)
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
RAW_PATH = DATA_DIR / "raw_vacancies.json"
CLEANED_PATH = DATA_DIR / "processed" / "cleaned_vacancies.json"
RAW_COLUMNS = (
    "vacancy_id", "title", "company", "salary_raw", "city", "experience",
    "url", "scraped_at",
)
SALARY_COLUMNS = (
    "salary_from", "salary_to", "currency", "salary_period", "salary_tax_status",
)
CLEANED_COLUMNS = (
    "vacancy_id", "title", "company", "salary_raw", "city", "city_raw",
    "experience", "experience_normalized", *SALARY_COLUMNS, "url", "scraped_at",
)

CITIES = {
    city.casefold(): city for city in (
        "Алматы", "Астана", "Атырау", "Усть-Каменогорск", "Шымкент", "Семей",
        "Петропавловск", "Уральск", "Актобе", "Тараз", "Караганда", "Павлодар",
        "Костанай", "Окленд", "Будва",
    )
}
CITIES.update({"нур-султан": "Астана", "нур-султан (астана)": "Астана"})
EXPERIENCE = {
    "без опыта": "no_experience",
    "опыт 1-3 года": "1-3_years",
    "опыт 3-6 лет": "3-6_years",
    "опыт более 6 лет": "6_plus_years",
}
DASHES = str.maketrans("‐‑‒–—−", "------")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}:[0-9]{2}"
                       r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])")

SQLITE_INTEGER_MAX = 2**63 - 1
AMOUNT = r"(?:[0-9]{1,3}(?: [0-9]{3}){1,6}|[0-9]{1,19})"
CURRENCY = r"[A-Za-z]{3}\b|[₸$₽€£¥₴₩₿₹]"
SALARY = re.compile(
    rf"(?:(?P<bound>от|до) )?(?P<first>{AMOUNT})"
    rf"(?: *- *(?P<second>{AMOUNT}))?(?: *(?P<currency>{CURRENCY}))?"
    r"(?P<suffix>(?: за [а-яё]+)?(?:,? (?:на руки|до вычета налогов))?)",
    re.IGNORECASE,
)
CURRENCY_ALIASES = {"₸": "KZT", "$": "USD", "₽": "RUB"}
PERIODS = {
    "месяц": "month", "смену": "shift", "час": "hour", "день": "day",
    "неделю": "week", "год": "year", "проект": "project", "вахту": "rotation",
}


def reject_json_constant(value: str):
    raise ValueError(f"{value} is not a JSON value")


def read_records(path: Path, required_columns: tuple[str, ...]) -> list[dict]:
    """Read a UTF-8 JSON array and reject incompatible schemas."""
    try:
        with path.open(encoding="utf-8-sig") as source:
            records = json.load(source, parse_constant=reject_json_constant)
    except FileNotFoundError as error:
        raise FileNotFoundError(f"JSON input file not found: {path}") from error
    except ValueError as error:
        raise ValueError(f"Invalid UTF-8 JSON in {path}: {error}") from error

    if not isinstance(records, list):
        raise ValueError(f"{path}: expected a JSON array of objects")
    for number, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            raise ValueError(f"{path}: record {number} must be an object")
        missing = set(required_columns).difference(record)
        if missing:
            raise ValueError(f"{path}: record {number} is missing columns: {', '.join(sorted(missing))}")
    return records


def normalize_text(value: object) -> str | None:
    return (" ".join(value.split()) or None) if isinstance(value, str) else None


def normalize_id(value: object) -> str | None:
    if type(value) is int:
        value = str(value)
    value = normalize_text(value)
    if value and re.fullmatch(r"[0-9]+", value):
        return value.lstrip("0") or None
    return None


def normalize_url(value: object, vacancy_id: str | None) -> str | None:
    url = normalize_text(value)
    if not url or " " in url:
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme in {"http", "https"}
        and (host == "hh.kz" or host.endswith(".hh.kz"))
        and parsed.username is None and port in (None, 80, 443)
        and vacancy_id is not None
        and parsed.path.rstrip("/") == f"/vacancy/{vacancy_id}"
    ):
        return url
    return None


def normalize_timestamp(value: object) -> str | None:
    value = normalize_text(value)
    if not value or not TIMESTAMP.fullmatch(value):
        return None
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return None


def normalize_city(value: object) -> str | None:
    value = normalize_text(value)
    if not value:
        return None
    label = value.partition(",")[0].strip().casefold().translate(DASHES)
    return CITIES.get(label.removeprefix("город "))


def normalize_experience(value: object) -> str:
    value = normalize_text(value)
    if value:
        label = re.sub(r" *- *", "-", value.casefold().translate(DASHES))
        return EXPERIENCE.get(label, "unknown")
    return "unknown"


def parse_salary(value: object) -> dict:
    """Extract bounds and explicit salary metadata from a single label."""
    empty = dict.fromkeys(SALARY_COLUMNS)
    value = normalize_text(value)
    if not value:
        return empty
    match = SALARY.fullmatch(value.translate(DASHES))
    if not match:
        return empty

    first = int(match["first"].replace(" ", ""))
    second = int(match["second"].replace(" ", "")) if match["second"] else None
    bound = (match["bound"] or "").casefold()
    if not 0 < first <= SQLITE_INTEGER_MAX:
        return empty
    if second is not None and (bound or not first <= second <= SQLITE_INTEGER_MAX):
        return empty

    currency = match["currency"]
    suffix = match["suffix"].casefold()
    period = re.search(r"\bза ([а-яё]+)", suffix)
    tax_status = None
    if suffix.endswith("на руки"):
        tax_status = "net"
    elif suffix.endswith("до вычета налогов"):
        tax_status = "gross"

    return {
        "salary_from": None if bound == "до" else first,
        "salary_to": None if bound == "от" else (first if second is None else second),
        "currency": CURRENCY_ALIASES.get(currency, currency.upper()) if currency else None,
        "salary_period": PERIODS.get(period[1]) if period else None,
        "salary_tax_status": tax_status,
    }


def clean_records(records: list[dict]) -> tuple[pd.DataFrame, dict]:
    """Normalize validated records and return the output frame and counters."""
    source = pd.DataFrame(records, columns=RAW_COLUMNS, dtype=object)
    frame = source.copy()
    raw_text = source.apply(lambda column: column.map(normalize_text))
    missing = raw_text.isna()
    frame["vacancy_id"] = frame["vacancy_id"].map(normalize_id)
    missing["vacancy_id"] = source["vacancy_id"].map(
        lambda value: value is None or (isinstance(value, str) and not normalize_text(value))
    )
    for column in ("title", "company", "experience"):
        frame[column] = raw_text[column]
    frame["city_raw"] = frame["city"].where(raw_text["city"].notna(), None)
    frame["salary_raw"] = frame["salary_raw"].where(raw_text["salary_raw"].notna(), None)
    frame["url"] = [normalize_url(url, vacancy_id) for url, vacancy_id in
                    zip(frame["url"], frame["vacancy_id"])]
    frame["scraped_at"] = frame["scraped_at"].map(normalize_timestamp)

    invalid_fields = frame[["vacancy_id", "title", "url", "scraped_at"]].isna()
    invalid = invalid_fields.any(axis=1)
    valid = frame.loc[~invalid].sort_values("scraped_at", ascending=False, kind="stable")
    cleaned = valid.drop_duplicates("vacancy_id").sort_index().copy()
    cleaned["city"] = cleaned["city"].map(normalize_city)
    cleaned["experience_normalized"] = cleaned["experience"].map(normalize_experience)
    salaries = pd.DataFrame(
        cleaned["salary_raw"].map(parse_salary).tolist(),
        index=cleaned.index, columns=SALARY_COLUMNS, dtype=object,
    )
    cleaned = cleaned.join(salaries)
    disclosed = cleaned["salary_raw"].notna()
    parsed = cleaned[["salary_from", "salary_to"]].notna().any(axis=1)
    failed = disclosed & ~parsed
    for row in cleaned.loc[failed, ["vacancy_id", "salary_raw"]].itertuples(index=False):
        LOGGER.warning("Unparsed salary for vacancy %s: %r", row.vacancy_id, row.salary_raw)

    stats = {
        "input_rows": len(frame),
        "missing_input_fields": {field: int(count) for field, count in missing.sum().items()},
        "invalid_rows": int(invalid.sum()),
        "invalid_fields": {field: int(count) for field, count in invalid_fields.sum().items()},
        "duplicate_rows_removed": len(valid) - len(cleaned),
        "cleaned_rows": len(cleaned),
        "missing_company": int(cleaned["company"].isna().sum()),
        "missing_salary": int((~disclosed).sum()),
        "parsed_salary": int(parsed.sum()),
        "unparsed_salary": int(failed.sum()),
        "parsed_salary_without_currency": int((parsed & cleaned["currency"].isna()).sum()),
        "normalized_timestamps": int(cleaned["scraped_at"].ne(raw_text["scraped_at"].loc[cleaned.index]).sum()),
        "normalized_cities": int(cleaned["city"].notna().sum()),
        "changed_city_labels": int((cleaned["city"].notna() & cleaned["city"].ne(cleaned["city_raw"])).sum()),
        "unknown_cities": int(cleaned["city"].isna().sum()),
        "normalized_experience": int(cleaned["experience_normalized"].ne("unknown").sum()),
        "unknown_experience": int(cleaned["experience_normalized"].eq("unknown").sum()),
        "normalized_text_fields": {
            column: int((raw_text[column].notna() & raw_text[column].ne(source[column])).sum())
            for column in ("title", "company", "experience")
        },
    }
    return cleaned.loc[:, list(CLEANED_COLUMNS)], stats


def write_cleaned_json(frame: pd.DataFrame, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, suffix=".tmp", delete=False,
        ) as target:
            temporary = Path(target.name)
            serializable = frame.astype(object).where(frame.notna(), None)
            json.dump(serializable.to_dict(orient="records"), target, ensure_ascii=False, indent=2, allow_nan=False)
            target.write("\n")
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def clean_vacancies(
    input_path: str | Path = RAW_PATH,
    output_path: str | Path = CLEANED_PATH,
    *,
    min_rows: int = 1,
) -> dict:
    """Clean an export, atomically write JSON, and return run statistics."""
    source, output = Path(input_path), Path(output_path)
    if source.resolve() == output.resolve():
        raise ValueError("Raw input and cleaned output must be different paths")
    if min_rows < 1:
        raise ValueError("min_rows must be at least 1")
    frame, stats = clean_records(read_records(source, RAW_COLUMNS))
    LOGGER.info("Cleaning summary for %s: %s", source, stats)
    if len(frame) < min_rows:
        raise ValueError(f"{source}: {len(frame)} valid unique vacancies, expected at least {min_rows}")
    write_cleaned_json(frame, output)
    LOGGER.info("Wrote %s cleaned vacancies to %s", len(frame), output)
    return {**stats, "output_path": str(output.resolve())}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=RAW_PATH)
    parser.add_argument("--output", type=Path, default=CLEANED_PATH)
    parser.add_argument("--min-rows", type=int, default=200)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        clean_vacancies(args.input, args.output, min_rows=args.min_rows)
    except (OSError, ValueError) as error:
        LOGGER.error("Cleaning failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
