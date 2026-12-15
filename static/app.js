// Globální proměnné
let ws = null;
let playerId = null;
let token = null;
let playerName = null;
let roomCode = null;
let currentGameState = null;
let pendingAction = null; // {type, name, solo_mode, room_code}
let reconnectAttempts = 0;
const MAX_RECONNECT_DELAY = 30000;

const COLORS = {
    red: "#e74c3c",
    blue: "#3498db",
    green: "#2ecc71",
    yellow: "#f1c40f"
};

const COLOR_NAMES = { red: "Červená", blue: "Modrá", green: "Zelená", yellow: "Žlutá" };

// Kód zavření, kterým server ukončí staré spojení, když se hráč připojí odjinud
const WS_CLOSE_REPLACED = 4000;

let boardAnchors = {};
let boardSvgElement = null;
let pawnsLayer = null;
let markersLayer = null;          // stopa posledního tahu a náhled cíle (pod figurkami)

// Figurky zůstávají v SVG mezi stavy, aby šly animovat: piece_id -> {g, anchorId, x, y, status, position}
const pieceEls = new Map();
let lastMovedPieceId = null;
const STEP_MS = 110;              // délka jednoho kroku animace figurky
const PIECE_R = 21;               // poloměr figurky v jednotkách SVG (políčka jsou po 60)
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const STACK_OFFSETS = [
    { dx: 0, dy: 0 },
    { dx: 10, dy: 0 },
    { dx: -10, dy: 0 },
    { dx: 0, dy: 10 },
    { dx: 0, dy: -10 }
];

// ── SVG board ────────────────────────────────────

async function loadBoardSvg() {
    const response = await fetch('/static/images/board_modern_52.svg');
    if (!response.ok) throw new Error(`Failed to load SVG: ${response.status}`);
    return await response.text();
}

function readAnchors(svgEl) {
    const anchors = {};
    svgEl.querySelectorAll('[id^="track-"], [id^="home-"], [id^="lane-"]').forEach(el => {
        anchors[el.id] = { x: Number(el.getAttribute("cx")), y: Number(el.getAttribute("cy")) };
    });
    return anchors;
}

function validateAnchors(anchors) {
    const errors = [];
    for (let i = 0; i < 52; i++) {
        if (!anchors[`track-${i}`]) errors.push(`track-${i}`);
    }
    ['red', 'blue', 'yellow', 'green'].forEach(color => {
        for (let i = 0; i < 4; i++) {
            if (!anchors[`home-${color}-${i}`]) errors.push(`home-${color}-${i}`);
            if (!anchors[`lane-${color}-${i}`]) errors.push(`lane-${color}-${i}`);
        }
    });
    if (errors.length > 0) {
        console.error('Missing anchors:', errors);
        throw new Error(`SVG validation failed: ${errors.length} missing anchors`);
    }
}

function pawnToAnchorId(pawn) {
    const color = pawn.color || 'red';
    const status = (pawn.status || '').toLowerCase();

    if (status === "track") return `track-${pawn.position % 52}`;
    if (status === "home") return `home-${color}-${pawn.home_position !== undefined ? pawn.home_position : 0}`;
    if (status === "home_lane") {
        let pos = 0;
        if (pawn.position !== undefined && pawn.position !== null) pos = Math.min(Math.max(pawn.position, 0), 3);
        return `lane-${color}-${pos}`;
    }
    if (status === "finished") return `lane-${color}-${pawn.position ?? 3}`;

    return `home-${color}-0`;
}

// ── DOMContentLoaded ─────────────────────────────

document.addEventListener("DOMContentLoaded", () => {
    const mainTitle = document.getElementById('main-title');
    if (mainTitle) mainTitle.addEventListener('click', () => window.location.reload());

    token = sessionStorage.getItem("token");
    playerId = sessionStorage.getItem("player_id");
    playerName = sessionStorage.getItem("player_name");
    roomCode = sessionStorage.getItem("room_code");

    // Jméno si prohlížeč pamatuje i po zavření, ať ho hráč nemusí psát pořád znovu
    const savedName = storageGet("player_name") || sessionStorage.getItem("player_name");
    const nameInput = document.getElementById("player-name");
    if (savedName && savedName !== "Hráč" && nameInput) nameInput.value = savedName;

    const codeInput = document.getElementById("room-code-input");

    // Hra s přáteli: založit místnost
    document.getElementById("create-room-btn")?.addEventListener("click", () => {
        const name = getNameFromInput();
        if (!name) return;
        pendingAction = { type: "create_room", name, solo_mode: false };
        openWebSocket();
    });

    // Připojit se ke hře podle kódu
    document.getElementById("join-room-btn")?.addEventListener("click", () => {
        const name = getNameFromInput();
        if (!name) return;
        const code = codeInput?.value.trim().toUpperCase();
        if (!code || !/^[A-Z]{4}$/.test(code)) {
            showError("Zadejte čtyřpísmenný kód místnosti");
            codeInput?.focus();
            return;
        }
        pendingAction = { type: "join_room", name, room_code: code };
        openWebSocket();
    });

    // Hra proti botům (jméno nepovinné)
    initBotCount();
    document.getElementById("solo-mode-btn")?.addEventListener("click", (e) => {
        e.preventDefault();
        const name = nameInput?.value.trim() || "Hráč";
        pendingAction = { type: "create_room", name, solo_mode: true, bots: getBotCount() };
        sessionStorage.setItem("player_name", name);
        openWebSocket();
    });

    nameInput?.addEventListener("input", () => document.querySelector(".login-name")?.classList.remove("needs-name"));
    // Enter ve jméně: má-li hráč kód (třeba z odkazu), rovnou se připojí
    nameInput?.addEventListener("keydown", (e) => {
        if (e.key !== "Enter") return;
        if (/^[A-Z]{4}$/i.test(codeInput?.value.trim() || "")) document.getElementById("join-room-btn")?.click();
        else nameInput.blur();
    });
    codeInput?.addEventListener("input", () => { codeInput.value = codeInput.value.toUpperCase().replace(/[^A-Z]/g, ""); });
    codeInput?.addEventListener("keydown", (e) => {
        if (e.key === "Enter") document.getElementById("join-room-btn")?.click();
    });

    // Odkaz na hru (?room=ABCD) předvyplní kód
    const linkCode = new URLSearchParams(window.location.search).get("room")?.toUpperCase();
    if (linkCode && /^[A-Z]{4}$/.test(linkCode) && codeInput) {
        codeInput.value = linkCode;
        document.querySelector(".mode-join")?.classList.add("highlight");
        if (!nameInput?.value) nameInput?.focus();
    }

    // Lobby: odkaz na hru a boti
    document.getElementById("share-room-btn")?.addEventListener("click", shareRoomLink);
    document.getElementById("add-bot-btn")?.addEventListener("click", () => sendMessage({ type: "add_bot" }));
    document.getElementById("players-list")?.addEventListener("click", (e) => {
        const btn = e.target.closest?.("[data-remove-bot]");
        if (btn) sendMessage({ type: "remove_bot", bot_id: btn.getAttribute("data-remove-bot") });
    });

    // Lobby buttons
    document.getElementById("ready-btn")?.addEventListener("click", handleSetReady);
    document.getElementById("start-game-btn")?.addEventListener("click", () => sendMessage({ type: "start_game" }));
    document.getElementById("leave-btn")?.addEventListener("click", handleLeaveLobby);
    document.getElementById("roll-dice-btn")?.addEventListener("click", () => sendMessage({ type: "roll_dice" }));
    document.getElementById("end-game-btn")?.addEventListener("click", handleEndGame);
    document.addEventListener("keydown", handleGameKeys);

    // Reconnect pokud máme token
    if (token && playerId) {
        pendingAction = null;
        openWebSocket();
    }

});

