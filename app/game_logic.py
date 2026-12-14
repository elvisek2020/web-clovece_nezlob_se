import secrets
import logging
from typing import Optional, Dict, Any, List, Tuple
from app.models import GameSession, Player, Piece, PieceStatus, GameStatus

logger = logging.getLogger(__name__)

# Konstanty podle specifikace
TRACK_LEN = 52  # track-0..51
LANE_LEN = 4  # lane-<color>-0..3

INITIAL_ROLL_ATTEMPTS = 3  # pokusy o šestku, když hráč nemá figurku na ploše

# Startovní indexy (pevné)
START_INDEX = {
    "red": 0,
    "blue": 13,
    "yellow": 26,
    "green": 39
}

# Entry indexy (vstup do cílové dráhy) - políčko těsně před startem
ENTRY_INDEX = {
    "red": (START_INDEX["red"] + TRACK_LEN - 1) % TRACK_LEN,      # 51
    "blue": (START_INDEX["blue"] + TRACK_LEN - 1) % TRACK_LEN,    # 12
    "yellow": (START_INDEX["yellow"] + TRACK_LEN - 1) % TRACK_LEN,  # 25
    "green": (START_INDEX["green"] + TRACK_LEN - 1) % TRACK_LEN    # 38
}


def initialize_game(session: GameSession) -> None:
    """Inicializuje hru"""
    if not session.solo_mode:
        if len(session.players) < 2:
            raise ValueError("Potřebujete alespoň 2 hráče")
    else:
        if len(session.players) < 1:
            raise ValueError("Potřebujete alespoň 1 hráče")
    
    if len(session.players) > 4:
        raise ValueError("Maximálně 4 hráči")
    
    # Přiřadí barvy a startovní pozice hráčům
    available_colors = session.COLORS.copy()
    
    for i, player in enumerate(session.players):
        # Pokud hráč nemá barvu, přiřadí se automaticky
        if not player.color:
            if available_colors:
                player.color = available_colors.pop(0)
        
        # Nastav startovní pozici podle barvy
        if player.color in START_INDEX:
            player.start_position = START_INDEX[player.color]
        
        # Resetuje figurky a statistiky
        for piece in player.pieces:
            piece.status = PieceStatus.HOME
            piece.position = piece.home_position  # home slot (0-3)
        player.stats_turns = 0
        player.stats_deployments = 0
        player.stats_moves = 0
        player.stats_captures = 0
        player.stats_sixes = 0
    
    session.status = GameStatus.PLAYING
    session.current_player_id = session.players[0].player_id
    session.can_roll_dice = True
    session.last_dice_roll = 0
    session.last_roll_value = 0
    session.last_roll_player_id = None
    session.winner_id = None
    # Inicializace počítadla pro první nasazení (3 pokusy pro každého hráče)
    session.initial_rolls_remaining = {player.player_id: INITIAL_ROLL_ATTEMPTS for player in session.players}


def roll_dice() -> int:
    """Hodí kostkou (1-6) — kryptograficky bezpečný generátor"""
    return secrets.randbelow(6) + 1


def get_own_piece_at_position(player: Player, state: str, position: int) -> Optional[Piece]:
    """Najde vlastní figurku na dané pozici.

    Pro "home_lane" se počítají i usazené figurky (FINISHED), protože obsazují políčko domečku.
    """
    for piece in player.pieces:
        if piece.position != position:
            continue
        if piece.status.value == state:
            return piece
        if state == PieceStatus.HOME_LANE.value and piece.status == PieceStatus.FINISHED:
            return piece
    return None


def _target(player: Player, piece: Piece, dice_roll: int) -> Optional[Tuple[PieceStatus, int]]:
    """Kam by figurka došla podle pravidel pohybu (bez ohledu na obsazení). None = nelze."""
    color = player.color
    if not color or piece.status == PieceStatus.FINISHED:
        return None

    if piece.status == PieceStatus.HOME:
        return (PieceStatus.TRACK, START_INDEX[color]) if dice_roll == 6 else None

    if piece.status == PieceStatus.TRACK:
        steps_to_entry = (ENTRY_INDEX[color] - piece.position + TRACK_LEN) % TRACK_LEN
        if dice_roll <= steps_to_entry:
            return PieceStatus.TRACK, (piece.position + dice_roll) % TRACK_LEN
        lane_step = dice_roll - steps_to_entry - 1
        return (PieceStatus.HOME_LANE, lane_step) if lane_step < LANE_LEN else None

    if piece.status == PieceStatus.HOME_LANE:
        new_lane_pos = piece.position + dice_roll
        return (PieceStatus.HOME_LANE, new_lane_pos) if new_lane_pos < LANE_LEN else None

    return None


