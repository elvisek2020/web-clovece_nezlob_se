import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture(autouse=True)
def clean_state():
    """Každý test začíná s prázdným globálním stavem serveru."""
    def reset():
        for task in list(main.disconnect_tasks.values()):
            task.cancel()
        for store in (
            main.rooms, main.connected_clients, main.player_tokens, main.player_room,
            main.player_last_activity, main.ip_connections, main.rate_limit_buckets,
            main.disconnect_tasks,
        ):
            store.clear()

    reset()
    yield
    reset()


@pytest.fixture
def client():
    # Bez "with" — neběží lifespan (úklidová smyčka a ping), testy jsou deterministické
    return TestClient(main.app)


def recv_until(ws, msg_type, limit=20):
    """Čte zprávy, dokud nepřijde požadovaný typ (ostatní, např. lobby_state, přeskočí)."""
    for _ in range(limit):
        msg = ws.receive_json()
        if msg.get("type") == msg_type:
            return msg
    raise AssertionError(f"Zpráva typu {msg_type!r} nepřišla")


def create_room(ws, name="Alice", solo=False):
    """Založí místnost. Solo hra startuje rovnou, čeká se tedy na první game_state."""
    ws.send_json({"type": "create_room", "name": name, "solo_mode": solo})
    joined = recv_until(ws, "joined")
    recv_until(ws, "game_state" if solo else "lobby_state")
    return joined


def join_room(ws, code, name):
    ws.send_json({"type": "join_room", "name": name, "room_code": code})
    joined = recv_until(ws, "joined")
    recv_until(ws, "lobby_state")
    return joined