function getNameFromInput() {
    const input = document.getElementById("player-name");
    const name = input?.value.trim();
    if (!name) {
        showError("Nejdřív zadejte své jméno");
        document.querySelector(".login-name")?.classList.add("needs-name");
        input?.focus();
        return null;
    }
    return name;
}

// localStorage v privátním okně může vyhodit výjimku — nesmí shodit zbytek skriptu
function storageGet(key) {
    try { return localStorage.getItem(key); } catch { return null; }
}

function storageSet(key, value) {
    try { localStorage.setItem(key, value); } catch { /* bez zapamatování */ }
}

function getBotCount() {
    const n = Number(storageGet("solo_bots"));
    return n >= 1 && n <= 3 ? n : 3;
}

function initBotCount() {
    const buttons = document.querySelectorAll(".bot-count [data-bots]");
    const render = () => buttons.forEach(b => b.setAttribute("aria-checked", String(Number(b.dataset.bots) === getBotCount())));
    buttons.forEach(b => b.addEventListener("click", () => {
        storageSet("solo_bots", b.dataset.bots);
        render();
    }));
    render();
}

async function shareRoomLink() {
    if (!roomCode) return;
    const url = `${window.location.origin}/?room=${encodeURIComponent(roomCode)}`;
    // Na mobilu nativní sdílení, jinak schránka
    if (navigator.share) {
        try {
            await navigator.share({ title: "Člověče, nezlob se", text: `Pojď si zahrát! Kód místnosti: ${roomCode}`, url });
            return;
        } catch (e) {
            if (e?.name === "AbortError") return;
        }
    }
    try {
        await navigator.clipboard.writeText(url);
        showToast("Odkaz na hru je zkopírovaný");
    } catch {
        showToast(`Odkaz na hru: ${url}`);
    }
}

// ── WebSocket ────────────────────────────────────

function openWebSocket() {
    if (ws && ws.readyState === WebSocket.OPEN) {
        sendPendingAction();
        return;
    }
    if (ws) { ws.onclose = null; ws.close(); ws = null; }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${protocol}//${window.location.host}/ws`);

    ws.onopen = () => {
        reconnectAttempts = 0;
        sendPendingAction();
    };

    ws.onmessage = (event) => {
        try {
            handleMessage(JSON.parse(event.data));
        } catch (e) {
            console.error("WS parse error:", e);
        }
    };

    ws.onerror = () => {};

    ws.onclose = (event) => {
        if (event.code === WS_CLOSE_REPLACED) {
            // Hra je otevřená v jiném okně — znovu se nepřipojovat, jinak by se okna přetahovala
            clearSession();
            showScreen("login-screen");
            showError("Hra byla otevřena v jiném okně");
            return;
        }
        if (token) {
            reconnectAttempts++;
            const delay = Math.min(1000 * Math.pow(2, reconnectAttempts - 1), MAX_RECONNECT_DELAY);
            setTimeout(() => openWebSocket(), delay);
        }
    };
}

function sendPendingAction() {
    if (pendingAction) {
        sendMessage(pendingAction);
        pendingAction = null;
    } else if (token) {
        sendMessage({ type: "reconnect", token });
    }
}

function sendMessage(message) {
    if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(message));
    }
}

// ── Message handler ──────────────────────────────

let isReady = false;

