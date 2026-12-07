# Sprint 5 Report: Network Impairment Testing, Stateful Reconnection & Final Retrospective

**By:** Kyle James  
**Course:** CS 457 – Computer Networks  
**Project:** Networked Connect 4 (Client-Server)  
**Date:** December 6, 2026  

---

## Part A: Network Impairment Testing & Stateful Reconnection

### 1. Lab Topology & Test Environment
I ran all of my Sprint 5 testing in Cisco Modeling Labs (CML) on a 4-node routed topology:

| Node | Role | Interface / IP | Subnet / Configuration |
| :--- | :--- | :--- | :--- |
| **`KJ-R1`** | Cisco IOSv Router | `Gi0/0`: `192.168.10.1/24`<br>`Gi0/1`: `192.168.11.1/24`<br>`Gi0/2`: `192.168.20.1/24` | Authoritative DNS (`server.james.edu` → `192.168.20.100`) & DHCP (`CLIENT1_POOL`, `CLIENT2_POOL`) |
| **`KJ-Server`** | Alpine Linux | `eth0`: `192.168.20.100/24` | Static IP; runs `server.py -p 8080` |
| **`KJ-Client1`** | Alpine Linux | `eth0`: `192.168.10.2/24` (DHCP) | Connects via `server.james.edu` as `Player1` (`X`) |
| **`KJ-Client2`** | Alpine Linux | `eth0`: `192.168.11.2/24` (DHCP) | Connects via `server.james.edu` as `Player2` (`O`) |

### 2. Link Impairment Configuration
To simulate a rough WAN connection, I enabled CML **Link Conditions** on the server-facing link (`KJ-R1 Gi0/2` ↔ `KJ-Server E0`) so every packet going to or from the server took the hit:

- **Latency:** `150 ms` (one-way, which comes out to ~300 ms round-trip)
- **Jitter:** `20 ms`
- **Packet Loss:** `8%`

![CML Link Condition Configuration](images/cml_link_condition.png)

---

### 3. Packet Capture Analysis (`sprint_5_degraded_network.pcap`)
I captured traffic directly on `Gi0/2` during a live match that covered normal turns, packet loss recovery, a sudden mid-game disconnect, and a full reconnect.

#### A. Match Initialization & Impaired Gameplay
1. **Lobby & Handshake:** `Player1` (`192.168.10.2`) completed a TCP 3-way handshake with `192.168.20.100:8080`, sent `{"msg_type": "JOIN", "payload": {"player_id": "Player1"}}`, and got back `LOBBY_WAIT`.
2. **Match Start:** `Player2` (`192.168.11.2`) connected and sent its `JOIN`. The server assigned roles (`X` and `O`) with `GAME_START` and pushed out the empty starting board (`X: 0, O: 0`, `active_turn: "X"`).
3. **Gameplay Under Impairment:** I played five turns across the degraded link (`X` col `2` → `O` col `3` → `X` col `2` → `O` col `4` → `X` col `2`), bringing the move count to `X: 3, O: 2`.
4. **Latency & Packet Loss Recovery:**
   - Ping and TCP delta times averaged right around **300 ms** (`287–308 ms`) across `Gi0/2`, lining up with the 150 ms one-way latency and 20 ms jitter.
   - Right after `Player1`'s second move (`X: 2, O: 1`), the 8% loss dropped the server's `STATE_UPDATE` headed to `Player2`. In Wireshark, you can clearly see TCP **retransmitting** that segment before `Player2` ACKed it and played col `4`. Because the game runs over TCP, the board never desynced or lost a move.

![Wireshark TCP Retransmissions](images/wireshark_retransmissions.png)

![Wireshark Round Trip Time Graph](images/wireshark_rtt.png)

#### B. Mid-Game Disconnection & 60-Second Grace Period
- On `Player O`'s turn (board at `X: 3, O: 2`, with `X` one piece away from winning in column `2`), I killed `Player1` mid-game using `Ctrl+C`.
- The capture shows `Player1`'s TCP teardown (`FIN`/`ACK`), and the server immediately lets `Player2` know what happened:

```json
{"msg_type": "OPPONENT_DISCONNECTED", "message": "Player 'Player1' (Player X) disconnected. Holding game state for 60s..."}
```

- Instead of crashing or ending the match, the server kept the board in memory and kicked off a 60-second grace timer for `Player1`.

