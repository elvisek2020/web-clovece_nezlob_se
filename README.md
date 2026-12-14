# Člověče, nezlob se

Real-time multiplayer webová aplikace pro hru Člověče, nezlob se (Ludo) v prohlížeči.

![Screenshot hry](images/screen-ludo.png)

## 📋 Popis

Online verze klasické deskové hry Člověče, nezlob se pro 2–4 hráče nebo solo režim. Hra běží v reálném čase přes WebSocket. Každá hra má vlastní místnost se čtyřpísmenným kódem, který zakladatel pošle ostatním. V solo režimu hraje jeden hráč proti třem botům.

## ✨ Funkce

- ✅ Úvodní stránka se třemi cestami: hra proti botům, hra s přáteli, připojení ke hře
- ✅ Real-time multiplayer hra pro 2–4 hráče v samostatných místnostech (kód nebo odkaz `?room=KÓD`)
- ✅ Boti i v multiplayeru: volná místa v lobby lze doplnit boty
- ✅ Solo režim proti 1–3 botům, kteří hrají sami
- ✅ Animovaný pohyb figurek po políčkách a hod kostkou, zvýraznění posledního tahu
- ✅ Náhled tahu (kam figurka dojde, koho vyhodí) a tlačítka pro volbu figurky
- ✅ Mobilní rozvržení s kostkou v pevné liště dole
- ✅ Lobby s výběrem barvy a připraveností hráčů
- ✅ Automatické ukončení tahu, když hráč nemá legální tah
- ✅ Návrat do hry po výpadku spojení (15 s na návrat)
- ✅ Ukončení hry po 30 minutách neaktivity
- ✅ SVG hrací plocha a statistiky hráčů

## 📖 Použití

### Hra s přáteli (2–4 hráči, lidé i boti)

1. **Založení hry**: Zadejte jméno a v kartě „Hra s přáteli“ klikněte na „Založit hru“. Zobrazí se kód místnosti.
2. **Pozvání**: Pošlete přátelům kód, nebo tlačítkem „Poslat odkaz na hru“ odkaz `…/?room=KÓD` (na mobilu nativní sdílení, jinak schránka).
3. **Připojení**: Ostatní zadají jméno a kód v kartě „Připojit se ke hře“ (z odkazu je kód předvyplněný). Když je místnost plná a je v ní bot, nový hráč ho nahradí.
4. **Boti**: Tlačítkem „+ Přidat bota“ doplníte volná místa, křížkem bota odeberete. Boti jsou vždy připraveni a hrají sami.
5. **Výběr barvy**: Vyberte si barvu. Barvu bota si můžete vzít, bot dostane tu vaši.
6. **Spuštění hry**: Hra začne sama, jakmile jsou připraveni všichni hráči (aspoň 2 včetně botů). Pokud už jste připraveni a přidáte bota, spusťte ji tlačítkem „Spustit hru“.
6. **Hraní**:
   - Hoďte kostkou tlačítkem „Hodit kostkou“
   - Táhněte kliknutím na zvýrazněnou figurku nebo na tlačítko s jejím číslem (najetím myší uvidíte, kam dojde)
   - Bez figurky na ploše máte 3 pokusy o šestku, po šestce a tahu házíte znovu
   - Na jednom políčku stojí jen jedna figurka: na soupeře vyhodíte, na vlastní nesmíte
   - Do domečku je nutné trefit se přesně
   - Cíl: obsadit všechna 4 políčka domečku

### Solo režim

1. **Spuštění**: Jméno je nepovinné. V kartě „Hra proti botům“ zvolte počet soupeřů (1–3, volba se pamatuje) a klikněte na „Hrát proti botům“. Hra začne hned.
2. **Boti**: Soupeře hrají boti sami: házejí a táhnou s krátkou pauzou, abyste tahy viděli. Volí vyhození, nasazení a vstup do domečku a vyhýbají se políčkům, kde je může soupeř vyhodit.
3. **Hraní**: Hrajete svou barvou, na tahu jste jen ve svém kole.
4. **Ukončení**: Hru lze kdykoliv ukončit tlačítkem „Ukončit hru“, „Nová hra“ na konci začne rovnou další.