function handleMessage(message) {
    switch (message.type) {
        case "ping":
            sendMessage({ type: "pong" });
            return;

        case "player_connection_lost":
        case "player_disconnected":
        case "player_reconnected":
            if (!message.message) break;
            if (isGameScreen()) addLogEntry({ text: message.message, kind: "system" });
            else showToast(message.message);
            break;

        case "game_reset":
            if (message.message) showToast(message.message);
            showScreen("login-screen");
            clearSession();
            break;

        case "joined":
            playerId = message.player_id;
            token = message.token;
            roomCode = message.room_code;
            const typedName = document.getElementById("player-name")?.value.trim();
            playerName = typedName || "Hráč";
            if (typedName) storageSet("player_name", typedName);

            sessionStorage.setItem("token", token);
            sessionStorage.setItem("player_id", playerId);
            sessionStorage.setItem("player_name", playerName);
            sessionStorage.setItem("room_code", roomCode);

            // Kód z odkazu už není potřeba — po obnovení stránky se hráč vrací přes token
            if (window.location.search) history.replaceState(null, "", "/");
            document.querySelector(".mode-join")?.classList.remove("highlight");
            // Solo hru server spouští sám, přijde rovnou game_started
            if (!message.solo_mode) showScreen("lobby-screen");
            break;

        case "reconnected":
            playerId = message.player_id;
            roomCode = message.room_code;
            break;

        case "lobby_state":
            updateLobby(message);
            const isGameActive = message.status === "playing" || message.status === "finished";
            const currentScreen = document.querySelector(".screen:not(.hidden)");
            if (isGameActive && currentScreen?.id === "game-screen") break;
            showScreen("lobby-screen");
            break;

        case "game_started":
            clearGameLog();
            addLogEntry({ text: "Hra začala", kind: "system" });
            showScreen("game-screen");
            break;

        case "game_state":
            currentGameState = message;
            if (message.status === "playing" || message.status === "finished") showScreen("game-screen");
            updateGame(message);
            break;

        case "dice_rolled": {
            const roller = currentGameState?.players?.find(p => p.player_id === message.player_id);
            rollDiceAnimation(message.dice_roll, roller?.color || null);
            logRoll(message);
            break;
        }

        case "piece_moved":
            lastMovedPieceId = message.result?.piece_id || null;
            logMove(message);
            break;

        case "game_end":
            addLogEntry({ text: `Vítěz: ${message.winner_name}`, kind: "system" });
            showGameEndDialog(message.winner_name);
            break;

        case "return_to_lobby":
            if (modalKind === "game-end") closeModal();
            showScreen("lobby-screen");
            break;

        case "solo_game_ended":
            showScreen("login-screen");
            clearSession();
            break;

        case "error":
            if (message.message === "Neplatný token" || message.message === "Místnost již neexistuje") {
                clearSession();
                showScreen("login-screen");
            }
            showError(message.message);
            break;
    }
}

// ── Screen & session ─────────────────────────────

function showScreen(screenId) {
    document.querySelectorAll(".screen").forEach(s => s.classList.add("hidden"));
    document.getElementById(screenId)?.classList.remove("hidden");
    if (screenId === "game-screen" && !boardSvgElement) initializeBoard();
}

function clearSession() {
    sessionStorage.removeItem("token");
    sessionStorage.removeItem("player_id");
    sessionStorage.removeItem("room_code");
    token = null;
    playerId = null;
    roomCode = null;
    isReady = false;
    clearGameLog();
    if (ws) { ws.onclose = null; ws.close(); ws = null; }
}

function showError(message) {
    const el = document.getElementById("login-error");
    const loginVisible = !document.getElementById("login-screen")?.classList.contains("hidden");
    if (!loginVisible) {
        // Mimo přihlášení by chyba v #login-error nebyla vidět
        showToast(message, "error");
        return;
    }
    if (el) {
        el.textContent = message;
        el.classList.add("show");
        setTimeout(() => el.classList.remove("show"), 5000);
    } else {
        showToast(message, "error");
    }
}

function showToast(text, kind = "info") {
    let stack = document.getElementById("toast-stack");
    if (!stack) {
        stack = document.createElement("div");
        stack.id = "toast-stack";
        stack.className = "toast-stack";
        stack.setAttribute("role", "status");
        stack.setAttribute("aria-live", "polite");
        document.body.appendChild(stack);
    }
    while (stack.children.length >= 3) stack.firstElementChild.remove();
    const toast = document.createElement("div");
    toast.className = `game-toast ${kind === "error" ? "error" : ""}`;
    toast.textContent = text;
    stack.appendChild(toast);
    requestAnimationFrame(() => toast.classList.add("show"));
    setTimeout(() => {
        toast.classList.remove("show");
        setTimeout(() => toast.remove(), 400);
    }, 4000);
}

// ── Lobby handlers ───────────────────────────────

function handleSetReady() {
    isReady = !isReady;
    sendMessage({ type: "set_ready", ready: isReady });
    const btn = document.getElementById("ready-btn");
    if (btn) btn.textContent = isReady ? "Zrušit" : "Připraven";
}

function handleLeaveLobby() {
    if (ws && ws.readyState === WebSocket.OPEN) sendMessage({ type: "leave_lobby" });
    clearSession();
    showScreen("login-screen");
}

function handleEndGame() {
    const solo = currentGameState?.solo_mode;
    const leave = () => {
        if (solo) {
            if (ws && ws.readyState === WebSocket.OPEN) sendMessage({ type: "end_solo_game" });
            clearSession();
            showScreen("login-screen");
        } else {
            handleLeaveLobby();
        }
    };
    if (currentGameState?.status !== "playing") { leave(); return; }
    if (solo) {
        confirmAction("Ukončit hru?", "Rozehraná hra proti botům skončí a nepůjde se k ní vrátit.", "Ukončit hru", leave, true);
    } else {
        confirmAction("Opustit hru?", "Ostatní hráči budou pokračovat bez vás. Zpět do této hry se už nepřipojíte.", "Opustit hru", leave, true);
    }
}

function isMyTurn(state) {
    // I v solo režimu hraje člověk jen svou barvou, za boty táhne server
    return state.current_player_id === playerId;
}

function handleGameKeys(e) {
    // Mezerník / Enter = hodit kostkou (jen na herní obrazovce a mimo formulářová pole)
    if (e.key !== " " && e.key !== "Enter") return;
    if (isModalOpen()) return;
    if (document.getElementById("game-screen")?.classList.contains("hidden")) return;
    if (["INPUT", "TEXTAREA", "BUTTON", "SELECT"].includes(document.activeElement?.tagName)) return;
    const btn = document.getElementById("roll-dice-btn");
    if (btn && !btn.disabled) {
        e.preventDefault();
        btn.click();
    }
}

function pluralAttempts(n) {
    if (n === 1) return "1 pokus";
    if (n >= 2 && n <= 4) return `${n} pokusy`;
    return `${n} pokusů`;
}

// ── Průběh hry ───────────────────────────────────
// Jeden řádek na hod: kdo, číslo na kostce a co se stalo. Tah doplní řádek svého hodu.
// Nejnovější nahoře; texty bez slovesa v osobě, ať sedí na „Vy“ i na jména.

const LOG_LIMIT = 80;
let pendingLogEntry = null; // { playerId, textEl } — hod, ke kterému ještě přijde tah

const MOVE_TEXT = {
    piece_exited_home: n => `nasazení figurky ${n}`,
    piece_moved: n => `tah figurkou ${n}`,
    piece_entered_lane: n => `figurka ${n} do domečku`,
    piece_moved_in_lane: n => `figurka ${n} v domečku`,
    piece_finished: n => `figurka ${n} v cíli`,
};

