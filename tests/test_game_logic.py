import pytest

from app.game_logic import (
    INITIAL_ROLL_ATTEMPTS, apply_roll, choose_bot_move, preview_move, ENTRY_INDEX, START_INDEX, can_move_piece, check_game_end, end_turn,
    get_can_move_pawn_ids, initialize_game, move_piece, roll_dice,
)
from app.models import GameSession, GameStatus, PieceStatus, Player


def make_game(colors=("red", "blue")):
    session = GameSession(room_code="TEST")
    for i, color in enumerate(colors):
        session.players.append(Player(player_id=f"p{i}", name=f"P{i}", token=f"t{i}", color=color))
    initialize_game(session)
    return session


def place(piece, status, position):
    piece.status = status
    piece.position = position


def test_initialize_game_sets_start_state():
    s = make_game()
    assert s.status == GameStatus.PLAYING
    assert s.current_player_id == "p0"
    assert s.initial_rolls_remaining == {"p0": 3, "p1": 3}
    assert s.players[1].start_position == START_INDEX["blue"]
    assert all(p.status == PieceStatus.HOME for pl in s.players for p in pl.pieces)


def test_initialize_game_requires_two_players_outside_solo():
    s = GameSession()
    s.players.append(Player(player_id="a", name="A", token="t", color="red"))
    with pytest.raises(ValueError):
        initialize_game(s)


def test_roll_dice_range():
    assert {roll_dice() for _ in range(500)} <= set(range(1, 7))


def test_leaving_home_needs_six():
    s = make_game()
    red = s.players[0]
    piece = red.pieces[0]
    assert not can_move_piece(s, red, piece, 5)
    assert can_move_piece(s, red, piece, 6)
    result = move_piece(s, red, piece, 6)
    assert result["action"] == "piece_exited_home"
    assert (piece.status, piece.position) == (PieceStatus.TRACK, START_INDEX["red"])


def test_cannot_leave_home_onto_own_piece():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, START_INDEX["red"])
    assert not can_move_piece(s, red, red.pieces[1], 6)


def test_leaving_home_captures_opponent_on_start():
    s = make_game()
    red, blue = s.players
    victim = blue.pieces[2]
    place(victim, PieceStatus.TRACK, START_INDEX["red"])
    result = move_piece(s, red, red.pieces[0], 6)
    assert result["action"] == "piece_exited_home_and_captured"
    assert victim.status == PieceStatus.HOME
    assert victim.position == victim.home_position
    assert red.stats_captures == 1


def test_track_move_and_capture():
    s = make_game()
    red, blue = s.players
    place(red.pieces[0], PieceStatus.TRACK, 5)
    place(blue.pieces[0], PieceStatus.TRACK, 9)
    result = move_piece(s, red, red.pieces[0], 4)
    assert result["action"] == "piece_moved_and_captured"
    assert red.pieces[0].position == 9
    assert blue.pieces[0].status == PieceStatus.HOME


def test_track_blocked_by_own_piece():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, 5)
    place(red.pieces[1], PieceStatus.TRACK, 8)
    assert not can_move_piece(s, red, red.pieces[0], 3)
    with pytest.raises(ValueError):
        move_piece(s, red, red.pieces[0], 3)


def test_track_wraps_around_for_non_red():
    s = make_game()
    blue = s.players[1]
    place(blue.pieces[0], PieceStatus.TRACK, 50)
    move_piece(s, blue, blue.pieces[0], 4)
    assert blue.pieces[0].position == 2


def test_entering_home_lane():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, ENTRY_INDEX["red"] - 1)  # 50
    result = move_piece(s, red, red.pieces[0], 3)
    assert result["action"] == "piece_entered_lane"
    assert (red.pieces[0].status, red.pieces[0].position) == (PieceStatus.HOME_LANE, 1)


def test_lane_overshoot_is_not_allowed():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, ENTRY_INDEX["red"])
    assert not can_move_piece(s, red, red.pieces[0], 5)