def preview_move(session: GameSession, player: Player, piece: Piece, dice_roll: int) -> Optional[Dict[str, Any]]:
    """Náhled tahu bez změny stavu: {"status", "position", "captured"} nebo None, je-li tah neplatný.

    Na jednom políčku smí stát jen jedna figurka: vlastní blokuje, soupeřova se vyhodí
    (jen na dráze, do domečku soupeř nesmí).
    """
    target = _target(player, piece, dice_roll)
    if not target:
        return None
    status, position = target

    if get_own_piece_at_position(player, status.value, position):
        return None

    captured = None
    if status == PieceStatus.TRACK:
        for other in session.players:
            if other.player_id == player.player_id:
                continue
            captured = next(
                (p for p in other.pieces if p.status == PieceStatus.TRACK and p.position == position),
                None,
            )
            if captured:
                break

    return {"status": status, "position": position, "captured": captured}


def can_move_piece(session: GameSession, player: Player, piece: Piece, dice_roll: int) -> bool:
    """Zkontroluje, zda může hráč pohnout figurkou"""
    return preview_move(session, player, piece, dice_roll) is not None


def settle_home_lane(player: Player) -> None:
    """Usadí figurky v domečku: souvislá řada od posledního políčka už nemá kam jít → FINISHED.

    Hráč vyhrává, když má obsazená všechna 4 políčka domečku (všechny figurky FINISHED).
    """
    for slot in range(LANE_LEN - 1, -1, -1):
        piece = get_own_piece_at_position(player, PieceStatus.HOME_LANE.value, slot)
        if not piece:
            break
        piece.status = PieceStatus.FINISHED


def move_piece(session: GameSession, player: Player, piece: Piece, dice_roll: int) -> Dict[str, Any]:
    """Provede tah (stejná pravidla jako preview_move) a vrátí popis pro klienty."""
    preview = preview_move(session, player, piece, dice_roll)
    if not preview:
        raise ValueError("Nelze pohnout figurkou")

    old_status, old_position = piece.status, piece.position
    captured = preview["captured"]
    logger.debug(
        f"[MOVE] pawn_id={piece.piece_id}, color={player.color}, state={old_status.value}, "
        f"position={old_position}, dice={dice_roll} -> {preview['status'].value}:{preview['position']}"
    )

    if captured:
        captured.status = PieceStatus.HOME
        captured.position = captured.home_position  # vrací se na svůj slot v domku
        player.stats_captures += 1

    piece.status = preview["status"]
    piece.position = preview["position"]

    if old_status == PieceStatus.HOME:
        player.stats_deployments += 1
        action = "piece_exited_home"
    else:
        player.stats_moves += 1
        if old_status == PieceStatus.TRACK and piece.status == PieceStatus.TRACK:
            action = "piece_moved"
        elif old_status == PieceStatus.TRACK:
            action = "piece_entered_lane"
        else:
            action = "piece_moved_in_lane"

    if piece.status == PieceStatus.HOME_LANE:
        settle_home_lane(player)
        if piece.status == PieceStatus.FINISHED:
            action = "piece_finished"

    if captured:
        action += "_and_captured"

    result = {
        "action": action,
        "piece_id": piece.piece_id,
        "old_position": old_position,
        "new_position": piece.position,
    }
    if captured:
        result["captured_piece_id"] = captured.piece_id
        result["captured_player_id"] = captured.player_id
    logger.info(f"[MOVE] {player.color}: {action} -> {piece.status.value}:{piece.position}")
    return result


def choose_bot_move(session: GameSession, player: Player, dice_roll: int, movable_ids: List[str]) -> Optional[str]:
    """Jednoduchá strategie bota: vyhodit > usadit v domečku > nasadit > do domečku > nejdál vpředu.

    Postih za políčko, na které může soupeř příště doskočit (1–6 polí za ním).
    """
    best_id, best_score = None, None
    pieces = {p.piece_id: p for p in player.pieces}
    for piece_id in movable_ids:
        piece = pieces.get(piece_id)
        preview = preview_move(session, player, piece, dice_roll) if piece else None
        if not preview:
            continue
        score = 0.0
        if preview["captured"]:
            score += 100
        if preview["status"] == PieceStatus.HOME_LANE:
            score += 60 + preview["position"]  # bezpečí; hlouběji je lépe
        if piece.status == PieceStatus.HOME:
            score += 70
        if piece.status == PieceStatus.TRACK:
            # Postup: čím blíž domečku, tím víc (figurky vpředu dotahujeme dřív)
            score += 30 - ((ENTRY_INDEX[player.color] - piece.position) % TRACK_LEN) / 2
        if preview["status"] == PieceStatus.TRACK and _threatened(session, player, preview["position"]):
            score -= 40
        if best_score is None or score > best_score:
            best_id, best_score = piece_id, score
    return best_id