function isGameScreen() {
    return !document.getElementById("game-screen")?.classList.contains("hidden");
}

function findPlayer(id) {
    return currentGameState?.players?.find(p => p.player_id === id) || null;
}

function logName(id, fallback) {
    return id === playerId ? "Vy" : (findPlayer(id)?.name || fallback || "");
}

function addLogEntry({ playerIdOf = null, name = "", die = null, text = "", kind = "" }) {
    const list = document.getElementById("game-log");
    if (!list) return null;
    const li = document.createElement("li");
    li.className = "log-entry" + (kind ? ` log-${kind}` : "");
    const color = findPlayer(playerIdOf)?.color;
    if (color) li.style.setProperty("--log-color", COLORS[color]);
    if (name) {
        const who = document.createElement("span");
        who.className = "log-who";
        who.textContent = name;
        li.appendChild(who);
    }
    if (die) {
        const d = document.createElement("span");
        d.className = "log-die";
        d.textContent = die;
        d.setAttribute("aria-label", `kostka ${die}`);
        li.appendChild(d);
    }
    const t = document.createElement("span");
    t.className = "log-text";
    t.textContent = text;
    li.appendChild(t);
    list.prepend(li);
    while (list.children.length > LOG_LIMIT) list.lastElementChild.remove();
    return li;
}

function clearGameLog() {
    const list = document.getElementById("game-log");
    if (list) list.innerHTML = "";
    pendingLogEntry = null;
}

function logRoll(message) {
    let text;
    if (message.attempts_left > 0) text = `ještě ${pluralAttempts(message.attempts_left)} o šestku`;
    else if (message.turn_ended) text = "žádný možný tah";
    else text = "volba tahu…";
    const li = addLogEntry({
        playerIdOf: message.player_id,
        name: logName(message.player_id, message.player_name),
        die: message.dice_roll,
        text,
    });
    const waitsForMove = li && !message.turn_ended && !(message.attempts_left > 0);
    pendingLogEntry = waitsForMove ? { playerId: message.player_id, textEl: li.querySelector(".log-text") } : null;
}

function logMove(message) {
    const r = message.result || {};
    const player = findPlayer(message.player_id);
    const idx = player?.pieces?.findIndex(p => p.piece_id === r.piece_id) ?? -1;
    const n = idx >= 0 ? idx + 1 : "";
    const describe = MOVE_TEXT[(r.action || "").replace(/_and_captured$/, "")];
    let text = describe ? describe(n) : "tah";
    if (r.captured_player_id) {
        const victim = r.captured_player_id === playerId ? "vaše figurka" : logName(r.captured_player_id, "soupeř");
        text += ` · vyhození: ${victim}`;
    }
    if (pendingLogEntry && pendingLogEntry.playerId === message.player_id) {
        pendingLogEntry.textEl.textContent = text;
        if (r.captured_player_id) pendingLogEntry.textEl.closest(".log-entry")?.classList.add("log-capture");
    } else {
        const li = addLogEntry({ playerIdOf: message.player_id, name: logName(message.player_id, message.player_name), text });
        if (r.captured_player_id) li?.classList.add("log-capture");
    }
    pendingLogEntry = null;
}

// ── Lobby UI ─────────────────────────────────────

function updateLobby(state) {
    // Room code
    const rcDisplay = document.getElementById("room-code-display");
    if (rcDisplay && state.room_code) {
        rcDisplay.innerHTML = `Kód místnosti: <span class="code">${escapeHtml(state.room_code)}</span>`;
    }

    const playersList = document.getElementById("players-list");
    if (!playersList) return;

    const isGameActive = state.status === "playing" || state.status === "finished";
    playersList.innerHTML = "";

    state.players.forEach(player => {
        const div = document.createElement("div");
        div.className = `player-item ${player.ready ? "ready" : ""} ${player.is_bot ? "is-bot" : ""}`;
        let statusText = isGameActive
            ? (player.pieces_count === 4 ? "Vyhrál!" : "Ve hře")
            : (player.ready ? "✓ Připraven" : "Čeká...");

        const colorName = player.color || '';
        const colorHex = colorName ? COLORS[colorName] : '';
        const colorDot = colorName
            ? `<span style="display:inline-block;width:20px;height:20px;background:${colorHex};border-radius:50%;margin-right:8px;border:2px solid #333;"></span>`
            : '';
        if (player.is_bot) statusText = isGameActive ? statusText : "Připraven";
        const badge = player.is_bot ? `<span class="bot-badge">bot</span>` : "";
        const you = player.player_id === playerId ? " (vy)" : "";
        const removable = player.is_bot && !isGameActive && !state.solo_mode;
        const removeBtn = removable
            ? `<button type="button" class="remove-bot-btn" data-remove-bot="${escapeHtml(player.player_id)}" aria-label="Odebrat ${escapeHtml(player.name)}" title="Odebrat bota">×</button>`
            : "";

        div.innerHTML = `<div class="player-item-left">${colorDot}<span class="player-name">${escapeHtml(player.name)}${you}</span>${badge}</div><div class="player-item-right"><span class="ready-status">${statusText}</span>${removeBtn}</div>`;
        playersList.appendChild(div);
    });

    updateColorSelection(state);

    const myPlayer = state.players.find(p => p.player_id === playerId);
    const readyBtn = document.getElementById("ready-btn");
    const startBtn = document.getElementById("start-game-btn");
    const addBotBtn = document.getElementById("add-bot-btn");
    const shareBtn = document.getElementById("share-room-btn");
    const maxPlayers = state.max_players || 4;
    if (addBotBtn) addBotBtn.style.display = (!isGameActive && !state.solo_mode && state.players.length < maxPlayers) ? "" : "none";
    if (shareBtn) shareBtn.style.display = (!isGameActive && !state.solo_mode && state.players.length < maxPlayers) ? "" : "none";

    if (isGameActive) {
        if (readyBtn) readyBtn.style.display = "none";
        if (startBtn) startBtn.style.display = "none";
    } else {
        if (readyBtn) {
            readyBtn.style.display = "";
            if (myPlayer) {
                isReady = myPlayer.ready || false;
                readyBtn.textContent = isReady ? "Zrušit" : "Připraven";
            }
        }
        // Start ručně jen když všichni připraveni a čeká se (např. po přidání bota); jinak startuje sám
        if (startBtn) startBtn.style.display = state.can_start ? "" : "none";
    }

    updateLobbyStatus(state, isGameActive);
}

