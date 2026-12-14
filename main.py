from contextlib import asynccontextmanager
import asyncio
import string
import secrets
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
import json
import re
import uuid
import logging
import time
import os
from collections import defaultdict
from typing import Dict, Optional
from app.models import GameSession, Player, GameStatus, PieceStatus
from app.game_logic import (
    INITIAL_ROLL_ATTEMPTS, apply_roll, choose_bot_move, initialize_game, preview_move, roll_dice, move_piece,
    end_turn, check_game_end, can_move_piece, has_pieces_on_board, get_can_move_pawn_ids,
)

log_level = os.getenv('LOG_LEVEL', 'INFO').upper()
logging.basicConfig(
    level=getattr(logging, log_level, logging.INFO),
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger(__name__)

# --- Konfigurace ---
MAX_WS_MESSAGE_SIZE = 4096
MAX_CONNECTIONS_PER_IP = 10
RATE_LIMIT_MESSAGES = 60  # solo hráč hází i za boty, rychlé klikání nesmí narazit
RATE_LIMIT_WINDOW = 10
PLAYER_NAME_MAX_LENGTH = 20
# \w v Pythonu pokrývá i diakritiku; mezera jen obyčejná (žádné tabulátory a nové řádky)
PLAYER_NAME_PATTERN = re.compile(r'^[\w \-]{1,20}$')
WS_PING_INTERVAL = 30
PLAYER_DISCONNECT_TIMEOUT = 120
DISCONNECT_GRACE_PERIOD = 15
CLEANUP_CHECK_INTERVAL = 15
MAX_ROOMS = 50
MAX_ROOMS_PER_IP = 5
EMPTY_ROOM_TIMEOUT = 300  # smazat prázdnou místnost po 5 min
GAME_INACTIVITY_TIMEOUT = 1800  # zrušit místnost (lobby, hru i dohranou hru) po 30 min neaktivity

COLOR_NAMES_CS = {"red": "Červený", "blue": "Modrý", "green": "Zelený", "yellow": "Žlutý"}
ROOM_CODE_LENGTH = 4
MAX_PLAYERS = 4
BOT_ACTION_DELAY = 0.8  # s mezi akcemi bota (hod, tah), aby hráč stihl sledovat animace

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

# Povolené originy pro WebSocket (a CORS). "*" = bez kontroly.
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self' ws: wss:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def load_version() -> str:
    try:
        return str(json.loads((STATIC_DIR / "version.json").read_text(encoding="utf-8")).get("version", ""))
    except Exception:
        return ""  # chybějící nebo poškozený soubor nesmí shodit aplikaci


APP_VERSION = load_version()


# ╔══════════════════════════════════════════════╗
# ║  Globální stav                               ║
# ╚══════════════════════════════════════════════╝

rooms: Dict[str, GameSession] = {}          # room_code -> session
connected_clients: Dict[str, WebSocket] = {}  # player_id -> ws
player_tokens: Dict[str, str] = {}          # player_id -> token
player_room: Dict[str, str] = {}            # player_id -> room_code
player_last_activity: Dict[str, float] = {}

ip_connections: Dict[str, int] = defaultdict(int)
rate_limit_buckets: Dict[str, list] = defaultdict(list)
disconnect_tasks: Dict[str, asyncio.Task] = {}


# ╔══════════════════════════════════════════════╗
# ║  Pomocné funkce                              ║
# ╚══════════════════════════════════════════════╝

def generate_room_code() -> str:
    while True:
        code = ''.join(secrets.choice(string.ascii_uppercase) for _ in range(ROOM_CODE_LENGTH))
        if code not in rooms:
            return code


def get_client_ip(websocket: WebSocket) -> str:
    # X-Forwarded-For se tu ručně nečte (šlo by ho podvrhnout a obejít limity).
    # Za reverzní proxy ho bezpečně zpracuje uvicorn podle FORWARDED_ALLOW_IPS.
    if websocket.client:
        return websocket.client.host
    return "unknown"


def is_origin_allowed(origin: Optional[str]) -> bool:
    if "*" in ALLOWED_ORIGINS:
        return True
    return origin in ALLOWED_ORIGINS


def as_str(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def check_rate_limit(client_key: str) -> bool:
    now = time.time()
    bucket = rate_limit_buckets[client_key]
    bucket[:] = [t for t in bucket if now - t < RATE_LIMIT_WINDOW]
    if len(bucket) >= RATE_LIMIT_MESSAGES:
        return True
    bucket.append(now)
    return False


def release_connection(client_ip: str, conn_key: str):
    ip_connections[client_ip] = max(0, ip_connections[client_ip] - 1)
    if ip_connections[client_ip] == 0:
        ip_connections.pop(client_ip, None)
    rate_limit_buckets.pop(conn_key, None)


def validate_player_name(name: str) -> Optional[str]:
    if not name:
        return "Jméno je povinné"
    if len(name) > PLAYER_NAME_MAX_LENGTH:
        return f"Jméno může mít maximálně {PLAYER_NAME_MAX_LENGTH} znaků"
    if not PLAYER_NAME_PATTERN.match(name):
        return "Jméno obsahuje nepovolené znaky"
    return None


def get_player_room(pid: str) -> Optional[GameSession]:
    code = player_room.get(pid)
    if code:
        return rooms.get(code)
    return None


def reset_room(room: GameSession):
    room.status = GameStatus.WAITING
    room.current_player_id = None
    room.last_dice_roll = 0
    room.last_roll_value = 0
    room.last_roll_player_id = None
    room.can_roll_dice = True
    room.initial_rolls_remaining = {}
    room.winner_id = None
    room.solo_mode = False
    room.solo_player_id = None
    room.last_activity = time.time()


def delete_room(room_code: str):
    room = rooms.pop(room_code, None)
    if room:
        if room.bot_task and not room.bot_task.done():
            room.bot_task.cancel()
        for p in room.players:
            player_room.pop(p.player_id, None)
            player_tokens.pop(p.player_id, None)
            player_last_activity.pop(p.player_id, None)
        logger.info(f"[ROOM] Místnost {room_code} smazána")


def remove_player_from_room(pid: str, room: GameSession):
    room.players = [p for p in room.players if p.player_id != pid]
    player_room.pop(pid, None)
    player_tokens.pop(pid, None)
    player_last_activity.pop(pid, None)
    connected_clients.pop(pid, None)
    room.last_activity = time.time()


# ╔══════════════════════════════════════════════╗
# ║  Broadcast / send                            ║
# ╚══════════════════════════════════════════════╝

async def broadcast_to_room(room: GameSession, message: dict):
    disconnected = []
    for p in room.players:
        ws = connected_clients.get(p.player_id)
        if ws:
            try:
                await ws.send_json(message)
            except Exception:
                disconnected.append(p.player_id)
    for pid in disconnected:
        connected_clients.pop(pid, None)


async def send_to_player(pid: str, message: dict):
    ws = connected_clients.get(pid)
    if ws:
        try:
            await ws.send_json(message)
        except Exception:
            logger.error(f"Chyba při odesílání zprávy hráči {pid}")


def lobby_can_start(room: GameSession) -> bool:
    """Hru lze spustit: aspoň 2 hráči (boti se počítají) a všichni připraveni (boti vždy jsou)."""
    return (
        room.status == GameStatus.WAITING
        and len(room.players) >= (1 if room.solo_mode else 2)
        and all(p.ready for p in room.players)
    )


async def send_lobby_state(room: GameSession):
    can_start = lobby_can_start(room)

    used_colors = {p.color for p in room.players if p.color}
    available_colors = [c for c in room.COLORS if c not in used_colors]

    await broadcast_to_room(room, {
        "type": "lobby_state",
        "room_code": room.room_code,
        "status": room.status.value,
        "players": [p.to_dict() for p in room.players],
        "can_start": can_start,
        "available_colors": available_colors,
        "all_colors": room.COLORS,
        "solo_mode": room.solo_mode,
        "max_players": MAX_PLAYERS,
    })


def movable_piece_ids(room: GameSession) -> list:
    """Figurky, kterými může hráč na tahu právě táhnout (klient je jen zvýrazní)."""
    if room.status != GameStatus.PLAYING or room.can_roll_dice or room.last_dice_roll <= 0:
        return []
    player = room.get_current_player()
    return get_can_move_pawn_ids(room, player, room.last_dice_roll) if player else []


def movable_moves(room: GameSession, piece_ids: list) -> list:
    """Kam by tahnutelné figurky došly — klient podle toho ukáže náhled tahu."""
    player = room.get_current_player()
    if not player:
        return []
    moves = []
    for piece in player.pieces:
        if piece.piece_id not in piece_ids:
            continue
        preview = preview_move(room, player, piece, room.last_dice_roll)
        if preview:
            moves.append({
                "piece_id": piece.piece_id,
                "status": preview["status"].value,
                "position": preview["position"],
                "captures": preview["captured"] is not None,
                "from_home": piece.status == PieceStatus.HOME,
            })
    return moves


def game_state_message(room: GameSession) -> dict:
    state = room.to_dict()
    state["type"] = "game_state"
    state["movable_piece_ids"] = movable_piece_ids(room)
    state["movable_moves"] = movable_moves(room, state["movable_piece_ids"])
    return state


async def send_game_state(room: GameSession):
    await broadcast_to_room(room, game_state_message(room))
    schedule_bots(room)


async def send_game_state_to_player(pid: str, room: GameSession):
    await send_to_player(pid, game_state_message(room))


def bot_name(color: str) -> str:
    return f"Bot {COLOR_NAMES_CS.get(color, color)}"


def create_bot(room: GameSession) -> Optional[Player]:
    """Přidá bota s první volnou barvou. Bot je vždy připraven a hraje za něj server."""
    used = {p.color for p in room.players if p.color}
    free = [c for c in room.COLORS if c not in used]
    if len(room.players) >= MAX_PLAYERS or not free:
        return None
    bot = Player(
        player_id=str(uuid.uuid4()),
        name=bot_name(free[0]),
        token=str(uuid.uuid4()),
        color=free[0],
        is_bot=True,
    )
    bot.ready = True
    room.players.append(bot)
    return bot


def add_solo_bots(room: GameSession):
    for _ in range(room.solo_bots):
        if not create_bot(room):
            break


async def start_room_game(room: GameSession) -> Optional[str]:
    """Spustí hru v místnosti. Vrací text chyby, nebo None."""
    if room.status != GameStatus.WAITING:
        return "Hra již běží"
    if room.solo_mode:
        for p in room.players:
            p.ready = True
        add_solo_bots(room)
    elif len(room.players) < 2:
        return "Potřebujete alespoň 2 hráče"
    if not all(p.ready for p in room.players):
        return "Všichni hráči musí být připraveni"
    try:
        initialize_game(room)
    except ValueError as e:
        return str(e)
    room.last_activity = time.time()
    await broadcast_to_room(room, {
        "type": "game_started",
        "message": "Hra začala!",
        "solo_mode": room.solo_mode,
    })
    await send_game_state(room)
    return None


# ╔══════════════════════════════════════════════╗
# ║  Hod, tah a boti                             ║
# ╚══════════════════════════════════════════════╝

async def perform_roll(room: GameSession, player: Player):
    """Hod kostkou hráče na tahu (člověk i bot) a rozeslání výsledku."""
    dice_value = roll_dice()
    outcome = apply_roll(room, player, dice_value)
    room.last_activity = time.time()
    await broadcast_to_room(room, {
        "type": "dice_rolled",
        "player_id": player.player_id,
        "player_name": player.name,
        "dice_roll": dice_value,
        "turn_ended": outcome["turn_ended"],
        "attempts_left": outcome["attempts_left"],
    })
    await send_game_state(room)


async def perform_move(room: GameSession, player: Player, piece_id: str) -> Optional[str]:
    """Tah figurkou hráče na tahu. Vrací text chyby, nebo None."""
    piece = next((p for p in player.pieces if p.piece_id == piece_id), None)
    if not piece:
        return "Figurka nenalezena"
    if not can_move_piece(room, player, piece, room.last_dice_roll):
        return "Nelze pohnout figurkou"

    result = move_piece(room, player, piece, room.last_dice_roll)
    room.last_activity = time.time()
    await broadcast_to_room(room, {
        "type": "piece_moved",
        "player_id": player.player_id,
        "player_name": player.name,
        "result": result,
    })

    winner_id = check_game_end(room)
    if winner_id:
        winner = room.get_player(winner_id)
        await broadcast_to_room(room, {
            "type": "game_end",
            "winner_id": winner_id,
            "winner_name": winner.name if winner else "",
        })
    else:
        end_turn(room, room.last_dice_roll, after_move=True)
    await send_game_state(room)
    return None


def current_bot(room: GameSession) -> Optional[Player]:
    if rooms.get(room.room_code) is not room or room.status != GameStatus.PLAYING:
        return None
    player = room.get_current_player()
    return player if player and player.is_bot else None


def schedule_bots(room: GameSession):
    """Je-li na tahu bot, spustí (jednu) úlohu, která za boty hraje, dokud není na tahu člověk."""
    if room.bot_task and not room.bot_task.done():
        return
    if current_bot(room):
        room.bot_task = asyncio.create_task(run_bots(room))


async def run_bots(room: GameSession):
    try:
        while True:
            if not current_bot(room):
                return
            await asyncio.sleep(BOT_ACTION_DELAY)
            bot = current_bot(room)
            if not bot:
                return
            if room.can_roll_dice:
                await perform_roll(room, bot)
                continue
            movable = movable_piece_ids(room)
            piece_id = choose_bot_move(room, bot, room.last_dice_roll, movable)
            if piece_id:
                await perform_move(room, bot, piece_id)
            else:
                # Pojistka — bez možného tahu by apply_roll tah ukončil sám
                end_turn(room, room.last_dice_roll)
                await send_game_state(room)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"[BOT] Chyba v místnosti {room.room_code}: {e}")


# ╔══════════════════════════════════════════════╗
# ║  Background tasky                            ║
# ╚══════════════════════════════════════════════╝

async def schedule_disconnect_removal(pid: str):
    """Po grace period odebere hráče z hry, pokud se nevrátil."""
    try:
        await asyncio.sleep(DISCONNECT_GRACE_PERIOD)
    except asyncio.CancelledError:
        return
    finally:
        disconnect_tasks.pop(pid, None)

    if pid in connected_clients:
        return

    await remove_dead_player(pid)


async def remove_dead_player(pid: str):
    await remove_player_and_notify(pid, "se odpojil")


async def remove_player_and_notify(pid: str, reason: str):
    """Odebere hráče z místnosti a ostatním pošle nový stav (odpojení i odchod)."""
    room = get_player_room(pid)
    if not room:
        player_room.pop(pid, None)
        player_tokens.pop(pid, None)
        player_last_activity.pop(pid, None)
        connected_clients.pop(pid, None)
        return

    player = room.get_player(pid)
    player_name = player.name if player else "Neznámý"
    logger.info(f"[ROOM] Odebírám hráče {player_name} ({pid}) z místnosti {room.room_code}: {reason}")

    was_current = room.current_player_id == pid
    nxt = room.get_next_player() if was_current else None
    remove_player_from_room(pid, room)

    solo_owner_left = room.solo_mode and room.solo_player_id == pid
    only_bots_left = not any(not p.is_bot for p in room.players)
    if only_bots_left or solo_owner_left:
        delete_room(room.room_code)
        return

    if room.status == GameStatus.PLAYING:
        if len(room.players) < 2 and not room.solo_mode:
            await broadcast_to_room(room, {
                "type": "game_reset",
                "message": f"{player_name} {reason} — hra ukončena",
            })
            delete_room(room.room_code)
        elif was_current:
            if not nxt or nxt.player_id == pid:
                nxt = room.players[0]
            if nxt:
                room.current_player_id = nxt.player_id
                room.can_roll_dice = True
                room.last_dice_roll = 0
                if not has_pieces_on_board(room, nxt):
                    room.initial_rolls_remaining[nxt.player_id] = INITIAL_ROLL_ATTEMPTS
            await broadcast_to_room(room, {
                "type": "player_disconnected",
                "message": f"{player_name} {reason} — pokračuje další hráč",
            })
            await send_game_state(room)
        else:
            await broadcast_to_room(room, {
                "type": "player_disconnected",
                "message": f"{player_name} {reason}",
            })
            await send_game_state(room)
    elif room.status == GameStatus.WAITING:
        await send_lobby_state(room)
    else:
        await send_game_state(room)


async def cleanup_task():
    while True:
        await asyncio.sleep(CLEANUP_CHECK_INTERVAL)
        try:
            await run_cleanup(time.time())
        except Exception as e:
            logger.error(f"[CLEANUP] Chyba: {e}")


async def run_cleanup(now: float):
    """Jeden průchod úklidu (odděleně kvůli testům)."""
    # Mrtvé hráče (odpojení + timeout)
    dead = [
        pid for pid, ts in list(player_last_activity.items())
        if now - ts > PLAYER_DISCONNECT_TIMEOUT and pid not in connected_clients
    ]
    for pid in dead:
        await remove_dead_player(pid)

    # Neaktivní místnosti (lobby, hra i dohraná hra) — ping/pong se jako aktivita nepočítá
    inactive = [
        (code, room) for code, room in list(rooms.items())
        if room.players and now - room.last_activity > GAME_INACTIVITY_TIMEOUT
    ]
    for code, room in inactive:
        logger.info(f"[CLEANUP] Místnost {code} zrušena pro neaktivitu ({GAME_INACTIVITY_TIMEOUT}s)")
        await broadcast_to_room(room, {
            "type": "game_reset",
            "message": "Místnost zrušena — 30 minut bez aktivity",
        })
        delete_room(code)

    # Prázdné místnosti
    empty = [
        code for code, room in list(rooms.items())
        if not room.players and now - room.last_activity > EMPTY_ROOM_TIMEOUT
    ]
    for code in empty:
        delete_room(code)


async def ping_clients():
    while True:
        await asyncio.sleep(WS_PING_INTERVAL)
        disconnected = []
        for pid, ws in list(connected_clients.items()):
            try:
                await ws.send_json({"type": "ping"})
            except Exception:
                disconnected.append(pid)
        for pid in disconnected:
            logger.info(f"[PING] Hráč {pid} nereaguje")
            connected_clients.pop(pid, None)


# ╔══════════════════════════════════════════════╗
# ║  FastAPI app                                 ║
# ╚══════════════════════════════════════════════╝

@asynccontextmanager
async def lifespan(_app):
    t1 = asyncio.create_task(cleanup_task())
    t2 = asyncio.create_task(ping_clients())
    yield
    t1.cancel()
    t2.cancel()

app = FastAPI(title="Online Člověče, nezlob se", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=["GET"], allow_headers=["*"])
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for key, value in SECURITY_HEADERS.items():
        response.headers.setdefault(key, value)
    return response


INDEX_HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace("__APP_VERSION__", APP_VERSION)


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def get_index():
    return HTMLResponse(INDEX_HTML, headers={"Cache-Control": "no-cache"})


@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check():
    return {"status": "ok", "rooms": len(rooms)}


# ╔══════════════════════════════════════════════╗
# ║  WebSocket endpoint                          ║
# ╚══════════════════════════════════════════════╝

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    client_ip = get_client_ip(websocket)

    if not is_origin_allowed(websocket.headers.get("origin")):
        await websocket.close(code=1008, reason="Nepovolený původ")
        return

    if ip_connections.get(client_ip, 0) >= MAX_CONNECTIONS_PER_IP:
        await websocket.close(code=1008, reason="Příliš mnoho spojení")
        return

    await websocket.accept()
    ip_connections[client_ip] += 1
    # Rate limit na spojení — hráči za jednou NAT si ho nesdílejí
    conn_key = f"{client_ip}:{id(websocket)}"
    player_id = None

    try:
        while True:
            data = await websocket.receive_text()

            if len(data) > MAX_WS_MESSAGE_SIZE:
                await websocket.send_json({"type": "error", "message": "Zpráva je příliš velká"})
                continue

            if check_rate_limit(conn_key):
                await websocket.send_json({"type": "error", "message": "Příliš mnoho požadavků"})
                continue

            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "Neplatný formát zprávy"})
                continue

            if not isinstance(message, dict) or not isinstance(message.get("type"), str):
                await websocket.send_json({"type": "error", "message": "Neplatný formát zprávy"})
                continue

            msg_type = message["type"][:32]

            if msg_type == "pong":
                if player_id:
                    player_last_activity[player_id] = time.time()
                continue

            if player_id:
                player_last_activity[player_id] = time.time()
                room = get_player_room(player_id)
                if room:
                    room.last_activity = time.time()

            if msg_type not in ("game_state", "lobby_state", "pong"):
                logger.info(f"[WS] {player_id or 'anon'}: {msg_type}")

            # Jedno spojení = jeden hráč v jedné místnosti
            if msg_type in ("create_room", "join_room", "reconnect") and player_id and get_player_room(player_id):
                await websocket.send_json({"type": "error", "message": "Už jste v místnosti"})
                continue

            # ── create_room ───────────────────────────────
            if msg_type == "create_room":
                name = as_str(message.get("name"))
                name_error = validate_player_name(name)
                if name_error:
                    await websocket.send_json({"type": "error", "message": name_error})
                    continue

                if len(rooms) >= MAX_ROOMS:
                    await websocket.send_json({"type": "error", "message": "Maximální počet místností dosažen"})
                    continue

                if sum(1 for r in rooms.values() if r.creator_ip == client_ip) >= MAX_ROOMS_PER_IP:
                    await websocket.send_json({"type": "error", "message": "Z této adresy je otevřeno příliš mnoho her"})
                    continue

                solo_mode = message.get("solo_mode") is True
                bots = message.get("bots", 3)
                if not isinstance(bots, int) or isinstance(bots, bool) or not 1 <= bots <= MAX_PLAYERS - 1:
                    bots = 3
                code = generate_room_code()
                room = GameSession(room_code=code, solo_mode=solo_mode, creator_ip=client_ip, solo_bots=bots)
                rooms[code] = room

                player_id = str(uuid.uuid4())
                token = str(uuid.uuid4())
                selected_color = room.COLORS[0]

                player = Player(player_id=player_id, name=name, token=token, color=selected_color)
                room.players.append(player)

                connected_clients[player_id] = websocket
                player_tokens[player_id] = token
                player_room[player_id] = code
                player_last_activity[player_id] = time.time()

                if solo_mode:
                    room.solo_player_id = player_id

                logger.info(f"[ROOM] Vytvořena místnost {code} hráčem {name} (solo={solo_mode})")

                await websocket.send_json({
                    "type": "joined",
                    "player_id": player_id,
                    "token": token,
                    "room_code": code,
                    "solo_mode": solo_mode,
                })
                if solo_mode:
                    # Solo hra nemá na co čekat — rovnou start
                    await start_room_game(room)
                else:
                    await send_lobby_state(room)

            # ── join_room ─────────────────────────────────
            elif msg_type == "join_room":
                name = as_str(message.get("name"))
                name_error = validate_player_name(name)
                if name_error:
                    await websocket.send_json({"type": "error", "message": name_error})
                    continue

                code = as_str(message.get("room_code")).upper()
                if not code or len(code) != ROOM_CODE_LENGTH:
                    await websocket.send_json({"type": "error", "message": "Neplatný kód místnosti"})
                    continue

                room = rooms.get(code)
                if not room:
                    await websocket.send_json({"type": "error", "message": "Místnost nenalezena"})
                    continue

                if room.status != GameStatus.WAITING:
                    await websocket.send_json({"type": "error", "message": "Hra v této místnosti už běží"})
                    continue

                if room.solo_mode:
                    await websocket.send_json({"type": "error", "message": "Místnost je v solo režimu"})
                    continue

                if len(room.players) >= MAX_PLAYERS:
                    # Plnou místnost s botem uvolní bot — člověk má přednost
                    bot = next((p for p in reversed(room.players) if p.is_bot), None)
                    if not bot:
                        await websocket.send_json({"type": "error", "message": "Místnost je plná"})
                        continue
                    room.players.remove(bot)

                if any(p.name.lower() == name.lower() for p in room.players):
                    await websocket.send_json({"type": "error", "message": "Jméno je již obsazené"})
                    continue

                player_id = str(uuid.uuid4())
                token = str(uuid.uuid4())

                used_colors = {p.color for p in room.players if p.color}
                available = [c for c in room.COLORS if c not in used_colors]
                selected_color = available[0] if available else room.COLORS[0]

                player = Player(player_id=player_id, name=name, token=token, color=selected_color)
                room.players.append(player)

                connected_clients[player_id] = websocket
                player_tokens[player_id] = token
                player_room[player_id] = code
                player_last_activity[player_id] = time.time()

                logger.info(f"[JOIN] {name} se připojil do místnosti {code}")

                await websocket.send_json({
                    "type": "joined",
                    "player_id": player_id,
                    "token": token,
                    "room_code": code,
                    "solo_mode": False,
                })
                await send_lobby_state(room)

            # ── reconnect ─────────────────────────────────
            elif msg_type == "reconnect":
                token = as_str(message.get("token"))
                if not token:
                    await websocket.send_json({"type": "error", "message": "Token je povinný"})
                    continue

                player_id = None
                for pid, t in player_tokens.items():
                    if secrets.compare_digest(t, token):
                        player_id = pid
                        break

                if not player_id:
                    await websocket.send_json({"type": "error", "message": "Neplatný token"})
                    continue

                room = get_player_room(player_id)
                if not room:
                    await websocket.send_json({"type": "error", "message": "Místnost již neexistuje"})
                    player_tokens.pop(player_id, None)
                    player_id = None
                    continue

                old_ws = connected_clients.get(player_id)
                connected_clients[player_id] = websocket
                player_last_activity[player_id] = time.time()
                if old_ws is not None and old_ws is not websocket:
                    try:
                        await old_ws.close(code=4000, reason="Připojeno odjinud")
                    except Exception:
                        pass

                pending = disconnect_tasks.pop(player_id, None)
                if pending:
                    pending.cancel()
                    logger.info(f"[RECONNECT] Hráč {player_id} se vrátil — zrušen disconnect timer")

                await websocket.send_json({
                    "type": "reconnected",
                    "player_id": player_id,
                    "room_code": room.room_code,
                })

                p = room.get_player(player_id)
                if p and room.status == GameStatus.PLAYING:
                    await broadcast_to_room(room, {
                        "type": "player_reconnected",
                        "player_id": player_id,
                        "player_name": p.name,
                        "message": f"Hráč {p.name} se vrátil",
                    })

                if room.status == GameStatus.WAITING:
                    await send_lobby_state(room)
                else:
                    await send_game_state_to_player(player_id, room)

            # ── Ostatní zprávy vyžadují room context ──────
            else:
                if not player_id:
                    await websocket.send_json({"type": "error", "message": "Nejste připojeni"})
                    continue

                room = get_player_room(player_id)
                if not room:
                    await websocket.send_json({"type": "error", "message": "Nejste v žádné místnosti"})
                    continue

                await handle_room_message(websocket, player_id, room, msg_type, message)

    except WebSocketDisconnect:
        logger.info(f"[WS_DISCONNECT] {player_id}")
    except Exception as e:
        logger.error(f"Chyba v WebSocket: {e}")
    finally:
        release_connection(client_ip, conn_key)
        # Hráč se mezitím mohl připojit novým spojením (reconnect) — to nesmíme odpojit.
        # Pokud spojení už dřív vyřadil ping/broadcast (None), úklid proběhnout musí.
        if player_id and connected_clients.get(player_id) in (websocket, None):
            connected_clients.pop(player_id, None)
            room = get_player_room(player_id)
            if room:
                p = room.get_player(player_id)
                if p and room.status == GameStatus.PLAYING:
                    await broadcast_to_room(room, {
                        "type": "player_connection_lost",
                        "player_id": player_id,
                        "player_name": p.name,
                        "message": f"Hráč {p.name} ztratil spojení — {DISCONNECT_GRACE_PERIOD}s na návrat",
                    })
                    old_task = disconnect_tasks.pop(player_id, None)
                    if old_task:
                        old_task.cancel()
                    disconnect_tasks[player_id] = asyncio.create_task(
                        schedule_disconnect_removal(player_id)
                    )