## 🚀 Deployment

### Předpoklady

- Docker a Docker Compose

### Vývoj (lokální build)

V `docker-compose.yml` je aktivní sekce `build`.

```bash
docker compose up -d --build
```

Aplikace bude dostupná na `http://localhost:8080` (port 8080 je mapován na port 8000 v kontejneru).

### Produkce (image z GHCR)

V `docker-compose.yml` zakomentujte `build` a odkomentujte `image`:

```yaml
services:
  app:
    image: ghcr.io/elvisek2020/web-clovece_nezlob_se:latest
```

```bash
docker compose up -d
```

#### Update aplikace

```bash
docker compose pull && docker compose up -d
```

#### Rollback na konkrétní verzi

V `docker-compose.yml` změňte tag image:

```yaml
services:
  app:
    image: ghcr.io/elvisek2020/web-clovece_nezlob_se:sha-<commit-sha>
```

### Konfigurace (proměnné prostředí)

Vzor je v `.env.example`.

| Proměnná | Výchozí | Popis |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`. V produkci doporučeno `WARNING`. |
| `CORS_ORIGINS` | `*` | Povolené adresy webu oddělené čárkou (např. `https://clovece.example.cz`). Kontroluje i hlavičku `Origin` u WebSocketu. `*` = bez kontroly. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IP adresy reverzní proxy, jejichž hlavičce `X-Forwarded-For` aplikace věří (čte ji uvicorn). Za Nginx Proxy Managerem nastavte jeho IP v dockerové síti. Bez proxy nechte výchozí hodnotu, jinak by šlo limity obejít podvrženou hlavičkou. |

### GitHub Container Registry (GHCR)

- **Latest**: `ghcr.io/elvisek2020/web-clovece_nezlob_se:latest`
- **Konkrétní commit**: `ghcr.io/elvisek2020/web-clovece_nezlob_se:sha-<commit-sha>`

Image je veřejný, pull nevyžaduje přihlášení. Workflow `.github/workflows/docker.yml` po každém push do `main` spustí testy a teprve po jejich úspěchu sestaví multi-arch image (`linux/amd64`, `linux/arm64`).

---

## 🔧 Technická dokumentace

### 🏗️ Architektura

- **Místnosti**: každá hra má vlastní místnost (`GameSession`) se čtyřpísmenným kódem, nejvýš 50 místností.
- **WebSocket komunikace**: veškerá komunikace probíhá přes `/ws`.
- **Server-side validace**: herní logika i kontrola tahů běží na serveru, frontend jen zobrazuje stav.
- **In-memory storage**: data jsou jen v RAM, restart kontejneru ukončí rozehrané hry.
- **SVG plocha**: figurky se umisťují na kotevní body v SVG.

### 🔒 Bezpečnost

