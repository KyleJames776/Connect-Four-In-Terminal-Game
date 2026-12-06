# Sprint 5 Report: Network Impairment Testing, Stateful Reconnection & Final Retrospective

**Author:** Kyle James  
**Course:** CS 457 – Computer Networks  
**Project:** Networked Connect 4 (Client-Server)  
**Date:** December 6, 2026  

---

## Part A: Network Impairment Testing & Stateful Reconnection

### 1. Lab Topology & Test Environment
Testing was conducted in Cisco Modeling Labs (CML) using a 4-node routed topology:

| Node | Role | Interface / IP | Subnet / Configuration |
| :--- | :--- | :--- | :--- |
| **`KJ-R1`** | Cisco IOSv Router | `Gi0/0`: `192.168.10.1/24`<br>`Gi0/1`: `192.168.11.1/24`<br>`Gi0/2`: `192.168.20.1/24` | Authoritative DNS (`server.james.edu` → `192.168.20.100`) & DHCP (`CLIENT1_POOL`, `CLIENT2_POOL`) |
| **`KJ-Server`** | Alpine Linux | `eth0`: `192.168.20.100/24` | Static IP; runs `server.py -p 8080` |
| **`KJ-Client1`** | Alpine Linux | `eth0`: `192.168.10.2/24` (DHCP) | Connects via `server.james.edu` as `Player1` (`X`) |
| **`KJ-Client2`** | Alpine Linux | `eth0`: `192.168.11.2/24` (DHCP) | Connects via `server.james.edu` as `Player2` (`O`) |

### 2. Link Impairment Configuration
CML **Link Conditions** were applied to the server-facing link (`KJ-R1 Gi0/2` ↔ `KJ-Server E0`) so that all client-server traffic experienced degraded WAN-like conditions:

* **Latency:** `150 ms` (one-way, yielding ~300 ms round-trip time)
* **Jitter:** `20 ms`
* **Packet Loss:** `8%`

![CML Link Condition Configuration](images/cml_link_condition.png)

---

### 3. Packet Capture Analysis (`sprint_5_degraded_network.pcap`)
Traffic was captured directly on `Gi0/2` during a live match that included normal gameplay, packet loss recovery, an abrupt mid-game client termination, and a full stateful reconnection.

#### A. Match Initialization & Impaired Gameplay
1. **Lobby & Handshake:** `Player1` (`192.168.10.2`) initiated a TCP 3-way handshake to `192.168.20.100:8080`, sent `{"msg_type": "JOIN", "payload": {"player_id": "Player1"}}`, and received `LOBBY_WAIT`.
2. **Match Start:** `Player2` (`192.168.11.2`) connected and sent `JOIN` (`Player2`). The server assigned roles (`X` and `O`) via `GAME_START` and broadcast the initial empty board (`X: 0, O: 0`, `active_turn: "X"`).
3. **Gameplay Under Impairment:** Five turns were played cleanly across the degraded link (`X` col `2` → `O` col `3` → `X` col `2` → `O` col `4` → `X` col `2`), bringing the move count to `X: 3, O: 2`.
4. **Latency & Packet Loss Recovery:**
   * Ping and TCP delta measurements confirmed an average round-trip time of **~300 ms** (`287–308 ms`) across `Gi0/2`, matching the configured 150 ms one-way latency and 20 ms jitter.
   * Immediately following `Player1`'s second move (`X: 2, O: 1`), the server's `STATE_UPDATE` packet to `Player2` was dropped by the 8% loss condition and visibly **retransmitted by TCP** before `Player2` acknowledged it and submitted col `4`. Because the application runs over TCP, no game state was lost or corrupted during the drop.

![Wireshark TCP Retransmissions](images/wireshark_retransmissions.png)

![Wireshark Round Trip Time Graph](images/wireshark_rtt.png)

#### B. Mid-Game Disconnection & 60-Second Grace Period
* On `Player O`'s turn (with the board at `X: 3, O: 2` and `X` threatening a vertical win in column `2`), `Player1` was abruptly terminated via `Ctrl+C`.
* The capture records `Player1`'s TCP teardown (`FIN`/`ACK`), followed immediately by the server notifying `Player2`:

```json
{"msg_type": "OPPONENT_DISCONNECTED", "message": "Player 'Player1' (Player X) disconnected. Holding game state for 60s..."}
```

* Rather than crashing or forfeiting the match, the server paused the session and started a 60-second grace timer for `Player1`.