function updateColorSelection(state) {
    const sel = document.getElementById("color-selection");
    const btns = document.getElementById("color-buttons");
    if (!sel || !btns) return;

    const myPlayer = state.players.find(p => p.player_id === playerId);
    if (!myPlayer || state.status !== "waiting") { sel.style.display = "none"; return; }

    sel.style.display = "block";
    btns.innerHTML = "";

    const allColors = state.all_colors || ["red", "blue", "green", "yellow"];
    // Barvu bota si hráč může vzít (bot dostane jeho barvu), barvu jiného člověka ne
    const usedColors = new Set(state.players.filter(p => p.player_id !== playerId && !p.is_bot).map(p => p.color).filter(Boolean));
    const botColors = new Set(state.players.filter(p => p.is_bot).map(p => p.color));

    allColors.forEach(color => {
        const button = document.createElement("button");
        button.className = "color-btn";
        button.style.backgroundColor = COLORS[color];
        button.style.border = myPlayer.color === color ? "3px solid #333" : "1px solid #ccc";
        button.title = usedColors.has(color) ? `${COLOR_NAMES[color]} (obsazeno)`
            : botColors.has(color) ? `${COLOR_NAMES[color]} (vyměnit s botem)` : COLOR_NAMES[color];
        button.setAttribute("aria-label", button.title);
        button.disabled = usedColors.has(color) && myPlayer.color !== color;
        if (myPlayer.color === color) button.innerHTML = "✓";
        button.onclick = () => {
            if (!usedColors.has(color) || myPlayer.color === color) {
                sendMessage({ type: "select_color", color });
            }
        };
        btns.appendChild(button);
    });
}

function updateLobbyStatus(state, isGameActive) {
    const div = document.getElementById("lobby-status");
    if (!div) return;
    div.className = "status-message";

    if (isGameActive) {
        div.textContent = state.status === "playing" ? "Probíhá hra" : "Hra skončila";
    } else if (state.can_start) {
        div.textContent = "Všichni jsou připraveni — spusťte hru.";
        div.classList.add("ready");
    } else if (state.players.length < 2) {
        div.textContent = "Pošlete přátelům kód nebo odkaz, nebo přidejte bota.";
        div.classList.add("waiting");
    } else {
        div.textContent = `Hra začne, až budou všichni připraveni (${state.players.length}/${state.max_players || 4}).`;
        div.classList.add("waiting");
    }
}

// ── Game UI ──────────────────────────────────────

function updateGame(state) {
    if (state.players) {
        const sid = state.solo_mode && state.solo_player_id ? state.solo_player_id : playerId;
        updateStatistics(state.players, sid);
    }

    const endBtn = document.getElementById("end-game-btn");
    if (endBtn) endBtn.textContent = state.solo_mode ? "Ukončit hru" : "Opustit hru";

    const myTurn = isMyTurn(state);
    const diceBtn = document.getElementById("roll-dice-btn");
    if (diceBtn) diceBtn.disabled = !(state.status === "playing" && myTurn && state.can_roll_dice);

    // Kostka: aktuální hod, jinak poslední hod (ztlumeně), aby nezmizel hned po předání tahu
    const cp = state.players?.find(p => p.player_id === state.current_player_id);
    if (state.last_dice_roll > 0) {
        updateDice(state.last_dice_roll, cp?.color || null, false);
    } else if (state.last_roll?.value > 0) {
        const roller = state.players?.find(p => p.player_id === state.last_roll.player_id);
        updateDice(state.last_roll.value, roller?.color || null, true);
    } else {
        updateDice(null, null, false);
    }
    updateTurnInfo(state, cp, myTurn);
    updatePlayers(state.players, state.current_player_id);
    updateGameBoard(state);

    if (state.status === "finished" && state.winner_id) {
        // Po obnovení stránky nebo návratu po výpadku musí být konec hry vidět
        const winner = state.players?.find(p => p.player_id === state.winner_id);
        if (winner && modalKind !== "game-end") showGameEndDialog(winner.name);
    }
}

function updateTurnInfo(state, cp, myTurn) {
    const el = document.getElementById("turn-info");
    if (!el) return;
    if (state.status !== "playing" || !cp) { el.textContent = ""; return; }
    const hex = COLORS[cp.color] || "#333";
    el.style.borderColor = hex;
    const action = state.can_roll_dice ? "hoďte kostkou" : "vyberte figurku";
    if (myTurn) {
        el.innerHTML = `<strong style="color:${hex}">Jste na tahu</strong> — ${action}`;
    } else {
        el.innerHTML = `Na tahu: <strong style="color:${hex}">${escapeHtml(cp.name)}</strong>${cp.is_bot ? " (bot)" : ""}`;
    }
}

let diceRolling = false;
let pendingDice = null;

function rollDiceAnimation(finalValue, color) {
    // Krátké „protočení“ kostky; stav, který mezitím přijde, se zobrazí až po něm
    const el = document.getElementById("dice");
    if (!el || reduceMotion) { updateDice(finalValue, color, false); return; }
    diceRolling = true;
    pendingDice = [finalValue, color, false];
    el.classList.add("rolling");
    let ticks = 0;
    const timer = setInterval(() => {
        el.textContent = 1 + Math.floor(Math.random() * 6);
        if (++ticks >= 7) {
            clearInterval(timer);
            diceRolling = false;
            el.classList.remove("rolling");
            updateDice(...pendingDice);
        }
    }, 60);
}

function updateDice(value, color, stale) {
    const el = document.getElementById("dice");
    if (!el) return;
    if (diceRolling) { pendingDice = [value, color, stale]; return; }
    el.textContent = value || "?";
    el.className = `dice dice-${value || "unknown"}${stale ? " stale" : ""}`;
    if (color && COLORS[color]) {
        el.style.backgroundColor = COLORS[color];
        el.style.color = "#fff";
        el.style.borderColor = COLORS[color];
    } else {
        el.style.backgroundColor = "#667eea";
        el.style.color = "#fff";
        el.style.borderColor = "#667eea";
    }
}

