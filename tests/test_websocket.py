import time
from contextlib import ExitStack

import pytest
from starlette.websockets import WebSocketDisconnect

import main
from app.models import GameStatus
from tests.conftest import create_room, join_room, recv_until


def wait_for(predicate, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# ── Vstupy a validace ───────────────────────────────────

def test_create_room(client):
    with client.websocket_connect("/ws") as ws:
        joined = create_room(ws)
        code = joined["room_code"]
        assert len(code) == main.ROOM_CODE_LENGTH
        assert code in main.rooms
        assert main.rooms[code].players[0].name == "Alice"


@pytest.mark.parametrize("name", ["", "   ", "<script>", "a\nb", "tab\there", "x" * 21, 123, None, ["A"], {"a": 1}])
def test_invalid_names_are_rejected(client, name):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "create_room", "name": name})
        assert ws.receive_json()["type"] == "error"
        # Spojení zůstává použitelné
        create_room(ws, "Řehoř Žluťoučký")
    assert len(main.rooms) == 0 or all(r.players[0].name == "Řehoř Žluťoučký" for r in main.rooms.values())


@pytest.mark.parametrize("payload", ["[]", "42", '"text"', "null", "{}", '{"type": 5}', "{bad json"])
def test_malformed_messages_do_not_kill_connection(client, payload):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(payload)
        assert ws.receive_json()["type"] == "error"
        create_room(ws)


def test_oversized_message(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text('{"type":"create_room","name":"' + "a" * main.MAX_WS_MESSAGE_SIZE + '"}')
        assert ws.receive_json() == {"type": "error", "message": "Zpráva je příliš velká"}


def test_non_string_fields_do_not_crash(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "join_room", "name": "Bob", "room_code": ["ABCD"]})
        assert ws.receive_json()["message"] == "Neplatný kód místnosti"
        ws.send_json({"type": "reconnect", "token": {"x": 1}})
        assert ws.receive_json()["message"] == "Token je povinný"
        create_room(ws)
        ws.send_json({"type": "select_color", "color": ["red"]})
        assert ws.receive_json()["message"] == "Neplatná barva"
        ws.send_json({"type": "move_piece", "piece_id": 1})
        assert ws.receive_json()["type"] == "error"


def test_solo_and_ready_flags_must_be_real_booleans(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "create_room", "name": "Alice", "solo_mode": "yes"})
        joined = recv_until(ws, "joined")
        assert joined["solo_mode"] is False
        recv_until(ws, "lobby_state")
        ws.send_json({"type": "set_ready", "ready": "true"})
        state = recv_until(ws, "lobby_state")
        assert state["players"][0]["ready"] is False


def test_unknown_message_type_is_not_echoed(client):
    with client.websocket_connect("/ws") as ws:
        create_room(ws)
        ws.send_json({"type": "<img src=x onerror=alert(1)>"})
        msg = ws.receive_json()
        assert msg["type"] == "error"
        assert "<img" not in msg["message"]


def test_room_actions_require_joined_player(client):
    with client.websocket_connect("/ws") as ws:
        for t in ("roll_dice", "start_game", "move_piece", "new_game"):
            ws.send_json({"type": t})
            assert ws.receive_json()["message"] == "Nejste připojeni"


# ── Limity a ochrana proti zneužití ─────────────────────

def test_rate_limit(client):
    with client.websocket_connect("/ws") as ws:
        for _ in range(main.RATE_LIMIT_MESSAGES):
            ws.send_json({"type": "roll_dice"})
            assert ws.receive_json()["message"] == "Nejste připojeni"
        ws.send_json({"type": "roll_dice"})
        assert ws.receive_json()["message"] == "Příliš mnoho požadavků"


def test_rate_limit_is_per_connection(client):
    with client.websocket_connect("/ws") as ws1, client.websocket_connect("/ws") as ws2:
        for _ in range(main.RATE_LIMIT_MESSAGES + 1):
            ws1.send_json({"type": "roll_dice"})
            ws1.receive_json()
        ws2.send_json({"type": "roll_dice"})
        assert ws2.receive_json()["message"] == "Nejste připojeni"


