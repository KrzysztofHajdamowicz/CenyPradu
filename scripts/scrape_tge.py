#!/usr/bin/env python3
"""
Scraper cen energii TGE — Rynek Dnia Następnego, Fixing I.

URL strony: https://tge.pl/energia-elektryczna-rdn?dateShow=DD-MM-YYYY
            (dateShow = delivery_date - 1 dzień, format DD-MM-YYYY)

Struktura HTML:
  Tabela: #rdn  (klasy: table table-hover table-rdb)
  Wiersze godzinowe: td[0]="YYYY-MM-DD_H01", td[1]="60", td[2]=cena Fixing I PLN/MWh
                     Przy zmianie czasu na zimowy (25 h) dodatkowa godzina: "_H02A"
  Wiersze 15-min:    td[0]="YYYY-MM-DD_Q00:15", td[1]="15" — ignorujemy
  Data:    .kontrakt-date > small  ("dla dostawy w dniu DD-MM-YYYY")

Format wyjściowy (data/prices/YYYY/MM/YYYY-MM-DD.json):
  {
    "date": "2026-02-28",
    "scraped_at": "2026-02-27T10:05:32Z",
    "unit": "PLN/MWh",
    "prices": [
      {"time": "2026-02-28 00:00:00+01:00", "price": 312.50},
      ...
    ]
  }

Uruchomienie:
  python scripts/scrape_tge.py                             # data dostawy = jutro
  python scripts/scrape_tge.py 2026-03-01                  # konkretna data (backfill)
  python scripts/scrape_tge.py --force                     # nadpisz istniejący plik
  python scripts/scrape_tge.py --verify 2026-03-01         # porównaj z istniejącym JSON
  DELIVERY_DATE=2026-03-01 python scripts/scrape_tge.py   # backfill (kompatybilność)
"""

import argparse
import json
import os
import re
import sys
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

TGE_BASE_URL = "https://tge.pl/energia-elektryczna-rdn"
WARSAW_TZ = ZoneInfo("Europe/Warsaw")
OUTPUT_DIR = "data/prices"

# Sanity checks — historyczny zakres cen energii w Polsce (PLN/MWh)
MIN_PRICE = -2_000.0  # Ujemne ceny możliwe przy nadpodaży OZE
MAX_PRICE = 10_000.0

# Identyfikator godziny w tabeli TGE: "_H01".."_H24". Przy zmianie czasu na zimowy
# TGE dodaje powtórzoną godzinę z literą, np. "_H02A" (doba ma wtedy 25 godzin).
HOUR_LABEL_RE = re.compile(r"_H(\d{2})([A-Z]?)$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Pobieranie HTML (requests + BeautifulSoup4)
# ---------------------------------------------------------------------------


def get_html_requests(url: str) -> str:
    """
    Pobiera HTML strony przy użyciu requests z nagłówkami przeglądarki.

    Wysyła żądanie GET z User-Agent i nagłówkami Accept typowymi dla Chrome,
    co pozwala ominąć podstawowe blokady po stronie TGE.
    """
    import requests

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/121.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8"
        ),
        "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }

    print(f"Ładowanie: {url}", file=sys.stderr)
    response = requests.get(url, headers=headers, timeout=30)
    response.raise_for_status()

    print("HTML pobrany.", file=sys.stderr)
    return response.text


# ---------------------------------------------------------------------------
# Parsowanie HTML
# ---------------------------------------------------------------------------


