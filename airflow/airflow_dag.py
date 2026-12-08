from datetime import timedelta
from pathlib import Path

import pendulum
from airflow.sdk import DAG, task

OUTPUT_DIR = Path(__file__).resolve().parents[1] / "data" / "airflow_output"

with DAG(
    dag_id="kazakhstan_it_job_market",
    start_date=pendulum.datetime(2026, 12, 1, tz="UTC"),
    schedule=timedelta(hours=24),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
):
    @task
    def scrape() -> str:
        from src.scraper import scrape_vacancies

        return scrape_vacancies(
            max_pages=12,
            output_path=str(OUTPUT_DIR / "raw_vacancies.json"),
            summary_path=str(OUTPUT_DIR / "scraping_summary.md"),
        )

    @task
    def clean(raw_path: str) -> str:
        from src.cleaner import clean_vacancies

        stats = clean_vacancies(
            input_path=raw_path,
            output_path=OUTPUT_DIR / "cleaned_vacancies.json",
            min_rows=200,
        )
        return stats["output_path"]

    @task
    def load(cleaned_path: str) -> None:
        from src.database import load_to_sqlite

        load_to_sqlite(
            cleaned_path=cleaned_path,
            database_path=OUTPUT_DIR / "jobs.db",
        )

    raw_file = scrape()
    cleaned_file = clean(raw_file)
    load(cleaned_file)