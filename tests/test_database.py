import json
import sqlite3
import unittest
from contextlib import closing

from _support import temporary_workspace

from src.cleaner import CLEANED_COLUMNS, DATA_DIR, RAW_PATH, clean_vacancies
from src.database import load_to_sqlite


def cleaned_vacancy(vacancy_id="100", **changes):
    return {
        "vacancy_id": vacancy_id,
        "title": "Тестировщик (middle+)",
        "company": None,
        "salary_raw": "от 2 000 $ за месяц, до вычета налогов",
        "city": "Алматы",
        "city_raw": "Алматы, проспект Абая, 52",
        "experience": "Без опыта",
        "experience_normalized": "no_experience",
        "salary_from": 2000,
        "salary_to": None,
        "currency": "USD",
        "salary_period": "month",
        "salary_tax_status": "gross",
        "url": f"https://almaty.hh.kz/vacancy/{vacancy_id}",
        "scraped_at": "2026-12-01T16:18:29.428212+00:00",
        **changes,
    }


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        directory = temporary_workspace(self)
        self.cleaned = directory / "processed" / "cleaned.json"
        self.cleaned.parent.mkdir()
        self.database = directory / "db" / "jobs.db"

    def write_cleaned(self, rows):
        self.cleaned.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    def load(self, rows):
        self.write_cleaned(rows)
        return load_to_sqlite(self.cleaned, self.database)

    def get_rows(self):
        with closing(sqlite3.connect(self.database)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute("SELECT * FROM vacancies ORDER BY vacancy_id")]

    def test_creation_and_persistence_of_all_values(self):
        row = cleaned_vacancy()
        no_salary = cleaned_vacancy("101", salary_raw=None, salary_from=None, currency=None,
                                    salary_period=None, salary_tax_status=None)
        self.assertFalse(self.database.exists())
        stats = self.load([row, no_salary])
        self.assertTrue(self.database.is_file())
        self.assertEqual((stats["inserted"], stats["updated"], stats["skipped"], stats["total_rows"]),
                         (2, 0, 0, 2))
        self.assertEqual(self.get_rows(), [row, no_salary])
        with closing(sqlite3.connect(self.database)) as connection:
            columns = {column[1]: (column[2], column[5])
                       for column in connection.execute("PRAGMA table_info(vacancies)")}
        self.assertEqual(list(columns), list(CLEANED_COLUMNS))
        self.assertEqual(columns["vacancy_id"], ("TEXT", 1))
        self.assertEqual(columns["salary_from"], ("INTEGER", 0))

    def test_primary_key_rejects_duplicate_in_direct_sql(self):
        self.load([cleaned_vacancy()])
        with closing(sqlite3.connect(self.database)) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO vacancies SELECT * FROM vacancies")
        self.assertEqual(len(self.get_rows()), 1)

    def test_repeated_loading_is_idempotent(self):
        row = cleaned_vacancy()
        first = self.load([row])
        second = load_to_sqlite(self.cleaned, self.database)
        self.assertEqual((first["inserted"], second["inserted"], second["updated"], second["skipped"]), (1, 0, 0, 1))
        self.assertEqual(self.get_rows(), [row])

    def test_only_newer_rows_update_and_missing_rows_are_retained(self):
        retained = cleaned_vacancy("101")
        self.load([cleaned_vacancy(), retained])
        updated = cleaned_vacancy(title="New title", scraped_at="2026-12-02T16:18:29.428212+00:00")
        stats = self.load([updated])
        self.assertEqual((stats["inserted"], stats["updated"], stats["skipped"]), (0, 1, 0))
        for stale in (cleaned_vacancy(), {**updated, "title": "Different at equal timestamp"}):
            self.assertEqual(self.load([stale])["skipped"], 1)
            self.assertEqual(self.get_rows(), [updated, retained])

    def test_failed_insert_rolls_back_previous_updates_and_inserts(self):
        original = cleaned_vacancy()
        self.load([original])
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("""
                CREATE TRIGGER reject_insert BEFORE INSERT ON vacancies
                WHEN NEW.vacancy_id = '999'
                BEGIN SELECT RAISE(ABORT, 'test write failure'); END
            """)
        with self.assertLogs("src.database", level="ERROR"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "test write failure"):
                self.load([
                    cleaned_vacancy(title="Updated", scraped_at="2026-12-02T16:18:29.428212+00:00"),
                    cleaned_vacancy("101"), cleaned_vacancy("999"),
                ])
        self.assertEqual(self.get_rows(), [original])

    def test_invalid_input_leaves_database_untouched(self):
        original = cleaned_vacancy()
        self.load([original])
        for rows, message in (
            ([], "must contain at least one vacancy"),
            ([{}], "missing columns"),
            ([original, original], "duplicate vacancy_id"),
            ([cleaned_vacancy(salary_from="2000")], "positive SQLite integer"),
            ([cleaned_vacancy(salary_from=2**63)], "positive SQLite integer"),
            ([cleaned_vacancy(salary_to=1000)], "salary_from exceeds salary_to"),
            ([cleaned_vacancy(scraped_at="2026-12-01T21:18:29.428212+05:00")], "fixed-width UTC"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.load(rows)
                self.assertEqual(self.get_rows(), [original])
        with self.assertRaisesRegex(ValueError, "must be different paths"):
            load_to_sqlite(self.cleaned, self.cleaned)

    def test_real_dataset_integration(self):
        project_files = [RAW_PATH, DATA_DIR / "scraping_summary.md", DATA_DIR.parent / "src" / "scraper.py"]
        before = {path: path.read_bytes() for path in project_files}
        stats = clean_vacancies(RAW_PATH, self.cleaned, min_rows=200)
        self.assertTrue(self.cleaned.is_file())
        output = self.cleaned.read_bytes()
        records = json.loads(output)
        self.assertGreaterEqual(len(records), 200)
        self.assertEqual(len(records), stats["cleaned_rows"])
        self.assertEqual(len({row["vacancy_id"] for row in records}), len(records))
        clean_vacancies(RAW_PATH, self.cleaned, min_rows=200)
        self.assertEqual(self.cleaned.read_bytes(), output)

        first = load_to_sqlite(self.cleaned, self.database)
        second = load_to_sqlite(self.cleaned, self.database)
        self.assertEqual((first["inserted"], first["total_rows"]), (len(records), len(records)))
        self.assertEqual((second["inserted"], second["updated"], second["skipped"], second["total_rows"]),
                         (0, 0, len(records), len(records)))
        self.assertEqual(self.get_rows(), sorted(records, key=lambda row: row["vacancy_id"]))
        self.assertEqual({path: path.read_bytes() for path in project_files}, before)


if __name__ == "__main__":
    unittest.main()