- Limit 10 spojení a 5 her na IP, 60 zpráv za 10 s na spojení, zprávy nejvýš 4 KB.
- IP klienta se bere ze spojení; `X-Forwarded-For` jen od proxy uvedené ve `FORWARDED_ALLOW_IPS`.
- Jedno spojení = jeden hráč v jedné místnosti.
- Kontrola typů všech vstupů, jméno jen z písmen, číslic, mezer, `-` a `_` (max. 20 znaků).
- Token pro návrat do hry je náhodné UUID, porovnává se v konstantním čase.
- Hlavičky `Content-Security-Policy` (skripty jen ze souborů), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`.
- Kontejner běží pod uživatelem bez oprávnění roota (UID 1000), API dokumentace je vypnutá.

### Technický stack

**Backend:** FastAPI (Python 3.12), WebSockety, Uvicorn

**Frontend:** Vanilla JavaScript, HTML5, CSS3, SVG

**Deployment:** Docker, Docker Compose, GitHub Actions, GHCR

### 📁 Struktura projektu

```
web-clovece_nezlob_se/
├── app/
│   ├── models.py              # Datové modely (GameSession, Player, Piece, stavy)
│   └── game_logic.py          # Pravidla hry (nasazení, pohyb, vyhození, cíl, střídání tahů)
├── static/
│   ├── index.html             # Stránka (přihlášení, lobby, hra); __APP_VERSION__ doplní server
│   ├── style.css
│   ├── app.js                 # WebSocket komunikace, UI, vykreslení figurek
│   ├── version.json           # Verze aplikace
│   └── images/                # SVG hrací plocha a pozadí
├── tests/                     # Testy (pytest)
├── main.py                    # FastAPI aplikace, WebSocket endpoint, správa místností
├── requirements.txt           # Závislosti aplikace
├── requirements-dev.txt       # Závislosti pro testy
├── .env.example               # Vzor konfigurace
├── Dockerfile
└── docker-compose.yml
```

### 🔧 API dokumentace

#### HTTP

- `GET /` – hlavní stránka
- `GET /health` – stav aplikace (`{"status": "ok", "rooms": N}`), používá ho healthcheck

#### WebSocket `/ws`

Zprávy jsou JSON objekty s polem `type`.

| Klient → server | Parametry |
|---|---|
| `create_room` | `name`, `solo_mode` (bool), `bots` (1–3, jen solo) |
| `join_room` | `name`, `room_code` |
| `reconnect` | `token` |
| `select_color` | `color` (`red`, `blue`, `green`, `yellow`) |
| `set_ready` | `ready` (bool) |
| `add_bot` | – (lobby, ne solo) |
| `remove_bot` | `bot_id` |
| `start_game`, `roll_dice`, `skip_turn`, `leave_lobby`, `end_solo_game`, `new_game` | – |
| `move_piece` | `piece_id` |

Server posílá mimo jiné `joined`, `reconnected`, `lobby_state`, `game_state`, `game_started`, `dice_rolled`, `piece_moved`, `game_end`, `player_disconnected`, `game_reset` a `error`.

### 💻 Vývoj

#### Spuštění bez Dockeru

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
```

```bash
.venv/bin/uvicorn main:app --reload
```

#### Testy

```bash
.venv/bin/pytest
```

Testy pokrývají pravidla hry, průběh hry přes WebSocket (lobby, tahy, odchod hráče, návrat po výpadku) a bezpečnost (validace vstupů, limity, hlavičky). Spouští se i v CI před buildem image.

#### Ruční testování

- **Multiplayer**: otevřete aplikaci ve více oknech prohlížeče.
- **Solo režim**: tlačítko „Solo režim“.
- **Logy**: `docker logs web-clovece_nezlob_se -f`, pro detail `LOG_LEVEL=DEBUG`.

#### Verze

Verze je v `static/version.json`. Server ji při startu doplní do stránky a za odkazy na `style.css` a `app.js` (`?v=`), aby prohlížeč po vydání nenačítal staré soubory. Po změně CSS nebo JS verzi zvyšte.

### 🎨 UI/UX

Aplikace používá **box-style komponenty** pro konzistentní vzhled:

- Všechny komponenty mají boxový vzhled s rámečky
- Konzistentní barvy a rozestupy
- Responzivní design
- SVG vizualizace hrací plochy s anchor body pro přesné pozicování figurek
- Automatické reconnect při ztrátě spojení (token se ukládá do sessionStorage)
- Zobrazení statistik hráčů během hry
- Barevné rozlišení hráčů v lobby i během hry

### 📚 Další zdroje

- [FastAPI dokumentace](https://fastapi.tiangolo.com/)
- [WebSocket API](https://developer.mozilla.org/en-US/docs/Web/API/WebSocket)
- [Docker dokumentace](https://docs.docker.com/)
- [SVG dokumentace](https://developer.mozilla.org/en-US/docs/Web/SVG)

📄 Licence

Tento projekt je vytvořen pro vzdělávací účely.