def test_spoofed_x_forwarded_for_does_not_bypass_connection_limit(client):
    with ExitStack() as stack:
        for i in range(main.MAX_CONNECTIONS_PER_IP):
            stack.enter_context(client.websocket_connect("/ws", headers={"x-forwarded-for": f"10.0.0.{i}"}))
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws", headers={"x-forwarded-for": "10.9.9.9"}):
                pass


def test_connection_counters_are_released(client):
    for _ in range(main.MAX_CONNECTIONS_PER_IP + 3):
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "roll_dice"})
            ws.receive_json()
    assert wait_for(lambda: not main.ip_connections and not main.rate_limit_buckets)


def test_origin_check(client, monkeypatch):
    monkeypatch.setattr(main, "ALLOWED_ORIGINS", ["https://clovece.example.cz"])
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"origin": "https://evil.example.com"}):
            pass
    with client.websocket_connect("/ws", headers={"origin": "https://clovece.example.cz"}) as ws:
        create_room(ws)


def test_one_connection_cannot_create_many_rooms(client):
    with client.websocket_connect("/ws") as ws:
        create_room(ws)
        for _ in range(5):
            ws.send_json({"type": "create_room", "name": "Alice"})
            assert ws.receive_json()["message"] == "Už jste v místnosti"
    assert len(main.rooms) == 1