def test_lane_exact_finish():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.HOME_LANE, 1)
    assert not can_move_piece(s, red, red.pieces[0], 3)
    result = move_piece(s, red, red.pieces[0], 2)
    assert result["action"] == "piece_finished"
    assert red.pieces[0].status == PieceStatus.FINISHED


def test_lane_blocked_by_own_piece():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.HOME_LANE, 0)
    place(red.pieces[1], PieceStatus.HOME_LANE, 1)
    assert not can_move_piece(s, red, red.pieces[0], 1)


def test_finished_piece_cannot_move():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.FINISHED, None)
    assert not can_move_piece(s, red, red.pieces[0], 6)


def test_can_move_ids_only_lists_legal_pieces():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, 10)
    assert get_can_move_pawn_ids(s, red, 3) == [red.pieces[0].piece_id]
    assert len(get_can_move_pawn_ids(s, red, 6)) == 4


def test_end_turn_six_after_move_keeps_player():
    s = make_game()
    end_turn(s, 6, after_move=True)
    assert s.current_player_id == "p0"
    assert s.can_roll_dice


@pytest.mark.parametrize("roll,after_move", [(3, True), (6, False), (2, False)])
def test_end_turn_passes_to_next(roll, after_move):
    s = make_game()
    end_turn(s, roll, after_move=after_move)
    assert s.current_player_id == "p1"
    assert s.last_dice_roll == 0
    assert s.initial_rolls_remaining["p1"] == 3


def test_check_game_end():
    s = make_game()
    blue = s.players[1]
    assert check_game_end(s) is None
    for piece in blue.pieces:
        place(piece, PieceStatus.FINISHED, None)
    assert check_game_end(s) == "p1"
    assert s.status == GameStatus.FINISHED


# ── Hod kostkou (apply_roll) ───────────────────────────

def test_three_attempts_for_six_without_pieces_on_board():
    s = make_game()
    red = s.players[0]
    results = [apply_roll(s, red, 3) for _ in range(INITIAL_ROLL_ATTEMPTS)]
    assert [r["attempts_left"] for r in results] == [2, 1, 0]
    assert [r["turn_ended"] for r in results] == [False, False, True]
    assert s.current_player_id == "p1"


def test_six_without_pieces_on_board_allows_deploy():
    s = make_game()
    red = s.players[0]
    r = apply_roll(s, red, 6)
    assert len(r["movable"]) == 4 and not r["turn_ended"]
    assert not s.can_roll_dice
    assert red.stats_sixes == 1


def test_single_roll_when_pieces_on_board_cannot_move():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.HOME_LANE, 2)  # 3 by přestřelilo cíl
    r = apply_roll(s, red, 3)
    assert r == {"movable": [], "turn_ended": True, "attempts_left": None}
    assert s.current_player_id == "p1"


def test_six_without_legal_move_forfeits_extra_roll():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, START_INDEX["red"])
    for piece in red.pieces[1:]:
        place(piece, PieceStatus.FINISHED, None)
    place(red.pieces[0], PieceStatus.HOME_LANE, 2)
    r = apply_roll(s, red, 6)
    assert r["turn_ended"] is True
    assert s.current_player_id == "p1"


def test_last_roll_survives_turn_change():
    s = make_game()
    apply_roll(s, s.players[0], 2)
    apply_roll(s, s.players[0], 2)
    apply_roll(s, s.players[0], 2)
    assert s.last_dice_roll == 0
    assert (s.last_roll_player_id, s.last_roll_value) == ("p0", 2)


# ── Domeček na 4 políčka ───────────────────────────────

def test_lane_piece_not_on_last_slot_stays_movable():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.HOME_LANE, 1)
    move_piece(s, red, red.pieces[0], 1)
    assert (red.pieces[0].status, red.pieces[0].position) == (PieceStatus.HOME_LANE, 2)
    assert can_move_piece(s, red, red.pieces[0], 1)


