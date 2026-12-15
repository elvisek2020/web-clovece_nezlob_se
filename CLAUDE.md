# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Realtime multiplayer hra Člověče, nezlob se: FastAPI + WebSocket, frontend ve vanilla JS, data jen v RAM (žádná databáze). Jazyk repa (README, komentáře, texty pro hráče) je čeština.

## Příkazy

Lokálně je systémový Python 3.15, image běží na 3.12. Testy proto spouštěj ve venv s 3.12:

```bash
uv venv -p 3.12 .venv && uv pip install -p .venv/bin/python -r requirements.txt -r requirements-dev.txt
.venv/bin/pytest                                   # všechny testy (pytest.ini: testpaths=tests, pythonpath=.)
.venv/bin/pytest tests/test_websocket.py -k reconnect   # jeden test / skupina
.venv/bin/uvicorn main:app --reload                # vývojový server na :8000
docker compose up -d --build                       # kontejner na http://localhost:8080
```

Linter ani formatter v projektu není. CI (`.github/workflows/docker.yml`) spustí `pytest` a teprve po úspěchu staví multi-arch image do `ghcr.io/elvisek2020/web-clovece_nezlob_se` (tagy `latest` a `sha-<commit>`).

## Architektura

- **`main.py`** (v kořeni, spouští se `uvicorn main:app`, ne `app.main:app`) drží veškerý serverový stav v globálních slovnících: `rooms` (kód → `GameSession`), `connected_clients` (player_id → WebSocket), `player_tokens`, `player_room`, `player_last_activity`, `disconnect_tasks`, plus počítadla pro limity. Kdo maže hráče nebo místnost, musí uklidit všechny slovníky (`remove_player_from_room`, `delete_room`).
- **Jeden endpoint `/ws`** zpracovává JSON zprávy s polem `type`. `create_room` / `join_room` / `reconnect` se řeší přímo v `websocket_endpoint`, vše ostatní v `handle_room_message`. Jedno spojení = jeden hráč v jedné místnosti. Po každé změně server rozešle celý stav (`send_lobby_state` / `game_state_message`, ten přidává `movable_piece_ids` a `movable_moves` s cílem každého tahu) a frontend jen vykreslí, co dostal. Hru spouští vždy `start_room_game`: multiplayer sám, jakmile jsou všichni (≥ 2) připraveni, solo hned při založení i po „Nová hra“.
- **`app/game_logic.py`** jsou čistá pravidla bez I/O. Jediným zdrojem pravidel pohybu je `preview_move` (cíl tahu, blokace, vyhození) — staví na něm `can_move_piece`, `move_piece`, náhled pro klienta i `choose_bot_move`. `apply_roll` zpracuje hod (legální tahy, `INITIAL_ROLL_ATTEMPTS` pokusy o šestku bez figurek na ploše, propadnutí tahu), `end_turn` extra hod po šestce a předání tahu. `last_roll_value` / `last_roll_player_id` drží poslední hod i po předání tahu (`last_dice_roll` se nuluje). Pozice: dráha 0–51 (`START_INDEX` red 0, blue 13, yellow 26, green 39), domeček (`home_lane`) má 4 políčka 0–3. `settle_home_lane` označí souvislou řadu figurek od políčka 3 jako `FINISHED` (pozice zůstává číslo políčka, figurka už nemá kam jít a stále políčko blokuje). Vítěz = všechny 4 figurky `FINISHED`.
- **Boti**: `Player.is_bot`, vytváří je `create_bot` (první volná barva, vždy `ready`). V solo je `add_solo_bots` přidá při startu podle `room.solo_bots` (1–3 z `create_room`). V multiplayer lobby je přidávají a odebírají zprávy `add_bot` / `remove_bot`. Člověk, který se připojí do plné místnosti, nahradí bota, a výběrem barvy bota se s ním vymění. Místnost, kde zbyli jen boti, se maže (`remove_player_and_notify`). Člověk hraje jen svou barvou, kontrola tahu je pro oba režimy stejná (`current_player_id == player_id`). Boti hrají sami: `send_game_state` volá `schedule_bots`, ten spustí jednu úlohu `run_bots` na místnost (`room.bot_task`), která po `BOT_ACTION_DELAY` hází a táhne přes stejné `perform_roll` / `perform_move` jako člověk, dokud není na tahu člověk. `delete_room` úlohu ruší.
- **Odpojení**: při ztrátě spojení během hry běží 15s `schedule_disconnect_removal`; `reconnect` s tokenem ho zruší a staré spojení zavře kódem 4000 (klient se pak sám znovu nepřipojuje). `finally` v endpointu uklízí, jen když `connected_clients[pid]` je to samé spojení nebo `None` (ping ho už vyřadil); jiné spojení znamená reconnect a to se odpojit nesmí. Odchod i vypršení jde přes `remove_player_and_notify` (předá tah, ukončí hru pod 2 hráče, smaže solo místnost).
- **Úklid na pozadí** (`cleanup_task` → `run_cleanup`, `ping_clients`) startuje v `lifespan`: hráč bez spojení 120 s, místnost v jakémkoli stavu bez aktivity 30 min (pong se nepočítá), prázdná místnost 5 min.
- **Frontend** (`static/app.js`): figurky se umisťují na kotevní body v `static/images/board_modern_52.svg` (`track-N`, `home-<barva>-N`, `lane-<barva>-N`, mapování v `pawnToAnchorId`). Klikací figurky a tlačítka pro volbu tahu určuje `movable_piece_ids` / `movable_moves` ze serveru, klient pravidla nepočítá. Figurky zůstávají v SVG mezi stavy (`pieceEls`), změnu pozice `renderPiecesSVG` animuje po políčkách (`movePath`, Web Animations API, pozice přes `style.transform`); vyhozená figurka jde domů až po doskoku. `prefers-reduced-motion` animace vypíná. Od 951 px je herní obrazovka `position: fixed` a stránka neroluje. Grid má dva sloupce (vlevo `.game-sidebar` s kostkou a hráči, pod ním `.game-side-info` se statistikou, průběhem hry a odchodem) a v širokém okně (`min-aspect-ratio: 8/5`) tři, kdy `.game-side-info` přejde doprava. Deska je čtverec podle volného místa (`container-type: size`, `min(100cqw, 100cqh)`). Na velkém monitoru panely zvětší `--ui-zoom` (CSS `zoom`, šířka `--sidebar-w` roste s ním), v nízkém okně (`max-height: 820px`) se zhušťují. Pod 950 px roluje stránka a box s kostkou je pevná lišta dole. Úvodní stránka má tři karty (proti botům / s přáteli / připojit se). Odkaz `/?room=KÓD` předvyplní kód a po připojení se z adresy smaže. Jméno hráče a počet botů pro solo se pamatují v `localStorage` (přes `storageGet` / `storageSet` v try/catch). Hody, tahy a odpojení hráčů jdou do boxu Průběh hry (`logRoll`, `logMove`, `addLogEntry`, jen přes `textContent`), ne do toastů. Chyby mimo přihlašovací obrazovku jdou do toastů (`showError` → `showToast`). Návrat po výpadku používá token v `sessionStorage`.