def test_max_rooms(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_ROOMS", 1)
    with client.websocket_connect("/ws") as ws1, client.websocket_connect("/ws") as ws2:
        create_room(ws1)
        ws2.send_json({"type": "create_room", "name": "Bob"})
        assert ws2.receive_json()["message"] == "Maximální počet místností dosažen"


# ── Lobby a průběh hry ──────────────────────────────────

def test_join_errors(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a)["room_code"]
        b.send_json({"type": "join_room", "name": "Bob", "room_code": "ZZZZ"})
        assert b.receive_json()["message"] == "Místnost nenalezena"
        b.send_json({"type": "join_room", "name": "alice", "room_code": code})
        assert b.receive_json()["message"] == "Jméno je již obsazené"
        join_room(b, code.lower(), "Bob")


def test_cannot_join_solo_room(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a, solo=True)["room_code"]
        b.send_json({"type": "join_room", "name": "Bob", "room_code": code})
        assert b.receive_json()["type"] == "error"
        assert len(main.rooms[code].players) == 4  # solo hráč + 3 boti, nikdo cizí


def test_color_taken(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a)["room_code"]
        join_room(b, code, "Bob")
        b.send_json({"type": "select_color", "color": "red"})
        assert recv_until(b, "error")["message"] == "Tato barva je již obsazena"


def start_two_player_game(client, a, b):
    code = create_room(a)["room_code"]
    join_room(b, code, "Bob")
    for ws in (a, b):
        ws.send_json({"type": "set_ready", "ready": True})
    # Jakmile jsou všichni připraveni, hra startuje sama
    recv_until(a, "game_started")
    recv_until(b, "game_started")
    return main.rooms[code]


def test_only_current_player_can_roll(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        assert room.current_player_id == room.players[0].player_id
        b.send_json({"type": "roll_dice"})
        assert recv_until(b, "error")["message"] == "Není váš tah"
        b.send_json({"type": "move_piece", "piece_id": room.players[0].pieces[0].piece_id})
        assert recv_until(b, "error")["message"] == "Není váš tah"


def test_cannot_move_other_players_piece(client, monkeypatch):
    monkeypatch.setattr(main, "roll_dice", lambda: 6)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        a.send_json({"type": "roll_dice"})
        recv_until(a, "dice_rolled")
        a.send_json({"type": "move_piece", "piece_id": room.players[1].pieces[0].piece_id})
        assert recv_until(a, "error")["message"] == "Figurka nenalezena"


def test_current_player_leaving_passes_turn(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b, \
            client.websocket_connect("/ws") as c:
        code = create_room(a)["room_code"]
        join_room(b, code, "Bob")
        join_room(c, code, "Cyril")
        for ws in (a, b, c):
            ws.send_json({"type": "set_ready", "ready": True})
        for ws in (a, b, c):
            recv_until(ws, "game_started")
        room = main.rooms[code]
        bob_id = room.players[1].player_id
        assert room.current_player_id == room.players[0].player_id

        a.send_json({"type": "leave_lobby"})
        state = recv_until(b, "player_disconnected")
        assert "odešel" in state["message"]
        assert room.current_player_id == bob_id
        b.send_json({"type": "roll_dice"})
        assert recv_until(b, "dice_rolled")["player_id"] == bob_id


def test_leaving_two_player_game_ends_it(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        a.send_json({"type": "leave_lobby"})
        assert recv_until(b, "game_reset")["type"] == "game_reset"
        assert room.room_code not in main.rooms


def test_solo_game_starts_immediately_and_new_game_restarts_it(client):
    with client.websocket_connect("/ws") as ws:
        code = create_room(ws, solo=True)["room_code"]
        room = main.rooms[code]
        assert room.status == GameStatus.PLAYING
        assert len(room.players) == 4  # 1 hráč + 3 boti
        assert {p.name for p in room.players[1:]} == {"Bot Modrý", "Bot Zelený", "Bot Žlutý"}

        room.status = GameStatus.FINISHED
        ws.send_json({"type": "new_game"})
        recv_until(ws, "game_started")
        state = recv_until(ws, "game_state")
        assert state["solo_mode"] is True
        assert state["status"] == "playing"
        assert len(state["players"]) == 4


def test_solo_owner_leaving_deletes_room(client):
    with client.websocket_connect("/ws") as ws:
        code = create_room(ws, solo=True)["room_code"]
        ws.send_json({"type": "leave_lobby"})
        assert wait_for(lambda: code not in main.rooms)


# ── Reconnect ───────────────────────────────────────────

def test_reconnect_with_invalid_token(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "reconnect", "token": "nonexistent"})
        assert ws.receive_json()["message"] == "Neplatný token"


def test_reconnect_replaces_old_connection_without_dropping_player(client):
    """Telefon přepne síť: nové spojení se připojí dřív, než staré dožije.

    Úklid starého spojení nesmí odpojit nové ani spustit odpočet odebrání hráče.
    """
    stack = ExitStack()
    ws1 = stack.enter_context(client.websocket_connect("/ws"))
    joined = create_room(ws1, solo=True)
    pid, token = joined["player_id"], joined["token"]

    with client.websocket_connect("/ws") as ws2:
        ws2.send_json({"type": "reconnect", "token": token})
        assert recv_until(ws2, "reconnected")["player_id"] == pid

        stack.close()  # staré spojení teprve teď dožije
        assert wait_for(lambda: main.ip_connections.get("testclient") == 1)
        assert main.connected_clients.get(pid) is not None
        assert pid not in main.disconnect_tasks
        ws2.send_json({"type": "roll_dice"})
        assert recv_until(ws2, "dice_rolled")


def test_reconnect_on_same_connection_is_rejected(client):
    with client.websocket_connect("/ws") as ws:
        joined = create_room(ws)
        ws.send_json({"type": "reconnect", "token": joined["token"]})
        assert ws.receive_json()["message"] == "Už jste v místnosti"


def test_connection_dropped_by_ping_still_notifies_others(client):
    """Když spojení vyřadí ping/broadcast dřív, než skončí smyčka, úklid se nesmí přeskočit."""
    with client.websocket_connect("/ws") as b:
        stack = ExitStack()
        a = stack.enter_context(client.websocket_connect("/ws"))
        room = start_two_player_game(client, a, b)
        alice_id = room.players[0].player_id
        main.connected_clients.pop(alice_id)  # jako by selhal ping
        stack.close()
        msg = recv_until(b, "player_connection_lost")
        assert msg["player_id"] == alice_id
        # Odpočet odebrání (disconnect_tasks) TestClient zruší spolu s event loopem spojení,
        # proto se tu ověřuje jen to, že úklid proběhl a ostatní dostali zprávu.


# ── Start, hod a tah ────────────────────────────────────

def test_game_does_not_start_until_everyone_is_ready(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a)["room_code"]
        join_room(b, code, "Bob")
        a.send_json({"type": "set_ready", "ready": True})
        recv_until(a, "lobby_state")
        assert main.rooms[code].status == GameStatus.WAITING
        b.send_json({"type": "set_ready", "ready": True})
        recv_until(a, "game_started")
        assert main.rooms[code].status == GameStatus.PLAYING


def test_movable_pieces_are_sent_with_game_state(client, monkeypatch):
    monkeypatch.setattr(main, "roll_dice", lambda: 6)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        state = recv_until(a, "game_state")
        assert state["movable_piece_ids"] == []
        a.send_json({"type": "roll_dice"})
        state = recv_until(a, "game_state")
        assert set(state["movable_piece_ids"]) == {p.piece_id for p in room.players[0].pieces}
        assert state["last_roll"] == {"player_id": room.players[0].player_id, "value": 6}


def test_roll_without_move_keeps_last_roll_visible(client, monkeypatch):
    monkeypatch.setattr(main, "roll_dice", lambda: 3)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        alice_id, bob_id = room.players[0].player_id, room.players[1].player_id
        for left in (2, 1):
            a.send_json({"type": "roll_dice"})
            rolled = recv_until(a, "dice_rolled")
            assert rolled["attempts_left"] == left and rolled["turn_ended"] is False
        a.send_json({"type": "roll_dice"})
        rolled = recv_until(a, "dice_rolled")
        assert rolled["turn_ended"] is True
        state = recv_until(a, "game_state")
        assert state["current_player_id"] == bob_id
        assert state["last_dice_roll"] == 0
        assert state["last_roll"] == {"player_id": alice_id, "value": 3}


def test_skip_turn_rejected_when_move_exists(client, monkeypatch):
    monkeypatch.setattr(main, "roll_dice", lambda: 6)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        a.send_json({"type": "roll_dice"})
        recv_until(a, "dice_rolled")
        a.send_json({"type": "skip_turn"})
        assert recv_until(a, "error")["message"] == "Máte možný tah, tah nelze přeskočit"
        assert room.current_player_id == room.players[0].player_id


def test_full_move_flow(client, monkeypatch):
    monkeypatch.setattr(main, "roll_dice", lambda: 6)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        alice = room.players[0]
        a.send_json({"type": "roll_dice"})
        recv_until(a, "dice_rolled")
        a.send_json({"type": "move_piece", "piece_id": alice.pieces[0].piece_id})
        moved = recv_until(b, "piece_moved")
        assert moved["result"]["action"] == "piece_exited_home"
        # Po šestce a tahu hází stejný hráč znovu
        assert room.current_player_id == alice.player_id and room.can_roll_dice


def test_winning_move_ends_game(client, monkeypatch):
    from app.game_logic import ENTRY_INDEX
    from app.models import PieceStatus
    monkeypatch.setattr(main, "roll_dice", lambda: 2)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        alice = room.players[0]
        for piece, slot in zip(alice.pieces[:3], (1, 2, 3)):
            piece.status, piece.position = PieceStatus.FINISHED, slot
        last = alice.pieces[3]
        last.status, last.position = PieceStatus.TRACK, ENTRY_INDEX[alice.color] - 1
        a.send_json({"type": "roll_dice"})
        recv_until(a, "dice_rolled")
        state = recv_until(a, "game_state")
        assert state["movable_moves"] == [{
            "piece_id": last.piece_id, "status": "home_lane", "position": 0,
            "captures": False, "from_home": False,
        }]
        a.send_json({"type": "move_piece", "piece_id": last.piece_id})
        end = recv_until(b, "game_end")
        assert end["winner_id"] == alice.player_id
        state = recv_until(b, "game_state")
        assert state["status"] == "finished"
        assert state["movable_piece_ids"] == []


def test_rooms_per_ip_limit(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_ROOMS_PER_IP", 2)
    with ExitStack() as stack:
        for i in range(2):
            create_room(stack.enter_context(client.websocket_connect("/ws")), f"Hráč {i}")
        ws = stack.enter_context(client.websocket_connect("/ws"))
        ws.send_json({"type": "create_room", "name": "Další"})
        assert ws.receive_json()["message"] == "Z této adresy je otevřeno příliš mnoho her"


# ── Úklid ───────────────────────────────────────────────

def test_cleanup_removes_inactive_finished_room(client):
    import asyncio
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        room.status = GameStatus.FINISHED
        room.last_activity -= main.GAME_INACTIVITY_TIMEOUT + 1
        code = room.room_code
        main.connected_clients.clear()  # zprávy z jiného event loopu tu neposíláme
        asyncio.run(main.run_cleanup(time.time()))
        assert code not in main.rooms
        assert not main.player_room


def test_cleanup_keeps_active_room(client):
    import asyncio
    with client.websocket_connect("/ws") as a:
        code = create_room(a)["room_code"]
        main.connected_clients.clear()
        asyncio.run(main.run_cleanup(time.time()))
        assert code in main.rooms


# ── Boti v solo režimu ──────────────────────────────────

def test_bots_play_on_their_own(client, monkeypatch):
    monkeypatch.setattr(main, "BOT_ACTION_DELAY", 0)
    monkeypatch.setattr(main, "roll_dice", lambda: 3)  # nikdo nenasadí, každý má 3 pokusy
    with client.websocket_connect("/ws") as ws:
        joined = create_room(ws, solo=True)
        room = main.rooms[joined["room_code"]]
        human = joined["player_id"]
        bots = {p.player_id for p in room.players if p.is_bot}
        assert len(bots) == 3
        for _ in range(3):
            ws.send_json({"type": "roll_dice"})
            recv_until(ws, "dice_rolled")
        # Boti odehrají sami a tah se vrátí člověku
        rollers = []
        while True:
            msg = ws.receive_json()
            if msg["type"] == "dice_rolled":
                rollers.append(msg["player_id"])
            if msg["type"] == "game_state" and msg["current_player_id"] == human and len(rollers) == 9:
                break
        assert set(rollers) == bots
        assert room.current_player_id == human


def test_bots_move_pieces(client, monkeypatch):
    monkeypatch.setattr(main, "BOT_ACTION_DELAY", 0)
    rolls = iter([3, 3, 3] + [6, 2] * 3 + [3] * 50)
    monkeypatch.setattr(main, "roll_dice", lambda: next(rolls))
    with client.websocket_connect("/ws") as ws:
        joined = create_room(ws, solo=True)
        room = main.rooms[joined["room_code"]]
        for _ in range(3):
            ws.send_json({"type": "roll_dice"})
            recv_until(ws, "dice_rolled")
        movers = set()
        while len(movers) < 3:
            msg = ws.receive_json()
            if msg["type"] == "piece_moved":
                movers.add(msg["player_id"])
        bots = [p for p in room.players if p.is_bot]
        assert movers == {b.player_id for b in bots}


def test_human_cannot_play_for_bots(client, monkeypatch):
    monkeypatch.setattr(main, "BOT_ACTION_DELAY", 30)  # bot „přemýšlí“, tah je jeho
    monkeypatch.setattr(main, "roll_dice", lambda: 3)
    with client.websocket_connect("/ws") as ws:
        joined = create_room(ws, solo=True)
        room = main.rooms[joined["room_code"]]
        for _ in range(3):
            ws.send_json({"type": "roll_dice"})
            recv_until(ws, "dice_rolled")
        assert room.get_current_player().is_bot
        ws.send_json({"type": "roll_dice"})
        assert recv_until(ws, "error")["message"] == "Není váš tah"
        assert room.bot_task is not None and not room.bot_task.done()

        ws.send_json({"type": "end_solo_game"})
        recv_until(ws, "solo_game_ended")
        assert joined["room_code"] not in main.rooms
        assert wait_for(lambda: room.bot_task.done())


# ── Boti v multiplayer lobby a počet botů v solo ────────

@pytest.mark.parametrize("bots,expected", [(1, 2), (2, 3), (3, 4), (0, 4), (5, 4), ("2", 4), (True, 4)])
def test_solo_bot_count(client, bots, expected):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "create_room", "name": "Alice", "solo_mode": True, "bots": bots})
        joined = recv_until(ws, "joined")
        recv_until(ws, "game_state")
        room = main.rooms[joined["room_code"]]
        assert len(room.players) == expected
        assert sum(p.is_bot for p in room.players) == expected - 1


def test_solo_bot_count_survives_new_game(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "create_room", "name": "Alice", "solo_mode": True, "bots": 1})
        joined = recv_until(ws, "joined")
        recv_until(ws, "game_state")
        room = main.rooms[joined["room_code"]]
        room.status = GameStatus.FINISHED
        ws.send_json({"type": "new_game"})
        recv_until(ws, "game_started")
        assert len(room.players) == 2


def test_add_and_remove_bot_in_lobby(client):
    with client.websocket_connect("/ws") as ws:
        code = create_room(ws)["room_code"]
        ws.send_json({"type": "add_bot"})
        state = recv_until(ws, "lobby_state")
        bots = [p for p in state["players"] if p["is_bot"]]
        assert len(bots) == 1 and bots[0]["ready"] is True and bots[0]["color"] == "blue"
        assert bots[0]["name"] == "Bot Modrý"
        ws.send_json({"type": "remove_bot", "bot_id": bots[0]["player_id"]})
        state = recv_until(ws, "lobby_state")
        assert len(state["players"]) == 1
        assert len(main.rooms[code].players) == 1


def test_cannot_remove_human_as_bot(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a)["room_code"]
        bob = join_room(b, code, "Bob")
        a.send_json({"type": "remove_bot", "bot_id": bob["player_id"]})
        assert recv_until(a, "error")["message"] == "Bot nenalezen"
        assert len(main.rooms[code].players) == 2


def test_lobby_full_with_bots(client):
    with client.websocket_connect("/ws") as ws:
        create_room(ws)
        for _ in range(3):
            ws.send_json({"type": "add_bot"})
            recv_until(ws, "lobby_state")
        ws.send_json({"type": "add_bot"})
        assert recv_until(ws, "error")["message"] == "Místnost je plná"


def test_human_replaces_bot_when_room_full(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a)["room_code"]
        for _ in range(3):
            a.send_json({"type": "add_bot"})
            recv_until(a, "lobby_state")
        join_room(b, code, "Bob")
        room = main.rooms[code]
        assert len(room.players) == 4
        assert sum(p.is_bot for p in room.players) == 2
        assert len({p.color for p in room.players}) == 4


def test_bots_cannot_be_added_in_solo_or_during_game(client):
    with client.websocket_connect("/ws") as ws:
        create_room(ws, solo=True)
        ws.send_json({"type": "add_bot"})
        assert recv_until(ws, "error")["message"] == "Boty lze měnit jen v lobby"


def test_human_with_bot_starts_game_when_ready(client, monkeypatch):
    monkeypatch.setattr(main, "BOT_ACTION_DELAY", 30)
    with client.websocket_connect("/ws") as ws:
        code = create_room(ws)["room_code"]
        ws.send_json({"type": "add_bot"})
        state = recv_until(ws, "lobby_state")
        assert state["can_start"] is False  # člověk ještě není připraven
        ws.send_json({"type": "set_ready", "ready": True})
        recv_until(ws, "game_started")
        assert main.rooms[code].status == GameStatus.PLAYING


def test_start_button_after_adding_bot_to_ready_player(client, monkeypatch):
    monkeypatch.setattr(main, "BOT_ACTION_DELAY", 30)
    with client.websocket_connect("/ws") as ws:
        code = create_room(ws)["room_code"]
        ws.send_json({"type": "set_ready", "ready": True})
        assert recv_until(ws, "lobby_state")["can_start"] is False  # sám hrát nemůže
        ws.send_json({"type": "add_bot"})
        assert recv_until(ws, "lobby_state")["can_start"] is True
        ws.send_json({"type": "start_game"})
        recv_until(ws, "game_started")
        assert main.rooms[code].status == GameStatus.PLAYING


def test_bots_play_in_multiplayer(client, monkeypatch):
    monkeypatch.setattr(main, "BOT_ACTION_DELAY", 0)
    monkeypatch.setattr(main, "roll_dice", lambda: 3)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a)["room_code"]
        join_room(b, code, "Bob")
        a.send_json({"type": "add_bot"})
        recv_until(a, "lobby_state")
        room = main.rooms[code]
        alice, bob, bot = room.players
        for ws in (a, b):
            ws.send_json({"type": "set_ready", "ready": True})
        recv_until(a, "game_started")
        for ws in (a, b):  # Alice a Bob odehrají po 3 pokusech
            for _ in range(3):
                ws.send_json({"type": "roll_dice"})
                recv_until(ws, "dice_rolled")
        bot_rolls = 0
        while True:  # bot hraje sám (3 pokusy) a tah se vrátí Alici
            msg = b.receive_json()
            if msg["type"] == "dice_rolled" and msg["player_id"] == bot.player_id:
                bot_rolls += 1
            if msg["type"] == "game_state" and msg["current_player_id"] == alice.player_id and bot_rolls:
                break
        assert bot_rolls == 3


