import json
import unittest

from _support import temporary_workspace

from src.cleaner import (
    CLEANED_COLUMNS, RAW_COLUMNS, SALARY_COLUMNS, clean_vacancies, normalize_text,
    parse_salary, read_records,
)


def vacancy(vacancy_id="12", **changes):
    return {
        "vacancy_id": vacancy_id,
        "title": "Backend Developer",
        "company": "ТОО\u00a0Example",
        "salary_raw": None,
        "city": "Нур-Султан (Астана), проспект Мангилик Ел, 8",
        "experience": "Опыт более 6\u00a0лет",
        "url": f"https://almaty.hh.kz/vacancy/{vacancy_id}",
        "scraped_at": "2026-12-01T21:18:29.428212+05:00",
        **changes,
    }


class SalaryTests(unittest.TestCase):
    def test_salary_formats(self):
        cases = (
            ("от\u00a0500\u202f000 ₸ за месяц, на руки", (500000, None, "KZT", "month", "net")),
            ("до 300 000 ₸ за месяц, на руки", (None, 300000, "KZT", "month", "net")),
            ("400 000 – 700 000 ₸ за месяц, до вычета налогов",
             (400000, 700000, "KZT", "month", "gross")),
            ("2 500 — 3 000 $ за месяц, на руки", (2500, 3000, "USD", "month", "net")),
            ("1000 ₽ за смену", (1000, 1000, "RUB", "shift", None)),
            ("500 RUB за час", (500, 500, "RUB", "hour", None)),
            ("5 000-6 000 usd", (5000, 6000, "USD", None, None)),
            ("10 000 KZT", (10000, 10000, "KZT", None, None)),
            ("800 € за день", (800, 800, "€", "day", None)),
            ("от 100 CAD", (100, None, "CAD", None, None)),
            ("500 за квартал", (500, 500, None, None, None)),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_salary(text), dict(zip(SALARY_COLUMNS, expected)))

    def test_missing_and_malformed_salaries(self):
        for text in (None, "\u202f", "договорная", "100 20 ₸", "700–500 ₸", "от 100–200 ₽",
                     "0 USD", "-500 ₸", "9223372036854775808 KZT", "500 ₸ в 2026 году"):
            with self.subTest(text=text):
                self.assertEqual(parse_salary(text), dict.fromkeys(SALARY_COLUMNS))


