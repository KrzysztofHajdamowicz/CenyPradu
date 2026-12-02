# CenyPradu

Automatyczne pobieranie i udostępnianie cen energii elektrycznej z Towarowej Giełdy Energii (TGE) wraz z kalkulatorem kosztów uwzględniającym taryfy dystrybucji.

## Jak to działa

```
TGE publ. 10:30 → timer systemd 11:00 → workflow_dispatch → GitHub Action → scraper → JSON w repo → GitHub Pages
                                                              ↑
                                              Taryfy dystrybucyjne (JSON)
                                                              ↓
                                               Frontend: wykresy + kalkulator
```

Workflow wyzwala domowy timer systemd przez `workflow_dispatch` (instrukcja: [deploy/trigger/](deploy/trigger/README.md)), bo cron GitHub Actions bywa opóźniony o wiele godzin. Cron w workflow zostaje jako zapas.

## Architektura projektu (fazy)

| Faza  | Opis                                            | Status      |
| ----- | ----------------------------------------------- | ----------- |
| **1** | Scraper TGE + GitHub Actions + GitHub Pages API | Gotowe      |
| **2** | Katalog taryf dystrybucyjnych (JSON)            | Zaplanowane |
| **3** | Frontend: wykresy, historia, kalkulator         | Zaplanowane |

## Dokumentacja

- [Architektura systemu](docs/architecture.md)
- [Zadanie 1: Scraper TGE](docs/task-1-scraper.md)
- [Zadanie 2: Taryfy dystrybucyjne](docs/task-2-tariffs.md)
- [Zadanie 3: Frontend](docs/task-3-frontend.md)

## Dane

Ceny godzinowe Fixing I z RDN (Rynek Dnia Następnego) dostępne pod:

```
https://<user>.github.io/CenyPradu/data/prices/YYYY/MM/YYYY-MM-DD.json
https://<user>.github.io/CenyPradu/data/prices/index.json
```

## Scraper — użycie lokalne

```bash
# Domyślnie pobiera ceny na jutro
uv run python scripts/scrape_tge.py

# Backfill — konkretna data dostawy
uv run python scripts/scrape_tge.py 2026-03-01

# Nadpisz istniejący plik JSON
uv run python scripts/scrape_tge.py --force 2026-03-01

# Weryfikacja — porównaj świeże dane ze strony TGE z zapisanym plikiem
uv run python scripts/scrape_tge.py --verify 2026-03-01
```

Testy offline (bez dostępu do sieci):

```bash
uv run python -m unittest discover -s tests -v
```

| Parametr    | Opis                                                                 |
| ----------- | -------------------------------------------------------------------- |
| `date`      | Opcjonalna data dostawy `YYYY-MM-DD` (domyślnie: jutro)             |
| `--force`   | Nadpisuje istniejący plik JSON zamiast go pomijać                    |
| `--verify`  | Pobiera dane i porównuje z zapisanym JSON (nie modyfikuje pliku)     |

Zmienna środowiskowa `DELIVERY_DATE` jest nadal obsługiwana (używana w GitHub Actions).
Poprawkę błędnie pobranego dnia można zrobić z GitHub Actions: workflow „Scrape TGE Prices” → *Run workflow* z `delivery_date` i zaznaczonym `force`.

## Źródło danych

**Towarowa Giełda Energii S.A.**

- Strona: https://wyniki.tge.pl/pl/wyniki/rdn/fixing-I/
- Dane: ceny godzinowe Fixing I (PLN/MWh), publikowane codziennie ok. 10:30
- Scraping: wymagany (brak publicznego API)
