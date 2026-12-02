# PvP server benchmark

## Performance update

The shared worker now skips overdue bot decisions after a stall. Ability, projectile, and map events still run on the match clock. Shared bot route searches have a smaller per-search node budget and reuse unaffected walking edges when cover changes. Routine checkpoints can commit two rooms together and retry each room separately if the batch fails. Ranked settlement uses a reward catalog warmed during worker startup.

| Workload | Baseline updates/s per room | Updated updates/s per room | Baseline p95 interval | Updated p95 interval |
|---|---:|---:|---:|---:|
| One casual room with eight bots | 48.8 | 49.5 | 24.5 ms | 23.8 ms |
| Four casual rooms | 39.4 | 43.7 | 50.9 ms | 38.5 ms |
| Eight casual rooms | 1.8 | 13.3 | 1,579 ms | 246 ms |
| One all-human room | 49.5 | 50.0 | 23.6 ms | 23.5 ms |

The eight-room workload remains above the 20 ms interval target. The forced ranked settlement sample fell from 253 ms to 18 ms and persisted one result per human in both runs. The worker still owns each room's simulation and checkpoints.

The 66-case map sweep covered 82,566 ticks again. Ticks over 20 ms fell from 886 to 350, and the highest observed tick fell from 198 ms to 128 ms.

All 48 Elite v2 balance replays also completed their benchmark windows. With the updated path search, Medusa's mean team damage share rose from 17.7% under balance version 1 to 21.2% under version 2. The median kill gap fell from 3.5 to 2.5. These runs ended at the 55-second cutoff.

At 550 synthetic profiles, the first lobby page occupied 34,184 JSON bytes within the 60,000-byte limit. The wire benchmark fetched all profiles in two pages. Clients can send the `online_next` account ID as `after` on an `online` request. Native name-based invitations resolve across all connected profiles.

## Baseline

One active room generally stayed near the 50 Hz target on an Apple M1 Pro. Four active rooms showed sustained late updates, and eight bot-heavy rooms overloaded the shared battle worker in two runs. The native TCP ping handler stayed responsive in the separate socket benchmark. The lobby also hit a reply-size limit at 550 synthetic profiles.

All runs used an isolated SQLite copy. The machine ran Python 3.12 on arm64 with the Python battle backend. The bundled C++ backend requires x64 Python. The workloads use short combat windows and synthetic clients, so the results describe the tested maps, rosters, and machine.

## Shared worker under load

Scripted clients sent movement and cast requests, drained per-player battle output, and encoded native frames. Each measurement ran for about 20 seconds after the intro. The two-human casual rooms used eight level-six Elite v2 bots. The one-, four-, and eight-room scenarios shared the same first maps and seeded rosters. The ranked room used the production policy selected for fresh accounts.

| Scenario | Clients | Updates/s per room | Tick interval p95 | Tick interval p99 | Intervals over 40 ms | Input queue p95 | Checkpoint p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 casual room, 8 bots | 2 | 48.8 | 24.5 ms | 32.9 ms | 0.3% | 20.3 ms | 22.4 ms |
| 1 all-human room | 10 | 49.5 | 23.6 ms | 24.9 ms | 0.2% | 17.7 ms | 11.5 ms |
| 1 ranked room, 8 bots | 2 | 49.3 | 24.1 ms | 28.4 ms | 0.3% | 19.7 ms | 13.8 ms |
| 4 casual rooms | 8 | 39.4 | 50.9 ms | 89.2 ms | 10.7% | 43.2 ms | 32.0 ms |
| 8 casual rooms | 16 | 1.8 | 1,579 ms | 1,635 ms | 100% | 1,592 ms | 48.4 ms |

Input queue time covers submission through dequeue inside the shared worker. The input queue rejected zero submissions. Its eight-room producer also fell behind when requesting aim samples from the worker, so it offered fewer commands than the intended cadence. The other eight-room run recorded a 1,868 ms p95 update interval with a different seeded set of rosters.

Per-recipient packet presentation was comparatively cheap. Its p95 ranged from 0.14 to 1.22 ms per room fanout in these cases. Native framing after mailbox drain was below 0.08 ms at p95 in every case.

The ranked fixture disconnected and re-entered one account in 12.8 ms through the service and generated a 9,145-byte snapshot. For one forced finish, the ranked settlement and checkpoint took 253 ms and persisted both history rows. That timing is one sample.

At baseline, a slow worker could advance the arena by enough wall time to replay several overdue bot decisions in the same tick. Routine checkpoint writes also ran one room at a time. [Shared worker](../bangbangclient/server/multiplayer_battle.py) · [Arena events](../bangbangclient/server/battle_runtime.py)

## All supported PvP maps

The map sweep used one seeded level-six 5v5 roster per map and retained that roster across Legacy, Elite v1, and Elite v2. Each case simulated 25 seconds in 20 ms steps. Arena tick timings include battle packet construction. Socket writes, per-recipient presentation, and database checkpoints are measured separately above.

| Policy | Frames | Frames over 20 ms | Share |
|---|---:|---:|---:|
| Legacy | 27,522 | 290 | 1.05% |
| Elite v1 | 27,522 | 300 | 1.09% |
| Elite v2 | 27,522 | 296 | 1.08% |

The table shows p99 arena tick time in milliseconds for all 22 shared PvP maps.

