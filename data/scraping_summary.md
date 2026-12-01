# Scraping Summary

- **Scraped at (UTC):** 2026-12-01T16:14:30.101565+00:00
- **Source URL:** `https://hh.kz/search/vacancy?area=40&industry=7&items_on_page=20&page={page}`
- **Pages scraped:** 12
- **Total cards found:** 240
- **Unique vacancies saved:** 240
- **With salary:** 151 (62.9%)
- **With experience:** 240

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