function updatePlayers(players, currentPlayerId) {
    const container = document.getElementById("players-container");
    if (!container) return;
    container.innerHTML = "";
    players.forEach(p => {
        const div = document.createElement("div");
        div.className = `player-card ${p.player_id === currentPlayerId ? "current" : ""}`;
        const hex = COLORS[p.color || 'red'] || COLORS.red;
        const finished = (p.pieces || []).filter(x => x.status === "finished").length;
        div.innerHTML = `<div class="player-name" style="color:${hex};font-weight:bold;">${escapeHtml(p.name)}</div><div class="player-progress" title="Figurky v cíli">${finished}/4 v cíli</div>`;
        container.appendChild(div);
    });
}

function updateStatistics(players, currentPlayerId) {
    const container = document.getElementById("statistics-container");
    if (!container) return;
    const p = players.find(x => x.player_id === currentPlayerId);
    if (!p?.stats) { container.innerHTML = "<div class='stat-item'>Žádné statistiky</div>"; return; }
    const s = p.stats;
    container.innerHTML = `
        <div class="stat-item"><span class="stat-label">Tahy</span><span class="stat-value">${s.turns||0}</span></div>
        <div class="stat-item"><span class="stat-label">Nasazení</span><span class="stat-value">${s.deployments||0}</span></div>
        <div class="stat-item"><span class="stat-label">Pohyby</span><span class="stat-value">${s.moves||0}</span></div>
        <div class="stat-item"><span class="stat-label">Vyhození</span><span class="stat-value">${s.captures||0}</span></div>
        <div class="stat-item"><span class="stat-label">Šestky</span><span class="stat-value">${s.sixes||0}</span></div>
    `;
}

// ── Board ────────────────────────────────────────

async function initializeBoard() {
    if (boardSvgElement) return;
    try {
        const svgText = await loadBoardSvg();
        const boardEl = document.getElementById("game-board");
        if (!boardEl) return;
        boardEl.innerHTML = svgText;
        boardSvgElement = boardEl.querySelector('svg');
        if (!boardSvgElement) throw new Error('SVG element not found');
        boardSvgElement.setAttribute("class", "ludo-board-svg");
        boardAnchors = readAnchors(boardSvgElement);
        validateAnchors(boardAnchors);
        pawnsLayer = boardSvgElement.querySelector('#pawns-layer');
        if (!pawnsLayer) {
            pawnsLayer = document.createElementNS(SVG_NS, "g");
            pawnsLayer.setAttribute("id", "pawns-layer");
            boardSvgElement.appendChild(pawnsLayer);
        }
        markersLayer = document.createElementNS(SVG_NS, "g");
        markersLayer.setAttribute("id", "markers-layer");
        boardSvgElement.insertBefore(markersLayer, pawnsLayer);
        pawnsLayer.addEventListener('click', handlePawnClick);
        pawnsLayer.addEventListener('mouseover', (e) => {
            const g = e.target.closest?.('[data-pawn-id]');
            if (g?.classList.contains('clickable')) showMovePreview(g.getAttribute('data-pawn-id'));
        });
        pawnsLayer.addEventListener('mouseout', () => showMovePreview(null));
    } catch (error) {
        console.error('Board init error:', error);
        openModal({
            title: "Hrací plochu se nepodařilo načíst",
            message: "Zkuste stránku obnovit. Ve hře budete pokračovat tam, kde jste skončili.",
            buttons: [{ label: "Obnovit stránku", kind: "primary", onClick: () => window.location.reload() }],
        });
    }
}

function updateGameBoard(state) {
    if (!boardSvgElement || !pawnsLayer) {
        initializeBoard().then(() => { if (boardSvgElement && pawnsLayer) renderPiecesSVG(state); });
        return;
    }
    renderPiecesSVG(state);
}

const SVG_NS = "http://www.w3.org/2000/svg";

function trackPath(from, to) {
    const ids = [];
    for (let i = from; i !== to; ) { i = (i + 1) % 52; ids.push(`track-${i}`); }
    return ids;
}

// Políčka, po kterých figurka při tahu projde (poslední = cíl). Skoky domů a z domu jsou přímé.
function movePath(prev, next, color, startIndex) {
    const nextId = pawnToAnchorId({ ...next, color });
    if (prev.status === "home" || next.status === "home") return [nextId];
    const inLane = (s) => s === "home_lane" || s === "finished";
    if (prev.status === "track" && next.status === "track") {
        return trackPath(prev.position, next.position);
    }
    if (prev.status === "track" && inLane(next.status)) {
        const entry = (startIndex + 51) % 52;
        const ids = prev.position === entry ? [] : trackPath(prev.position, entry);
        for (let i = 0; i <= next.position; i++) ids.push(`lane-${color}-${i}`);
        return ids;
    }
    if (inLane(prev.status) && inLane(next.status)) {
        const ids = [];
        for (let i = prev.position + 1; i <= next.position; i++) ids.push(`lane-${color}-${i}`);
        return ids.length ? ids : [nextId];
    }
    return [nextId];
}

function animatePiece(entry, points, delay = 0) {
    const g = entry.g;
    if (entry.anim) entry.anim.finish();
    const last = points[points.length - 1];
    g.style.transform = `translate(${last.x}px, ${last.y}px)`;
    if (reduceMotion || points.length < 2) return 0;
    // Každý krok je „skok“: uprostřed mezi políčky se figurka mírně zvětší
    const frames = [{ transform: `translate(${points[0].x}px, ${points[0].y}px) scale(1)` }];
    for (let i = 1; i < points.length; i++) {
        const a = points[i - 1], b = points[i];
        frames.push({ transform: `translate(${(a.x + b.x) / 2}px, ${(a.y + b.y) / 2}px) scale(1.25)` });
        frames.push({ transform: `translate(${b.x}px, ${b.y}px) scale(1)` });
    }
    const duration = STEP_MS * (points.length - 1);
    entry.anim = g.animate(frames, { duration, delay, easing: "linear", fill: "backwards" });
    return duration + delay;
}