#### C. Stateful Reconnection & Resumed Play
* Within the 60-second window, `Player1` re-ran `python3 client.py -i server.james.edu -p 8080 -n Player1`, opening a new TCP connection on a fresh ephemeral port.
* Upon receiving `{"msg_type": "JOIN", "payload": {"player_id": "Player1"}}`, the server matched `Player1` to the held session, canceled the grace timer, and sent a `STATE_RESUME` payload containing the exact pre-disconnect board (`X: 3, O: 2`, `active_turn: "O"`):

```json
{"msg_type": "STATE_RESUME", "role": "X", "board": [[" ", " ", " ", " ", " ", " ", " "], [" ", " ", " ", " ", " ", " ", " "], [" ", " ", " ", " ", " ", " ", " "], [" ", " ", "X", " ", " ", " ", " "], [" ", " ", "X", " ", " ", " ", " "], [" ", " ", "X", "O", "O", " ", " "]], "scores": {"X": 3, "O": 2}, "active_turn": "O", "message": "Welcome back, Player1! Session restored."}
```

* Simultaneously, the server sent `OPPONENT_RECONNECTED` to `Player2`.
* `Player2` then played `{"msg_type": "MOVE", "payload": {"col": "2"}}` to block `Player1`'s three-in-a-row, and both clients received the synchronized `STATE_UPDATE` (`X: 3, O: 3`, `active_turn: "X"`).

![Wireshark STATE_RESUME Stream](images/wireshark_state_resume.png)

![Client Terminals Reconnect](images/terminal_reconnect.png)

---

## Part B: Architectural Choices, Libraries & Final Retrospective

### 1. Architectural Choices
* **Authoritative Client-Server Model:** All board state, turn validation, win/draw detection, and score tracking live exclusively on `KJ-Server`. Clients act as thin interfaces that submit `MOVE` intents and render `STATE_UPDATE` / `STATE_RESUME` broadcasts, preventing client-side desynchronization or cheating.
* **TCP over UDP:** Connect 4 is a turn-based game where state integrity and ordered delivery matter far more than shaving milliseconds off latency. Using TCP allowed the transport layer to automatically handle retransmissions and ordering under the 8% packet loss condition without requiring custom ACK/retry logic in application code.
* **Structured JSON Protocol:** All messages use explicit `msg_type` fields (`JOIN`, `LOBBY_WAIT`, `GAME_START`, `MOVE`, `STATE_UPDATE`, `OPPONENT_DISCONNECTED`, `OPPONENT_RECONNECTED`, `STATE_RESUME`). This made packet inspection in Wireshark straightforward and simplified extending the protocol for Sprint 5 reconnection.
* **Identity-Based Session Recovery:** Decoupling a player's game slot (`player_id` + role `X`/`O`) from their underlying TCP socket object allowed a reconnecting client on a brand-new ephemeral port to seamlessly reattach to an in-progress match.

### 2. Libraries & Tooling Summary

| Component | Category | Purpose in Project |
| :--- | :--- | :--- |
| **`socket`** | Python Stdlib | Low-level TCP IPv4 socket creation, binding, and stream I/O |
| **`threading`** | Python Stdlib | Concurrent handling of client connections and the 60-second disconnect grace timer |
| **`json`** | Python Stdlib | Serialization and deserialization of structured protocol messages |
| **`argparse`** | Python Stdlib | CLI flag parsing (`-i` host/DNS, `-p` port, `-n` player ID) |
| **Cisco Modeling Labs (CML)** | Network Emulation | 4-node routed topology (`KJ-R1` IOSv + 3 Alpine Linux nodes) and `Gi0/2` link impairments |
| **Wireshark** | Packet Analysis | Inspecting TCP handshakes, retransmissions, RTT, and JSON application payloads |

### 3. Project Retrospective
* **What Went Well:** Implementing the authoritative server architecture early paid off in Sprint 5—adding `STATE_RESUME` and the 60-second grace period required no changes to the core Connect 4 board logic. Testing under 150 ms latency and 8% packet loss confirmed that the protocol remained responsive and consistent without freezing or desyncing.
* **Challenges Overcome:** Configuring the CML lab environment under active link impairments highlighted how sensitive real-world tooling is to packet loss—external DNS queries timed out on `KJ-Server` until the impairment was temporarily bypassed and local `/etc/hosts` mapping was used to install Python 3. Recovering from router resets also reinforced the importance of saving running configs (`write memory`) and verifying interface states (`show ip int br`) before running captures.
* **Future Improvements:** Adding an explicit application-level heartbeat (`PING`/`PONG`) would detect silent half-open TCP drops (such as a pulled cable where no `FIN`/`RST` is sent) much faster than waiting for OS TCP keepalive timeouts. Supporting multiple concurrent game lobbies on the same server instance would also make the architecture production-ready.