# ╔══════════════════════════════════════════════╗
# ║  Herní zprávy (v kontextu místnosti)         ║
# ╚══════════════════════════════════════════════╝

async def handle_room_message(
    websocket: WebSocket,
    player_id: str,
    room: GameSession,
    msg_type: str,
    message: dict,
):
    # ── select_color ──────────────────────────────
    if msg_type == "select_color":
        if room.status != GameStatus.WAITING:
            await websocket.send_json({"type": "error", "message": "Barvu lze změnit pouze před začátkem hry"})
            return

        player = room.get_player(player_id)
        if not player:
            return

        color = message.get("color")
        if not isinstance(color, str) or color not in room.COLORS:
            await websocket.send_json({"type": "error", "message": "Neplatná barva"})
            return

        holder = next((p for p in room.players if p.player_id != player_id and p.color == color), None)
        if holder and not holder.is_bot:
            await websocket.send_json({"type": "error", "message": "Tato barva je již obsazena"})
            return
        if holder:
            # Bot se s hráčem vymění o barvu
            old = player.color or next(c for c in room.COLORS if c not in {p.color for p in room.players})
            holder.color = old
            holder.name = bot_name(old)

        player.color = color
        await send_lobby_state(room)

    # ── add_bot / remove_bot (multiplayer lobby) ──
    elif msg_type in ("add_bot", "remove_bot"):
        if room.solo_mode or room.status != GameStatus.WAITING:
            await websocket.send_json({"type": "error", "message": "Boty lze měnit jen v lobby"})
            return
        if msg_type == "add_bot":
            if not create_bot(room):
                await websocket.send_json({"type": "error", "message": "Místnost je plná"})
                return
        else:
            bot_id = message.get("bot_id")
            bot = room.get_player(bot_id) if isinstance(bot_id, str) else None
            if not bot or not bot.is_bot:
                await websocket.send_json({"type": "error", "message": "Bot nenalezen"})
                return
            room.players.remove(bot)
        room.last_activity = time.time()
        await send_lobby_state(room)

    # ── set_ready ─────────────────────────────────
    elif msg_type == "set_ready":
        player = room.get_player(player_id)
        if not player:
            return
        player.ready = message.get("ready") is True
        if not room.solo_mode and lobby_can_start(room):
            # Všichni připraveni (boti vždy) → hra startuje sama
            error = await start_room_game(room)
            if error:
                await websocket.send_json({"type": "error", "message": error})
                await send_lobby_state(room)
            return
        await send_lobby_state(room)

    # ── start_game ────────────────────────────────
    elif msg_type == "start_game":
        error = await start_room_game(room)
        if error:
            await websocket.send_json({"type": "error", "message": error})

    # ── roll_dice ─────────────────────────────────
    elif msg_type == "roll_dice":
        if room.status != GameStatus.PLAYING:
            await websocket.send_json({"type": "error", "message": "Hra neběží"})
            return

        # I v solo režimu hraje člověk jen svou barvou, za boty táhne server
        player = room.get_player(player_id)
        if room.current_player_id != player_id or not player:
            await websocket.send_json({"type": "error", "message": "Není váš tah"})
            return

        if not room.can_roll_dice:
            await websocket.send_json({"type": "error", "message": "Nemůžete házet kostkou"})
            return

        await perform_roll(room, player)

    # ── move_piece ────────────────────────────────
    elif msg_type == "move_piece":
        if room.status != GameStatus.PLAYING:
            await websocket.send_json({"type": "error", "message": "Hra neběží"})
            return

        player = room.get_player(player_id)
        if room.current_player_id != player_id or not player:
            await websocket.send_json({"type": "error", "message": "Není váš tah"})
            return

        if room.can_roll_dice:
            await websocket.send_json({"type": "error", "message": "Nejdříve hoďte kostkou"})
            return

        piece_id = message.get("piece_id")
        if not isinstance(piece_id, str) or not piece_id:
            await websocket.send_json({"type": "error", "message": "piece_id je povinný"})
            return

        try:
            error = await perform_move(room, player, piece_id)
        except Exception as e:
            logger.error(f"[MOVE] Chyba: {e}")
            error = "Nelze pohnout figurkou"
        if error:
            await websocket.send_json({"type": "error", "message": error})

    # ── skip_turn ─────────────────────────────────
    elif msg_type == "skip_turn":
        if room.status != GameStatus.PLAYING:
            return

        if room.current_player_id != player_id:
            return

        if room.can_roll_dice:
            await websocket.send_json({"type": "error", "message": "Nejdříve hoďte kostkou"})
            return

        if movable_piece_ids(room):
            await websocket.send_json({"type": "error", "message": "Máte možný tah, tah nelze přeskočit"})
            return

        cp = room.get_current_player()
        end_turn(room, room.last_dice_roll)
        await broadcast_to_room(room, {
            "type": "turn_skipped",
            "player_id": cp.player_id if cp else player_id,
            "player_name": cp.name if cp else "unknown",
        })
        await send_game_state(room)

    # ── leave_lobby ───────────────────────────────
    elif msg_type == "leave_lobby":
        await remove_player_and_notify(player_id, "odešel")

    # ── end_solo_game ─────────────────────────────
    elif msg_type == "end_solo_game":
        if not room.solo_mode or room.solo_player_id != player_id:
            await websocket.send_json({"type": "error", "message": "Tuto akci lze provést pouze v solo režimu"})
            return

        code = room.room_code
        await websocket.send_json({"type": "solo_game_ended", "message": "Hra byla ukončena"})
        delete_room(code)

    # ── new_game ──────────────────────────────────
    elif msg_type == "new_game":
        if room.status != GameStatus.FINISHED:
            await websocket.send_json({"type": "error", "message": "Hra ještě neskončila"})
            return

        was_solo = room.solo_mode
        solo_player_id = room.solo_player_id
        reset_room(room)

        if was_solo:
            # Boti se při startu vytvoří znovu, solo režim zůstává
            room.players = [p for p in room.players if p.player_id == solo_player_id]
            room.solo_mode = True
            room.solo_player_id = solo_player_id

        for p in room.players:
            p.ready = p.is_bot  # boti zůstávají připraveni
            p.stats_turns = 0
            p.stats_deployments = 0
            p.stats_moves = 0
            p.stats_captures = 0
            p.stats_sixes = 0
            for piece in p.pieces:
                piece.status = PieceStatus.HOME
                piece.position = piece.home_position

        if was_solo:
            await start_room_game(room)
            return

        await broadcast_to_room(room, {
            "type": "return_to_lobby",
            "message": "Nová hra — vracíme se do lobby",
        })
        await send_lobby_state(room)

    else:
        await websocket.send_json({"type": "error", "message": "Neznámý typ zprávy"})
