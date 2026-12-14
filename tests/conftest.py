import asyncio

import anyio.from_thread
import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture(autouse=True)
def clean_state():
    """Každý test začíná s prázdným globálním stavem serveru."""
    def reset():
        for store in (
            main.rooms, main.connected_clients, main.player_tokens, main.player_room,
            main.player_last_activity, main.ip_connections, main.rate_limit_buckets,
            main.disconnect_tasks,
        ):
            store.clear()

    reset()
    yield
    reset()


async def _cancel_background_tasks():
    tasks = list(main.disconnect_tasks.values())
    tasks += [r.bot_task for r in main.rooms.values() if r.bot_task]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def client():
    """TestClient, jehož všechna spojení běží v jedné smyčce událostí — jako na serveru.

    Bez sdíleného portálu dostane každé WebSocket spojení vlastní vlákno a smyčku. Server pak
    při rozesílání zapisuje do fronty jiné smyčky, což není bezpečné mezi vlákny: probuzení
    příjemce se občas ztratí a test visí. Bez "with" neběží lifespan (úklid a ping).
    """
    with anyio.from_thread.start_blocking_portal() as portal:
        test_client = TestClient(main.app)
        test_client.portal = portal
        yield test_client
        portal.call(_cancel_background_tasks)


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