| Map ID | Mode | Legacy | Elite v1 | Elite v2 |
|---:|---|---:|---:|---:|
| 70 | `escort_bomb` | 19.53 | 21.61 | 16.40 |
| 30 | `death_mine` | 7.68 | 15.16 | 18.44 |
| 40 | `death_city` | 10.52 | 18.27 | 14.77 |
| 7 | `occupy_desert` | 23.75 | 21.75 | 22.81 |
| 9 | `occupy_tomb` | 11.54 | 18.63 | 18.66 |
| 10 | `occupy_freight` | 27.02 | 21.14 | 33.69 |
| 12 | `base_mineral` | 30.95 | 18.98 | 29.23 |
| 14 | `base_ruins` | 22.67 | 23.35 | 24.13 |
| 37 | `occupy_military` | 6.28 | 8.91 | 10.07 |
| 50 | `base_town` | 30.49 | 30.26 | 36.00 |
| 169 | `base_polar` | 32.70 | 27.95 | 29.80 |
| 170 | `occupy_quicksand` | 24.70 | 17.34 | 18.02 |
| 1 | `pk_maya` | 17.96 | 19.85 | 34.16 |
| 4 | `pk_snow` | 21.41 | 19.65 | 16.57 |
| 17 | `pk_fastfood` | 24.94 | 21.52 | 17.39 |
| 18 | `pk_totem` | 13.67 | 10.03 | 12.66 |
| 19 | `pk_robo` | 8.57 | 9.47 | 11.51 |
| 20 | `pk_cow` | 18.78 | 22.85 | 21.32 |
| 21 | `pk_lightning` | 33.73 | 17.25 | 14.71 |
| 34 | `pk_polar` | 41.30 | 39.42 | 40.18 |
| 35 | `pk_fortress` | 10.29 | 39.13 | 15.80 |
| 36 | `pk_mine` | 34.89 | 23.12 | 20.69 |

The worst measured tick took 198.4 ms on PK Fortress with Elite v1. Profiling the same simulated frame attributed 79% of profiled time to bot walking, including fallback path searches and collision checks. On PK Lightning, bot walking accounted for 99% of the profiled time in its 174.7 ms spike. A third peak on PK Maya did not recur at a comparable cost during profiling. [Bot walking](../bangbangclient/server/bot_ai.py) · [Navigation](../bangbangclient/server/bot_pro_navigation.py)

## Native TCP, lobby, and matchmaking

An independently launched server accepted all 2,430 native heartbeat requests over loopback. The p95 round trip was 0.17 ms at one connection, 1.88 ms at 16, and 7.27 ms at 64. HTTP health p95 was 1.65 ms across 40 requests. These requests measure basic transport and dispatch.

Two authenticated native clients created and joined a real shared room, readied, locked tank selection, received the same scene, entered it, and received both battle snapshots. Selection through both start packets took 113 ms. Both entry snapshots arrived in 14 ms. Once inside, p95 time to receive both clients' heartbeat replies was 3.55 ms over 20 samples.

| Synthetic lobby population | Snapshot and JSON p95 | Snapshot bytes | Ranked pairs claimed | Claim time | Native snapshot encodes |
|---:|---:|---:|---:|---:|---|
| 10 | 0.07 ms | 1,284 | 5 | 0.11 ms | Yes |
| 100 | 0.15 ms | 11,366 | 50 | 0.91 ms | Yes |
| 500 | 0.80 ms | 56,966 | 250 | 3.43 ms | Yes |
| 550 | 0.87 ms | 62,666 | 275 | 3.90 ms | No |

The lobby serializes the full online list and the native Rooms v1 encoder rejects replies above 60,000 JSON bytes. Display name and account ID lengths affect when the cap is reached. [Room snapshot and encoder](../bangbangclient/server/multiplayer_rooms.py)

## Tank balance with Elite v2

The earlier Legacy duels provided a controlled solo comparison. This follow-up replayed two seeded level-six rosters on each of six live maps, with both camp assignments and both balance versions. The 48 runs covered PK Snow, Desert Capture, Mineral Base, Cow, Death Mine, and Escort. Each ran for up to 55 simulated seconds. Only one match finished within that window. The comparison uses early combat measures.

| Tank | Appearances per version | Version 1 team damage share | Version 2 team damage share |
|---|---:|---:|---:|
| Medusa | 6 | 18.6% | 24.0% |
| Ghost Rider | 6 | 19.8% | 15.8% |
| Hulk | 4 | 14.4% | 16.7% |
| Dracula | 2 | 21.8% | 16.7% |

The median gap in credited tank kills dropped from 2.5 to 1.5 across the matched windows. Hulk's team damage share rose in this small sample despite his lower solo duel score. Damage share captures one part of a tank's contribution and varies with teammates and objectives. [Earlier balance benchmark](tank-balance-benchmark.md)

## Reproduce

From the workspace root, run each workload separately for comparable timing. The service and native runs measure loopback or in-process clients. Remote network latency, Godot rendering, and standalone PvE workloads are outside the scope.

```sh
python3 tool/benchmark_multiplayer.py maps --output /tmp/pvp-maps.json
python3 tool/benchmark_multiplayer.py service --seconds 20 --output /tmp/pvp-service.json
python3 tool/benchmark_multiplayer.py lobby --output /tmp/pvp-lobby.json
python3 tool/benchmark_multiplayer.py network --output /tmp/pvp-network.json
python3 tool/benchmark_multiplayer.py elite-balance --seconds 55 --output /tmp/pvp-elite-balance.json
```

The benchmark harness compiled and all 73 backend tests passed.
