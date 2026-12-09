# Kazakhstan IT Job Market Intelligence

The project collects vacancy cards from the public Kazakhstan HeadHunter search on hh.kz. Playwright opens the paginated results in Chromium, Pandas cleans and validates the vacancy records, and SQLite stores them in the `vacancies` table. The source search can include roles outside IT.

## Setup

Use Ubuntu 24.04 with Python 3.12. On Windows, run these commands in Ubuntu under WSL 2. Run the commands from the repository root.

```bash
sudo apt update
sudo apt install -y python3-venv
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt --constraint \
  'https://raw.githubusercontent.com/apache/airflow/constraints-3.4.0/constraints-3.12.txt'
python -m playwright install --with-deps chromium
```

## Run the scraper

```bash
python -m src.scraper
```

This scrapes up to 12 result pages and writes `data/raw_vacancies.json` and `data/scraping_summary.md`. This standalone command replaces the two files at those paths.

## Run the full pipeline with Airflow

```bash
source .venv/bin/activate
export AIRFLOW_HOME="$HOME/airflow-kz-jobs"
export AIRFLOW__CORE__DAGS_FOLDER="$PWD/airflow"
export AIRFLOW__CORE__LOAD_EXAMPLES=False
export PYTHONPATH="$PWD"
airflow standalone
```

Open [Airflow](http://localhost:8080) and sign in as `admin`. On first startup the generated password appears in the terminal. Airflow keeps it in `$AIRFLOW_HOME/simple_auth_manager_passwords.json.generated`.

Open `kazakhstan_it_job_market`, enable it, and select **Trigger DAG** to run it manually. If a scheduled run is already active, you can follow that run instead. Open the run and select a task to view its logs.

The [DAG](airflow/airflow_dag.py) runs `scrape`, `clean` and `load` in sequence. TaskFlow passes JSON file paths between tasks using XCom. The scheduler runs the DAG every 24 hours, with up to two retries per failed task at five-minute intervals. The DAG allows one active run at a time. The cleaning task requires at least 200 valid unique vacancies before loading.

## Output and run evidence

Airflow writes `raw_vacancies.json`, `scraping_summary.md`, `cleaned_vacancies.json` and `jobs.db` under `data/airflow_output/`. The [SQLite schema and loader](src/database.py) use `vacancy_id` as the primary key and update an existing row when a newer version arrives.

The manual run on 9 December 2026 (Kazakhstan time, UTC+5) finished in 1 minute 13 seconds. It collected and cleaned 240 vacancies, then updated 240 existing rows with zero inserts. The SQLite snapshot contains 240 distinct vacancy IDs.

- [Successful tasks](docs/airflow-evidence/successful-run.jpg) and [run history](docs/airflow-evidence/run-history.jpg)
- Task logs for [scrape](docs/airflow-evidence/scrape.log), [clean](docs/airflow-evidence/clean.log) and [load](docs/airflow-evidence/load.log). Local machine names and filesystem prefixes were redacted.
- [SQLite snapshot](docs/airflow-evidence/jobs.db)

This README and the Airflow DAG were prepared with AI assistance. The execution evidence comes from a live run.
