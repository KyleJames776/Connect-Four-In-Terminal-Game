import socket
import threading
import argparse
import json
import struct
import sys

GRACE_PERIOD_SECONDS = 60

# --- Framing Utilities ---
def send_msg(sock, msg_dict):
    """Packs a JSON dict with a 4-byte Big-Endian length prefix (!I)."""
    if sock is None:
        return
    try:
        payload = json.dumps(msg_dict).encode('utf-8')
        header = struct.pack('!I', len(payload))
        sock.sendall(header + payload)
    except (ConnectionResetError, BrokenPipeError, OSError) as e:
        print(f"[ERROR] Failed to send message: {e}")

def recv_exact(sock, n):
    """Reads exactly n bytes from the socket. Returns None on EOF."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)

def recv_msg(sock):
    """Unpacks the 4-byte length prefix and reads the JSON payload."""
    header = recv_exact(sock, 4)
    if not header:
        return None
    payload_len = struct.unpack('!I', header)[0]
    payload = recv_exact(sock, payload_len)
    if not payload:
        return None
    return json.loads(payload.decode('utf-8'))


# --- Shared Game State ---
game_lock = threading.Lock()
board = [[" " for _ in range(7)] for _ in range(6)]
scores = {"X": 0, "O": 0}
active_turn = "X"
game_started = False
game_over = False

# Maps player_id -> {"sock": socket, "role": "X"/"O", "status": "CONNECTED"/"TEMPORARILY_DISCONNECTED", "addr": addr}
players = {}

def apply_gravity(col, role):
    """Drops the piece to the lowest available row. Returns True if successful."""
    for row in range(5, -1, -1):
        if board[row][col] == " ":
            board[row][col] = role
            return True
    return False

def check_win(piece):
    """Checks the board for a 4-in-a-row alignment."""
    for c in range(4):
        for r in range(6):
            if board[r][c] == piece and board[r][c+1] == piece and board[r][c+2] == piece and board[r][c+3] == piece:
                return True
    for c in range(7):
        for r in range(3):
            if board[r][c] == piece and board[r+1][c] == piece and board[r+2][c] == piece and board[r+3][c] == piece:
                return True
    for c in range(4):
        for r in range(3):
            if board[r][c] == piece and board[r+1][c+1] == piece and board[r+2][c+2] == piece and board[r+3][c+3] == piece:
                return True
    for c in range(4):
        for r in range(3, 6):
            if board[r][c] == piece and board[r-1][c+1] == piece and board[r-2][c+2] == piece and board[r-3][c+3] == piece:
                return True
    return False

def broadcast(msg, exclude_id=None):
    """Sends a message to all currently connected players."""
    for pid, pdata in players.items():
        if pid != exclude_id and pdata["status"] == "CONNECTED" and pdata["sock"]:
            send_msg(pdata["sock"], msg)

def check_grace_timeout(player_id):
    """Forfeits the match if the disconnected player did not return within the grace period."""
    global game_over
    with game_lock:
        if game_over:
            return
        pdata = players.get(player_id)
        if pdata and pdata["status"] == "TEMPORARILY_DISCONNECTED":
            print(f"[TIMEOUT] Grace period expired for {player_id} (Player {pdata['role']}). Ending match.")
            game_over = True
            winner = "O" if pdata["role"] == "X" else "X"
            broadcast({
                "msg_type": "GAME_OVER",
                "result": "FORFEIT (Grace period expired)",
                "winner": winner
            })

def handle_client(client_sock, addr):
    global active_turn, game_started, game_over
    player_id = None
    role = None

    
    try:
        join_msg = recv_msg(client_sock)
        if not join_msg or join_msg.get("msg_type") != "JOIN":
            client_sock.close()
            return
        player_id = join_msg["payload"]["player_id"]
    except (ConnectionResetError, BrokenPipeError, KeyError, OSError):
        client_sock.close()
        return

    with game_lock:
        if game_over:
            send_msg(client_sock, {"msg_type": "ERROR", "message": "Game has already ended."})
            client_sock.close()
            return

       
        if player_id in players:
            if players[player_id]["status"] == "TEMPORARILY_DISCONNECTED":
                players[player_id]["sock"] = client_sock
                players[player_id]["status"] = "CONNECTED"
                players[player_id]["addr"] = addr
                role = players[player_id]["role"]
                print(f"[RECONNECT] Player '{player_id}' (Player {role}) reconnected from {addr}! Resuming state.")

                send_msg(client_sock, {
                    "msg_type": "STATE_RESUME",
                    "role": role,
                    "board": board,
                    "scores": scores,
                    "active_turn": active_turn,
                    "message": f"Welcome back, {player_id}! Session restored."
                })
                broadcast({
                    "msg_type": "OPPONENT_RECONNECTED",
                    "message": f"Player '{player_id}' (Player {role}) has reconnected. Match resuming!"
                }, exclude_id=player_id)
            else:
                send_msg(client_sock, {"msg_type": "ERROR", "message": f"Player ID '{player_id}' is already connected."})
                client_sock.close()
                return

        elif len(players) < 2:
            role = "X" if len(players) == 0 else "O"
            players[player_id] = {
                "sock": client_sock,
                "role": role,
                "status": "CONNECTED",
                "addr": addr
            }
            print(f"[*] Player '{player_id}' assigned Role {role} from {addr}")

            if len(players) == 1:
                send_msg(client_sock, {"msg_type": "LOBBY_WAIT", "message": "Waiting for Player 2 to join..."})
            elif len(players) == 2:
                game_started = True
                for pid, pdata in players.items():
                    send_msg(pdata["sock"], {
                        "msg_type": "GAME_START",
                        "role": pdata["role"],
                        "starting_turn": active_turn
                    })
                broadcast({
                    "msg_type": "STATE_UPDATE",
                    "board": board,
                    "scores": scores,
                    "active_turn": active_turn
                })
        else:
            send_msg(client_sock, {"msg_type": "ERROR", "message": "Game room is full."})
            client_sock.close()
            return


    while True:
        try:
            msg = recv_msg(client_sock)
            if not msg:
                break  # Clean EOF

            if msg.get("msg_type") == "MOVE":
                with game_lock:
                    if game_over:
                        break
                    if active_turn != role:
                        send_msg(client_sock, {"msg_type": "ERROR", "message": "Not your turn!"})
                        continue

                    try:
                        col = int(msg["payload"]["col"])
                    except (ValueError, KeyError):
                        send_msg(client_sock, {"msg_type": "ERROR", "message": "Invalid column format."})
                        continue

                    if col < 0 or col > 6:
                        send_msg(client_sock, {"msg_type": "ERROR", "message": "Column must be 0-6."})
                        continue

                    if not apply_gravity(col, role):
                        send_msg(client_sock, {"msg_type": "ERROR", "message": "Column is full."})
                        continue

                    scores[role] += 1  # Track pieces played / move score

                    if check_win(role):
                        game_over = True
                        broadcast({
                            "msg_type": "STATE_UPDATE",
                            "board": board,
                            "scores": scores,
                            "active_turn": None
                        })
                        broadcast({"msg_type": "GAME_OVER", "result": "WIN", "winner": role})
                        break

                    active_turn = "O" if role == "X" else "X"
                    broadcast({
                        "msg_type": "STATE_UPDATE",
                        "board": board,
                        "scores": scores,
                        "active_turn": active_turn
                    })

        except (ConnectionResetError, BrokenPipeError, OSError):
            break


    with game_lock:
        if not game_over and player_id in players and players[player_id]["sock"] == client_sock:
            players[player_id]["status"] = "TEMPORARILY_DISCONNECTED"
            players[player_id]["sock"] = None
            print(f"[!] Player '{player_id}' (Player {role}) disconnected abruptly.")
            print(f"[*] Preserving game state in memory for {GRACE_PERIOD_SECONDS}s grace period...")

            broadcast({
                "msg_type": "OPPONENT_DISCONNECTED",
                "message": f"Player '{player_id}' (Player {role}) disconnected. Holding game state for {GRACE_PERIOD_SECONDS}s..."
            }, exclude_id=player_id)

            timer = threading.Timer(GRACE_PERIOD_SECONDS, check_grace_timeout, args=(player_id,))
            timer.daemon = True
            timer.start()

    client_sock.close()


def main():
    parser = argparse.ArgumentParser(description="Connect 4 Game Server (Stateful)")
    parser.add_argument('-p', type=int, required=True, help="Listening port")
    args = parser.parse_args()

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('0.0.0.0', args.p))
    server.listen(5)
    print(f"[*] Server listening on 0.0.0.0:{args.p}")

    try:
        while True:
            client_sock, addr = server.accept()
            threading.Thread(target=handle_client, args=(client_sock, addr), daemon=True).start()
    except KeyboardInterrupt:
        print("\n[*] Shutting down server.")
        sys.exit(0)

if __name__ == "__main__":
    main()