## Bezpečnost a omezení, která testy hlídají

- IP klienta je `websocket.client.host`. `X-Forwarded-For` ručně nečti: zpracuje ho uvicorn jen od adres ve `FORWARDED_ALLOW_IPS`. Rate limit je na spojení, limit spojení na IP.
- Každé pole ze zprávy ověř typově (`as_str`, `is True`, `isinstance`) — nevalidní vstup nesmí shodit spojení.
- CSP povoluje skripty jen ze souborů: žádné inline `<script>` ani `onclick=`, události přes `addEventListener`.
- Žádné `alert()` / `confirm()` / `prompt()` (hlídá test): dialogy jdou přes jeden modal `#confirm-overlay` v `index.html` — `confirmAction(title, message, okLabel, cb, danger)` podle konvence `web-app-interactions`, obecně `openModal({title, message, buttons, kind, dismissible})`. Escape a klik na pozadí zavírají (jen když `dismissible`), Tab zůstává v dialogu, fokus se vrací. Konec hry je nezavíratelný modal `kind: "game-end"`; herní klávesy (mezerník) při otevřeném dialogu nefungují. Text od uživatele do `innerHTML` jen přes `escapeHtml`.
- `index.html` je statický, server při startu nahradí `__APP_VERSION__` verzí ze `static/version.json` (zobrazení a `?v=` u CSS/JS). Verze se načítá jednou při startu.

## Testy

`tests/conftest.py` před každým testem vyčistí globální stav v `main.py` a nabízí `create_room`, `join_room`, `recv_until`. Fixture `client` sdílí jeden blocking portal (jednu smyčku událostí) pro všechna spojení — bez něj má každé WebSocket spojení vlastní vlákno a rozesílání zpráv mezi nimi občas ztratí probuzení (testy náhodně visí). `TestClient` se používá bez `with`, aby neběžel lifespan. Serverový `finally` starého spojení v TestClientu proběhne až po zavření klienta, ne hned po `close()` ze serveru. Pro deterministický hod kostkou monkeypatchuj `main.roll_dice`, pro testy botů `main.BOT_ACTION_DELAY = 0`. `pytest-timeout` (30 s) ukončí test, který čeká na zprávu, jež nepřijde.

## Konvence repa

- Commit, push ani změnu verze nedělej bez výslovného pokynu.
- Verze ve `static/version.json` se zvedá při změně `app.js` / `style.css` a při vydání. Formát `RRRRMMDD.HHMM`, nastavit: `printf '{"version": "%s"}\n' "$(date +%Y%m%d.%H%M)" > static/version.json`.
- `_docs/` a `_backup/` jsou lokální a necommitují se. Konfigurace jen přes proměnné prostředí (`LOG_LEVEL`, `CORS_ORIGINS`, `FORWARDED_ALLOW_IPS`, vzor v `.env.example`).