function createPieceElement(piece, colorName, number) {
    const g = document.createElementNS(SVG_NS, "g");
    g.setAttribute("data-pawn-id", piece.piece_id);
    const hit = document.createElementNS(SVG_NS, "circle");   // větší neviditelná plocha pro klepnutí
    hit.setAttribute("class", "piece-hit");
    hit.setAttribute("r", 29);
    hit.setAttribute("fill", "transparent");
    const circle = document.createElementNS(SVG_NS, "circle");
    circle.setAttribute("class", "piece-body");
    circle.setAttribute("r", PIECE_R);
    circle.setAttribute("fill", COLORS[colorName] || "#ccc");
    const text = document.createElementNS(SVG_NS, "text");
    text.setAttribute("y", 6);
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("font-size", "17");
    text.setAttribute("font-weight", "bold");
    text.setAttribute("fill", colorName === "yellow" ? "#333" : "#fff");
    text.textContent = number;
    g.append(hit, circle, text);
    return g;
}

function renderPiecesSVG(state) {
    if (!pawnsLayer || !boardAnchors) return;

    // Které figurky lze táhnout, určuje server (stejná pravidla jako při tahu)
    const movable = new Set(isMyTurn(state) ? (state.movable_piece_ids || []) : []);
    const items = [];
    const perAnchor = {};
    state.players.forEach((player, pi) => {
        const colorName = player.color || ['red', 'blue', 'green', 'yellow'][pi] || 'red';
        player.pieces.forEach((piece, idx) => {
            const anchorId = pawnToAnchorId({ ...piece, color: colorName, home_position: piece.home_position ?? idx });
            const anchor = boardAnchors[anchorId];
            if (!anchor) return;
            const stackIndex = perAnchor[anchorId] = (perAnchor[anchorId] ?? -1) + 1;
            const offset = STACK_OFFSETS[stackIndex] || { dx: 0, dy: 0 };
            items.push({ piece, player, colorName, idx, anchorId, x: anchor.x + offset.dx, y: anchor.y + offset.dy });
        });
    });

    // Nejdřív tažená figurka, vyhozené se vrací domů až po jejím doskoku
    let moverDuration = 0;
    const seen = new Set();
    const captured = [];
    items.forEach(item => {
        const { piece, colorName, player } = item;
        seen.add(piece.piece_id);
        let entry = pieceEls.get(piece.piece_id);
        if (!entry) {
            entry = { g: createPieceElement(piece, colorName, item.idx + 1) };
            pieceEls.set(piece.piece_id, entry);
            pawnsLayer.appendChild(entry.g);
            entry.g.style.transform = `translate(${item.x}px, ${item.y}px)`;
        } else if (entry.anchorId !== item.anchorId) {
            if (piece.status === "home" && entry.status !== "home") {
                captured.push({ entry, item });
            } else {
                const ids = movePath(entry, piece, colorName, player.start_position ?? 0);
                const points = [{ x: entry.x, y: entry.y }, ...ids.slice(0, -1).map(id => boardAnchors[id]).filter(Boolean), { x: item.x, y: item.y }];
                pawnsLayer.appendChild(entry.g); // tažená figurka navrch
                if (piece.piece_id === lastMovedPieceId) drawMoveTrail(entry.x, entry.y, colorName);
                moverDuration = Math.max(moverDuration, animatePiece(entry, points));
            }
        } else if (entry.x !== item.x || entry.y !== item.y) {
            entry.g.style.transform = `translate(${item.x}px, ${item.y}px)`;
        }
        Object.assign(entry, { anchorId: item.anchorId, x: item.x, y: item.y, status: piece.status, position: piece.position });

        const g = entry.g;
        g.classList.toggle("clickable", movable.has(piece.piece_id));
        g.classList.toggle("finished", piece.status === "finished");
        g.classList.toggle("last-moved", piece.piece_id === lastMovedPieceId);
        g.setAttribute("aria-label", `${COLOR_NAMES[colorName] || ""} figurka ${item.idx + 1}`);
    });
    captured.forEach(({ entry, item }) => {
        animatePiece(entry, [{ x: entry.x, y: entry.y }, { x: item.x, y: item.y }], moverDuration);
        Object.assign(entry, { x: item.x, y: item.y });
    });
    // Figurky hráčů, kteří odešli
    for (const [id, entry] of pieceEls) {
        if (!seen.has(id)) { entry.g.remove(); pieceEls.delete(id); }
    }
    renderMoveChoices(state, movable);
}

function drawMoveTrail(x, y, colorName) {
    if (!markersLayer) return;
    markersLayer.querySelectorAll(".move-trail").forEach(el => el.remove());
    const c = document.createElementNS(SVG_NS, "circle");
    c.setAttribute("class", "move-trail");
    c.setAttribute("cx", x);
    c.setAttribute("cy", y);
    c.setAttribute("r", PIECE_R);
    c.setAttribute("stroke", COLORS[colorName] || "#333");
    markersLayer.appendChild(c);
}

function moveInfo(pieceId) {
    return (currentGameState?.movable_moves || []).find(m => m.piece_id === pieceId);
}

function showMovePreview(pieceId) {
    if (!markersLayer) return;
    markersLayer.querySelectorAll(".move-target").forEach(el => el.remove());
    pieceEls.forEach(e => e.g.classList.remove("preview"));
    const move = pieceId && moveInfo(pieceId);
    const cp = currentGameState?.players?.find(p => p.player_id === currentGameState.current_player_id);
    if (!move || !cp) return;
    pieceEls.get(pieceId)?.g.classList.add("preview");
    const anchor = boardAnchors[pawnToAnchorId({ status: move.status, position: move.position, color: cp.color })];
    if (!anchor) return;
    const c = document.createElementNS(SVG_NS, "circle");
    c.setAttribute("class", `move-target${move.captures ? " captures" : ""}`);
    c.setAttribute("cx", anchor.x);
    c.setAttribute("cy", anchor.y);
    c.setAttribute("r", PIECE_R + 4);
    c.setAttribute("stroke", COLORS[cp.color] || "#333");
    markersLayer.appendChild(c);
}

function describeMove(move) {
    if (move.captures) return "vyhodí soupeře";
    if (move.from_home) return "nasadit";
    if (move.status === "finished" || move.status === "home_lane") return "do domečku";
    return "táhnout";
}