def test_pieces_settle_from_last_slot():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.FINISHED, 3)
    place(red.pieces[1], PieceStatus.HOME_LANE, 0)
    place(red.pieces[2], PieceStatus.TRACK, ENTRY_INDEX["red"])
    result = move_piece(s, red, red.pieces[2], 3)  # do políčka 2, hned za usazenou figurku
    assert result["action"] == "piece_finished"
    assert (red.pieces[2].status, red.pieces[2].position) == (PieceStatus.FINISHED, 2)
    # Figurka na políčku 0 má před sebou volné políčko 1, usazená není
    assert red.pieces[1].status == PieceStatus.HOME_LANE


def test_settled_piece_blocks_its_slot():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.FINISHED, 3)
    place(red.pieces[1], PieceStatus.HOME_LANE, 1)
    assert not can_move_piece(s, red, red.pieces[1], 2)
    place(red.pieces[2], PieceStatus.TRACK, ENTRY_INDEX["red"])
    assert not can_move_piece(s, red, red.pieces[2], 4)


def test_win_needs_all_four_home_slots():
    s = make_game()
    red = s.players[0]
    for piece, slot in zip(red.pieces[:3], (1, 2, 3)):
        place(piece, PieceStatus.FINISHED, slot)
    place(red.pieces[3], PieceStatus.TRACK, ENTRY_INDEX["red"] - 1)
    assert check_game_end(s) is None
    move_piece(s, red, red.pieces[3], 2)  # entry-1 → entry → lane 0
    assert red.pieces[3].status == PieceStatus.FINISHED
    assert check_game_end(s) == "p0"


def test_lane_entry_counts_as_move():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, ENTRY_INDEX["red"])
    move_piece(s, red, red.pieces[0], 1)
    assert red.stats_moves == 1


def test_preview_reports_capture_without_changing_state():
    s = make_game()
    red, blue = s.players
    place(red.pieces[0], PieceStatus.TRACK, 5)
    place(blue.pieces[0], PieceStatus.TRACK, 8)
    preview = preview_move(s, red, red.pieces[0], 3)
    assert preview["captured"] is blue.pieces[0]
    assert red.pieces[0].position == 5 and blue.pieces[0].status == PieceStatus.TRACK


# ── Strategie bota ──────────────────────────────────────

def ids(*pieces):
    return [p.piece_id for p in pieces]


def test_bot_prefers_capture():
    s = make_game()
    red, blue = s.players
    place(red.pieces[0], PieceStatus.TRACK, 20)
    place(red.pieces[1], PieceStatus.TRACK, 30)
    place(blue.pieces[0], PieceStatus.TRACK, 33)
    assert choose_bot_move(s, red, 3, ids(red.pieces[0], red.pieces[1])) == red.pieces[1].piece_id


def test_bot_prefers_deploy_over_plain_move():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, 20)
    choice = choose_bot_move(s, red, 6, ids(*red.pieces))
    assert choice in ids(*red.pieces[1:])


def test_bot_prefers_entering_home():
    s = make_game()
    red = s.players[0]
    place(red.pieces[0], PieceStatus.TRACK, 10)
    place(red.pieces[1], PieceStatus.TRACK, ENTRY_INDEX["red"] - 1)
    assert choose_bot_move(s, red, 3, ids(red.pieces[0], red.pieces[1])) == red.pieces[1].piece_id


def test_bot_avoids_square_in_front_of_opponent():
    s = make_game()
    red, blue = s.players
    place(red.pieces[0], PieceStatus.TRACK, 20)   # skončí na 22, blue na 19 ho může vyhodit
    place(red.pieces[1], PieceStatus.TRACK, 18)   # skončí na 20, blue na 19 je za ní jen 1 pole… taky ohrožená
    place(red.pieces[2], PieceStatus.TRACK, 30)   # skončí na 32, nikdo za ní
    place(blue.pieces[0], PieceStatus.TRACK, 19)
    assert choose_bot_move(s, red, 2, ids(*red.pieces[:3])) == red.pieces[2].piece_id


def test_bot_returns_none_without_moves():
    s = make_game()
    assert choose_bot_move(s, s.players[0], 3, []) is None
