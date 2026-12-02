# Wyzwalacz scrapera (timer systemd)

Cron GitHub Actions (`schedule:`) bywa opóźniony o wiele godzin — w listopadzie 2026
uruchomienia zaplanowane na 10:00 UTC startowały między 16:00 a 23:00 UTC.
Opóźnienie dotyczy samego utworzenia uruchomienia, więc własny runner tego nie naprawi.

Zamiast tego domowa maszyna (VM/LXC) o stałej porze wywołuje `workflow_dispatch`
przez REST API. Job dalej wykonuje się na `ubuntu-latest`, a maszyna potrzebuje
jedynie wyjścia na `api.github.com:443` (plus DNS i NTP).

```
timer systemd (11:00, 13:00, 16:00 Europe/Warsaw)
  → cenypradu-trigger.sh
      ├─ GET  /repos/…/contents/data/prices/RRRR/MM/<jutro>.json   → 200: koniec
      └─ POST /repos/…/actions/workflows/scrape-prices.yml/dispatches
```

Cron w workflow zostaje jako zapas; nakładające się uruchomienia serializuje
`concurrency`, a spóźniony cron przed 11:00 czasu polskiego jest pomijany.

## Pliki

| Plik                       | Cel                                              |
| -------------------------- | ------------------------------------------------ |
| `cenypradu-trigger.sh`     | Sprawdza, czy ceny na jutro są w repo; jeśli nie — wyzwala workflow |
| `cenypradu-trigger.service`| Usługa oneshot (DynamicUser, utwardzona), token przez `LoadCredential` |
| `cenypradu-trigger.timer`  | 11:00, 13:00, 16:00 czasu polskiego, `Persistent=true` |

Wymagania: systemd ≥ 247 (`LoadCredential`), `curl`, `tzdata`.

## 1. Token (fine-grained PAT)

GitHub → Settings → Developer settings → Personal access tokens →
**Fine-grained tokens** → *Generate new token*
(<https://github.com/settings/personal-access-tokens/new>):

- **Token name:** `cenypradu-trigger`
- **Expiration:** wg uznania (np. 1 rok — wpisz sobie przypomnienie o rotacji)
- **Repository access:** *Only select repositories* → `cenypradu`
- **Permissions → Repository → Actions:** *Read and write*
  (Metadata: Read-only dodaje się automatycznie). Nic więcej.

Token pozwala wyłącznie uruchamiać/anulować workflowy tego repo — nie daje zapisu
do kodu. `gh auth token` się do tego **nie** nadaje (to token z szerokimi uprawnieniami).

## 2. Instalacja

```bash
sudo install -m 0755 cenypradu-trigger.sh /usr/local/bin/
sudo install -m 0644 cenypradu-trigger.service cenypradu-trigger.timer /etc/systemd/system/
sudo install -d -m 0700 /etc/cenypradu
sudo sh -c 'umask 077; cat > /etc/cenypradu/gh-token'   # wklej token, Enter, Ctrl+D
sudo systemctl daemon-reload
sudo systemctl enable --now cenypradu-trigger.timer
```

## 3. Sprawdzenie

```bash
# Test bez wyzwalania workflow
sudo systemd-run --wait --pipe -p LoadCredential=gh-token:/etc/cenypradu/gh-token \
  -E DRY_RUN=1 /usr/local/bin/cenypradu-trigger.sh

# Ręczne uruchomienie usługi (prawdziwe wyzwolenie, jeśli brak cen na jutro)
sudo systemctl start cenypradu-trigger.service
journalctl -u cenypradu-trigger.service -n 20

# Najbliższe uruchomienia
systemctl list-timers cenypradu-trigger.timer
```

Backfill konkretnego dnia: `DELIVERY_DATE=2026-12-03` (zmienna środowiskowa),
np. `sudo systemd-run --wait --pipe -p LoadCredential=gh-token:/etc/cenypradu/gh-token -E DELIVERY_DATE=2026-12-03 /usr/local/bin/cenypradu-trigger.sh`.

## Sieć (izolowany VLAN)

Maszyna może stać w odizolowanym VLAN-ie bez dostępu do sieci domowej.
Wystarczy ruch wychodzący: DNS (do bramy), NTP (UDP 123) i HTTPS do `api.github.com`.
Poprawny czas jest istotny — timer działa wg zegara systemowego.