// Velká tlačítka pro figurky, kterými lze táhnout — na mobilu se malé figurky špatně trefují
function renderMoveChoices(state, movable) {
    const box = document.getElementById("move-choices");
    if (!box) return;
    box.innerHTML = "";
    const cp = state.players?.find(p => p.player_id === state.current_player_id);
    if (!cp || movable.size === 0) return;
    let deployOffered = false;
    cp.pieces.forEach((piece, idx) => {
        if (!movable.has(piece.piece_id)) return;
        const move = (state.movable_moves || []).find(m => m.piece_id === piece.piece_id) || {};
        // Nasazení z domku je stejné pro kteroukoli figurku — stačí jedno tlačítko
        if (move.from_home) {
            if (deployOffered) return;
            deployOffered = true;
        }
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "move-choice";
        btn.style.borderColor = COLORS[cp.color] || "#667eea";
        btn.innerHTML = `<span class="move-choice-num" style="background:${COLORS[cp.color]};color:${cp.color === "yellow" ? "#333" : "#fff"}">${idx + 1}</span><span class="move-choice-desc">${escapeHtml(describeMove(move))}</span>`;
        btn.setAttribute("aria-label", `Figurka ${idx + 1}: ${describeMove(move)}`);
        btn.addEventListener("click", () => sendMessage({ type: "move_piece", piece_id: piece.piece_id }));
        btn.addEventListener("mouseenter", () => showMovePreview(piece.piece_id));
        btn.addEventListener("mouseleave", () => showMovePreview(null));
        btn.addEventListener("focus", () => showMovePreview(piece.piece_id));
        btn.addEventListener("blur", () => showMovePreview(null));
        box.appendChild(btn);
    });
}

function handlePawnClick(event) {
    let target = event.target;
    while (target && target !== pawnsLayer) {
        if (target.hasAttribute?.('data-pawn-id')) {
            if (target.classList?.contains('clickable')) {
                sendMessage({ type: "move_piece", piece_id: target.getAttribute('data-pawn-id') });
            }
            return;
        }
        target = target.parentNode;
    }
}

// ── Modální dialog ───────────────────────────────
// Jeden dialog (#confirm-overlay) pro potvrzení, hlášení i konec hry. Žádné confirm()/alert():
// ty blokují stránku (i WebSocket zprávy), nejdou nastylovat a na mobilu vypadají cize.

let modalKind = null;          // co je otevřené ("confirm", "game-end", …), null = nic
let modalDismissible = true;   // smí Escape / klik na pozadí dialog zavřít
let modalCancel = null;        // co udělat při zavření bez volby
let modalReturnFocus = null;   // kam vrátit fokus po zavření

function isModalOpen() {
    return modalKind !== null;
}

/**
 * Otevře modální dialog.
 * buttons: [{ label, kind: "primary" | "secondary" | "danger", onClick }] — první tlačítko je vlevo,
 * fokus dostane poslední (hlavní akce). dismissible: false = Escape ani pozadí dialog nezavřou.
 */
function openModal({ title, message, buttons, kind = "dialog", dismissible = true, onCancel = null }) {
    const overlay = document.getElementById("confirm-overlay");
    if (!overlay) return false;
    if (!isModalOpen()) modalReturnFocus = document.activeElement;
    document.getElementById("confirm-title").textContent = title;
    const msg = document.getElementById("confirm-message");
    msg.textContent = message || "";
    msg.hidden = !message;

    const actions = document.getElementById("confirm-actions");
    actions.innerHTML = "";
    buttons.forEach(({ label, kind: btnKind = "secondary", onClick }) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `btn-${btnKind}`;
        btn.textContent = label;
        btn.addEventListener("click", () => {
            closeModal(false);
            if (onClick) onClick();
        });
        actions.appendChild(btn);
    });

    modalKind = kind;
    modalDismissible = dismissible;
    modalCancel = onCancel;
    overlay.hidden = false;
    document.body.classList.add("modal-open");
    actions.lastElementChild?.focus();
    return true;
}

function closeModal(cancelled = true) {
    const overlay = document.getElementById("confirm-overlay");
    if (!overlay || !isModalOpen()) return;
    const cancel = cancelled ? modalCancel : null;
    overlay.hidden = true;
    document.body.classList.remove("modal-open");
    modalKind = null;
    modalCancel = null;
    const back = modalReturnFocus;
    modalReturnFocus = null;
    if (back?.isConnected && !back.closest?.(".hidden")) back.focus();
    if (cancel) cancel();
}

// Potvrzení akce (API podle konvence web-app-interactions)
function confirmAction(title, message, okLabel, cb, danger) {
    return openModal({
        title,
        message,
        kind: "confirm",
        buttons: [
            { label: "Zrušit", kind: "secondary" },
            { label: okLabel || "Potvrdit", kind: danger ? "danger" : "primary", onClick: cb },
        ],
    });
}

function closeConfirm() {
    closeModal();
}

// Escape zavírá, Tab zůstává uvnitř dialogu, klik na ztmavené pozadí zavírá
document.addEventListener("keydown", (e) => {
    if (!isModalOpen()) return;
    if (e.key === "Escape") {
        e.preventDefault();
        if (modalDismissible) closeModal();
        return;
    }
    if (e.key === "Tab") {
        const focusable = [...document.querySelectorAll("#confirm-overlay button")];
        if (!focusable.length) return;
        const first = focusable[0], last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
        else if (!e.target.closest?.("#confirm-overlay")) { e.preventDefault(); first.focus(); }
    }
}, true);

document.addEventListener("click", (e) => {
    if (e.target.id === "confirm-overlay" && modalDismissible) closeModal();
});

function showGameEndDialog(winnerName) {
    const me = currentGameState?.players?.find(p => p.player_id === playerId);
    const iWon = me && currentGameState?.winner_id === me.player_id;
    openModal({
        kind: "game-end",
        title: iWon ? "Vyhráli jste!" : "Hra skončila",
        message: iWon ? "Všechny vaše figurky jsou v domečku." : `Vyhrál: ${winnerName}`,
        dismissible: false,
        buttons: [
            { label: "Odejít", kind: "secondary", onClick: handleLeaveLobby },
            { label: "Nová hra", kind: "primary", onClick: () => sendMessage({ type: "new_game" }) },
        ],
    });
}

function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
}