class CleanerTests(unittest.TestCase):
    def setUp(self):
        directory = temporary_workspace(self)
        self.raw = directory / "raw.json"
        self.cleaned = directory / "processed" / "cleaned.json"

    def write_input(self, records):
        self.raw.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    def run_cleaner(self, records):
        self.write_input(records)
        stats = clean_vacancies(self.raw, self.cleaned)
        return json.loads(self.cleaned.read_text(encoding="utf-8")), stats

    def test_read_valid_json_with_bom(self):
        records = [vacancy()]
        self.raw.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8-sig")
        self.assertEqual(read_records(self.raw, RAW_COLUMNS), records)

    def test_missing_file_and_malformed_json(self):
        with self.assertRaisesRegex(FileNotFoundError, "input file not found"):
            clean_vacancies(self.raw, self.cleaned)
        for data in ("[", "[NaN]"):
            with self.subTest(data=data):
                self.raw.write_text(data, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Invalid UTF-8 JSON"):
                    clean_vacancies(self.raw, self.cleaned)

    def test_invalid_schema(self):
        no_salary_column = vacancy()
        del no_salary_column["salary_raw"]
        for data, message in (({}, "expected a JSON array"), ([12], "record 1 must be an object"),
                              ([no_salary_column], "missing columns: salary_raw")):
            with self.subTest(data=data):
                self.write_input(data)
                with self.assertRaisesRegex(ValueError, message):
                    clean_vacancies(self.raw, self.cleaned)

    def test_unicode_whitespace_preserves_text_and_punctuation(self):
        self.assertEqual(normalize_text("\t Тестировщик\u00a0\u202f(middle+)\n"), "Тестировщик (middle+)")
        self.assertIsNone(normalize_text(None))
        self.assertIsNone(normalize_text(" \u202f"))

    def test_nullable_company_salary_and_unknown_location(self):
        rows, stats = self.run_cleaner([
            vacancy(company=None, city="Неизвестный адрес, 52", experience="\u202f"),
        ])
        row = rows[0]
        self.assertEqual(list(row), list(CLEANED_COLUMNS))
        self.assertIsNone(row["company"])
        self.assertIsNone(row["salary_raw"])
        self.assertTrue(all(row[field] is None for field in SALARY_COLUMNS))
        self.assertIsNone(row["city"])
        self.assertEqual(row["city_raw"], "Неизвестный адрес, 52")
        self.assertIsNone(row["experience"])
        self.assertEqual(row["experience_normalized"], "unknown")
        self.assertEqual((stats["missing_company"], stats["missing_salary"], stats["unknown_cities"]), (1, 1, 1))

    def test_normalized_cities_experience_and_timestamp(self):
        records = [
            vacancy(),
            vacancy("13", city="  Алматы, проспект Абая, 52  ", experience="Без опыта"),
            vacancy("14", city="Усть-Каменогорск", experience="Опыт 1 – 3 года"),
            vacancy("15", city="город Окленд, Warfield Avenue", experience="Опыт 3-6 лет"),
        ]
        rows, stats = self.run_cleaner(records)
        self.assertEqual([row["city"] for row in rows], ["Астана", "Алматы", "Усть-Каменогорск", "Окленд"])
        self.assertEqual(rows[1]["city_raw"], records[1]["city"])
        self.assertEqual([row["experience_normalized"] for row in rows],
                         ["6_plus_years", "no_experience", "1-3_years", "3-6_years"])
        self.assertEqual(rows[0]["company"], "ТОО Example")
        self.assertEqual(rows[0]["scraped_at"], "2026-12-01T16:18:29.428212+00:00")
        self.assertEqual(stats["normalized_timestamps"], 4)

    def test_bad_ids_titles_urls_and_timestamps_are_rejected(self):
        rows, stats = self.run_cleaner([
            vacancy(), vacancy(None), vacancy("13", title=" \u00a0"), vacancy("14", url=None),
            vacancy("15", scraped_at="2026-12-01T16:18:29"),
            vacancy("16", scraped_at="2026-02-30T16:18:29Z"),
            vacancy("17", url="https://hh.kz.example.com/vacancy/17"),
            vacancy("18", url="https://hh.kz/vacancy/19"),
            vacancy("19", scraped_at="2026-12-01T16:18:29+00:99"),
        ])
        self.assertEqual([row["vacancy_id"] for row in rows], ["12"])
        self.assertEqual(stats["input_rows"], 9)
        self.assertEqual(stats["invalid_rows"], 8)
        self.assertEqual(stats["invalid_fields"], {"vacancy_id": 1, "title": 1, "url": 4, "scraped_at": 3})
        self.assertEqual(stats["cleaned_rows"], 1)

    def test_deduplication_uses_latest_valid_utc_and_first_row_for_ties(self):
        rows, stats = self.run_cleaner([
            vacancy("12", title="Older", scraped_at="2026-12-01T21:00:00+05:00"),
            vacancy(12, title="Latest", scraped_at="2026-12-01T17:00:00Z"),
            vacancy("12", title="Tie", scraped_at="2026-12-01T17:00:00+00:00"),
            vacancy("12", title=None, scraped_at="2026-12-02T17:00:00Z"),
        ])
        self.assertEqual([(row["vacancy_id"], row["title"]) for row in rows], [("12", "Latest")])
        self.assertEqual(stats["invalid_rows"], 1)
        self.assertEqual(stats["duplicate_rows_removed"], 2)
        self.assertEqual(stats["cleaned_rows"], 1)

    def test_salary_parsing_failure_preserves_original_and_logs_diagnostic(self):
        salary = "  Зарплата по договорённости\u00a0 "
        with self.assertLogs("src.cleaner", level="WARNING") as logs:
            rows, stats = self.run_cleaner([vacancy(salary_raw=salary)])
        self.assertIn("Unparsed salary for vacancy 12", logs.output[0])
        self.assertEqual(rows[0]["salary_raw"], salary)
        self.assertIsNone(rows[0]["salary_from"])
        self.assertEqual((stats["missing_salary"], stats["parsed_salary"], stats["unparsed_salary"]), (0, 0, 1))

    def test_invalid_run_does_not_replace_existing_output(self):
        self.run_cleaner([vacancy()])
        original = self.cleaned.read_bytes()
        with self.assertRaisesRegex(ValueError, "expected at least 200"):
            clean_vacancies(self.raw, self.cleaned, min_rows=200)
        self.assertEqual(self.cleaned.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "must be different paths"):
            clean_vacancies(self.raw, self.raw)

    def test_empty_export_does_not_create_output(self):
        self.write_input([])
        with self.assertRaisesRegex(ValueError, "0 valid unique vacancies"):
            clean_vacancies(self.raw, self.cleaned)
        self.assertFalse(self.cleaned.exists())


if __name__ == "__main__":
    unittest.main()
