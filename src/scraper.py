import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

BASE_URL = "https://hh.kz/search/vacancy?area=40&industry=7&items_on_page=20&page={page}"
SALARY_RE = re.compile(r"[^\n]*(?:₸|₽|\$|€|KZT|USD|RUB)[^\n]*")


def extract_vacancy_id(url: str) -> str:
    match = re.search(r"/vacancy/(\d+)", url)
    return match.group(1) if match else url


def safe_text(card, selector: str):
    el = card.query_selector(selector)
    return el.inner_text().strip() if el else None


def extract_salary(card):
    salary = safe_text(card, '[data-qa="vacancy-serp__vacancy-compensation"]')
    if salary:
        return salary
    text = card.inner_text()
    match = SALARY_RE.search(text)
    return match.group(0).strip() if match else None


def load_page_with_retries(page, url: str, max_retries: int = 3) -> bool:
    for attempt in range(1, max_retries + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector('[data-qa="vacancy-serp__vacancy"]', timeout=15000)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(0.5)
            return True
        except (PlaywrightTimeoutError, Exception) as e:
            wait_sec = attempt * 2
            logger.warning(f"Attempt {attempt}/{max_retries} failed for {url}: {e}")
            if attempt < max_retries:
                logger.info(f"Retrying in {wait_sec}s...")
                time.sleep(wait_sec)
    logger.error(f"Skipping {url} after {max_retries} failed attempts.")
    return False


def save_summary(
    summary_path: str,
    scraped_at: str,
    pages_scraped: int,
    total_found: int,
    vacancies: list,
):
    with_salary = sum(1 for v in vacancies if v["salary_raw"])
    with_exp = sum(1 for v in vacancies if v["experience"])

    content = f"""# Scraping Summary

- **Scraped at (UTC):** {scraped_at}
- **Source URL:** `{BASE_URL}`
- **Pages scraped:** {pages_scraped}
- **Total cards found:** {total_found}
- **Unique vacancies saved:** {len(vacancies)}
- **With salary:** {with_salary} ({with_salary / len(vacancies) * 100:.1f}% if vacancies else 0)
- **With experience:** {with_exp}

## JSON Schema (`data/raw_vacancies.json`)

| Field | Description |
| :--- | :--- |
| `vacancy_id` | Unique hh.kz vacancy ID (primary key) |
| `title` | Vacancy title |
| `company` | Employer name |
| `salary_raw` | Raw salary string (or `null`) |
| `city` | City / address |
| `experience` | Required experience (or `null`) |
| `url` | Clean vacancy URL |
| `scraped_at` | UTC timestamp of scraping |
"""
    # Fix percentage formatting cleanly
    pct = (with_salary / len(vacancies) * 100) if vacancies else 0.0
    content = content.replace(
        f"({with_salary / len(vacancies) * 100:.1f}% if vacancies else 0)" if vacancies else "(0.0% if vacancies else 0)",
        f"({pct:.1f}%)",
    )

    with open(summary_path, "w", encoding="utf-8") as f:
        f.write(content)
    logger.info(f"Saved scraping summary to {summary_path}")


def scrape_vacancies(
    max_pages: int = 12,
    output_path: str = "data/raw_vacancies.json",
    summary_path: str = "data/scraping_summary.md",
) -> str:
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    vacancies = []
    seen_ids = set()
    total_found = 0
    pages_scraped = 0
    scraped_at = datetime.now(timezone.utc).isoformat()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        for page_num in range(max_pages):
            url = BASE_URL.format(page=page_num)
            logger.info(f"Scraping page {page_num + 1}/{max_pages}: {url}")

            if not load_page_with_retries(page, url, max_retries=3):
                continue

            cards = page.query_selector_all('[data-qa="vacancy-serp__vacancy"]')
            if not cards:
                logger.info("No more vacancy cards found. Stopping.")
                break

            pages_scraped += 1
            for card in cards:
                title_el = card.query_selector('[data-qa="serp-item__title"]')
                if not title_el:
                    continue

                vac_url = title_el.get_attribute("href") or ""
                vac_id = extract_vacancy_id(vac_url)
                total_found += 1

                if vac_id in seen_ids:
                    continue
                seen_ids.add(vac_id)

                vacancies.append({
                    "vacancy_id": vac_id,
                    "title": title_el.inner_text().strip(),
                    "company": safe_text(card, '[data-qa="vacancy-serp__vacancy-employer"]'),
                    "salary_raw": extract_salary(card),
                    "city": safe_text(card, '[data-qa="vacancy-serp__vacancy-address"]'),
                    "experience": safe_text(card, '[data-qa^="vacancy-serp__vacancy-work-experience"]'),
                    "url": vac_url.split("?")[0],
                    "scraped_at": scraped_at,
                })

            if not page.query_selector('[data-qa="pager-next"]'):
                logger.info("Reached the last page.")
                break

            time.sleep(1.5)

        browser.close()

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(vacancies, f, ensure_ascii=False, indent=2)

    logger.info(f"Done! Saved {len(vacancies)} unique vacancies (out of {total_found}) to {output_path}")
    save_summary(summary_path, scraped_at, pages_scraped, total_found, vacancies)
    return output_path


if __name__ == "__main__":
    scrape_vacancies(max_pages=12)