def parse_html_table(html: str, delivery_date: date) -> list[float]:
    """
    Parsuje HTML strony TGE i zwraca listę cen Fixing I (PLN/MWh)
    w kolejności chronologicznej (H01, H02, ..., H24; 25 przy fall-back).

    Struktura tabeli (#rdn):
      - td[0]: identyfikator instrumentu, np. "2026-02-28_H01", "2026-02-28_Q00:15"
      - td[1]: typ instrumentu: "60" = godzinowy, "15" = 15-minutowy
      - td[2]: cena Fixing I (PLN/MWh), format: "312,50" lub "1 234,56" lub "-"
      - td[3]: wolumen Fixing I (MWh) — ignorujemy
      - ...

    Filtrujemy tylko wiersze godzinowe: identyfikator kończy się na _H\\d{2}
    z opcjonalną literą. Na dzień fall-back TGE dodaje godzinę "H02A"
    (25 wierszy łącznie). Wiersze sortujemy po (numer godziny, litera), więc
    H02A trafia między H02 a H03 niezależnie od pozycji w tabeli HTML.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")

    # Weryfikacja daty z nagłówka strony (niezgodność przerywa program)
    _verify_page_date(soup, delivery_date)

    # Wyciągnij ciało tabeli
    tbody = soup.select_one("#rdn > tbody")
    if tbody is None:
        print(
            "ERROR: Nie znaleziono #rdn > tbody.\n"
            "Sprawdź czy strona TGE nie zmieniła struktury.",
            file=sys.stderr,
        )
        return []

    # (numer godziny, litera, etykieta, cena)
    hours: list[tuple[int, str, str, float]] = []
    for row in tbody.select("tr"):
        tds = row.select("td")
        if len(tds) < 3:
            continue

        instrument = tds[0].get_text(strip=True)

        # Filtruj tylko wiersze godzinowe: np. "2026-02-28_H01", "2026-10-25_H02A"
        match = HOUR_LABEL_RE.search(instrument)
        if match is None:
            continue

        price_text = tds[2].get_text(strip=True)  # td[3] (1-indexed) = Fixing I kurs
        price = _parse_price(price_text)
        if price is None:
            print(
                f"WARN: nie można sparsować ceny '{price_text}' ({instrument})",
                file=sys.stderr,
            )
            continue

        suffix = match.group(2).upper()
        label = f"H{match.group(1)}{suffix}"  # "H01", "H02", "H02A", ...
        hours.append((int(match.group(1)), suffix, label, price))

    html_order = [h[2] for h in hours]
    hours.sort(key=lambda h: (h[0], h[1]))
    if html_order != [h[2] for h in hours]:
        print(
            "WARN: kolejność godzin w tabeli TGE różni się od chronologicznej "
            f"(w HTML: {', '.join(html_order)}) — posortowano.",
            file=sys.stderr,
        )

    labels = [h[2] for h in hours]
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    if duplicates:
        print(
            f"ERROR: zduplikowane godziny w tabeli TGE: {', '.join(duplicates)}.",
            file=sys.stderr,
        )
        return []

    for _, _, label, price in hours:
        print(f"  {label} → {price:.2f} PLN/MWh", file=sys.stderr)

    return [h[3] for h in hours]


def _verify_page_date(soup, delivery_date: date) -> None:
    """
    Weryfikuje datę dostawy z elementu .kontrakt-date na stronie TGE.
    Jeśli data nie pasuje (np. TGE jeszcze nie opublikowało cen i strona pokazuje
    poprzedni dzień), kończy program kodem 1 — nic nie jest zapisywane.

    Element .kontrakt-date ma strukturę:
      <h4 class="kontrakt-date">
        <a>Kontrakty</a>
        <small>dla dostawy w dniu DD-MM-YYYY</small>
      </h4>
    """
    expected = delivery_date.strftime("%d-%m-%Y")

    for el in soup.select(".kontrakt-date"):
        text = el.get_text(strip=True)
        found_dates = re.findall(r"\d{2}-\d{2}-\d{4}", text)
        if not found_dates:
            continue

        page_date = found_dates[-1]  # Data dostawy jest zazwyczaj ostatnią w tekście
        if page_date == expected:
            print(f"Data dostawy potwierdzona: {page_date}", file=sys.stderr)
        else:
            print(
                f"ERROR: data na stronie ({page_date}) ≠ oczekiwana ({expected}).\n"
                "  Możliwe: TGE jeszcze nie opublikowało cen lub URL dateShow jest błędny.",
                file=sys.stderr,
            )
            sys.exit(1)
        return

    print(
        "WARN: nie znaleziono .kontrakt-date — pomijam weryfikację daty.",
        file=sys.stderr,
    )


def _parse_price(text: str) -> float | None:
    """
    Parsuje cenę z komórki tabeli TGE.

    Obsługiwane formaty:
      "312,50"    → 312.50  (format polski)
      "1 234,56"  → 1234.56 (tysiące rozdzielone spacją)
      "1.234,56"  → 1234.56 (tysiące z kropką, dziesiętne z przecinkiem)
      "-"         → None    (brak ceny)
    """
    text = text.strip().replace("\xa0", " ").replace("\u202f", " ")

    if text in ("", "-", "—", "N/A", "n/a", "brak"):
        return None

    # Usuń separatory tysięcy (spacja, twarda spacja)
    text = text.replace(" ", "")

    if "," in text and "." in text:
        # "1.234,56" → "1234.56"
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        # "312,50" → "312.50"
        text = text.replace(",", ".")

    try:
        return float(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Budowanie listy z timestampami ISO 8601
# ---------------------------------------------------------------------------


def build_price_list(delivery_date: date, prices: list[float]) -> list[dict]:
    """
    Konwertuje listę cen (w kolejności chronologicznej) na listę obiektów:
        [{"time": "YYYY-MM-DD HH:MM:SS±HH:MM", "price": 312.50}, ...]

    Algorytm timestamp (poprawna obsługa DST):
      1. Wyznacz lokalną północ dnia dostawy (00:00 czas Warsaw)
      2. Przelicz na UTC
      3. Dla każdego ordinal (0, 1, 2, ...): UTC + ordinal godzin → local Warsaw

    Przykład fall-back (2026-10-25, 25 godzin):
      ordinal 0 → 00:00+02:00 (H01, CEST)
      ordinal 2 → 02:00+02:00 (H02A, CEST — przed cofnięciem zegarka)
      ordinal 3 → 02:00+01:00 (H03,  CET — po cofnięciu zegarka)
      ordinal 24 → 23:00+01:00 (H24, CET)

    Przykład spring-forward (2026-03-29, 23 godziny):
      ordinal 1 → 01:00+01:00 (CET)
      ordinal 2 → 03:00+02:00 (CEST — przeskok przez 02:00)
    """
    local_midnight = datetime(
        delivery_date.year,
        delivery_date.month,
        delivery_date.day,
        0,
        0,
        0,
        tzinfo=WARSAW_TZ,
    )
    midnight_utc = local_midnight.astimezone(ZoneInfo("UTC"))

    result = []
    for ordinal, price in enumerate(prices):
        utc_dt = midnight_utc + timedelta(hours=ordinal)
        local_dt = utc_dt.astimezone(WARSAW_TZ)
        result.append(
            {
                "time": _format_local_dt(local_dt),
                "price": price,
            }
        )

    return result


def _format_local_dt(dt: datetime) -> str:
    """Formatuje datetime jako 'YYYY-MM-DD HH:MM:SS±HH:MM'."""
    offset = dt.utcoffset()
    total_sec = int(offset.total_seconds())
    sign = "+" if total_sec >= 0 else "-"
    total_sec = abs(total_sec)
    return (
        dt.strftime("%Y-%m-%d %H:%M:%S")
        + f"{sign}{total_sec // 3600:02d}:{(total_sec % 3600) // 60:02d}"
    )


# ---------------------------------------------------------------------------
# Walidacja
# ---------------------------------------------------------------------------


def expected_hours(delivery_date: date) -> int:
    """
    Zwraca liczbę godzin w dobie dostawy (czas Europe/Warsaw):
    23 (zmiana na czas letni), 24 (zwykły dzień), 25 (zmiana na czas zimowy).
    """
    start = datetime(
        delivery_date.year, delivery_date.month, delivery_date.day, tzinfo=WARSAW_TZ
    )
    next_day = delivery_date + timedelta(days=1)
    end = datetime(next_day.year, next_day.month, next_day.day, tzinfo=WARSAW_TZ)
    # Odejmowanie w UTC — przy tym samym tzinfo Python liczy różnicę "na zegarze"
    return int((end.astimezone(UTC) - start.astimezone(UTC)) / timedelta(hours=1))


def validate_prices(prices: list[dict], delivery_date: date) -> None:
    """
    Sprawdza poprawność pobranych danych. Rzuca ValueError przy problemie.
    """
    n = len(prices)
    expected = expected_hours(delivery_date)
    if n != expected:
        raise ValueError(
            f"Nieoczekiwana liczba godzin: {n} (oczekiwano {expected} dla "
            f"{delivery_date.isoformat()}).\n"
            "  Sprawdź: zmiana czasu DST (np. godzina H02A), lub błąd parsowania tabeli TGE."
        )

    date_str = delivery_date.strftime("%Y-%m-%d")
    for entry in prices:
        if not entry["time"].startswith(date_str):
            raise ValueError(
                f"Błędna data w danych: '{entry['time']}' (oczekiwano {date_str})."
            )
        p = entry["price"]
        if not (MIN_PRICE <= p <= MAX_PRICE):
            raise ValueError(
                f"Cena poza zakresem: {p} PLN/MWh (limit: {MIN_PRICE}–{MAX_PRICE})."
            )

    vals = [e["price"] for e in prices]
    print(
        f"Walidacja OK: {n} godzin | "
        f"min={min(vals):.2f}  max={max(vals):.2f}  avg={sum(vals) / n:.2f} PLN/MWh",
        file=sys.stderr,
    )


# ---------------------------------------------------------------------------
# Zapis do pliku
# ---------------------------------------------------------------------------


def _price_file_path(delivery_date: date) -> str:
    """Zwraca ścieżkę data/prices/YYYY/MM/YYYY-MM-DD.json."""
    date_str = delivery_date.strftime("%Y-%m-%d")
    return os.path.join(
        OUTPUT_DIR,
        str(delivery_date.year),
        f"{delivery_date.month:02d}",
        f"{date_str}.json",
    )


def save_prices(
    delivery_date: date, prices: list[dict], *, force: bool = False
) -> None:
    """
    Zapisuje ceny do data/prices/YYYY/MM/YYYY-MM-DD.json i aktualizuje index.json.
    Nie nadpisuje istniejącego pliku chyba że force=True.
    """
    price_file = _price_file_path(delivery_date)
    os.makedirs(os.path.dirname(price_file), exist_ok=True)

    date_str = delivery_date.strftime("%Y-%m-%d")

    if os.path.exists(price_file) and not force:
        print(f"Plik {price_file} już istnieje — pomijam.", file=sys.stderr)
        return

    scraped_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = {
        "date": date_str,
        "scraped_at": scraped_at,
        "unit": "PLN/MWh",
        "prices": prices,
    }

    with open(price_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"Zapisano: {price_file}  ({len(prices)} godzin)", file=sys.stderr)

    _update_index(date_str, scraped_at)


def _update_index(date_str: str, updated_at: str) -> None:
    index_file = os.path.join(OUTPUT_DIR, "index.json")

    if os.path.exists(index_file):
        with open(index_file, "r", encoding="utf-8") as f:
            index = json.load(f)
    else:
        index = {"dates": []}

    if date_str not in index["dates"]:
        index["dates"].append(date_str)
        index["dates"].sort()

    index["latest"] = index["dates"][-1]
    index["updated_at"] = updated_at

    with open(index_file, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2, ensure_ascii=False)
    print(f"Zaktualizowano: {index_file}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Weryfikacja — porównanie świeżo pobranych danych z istniejącym JSON
# ---------------------------------------------------------------------------


def verify_prices(delivery_date: date, fresh_prices: list[dict]) -> bool:
    """
    Porównuje świeżo pobrane ceny z zapisanym plikiem JSON.
    Zwraca True jeśli dane się zgadzają, False jeśli są różnice.
    """
    price_file = _price_file_path(delivery_date)

    if not os.path.exists(price_file):
        print(f"ERROR: Brak pliku {price_file} do weryfikacji.", file=sys.stderr)
        return False

    with open(price_file, "r", encoding="utf-8") as f:
        saved = json.load(f)

    saved_prices = saved.get("prices", [])
    ok = True

    if len(fresh_prices) != len(saved_prices):
        print(
            f"RÓŻNICA: liczba godzin: pobrane={len(fresh_prices)}, "
            f"zapisane={len(saved_prices)}",
            file=sys.stderr,
        )
        ok = False

    n = min(len(fresh_prices), len(saved_prices))
    diffs = 0
    for i in range(n):
        fp, sp = fresh_prices[i], saved_prices[i]
        time_match = fp["time"] == sp["time"]
        price_match = fp["price"] == sp["price"]

        if not time_match or not price_match:
            diffs += 1
            parts = []
            if not time_match:
                parts.append(f"time: {sp['time']} → {fp['time']}")
            if not price_match:
                parts.append(f"price: {sp['price']} → {fp['price']}")
            print(f"  [{i}] {', '.join(parts)}", file=sys.stderr)

    if diffs:
        print(f"RÓŻNICA: {diffs} godzin(y) z różnymi wartościami.", file=sys.stderr)
        ok = False

    if ok:
        print(
            f"VERIFY OK: {price_file} — {len(fresh_prices)} godzin, "
            "dane zgodne ze źródłem.",
            file=sys.stderr,
        )
    else:
        print(f"VERIFY FAIL: {price_file} — wykryto różnice!", file=sys.stderr)

    return ok


# ---------------------------------------------------------------------------
# Pobieranie i parsowanie — wspólny krok
# ---------------------------------------------------------------------------


def fetch_and_parse(delivery_date: date) -> list[dict]:
    """
    Pobiera HTML z TGE, parsuje tabelę, buduje timestampy i waliduje.
    Zwraca gotową listę price entries lub wywołuje sys.exit(1) przy błędzie.
    """
    date_str = delivery_date.strftime("%Y-%m-%d")

    query_date = delivery_date - timedelta(days=1)
    url = f"{TGE_BASE_URL}?dateShow={query_date.strftime('%d-%m-%Y')}"

    try:
        html = get_html_requests(url)
    except Exception as e:  # noqa: BLE001 — granica CLI, każdy błąd pobierania kończy program
        print(f"ERROR: Nie udało się pobrać strony: {e}", file=sys.stderr)
        sys.exit(1)

    raw_prices = parse_html_table(html, delivery_date)
    if not raw_prices:
        print(
            f"\nERROR: Brak cen dla daty {date_str}.\n"
            "\nMożliwe przyczyny:\n"
            "  1. TGE nie opublikowało jeszcze cen (normalna publikacja o 10:30)\n"
            "  2. Błędny parametr dateShow — sprawdź logikę delivery_date - 1 dzień\n"
            "  3. Strona TGE zmieniła strukturę tabeli\n"
            "  4. Strona zablokowała scraper (sprawdź debug_screenshot.png)\n"
            f"\nURL próbowany: {url}",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"Znaleziono {len(raw_prices)} godzin.", file=sys.stderr)

    prices = build_price_list(delivery_date, raw_prices)

    try:
        validate_prices(prices, delivery_date)
    except ValueError as e:
        print(f"ERROR walidacji: {e}", file=sys.stderr)
        sys.exit(1)

    return prices


# ---------------------------------------------------------------------------
# CLI i główna funkcja
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scraper cen energii TGE — Rynek Dnia Następnego, Fixing I.",
    )
    parser.add_argument(
        "date",
        nargs="?",
        default=None,
        help="Data dostawy YYYY-MM-DD (domyślnie: jutro).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Nadpisz istniejący plik JSON zamiast go pomijać.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help=(
            "Pobierz dane ze strony TGE i porównaj z istniejącym plikiem JSON. "
            "Nie modyfikuje pliku — służy do weryfikacji poprawności scrapera."
        ),
    )
    return parser.parse_args(argv)


def resolve_delivery_date(args: argparse.Namespace) -> date:
    """Wyznacza datę dostawy z argumentu CLI, zmiennej środowiskowej lub domyślnie jutro."""
    if args.date:
        src = args.date
    else:
        src = os.environ.get("DELIVERY_DATE", "").strip()

    if src:
        try:
            return date.fromisoformat(src)
        except ValueError:
            print(
                f"ERROR: Nieprawidłowa data '{src}'. Oczekiwano YYYY-MM-DD.",
                file=sys.stderr,
            )
            sys.exit(1)

    return datetime.now(WARSAW_TZ).date() + timedelta(days=1)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    delivery_date = resolve_delivery_date(args)
    date_str = delivery_date.strftime("%Y-%m-%d")

    print(f"=== TGE Fixing I | data dostawy: {date_str} ===", file=sys.stderr)

    if args.verify:
        prices = fetch_and_parse(delivery_date)
        ok = verify_prices(delivery_date, prices)
        sys.exit(0 if ok else 1)

    price_file = _price_file_path(delivery_date)
    if os.path.exists(price_file) and not args.force:
        print(f"Plik {price_file} już istnieje — nic do zrobienia.", file=sys.stderr)
        sys.exit(0)

    prices = fetch_and_parse(delivery_date)
    save_prices(delivery_date, prices, force=args.force)
    print("=== Gotowe ===", file=sys.stderr)


if __name__ == "__main__":
    main()