#### C. Stateful Reconnection & Resumed Play
- Inside that 60-second window, I restarted `Player1` with `python3 client.py -i server.james.edu -p 8080 -n Player1`, which opened a brand-new TCP connection on a new ephemeral port.
- Once the server saw `{"msg_type": "JOIN", "payload": {"player_id": "Player1"}}`, it matched `Player1` to the paused session, canceled the timer, and sent a `STATE_RESUME` packet with the exact pre-disconnect board (`X: 3, O: 2`, `active_turn: "O"`):

```json
{"msg_type": "STATE_RESUME", "role": "X", "board": [[" ", " ", " ", " ", " ", " ", " "], [" ", " ", " ", " ", " ", " ", " "], [" ", " ", " ", " ", " ", " ", " "], [" ", " ", "X", " ", " ", " ", " "], [" ", " ", "X", " ", " ", " ", " "], [" ", " ", "X", "O", "O", " ", " "]], "scores": {"X": 3, "O": 2}, "active_turn": "O", "message": "Welcome back, Player1! Session restored."}
```

- At the same time, the server sent `OPPONENT_RECONNECTED` to `Player2`.
- From there, `Player2` played `{"msg_type": "MOVE", "payload": {"col": "2"}}` to block `Player1`'s three-in-a-row, and both clients got the updated `STATE_UPDATE` (`X: 3, O: 3`, `active_turn: "X"`).

![Wireshark STATE_RESUME Stream](images/wireshark_state_resume.png)

![Client Terminals Reconnect](images/terminal_reconnect.png)

---

## Part B: Architectural Choices, Libraries & Final Retrospective

### 1. Architectural Choices
- **Authoritative Client-Server Model:** All of the actual game logic,board state, turn checks, win/draw detection, and move counts,lives on `KJ-Server`. The clients just send `MOVE` requests and draw whatever `STATE_UPDATE` or `STATE_RESUME` the server sends back, which keeps both screens in sync and prevents client-side tampering.
- **TCP over UDP:** Since Connect 4 is turn-based, reliable and ordered delivery matters way more than shaving off a few milliseconds. Running over TCP let the OS handle retransmissions and ordering automatically under 8% packet loss instead of me having to reinvent ACKs and retries in Python.
- **Structured JSON Protocol:** Every packet uses a clear `msg_type` (`JOIN`, `LOBBY_WAIT`, `GAME_START`, `MOVE`, `STATE_UPDATE`, `OPPONENT_DISCONNECTED`, `OPPONENT_RECONNECTED`, `STATE_RESUME`). Keeping it plain-text JSON made debugging in Wireshark much easier and made adding the Sprint 5 reconnect messages straightforward.
- **Identity-Based Session Recovery:** By tying a player's game slot (`player_id` and role `X`/`O`) to their name instead of their raw socket object, a reconnecting client on a new port can drop right back into an active game.

### 2. Libraries & Tooling Summary

| Component | Category | Purpose in Project |
| :--- | :--- | :--- |
| **`socket`** | Python Stdlib | TCP IPv4 socket setup, binding, and sending/receiving data |
| **`threading`** | Python Stdlib | Handling multiple client connections and running the 60-second grace timer |
| **`json`** | Python Stdlib | Encoding and decoding our custom protocol messages |
| **`argparse`** | Python Stdlib | Parsing CLI flags (`-i` host/DNS, `-p` port, `-n` player ID) |
| **Cisco Modeling Labs (CML)** | Network Emulation | 4-node routed lab (`KJ-R1` IOSv + 3 Alpine Linux nodes) and `Gi0/2` link impairments |
| **Wireshark** | Packet Analysis | Checking TCP handshakes, retransmissions, RTT, and JSON payloads |

### 3. Project Retrospective
- **What Went Well:** Building the authoritative server early on really paid off in Sprint 5. Adding `STATE_RESUME` and the 60-second grace period didn't require touching the core Connect 4 board logic at all. Even with 150 ms latency and 8% packet loss turned on, the game stayed playable and never froze or desynced.
- **Challenges Overcome:** Working inside CML with link impairments turned on showed how fast normal tools break under packet loss, the external DNS lookups kept timing out on `KJ-Server` until I temporarily turned off the impairment and used `/etc/hosts` to get Python 3 installed. Dealing with router resets also taught me to always save my running config (`write memory`) and double-check `show ip int br` before starting a capture.
- **Future Improvements:** If I kept building on this, I'd add an application-level heartbeat (`PING`/`PONG`) so the server can catch silent drops (like an unplugged cable where no `FIN`/`RST` ever arrives) without waiting on OS TCP keepalives. Supporting multiple concurrent matches on the same server would also be a good next step.