def test_color_swap_with_bot(client):
    with client.websocket_connect("/ws") as ws:
        code = create_room(ws)["room_code"]  # Alice = red
        ws.send_json({"type": "add_bot"})    # bot = blue
        recv_until(ws, "lobby_state")
        ws.send_json({"type": "select_color", "color": "blue"})
        state = recv_until(ws, "lobby_state")
        colors = {p["name"]: p["color"] for p in state["players"]}
        assert colors == {"Alice": "blue", "Bot Červený": "red"}


def test_last_human_leaving_lobby_with_bots_deletes_room(client):
    with client.websocket_connect("/ws") as ws:
        code = create_room(ws)["room_code"]
        ws.send_json({"type": "add_bot"})
        recv_until(ws, "lobby_state")
        ws.send_json({"type": "leave_lobby"})
        assert wait_for(lambda: code not in main.rooms)


def test_game_continues_with_human_and_bot_after_other_leaves(client, monkeypatch):
    monkeypatch.setattr(main, "BOT_ACTION_DELAY", 30)
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        code = create_room(a)["room_code"]
        join_room(b, code, "Bob")
        a.send_json({"type": "add_bot"})
        recv_until(a, "lobby_state")
        for ws in (a, b):
            ws.send_json({"type": "set_ready", "ready": True})
        recv_until(a, "game_started")
        b.send_json({"type": "leave_lobby"})
        recv_until(a, "player_disconnected")
        room = main.rooms[code]
        assert room.status == GameStatus.PLAYING
        assert [p.name for p in room.players] == ["Alice", "Bot Zelený"]


def test_new_game_keeps_bots_ready(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        room = start_two_player_game(client, a, b)
        room.status = GameStatus.WAITING
        a.send_json({"type": "add_bot"})
        recv_until(a, "lobby_state")
        room.status = GameStatus.FINISHED
        a.send_json({"type": "new_game"})
        state = recv_until(a, "lobby_state")
        ready = {p["name"]: p["ready"] for p in state["players"]}
        assert ready == {"Alice": False, "Bob": False, "Bot Zelený": True}