def _threatened(session: GameSession, player: Player, position: int) -> bool:
    """Může nějaký soupeř příštím hodem (1–6) doskočit na dané políčko dráhy?"""
    for other in session.players:
        if other.player_id == player.player_id or not other.color:
            continue
        for p in other.pieces:
            if p.status != PieceStatus.TRACK:
                continue
            distance = (position - p.position) % TRACK_LEN
            steps_to_entry = (ENTRY_INDEX[other.color] - p.position) % TRACK_LEN
            if 1 <= distance <= 6 and distance <= steps_to_entry:
                return True
    return False


def has_pieces_on_board(session: GameSession, player: Player) -> bool:
    """Zkontroluje, zda má hráč nějaké figurky na hrací ploše (track nebo home_lane)"""
    return any(
        piece.status == PieceStatus.TRACK or piece.status == PieceStatus.HOME_LANE
        for piece in player.pieces
    )


def get_can_move_pawn_ids(session: GameSession, player: Player, dice_roll: int) -> List[str]:
    """Vrátí seznam ID figurek, kterými může hráč táhnout"""
    can_move = []
    for piece in player.pieces:
        if can_move_piece(session, player, piece, dice_roll):
            can_move.append(piece.piece_id)
    return can_move


def apply_roll(session: GameSession, player: Player, dice_value: int) -> Dict[str, Any]:
    """Zpracuje hod kostkou hráče, který je na tahu.

    Vrací {"movable": [...], "turn_ended": bool, "attempts_left": int | None}.
    - Má-li hráč legální tah, čeká se na výběr figurky.
    - Bez figurek na ploše má hráč INITIAL_ROLL_ATTEMPTS pokusů o šestku.
    - Jinak (i po šestce bez možného tahu) tah propadá.
    """
    session.last_dice_roll = dice_value
    session.last_roll_value = dice_value
    session.last_roll_player_id = player.player_id
    if dice_value == 6:
        player.stats_sixes += 1

    movable = get_can_move_pawn_ids(session, player, dice_value)
    if movable:
        session.can_roll_dice = False
        return {"movable": movable, "turn_ended": False, "attempts_left": None}

    if dice_value != 6 and not has_pieces_on_board(session, player):
        left = session.initial_rolls_remaining.get(player.player_id, 0) - 1
        session.initial_rolls_remaining[player.player_id] = max(left, 0)
        if left > 0:
            session.can_roll_dice = True
            return {"movable": [], "turn_ended": False, "attempts_left": left}
        end_turn(session, dice_value, after_move=False)
        return {"movable": [], "turn_ended": True, "attempts_left": 0}

    end_turn(session, dice_value, after_move=False)
    return {"movable": [], "turn_ended": True, "attempts_left": None}


def end_turn(session: GameSession, dice_roll: int, after_move: bool = False) -> None:
    """Ukončí tah hráče"""
    current_player = session.get_current_player()
    if not current_player:
        return
    
    # Aktualizuj statistiky - tah
    if not after_move or dice_roll != 6:
        current_player.stats_turns += 1
    
    # Pokud hráč hodil 6 a pohnul figurkou, může házet znovu
    if dice_roll == 6 and after_move:
        session.can_roll_dice = True
        return
    
    # Pokud hráč hodil 6, ale neměl žádný legální tah, extra hod propadne (MVP)
    if dice_roll == 6 and not after_move:
        # Propadne - přejde na dalšího hráče
        session.last_dice_roll = 0
        next_player = session.get_next_player()
        if next_player:
            session.current_player_id = next_player.player_id
            # Pokud nový hráč nemá figurky na ploše, reset počítadla
            if not has_pieces_on_board(session, next_player):
                session.initial_rolls_remaining[next_player.player_id] = INITIAL_ROLL_ATTEMPTS
        session.can_roll_dice = True
        return
    
    # Pokud hráč nehodil 6, přejde na dalšího hráče
    if dice_roll != 6 or not after_move:
        # Vynuluj kostku před předáním tahu dalšímu hráči
        session.last_dice_roll = 0
        # Reset počítadla pro nového hráče (pokud nemá figurky na ploše)
        next_player = session.get_next_player()
        if next_player:
            session.current_player_id = next_player.player_id
            # Pokud nový hráč nemá figurky na ploše, reset počítadla
            if not has_pieces_on_board(session, next_player):
                session.initial_rolls_remaining[next_player.player_id] = INITIAL_ROLL_ATTEMPTS
        session.can_roll_dice = True


def check_game_end(session: GameSession) -> Optional[str]:
    """Zkontroluje, zda hra skončila (někdo vyhrál)"""
    for player in session.players:
        finished_pieces = [p for p in player.pieces if p.status == PieceStatus.FINISHED]
        if len(finished_pieces) == 4:
            # Hráč má všechny figurky v cíli - vyhrál!
            session.status = GameStatus.FINISHED
            session.winner_id = player.player_id
            return player.player_id
    
    return None
