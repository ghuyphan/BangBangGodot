# Tank balance benchmark

[Current PvP rules](#current-pvp-rules) · [Second PvP balance pass](#second-pvp-balance-pass) · [First PvP balance pass](#pvp-balance-follow-up) · [Navigation performance follow-up](#navigation-performance-follow-up)

## 1v1 balance

All 91 playable tanks ran against all 90 opponents twice at tank levels 1 and 6. The run completed **16,380 duels** without an exception. Each tank has **180 results per level**. The score is wins plus half of draws, divided by the number of duels.

| Tank | Level 1 score | Level 6 score | Combined |
|---|---:|---:|---:|
| Ghost Rider | 94.4% | 92.8% | 93.6% |
| Triệu Vân | 93.3% | 93.3% | 93.3% |
| Hulk | 90.6% | 89.4% | 90.0% |
| Pegasus | 89.4% | 90.6% | 90.0% |
| Dracula | 90.0% | 90.0% | 90.0% |
| Transformer | 18.3% | 15.0% | 16.7% |
| Na Tra | 17.5% | 13.9% | 15.7% |
| Star Lord | 10.6% | 18.1% | 14.3% |
| Hỏa Thần | 7.8% | 8.1% | 7.9% |
| Medusa | 1.7% | 2.2% | 1.9% |

Ghost Rider won 337 of 360 bouts, including 323 KOs. Triệu Vân won 336 with 244 KOs. Medusa had seven wins across both levels, six by KO. Groot gained the most from level 1 to level 6 (+8.6 percentage points). Gilgamesh had the largest drop (−7.8 points).

| Level | Duels | Single KO | Median time to KO | HP decision | Draws |
|---|---:|---:|---:|---:|---:|
| 1 | 8,190 | 7,235 | 13.00 s | 938 | 17 |
| 6 | 8,190 | 7,261 | 13.06 s | 905 | 24 |

The same tank won both side assignments in 6,429 of 8,190 level-and-matchup pairs (78.5%). The first spawn won 49.1% of bouts with a winner. A 96-duel replay matched the original results exactly.

The rankings reflect solo Legacy bot play. Ally-dependent skills such as Baymax's rescue and link have limited value in a duel. The rankings give a baseline for this particular combat setup. [Baymax targeting rules](../bangbangclient/server/baymax_actions.py#L251)

## 5v5 stress test

All 30 rooms ran without exceptions or tank HP invariant violations. Across **132,807 arena ticks** and **44 minutes 16 seconds** of simulated play, the median tick took **0.91 ms**, p95 took **9.27 ms**, and p99 took **24.32 ms**. **1,899 ticks (1.43%)** exceeded the 20 ms simulation budget. The largest single tick took **275.41 ms**.

| Map | Rooms | Arena ticks | Ticks over 20 ms | Peak tick |
|---|---:|---:|---:|---:|
| PK Snow (4) | 10 | 45,010 | 900 (2.00%) | 240.60 ms |
| Desert Capture (7) | 10 | 45,010 | 891 (1.98%) | 275.41 ms |
| Death Mine (30) | 10 | 42,787 | 108 (0.25%) | 179.18 ms |

Legacy rooms exceeded the budget on 1.10% of frames, compared with 1.75% in Elite v2 rooms. The two policies used different rosters. Across all rooms, the server generated 417,530 packets and processed 604 tank deaths. The largest observed room had 107 registered actors, including map objects and summons. The largest scheduled-event queue held 359 entries.

The timing run used Python 3.12 on an arm64 Mac. The bundled C++ backend requires x64 Python, so this run exercised the Python fallback. It measured one arena at a time.

Replays of the three worst frames spent 86–95% of profiled tick time in bot walking and pathfinding. The worst frame occurred 14.50 simulated seconds into stress case 20. Its Elite v2 route search performed about 10,800 movement checks in one tick. [Bot movement](../bangbangclient/server/bot_ai.py#L336) · [Elite route search](../bangbangclient/server/bot_pro_navigation.py#L80)

## Scripted input and regression checks

The 182 mirror cases sent **54,600 cast inputs** and got 7,585 nonempty responses with zero exceptions. All 25 backend tests passed, and all server, test, and benchmark Python files compiled.

## Reproduce

Run from the workspace root. The harness takes a read-only SQLite snapshot into a temporary directory, then runs the server simulation in process. Use `--baseline-balance` to select the original tank stats. The commands use whichever version of the navigator is installed in the checkout.

```sh
python3 tool/benchmark_tanks.py duels --baseline-balance --workers 6 --output /tmp/bb-duels.json.gz
python3 tool/benchmark_tanks.py stress --baseline-balance --output /tmp/bb-stress.json
python3 tool/benchmark_tanks.py inputs --baseline-balance --output /tmp/bb-inputs.json
python3 tool/run_check.py -- python3 -m unittest discover -s bangbangclient/tests -p 'test_*.py'
```

All three modes default to seed `8421`. Pass `--case N` to replay the Nth case from the full run with the same arguments.

- **Duels.** Every pair faced off twice per level, swapping sides and retaining the pair seed. Both tanks used Legacy AI on test map 101. Each result went to the first KO or, at 35 simulated seconds, the tank with more remaining HP as a share of max HP. A difference of one percentage point or less and simultaneous KOs counted as draws.
- **Team stress.** Each roster ran up to 90 simulated seconds at the server's 20 ms cadence. All 91 tanks appeared on each map. Each map had five Legacy rooms and five Elite v2 rooms, timed one at a time after preparing navigation. Frame times measure `BattleArena.tick()` including combat packet construction. The server's socket, persistence, and Godot rendering costs are outside this measurement.
- **Scripted input.** Each tank played its mirror at both levels for 30 simulated seconds. The harness sent seeded native C503 casts for slots 0, 1, 2, and 10. The pass criterion was exception-free execution. Range, targeting, passive-only slots, and cooldowns limit which inputs produce a response.
- **Loadouts.** All benchmark tanks used base stats at the specified level with zero strengthening and no crystals, guild loadouts, or boosters.

## All 91 tank results

| # | Tank | ID | Level 1 W–L–D | L1 score | Level 6 W–L–D | L6 score | L6 − L1 |
|--:|---|---:|---:|---:|---:|---:|---:|
| 1 | Ghost Rider | 10000038 | 170–10–0 | 94.4% | 167–13–0 | 92.8% | -1.7 pp |
| 2 | Triệu Vân | 10000067 | 168–12–0 | 93.3% | 168–12–0 | 93.3% | +0.0 pp |
| 3 | Hulk | 10000034 | 162–16–2 | 90.6% | 160–18–2 | 89.4% | -1.1 pp |
| 4 | Pegasus | 10000035 | 161–19–0 | 89.4% | 163–17–0 | 90.6% | +1.1 pp |
| 5 | Dracula | 10000057 | 162–18–0 | 90.0% | 162–18–0 | 90.0% | +0.0 pp |
| 6 | Mikasa | 10000078 | 159–21–0 | 88.3% | 162–18–0 | 90.0% | +1.7 pp |
| 7 | Ông già Noel | 10000054 | 156–24–0 | 86.7% | 157–23–0 | 87.2% | +0.6 pp |
| 8 | Sasuke | 10000093 | 155–24–1 | 86.4% | 154–25–1 | 85.8% | -0.6 pp |
| 9 | Night Wing | 10000114 | 149–31–0 | 82.8% | 157–23–0 | 87.2% | +4.4 pp |
| 10 | Lữ Bố | 10000075 | 143–37–0 | 79.4% | 141–39–0 | 78.3% | -1.1 pp |
| 11 | Tào Tháo | 10000091 | 141–39–0 | 78.3% | 139–39–2 | 77.8% | -0.6 pp |
| 12 | Ngộ Không | 10000036 | 139–40–1 | 77.5% | 138–42–0 | 76.7% | -0.8 pp |
| 13 | Thạch Thần | 10000109 | 138–40–2 | 77.2% | 135–42–3 | 75.8% | -1.4 pp |
| 14 | Saitama | 10000102 | 135–44–1 | 75.3% | 136–43–1 | 75.8% | +0.6 pp |
| 15 | Ngưu Ma Vương | 10000103 | 131–47–2 | 73.3% | 139–40–1 | 77.5% | +4.2 pp |
| 16 | Minion | 10000060 | 136–44–0 | 75.6% | 128–51–1 | 71.4% | -4.2 pp |
| 17 | Hoa Mộc Lan | 10000099 | 133–47–0 | 73.9% | 129–51–0 | 71.7% | -2.2 pp |
| 18 | Ichigo | 10000064 | 127–53–0 | 70.6% | 134–46–0 | 74.4% | +3.9 pp |
| 19 | Thợ Săn Thời Gian | 10000050 | 129–51–0 | 71.7% | 129–51–0 | 71.7% | +0.0 pp |
| 20 | Daredevil | 10000115 | 122–58–0 | 67.8% | 136–44–0 | 75.6% | +7.8 pp |
| 21 | Thiên Thần | 10000061 | 126–52–2 | 70.6% | 128–50–2 | 71.7% | +1.1 pp |
| 22 | Natsu | 10000090 | 123–56–1 | 68.6% | 130–49–1 | 72.5% | +3.9 pp |
| 23 | Hồ Lô | 10000037 | 126–52–2 | 70.6% | 124–56–0 | 68.9% | -1.7 pp |
| 24 | Chopper | 10000029 | 122–58–0 | 67.8% | 123–55–2 | 68.9% | +1.1 pp |
| 25 | Panda | 10000003 | 116–61–3 | 65.3% | 124–55–1 | 69.2% | +3.9 pp |
| 26 | Kirito | 10000096 | 118–62–0 | 65.6% | 119–61–0 | 66.1% | +0.6 pp |
| 27 | Tư Mã Ý | 10000098 | 114–66–0 | 63.3% | 116–64–0 | 64.4% | +1.1 pp |
| 28 | Athena | 10000085 | 112–68–0 | 62.2% | 115–64–1 | 64.2% | +1.9 pp |
| 29 | Optimus Prime | 10000062 | 111–68–1 | 61.9% | 115–65–0 | 63.9% | +1.9 pp |
| 30 | Deadpool | 10000070 | 112–68–0 | 62.2% | 107–72–1 | 59.7% | -2.5 pp |
| 31 | Groot | 10000002 | 99–81–0 | 55.0% | 114–65–1 | 63.6% | +8.6 pp |
| 32 | Phượng Hoàng Lửa | 10000059 | 103–77–0 | 57.2% | 108–72–0 | 60.0% | +2.8 pp |
| 33 | Quan Vũ | 10000056 | 100–80–0 | 55.6% | 107–73–0 | 59.4% | +3.9 pp |
| 34 | Kakashi | 10000055 | 103–76–1 | 57.5% | 97–82–1 | 54.2% | -3.3 pp |
| 35 | Elsa | 10000106 | 97–83–0 | 53.9% | 96–83–1 | 53.6% | -0.3 pp |
| 36 | Magneto | 10000097 | 94–86–0 | 52.2% | 98–82–0 | 54.4% | +2.2 pp |
| 37 | Nữ Thần Thời Gian | 10000113 | 99–79–2 | 55.6% | 90–87–3 | 50.8% | -4.7 pp |
| 38 | Edwina Knight | 10000066 | 98–82–0 | 54.4% | 91–86–3 | 51.4% | -3.1 pp |
| 39 | Songoku | 10000042 | 97–83–0 | 53.9% | 92–86–2 | 51.7% | -2.2 pp |
| 40 | Luffy | 10000046 | 97–82–1 | 54.2% | 89–90–1 | 49.7% | -4.4 pp |
| 41 | Aquaman | 10000110 | 95–85–0 | 52.8% | 92–88–0 | 51.1% | -1.7 pp |
| 42 | Thủy Tinh | 10000079 | 94–86–0 | 52.2% | 89–91–0 | 49.4% | -2.8 pp |
| 43 | Pea Shooter | 10000033 | 89–91–0 | 49.4% | 91–89–0 | 50.6% | +1.1 pp |
| 44 | Bò Cạp Độc | 10000069 | 87–93–0 | 48.3% | 93–87–0 | 51.7% | +3.3 pp |
| 45 | Người Sói | 10000040 | 83–95–2 | 46.7% | 92–88–0 | 51.1% | +4.4 pp |
| 46 | Sơn Tinh | 10000051 | 88–92–0 | 48.9% | 88–92–0 | 48.9% | +0.0 pp |
| 47 | Lạc Long Quân | 10000094 | 91–89–0 | 50.6% | 84–95–1 | 46.9% | -3.6 pp |
| 48 | Gia Cát Lượng | 10000084 | 86–94–0 | 47.8% | 89–91–0 | 49.4% | +1.7 pp |
| 49 | Bọt Biển | 10000045 | 89–91–0 | 49.4% | 84–95–1 | 46.9% | -2.5 pp |
| 50 | Điêu Thuyền | 10000074 | 89–90–1 | 49.7% | 84–96–0 | 46.7% | -3.1 pp |
| 51 | Kiếm Thần | 10000081 | 87–93–0 | 48.3% | 85–95–0 | 47.2% | -1.1 pp |
| 52 | Superman | 10000053 | 84–95–1 | 46.9% | 86–94–0 | 47.8% | +0.8 pp |
| 53 | Hikari | 10000107 | 87–93–0 | 48.3% | 79–101–0 | 43.9% | -4.4 pp |
| 54 | Black Panther | 10000100 | 83–97–0 | 46.1% | 75–105–0 | 41.7% | -4.4 pp |
| 55 | Zoro | 10000077 | 76–104–0 | 42.2% | 80–100–0 | 44.4% | +2.2 pp |
| 56 | Cửu Vĩ Hồ | 10000086 | 71–109–0 | 39.4% | 75–105–0 | 41.7% | +2.2 pp |
| 57 | Shadowblade | 10000108 | 78–102–0 | 43.3% | 68–112–0 | 37.8% | -5.6 pp |
| 58 | Kurumi | 10000095 | 79–101–0 | 43.9% | 66–114–0 | 36.7% | -7.2 pp |
| 59 | Joker | 10000071 | 69–111–0 | 38.3% | 74–106–0 | 41.1% | +2.8 pp |
| 60 | Chu Du | 10000112 | 72–108–0 | 40.0% | 71–109–0 | 39.4% | -0.6 pp |
| 61 | Bí Ngô Vương | 10000052 | 70–110–0 | 38.9% | 70–110–0 | 38.9% | +0.0 pp |
| 62 | Tiên Cá | 10000065 | 70–110–0 | 38.9% | 64–116–0 | 35.6% | -3.3 pp |
| 63 | Spider Man | 10000008 | 63–117–0 | 35.0% | 68–112–0 | 37.8% | +2.8 pp |
| 64 | Falcon | 10000104 | 68–112–0 | 37.8% | 62–118–0 | 34.4% | -3.3 pp |
| 65 | Hades | 10000092 | 57–123–0 | 31.7% | 71–108–1 | 39.7% | +8.1 pp |
| 66 | Doctor Strange | 10000083 | 63–117–0 | 35.0% | 62–116–2 | 35.0% | +0.0 pp |
| 67 | Apocalypse | 10000072 | 58–122–0 | 32.2% | 61–119–0 | 33.9% | +1.7 pp |
| 68 | Thor | 10000039 | 55–125–0 | 30.6% | 61–119–0 | 33.9% | +3.3 pp |
| 69 | Kaneki - Ghoul | 10000076 | 51–128–1 | 28.6% | 62–117–1 | 34.7% | +6.1 pp |
| 70 | Sniper | 10000101 | 61–119–0 | 33.9% | 52–127–1 | 29.2% | -4.7 pp |
| 71 | Pikachu | 10000047 | 57–123–0 | 31.7% | 56–124–0 | 31.1% | -0.6 pp |
| 72 | Gilgamesh | 10000088 | 61–118–1 | 34.2% | 47–132–1 | 26.4% | -7.8 pp |
| 73 | Thánh Gióng | 10000043 | 51–129–0 | 28.3% | 54–125–1 | 30.3% | +1.9 pp |
| 74 | Thạch Sanh | 10000063 | 55–125–0 | 30.6% | 47–133–0 | 26.1% | -4.4 pp |
| 75 | Tsubasa | 10000111 | 52–128–0 | 28.9% | 49–131–0 | 27.2% | -1.7 pp |
| 76 | Dương Tiễn | 10000087 | 44–136–0 | 24.4% | 50–130–0 | 27.8% | +3.3 pp |
| 77 | Sát thủ | 10000048 | 46–133–1 | 25.8% | 43–136–1 | 24.2% | -1.7 pp |
| 78 | Gundam | 10000019 | 40–140–0 | 22.2% | 42–138–0 | 23.3% | +1.1 pp |
| 79 | Dark Knight | 10000030 | 44–136–0 | 24.4% | 35–145–0 | 19.4% | -5.0 pp |
| 80 | Naruto | 10000044 | 41–139–0 | 22.8% | 37–143–0 | 20.6% | -2.2 pp |
| 81 | Teddy Bear | 10000032 | 37–141–2 | 21.1% | 35–142–3 | 20.3% | -0.8 pp |
| 82 | Doraemon | 10000080 | 35–145–0 | 19.4% | 37–141–2 | 21.1% | +1.7 pp |
| 83 | Captain | 10000031 | 36–143–1 | 20.3% | 34–146–0 | 18.9% | -1.4 pp |
| 84 | Iron Man | 10000001 | 33–147–0 | 18.3% | 36–144–0 | 20.0% | +1.7 pp |
| 85 | Legolas | 10000041 | 32–148–0 | 17.8% | 36–144–0 | 20.0% | +2.2 pp |
| 86 | Baymax | 10000073 | 33–146–1 | 18.6% | 31–149–0 | 17.2% | -1.4 pp |
| 87 | Transformer | 10000049 | 33–147–0 | 18.3% | 27–153–0 | 15.0% | -3.3 pp |
| 88 | Na Tra | 10000082 | 31–148–1 | 17.5% | 25–155–0 | 13.9% | -3.6 pp |
| 89 | Star Lord | 10000089 | 19–161–0 | 10.6% | 32–147–1 | 18.1% | +7.5 pp |
| 90 | Hỏa Thần | 10000105 | 14–166–0 | 7.8% | 14–165–1 | 8.1% | +0.3 pp |
| 91 | Medusa | 10000058 | 3–177–0 | 1.7% | 4–176–0 | 2.2% | +0.6 pp |

## PvP balance follow-up

The first tuning pass changes 28 of the 91 tanks. HP and attack adjustments apply to the strengthened base row before flat equipment bonuses. New PvP matches apply the same rules to humans and bots. Checkpoints retain their balance version across reconnects and Death Mine rounds. PvE and World Boss use their existing progression.

Ghost Rider's soul aura now ticks every 500 ms in PvP and still starts at 150% of his PvP max HP. Triệu Vân receives 75% of his previous lifesteal at the same stack count. Medusa gains 20% base HP and 24% base attack, and her basic shot interval drops from 1,000 ms to 880 ms. The full per-tank changes are in the server tuning table. [PvP tank tuning](../bangbangclient/server/tank_pvp_balance.py)

The follow-up replay covered **2,912 matched duels**. Each tank faced 16 opponents twice per level, using the original seeds, side assignments, levels, and win rule. The standard deviation of the 91 combined duel scores fell from **22.77 to 21.35 percentage points**. The range narrowed from **0.0–96.9%** to **10.9–92.2%**. The number of tanks below 20% rose from nine to eleven, and the number above 80% fell from ten to nine.

| Tank | Before | After |
|---|---:|---:|
| Dracula | 96.9% | 92.2% |
| Ghost Rider | 90.6% | 85.9% |
| Triệu Vân | 87.5% | 78.1% |
| Hỏa Thần | 14.1% | 32.8% |
| Teddy Bear | 15.6% | 28.1% |
| Star Lord | 4.7% | 17.2% |
| Medusa | 0.0% | 10.9% |

The solo sample leaves wide gaps at both ends. Ally-dependent kits were evaluated in the team run as well, where a tank's damage share is only one measure of its contribution. For example, the baseline Na Tra averaged 32.5% of his team's damage despite a low duel score.

```sh
python3 tool/benchmark_tanks.py duels --balance-version 1 --opponents 16 --workers 6 --output /tmp/bb-duels-tuned.json.gz
python3 tool/benchmark_tanks.py stress --balance-version 1 --output /tmp/bb-stress-tuned.json
python3 tool/benchmark_tanks.py inputs --balance-version 1 --output /tmp/bb-inputs-tuned.json
```

Add `--baseline-balance` to replay the original tank rules using the current navigator.

## Current PvP rules

Version 3 buffs Captain, Teddy Bear, Kaneki, Doraemon, Na Tra, and Doctor Strange. It trims base HP and attack on Ngộ Không, Ichigo, Tào Tháo, Sasuke, Night Wing, and Daredevil. The changes reflect duel and team replay results. Medusa's primary snake hit rises from 1.51× to 1.85× energy attack. Its bounces retain their existing damage. [PvP rules table](../bangbangclient/server/tank_pvp_balance.py)

Version 3 applies to new PvP matches. Saved matches retain the version on their checkpoint.

The comparison used 2,912 matched Legacy duels per version and 48 Elite v2 team replays across PK Snow, Desert Capture, Mineral Base, Cow, Death Mine, and Escort. The team replays rotated the adjusted tanks through seeded rosters and swapped camps. Each version had 24 replays of up to 55 seconds. The median team kill gap fell from 3 to 2, and the standard deviation of duel scores fell from 18.06 to 17.41 percentage points.

| Tank | V2 duel score | V3 duel score | V2 → V3 team kills | V2 → V3 team deaths |
|---|---:|---:|---:|---:|
| Captain | 18.8% | 34.4% | 4 → 5 | 5 → 6 |
| Teddy Bear | 35.9% | 62.5% | 5 → 6 | 5 → 6 |
| Kaneki - Ghoul | 34.4% | 42.2% | 9 → 13 | 11 → 8 |
| Na Tra | 15.6% | 17.2% | 3 → 10 | 15 → 11 |
| Medusa | 20.3% | 18.8% | 7 → 13 | 15 → 18 |
| Night Wing | 79.7% | 73.4% | 9 → 9 | 13 → 14 |

Medusa's average share of team tank damage was 21.3% in version 2 and 21.9% in version 3. Her 1v1 score was one win lower in the 64-duel sample. The team rows summarize 10 or 12 appearances per tank per version.

All eight full-length PK Snow matches reached the normal scoring end. Across four matches per version, the median team kill gap fell from 9.5 to 8. Medusa's damage share rose from 25.5% to 27.1%, and her total kills rose from 18 to 25 across those appearances. These full-match results cover two seeded lineups on one map.

```sh
python3 tool/benchmark_tanks.py duels --opponents 16 --balance-version 2 --output /tmp/pvp-v2-duels.json.gz
python3 tool/benchmark_tanks.py duels --opponents 16 --balance-version 3 --output /tmp/pvp-v3-duels.json.gz
python3 tool/benchmark_multiplayer.py elite-balance --seconds 55 --balance-versions 2 3 \
  --focus 10000031 10000032 10000036 10000058 10000064 10000076 10000080 10000082 10000083 10000091 10000093 10000114 10000115 \
  --output /tmp/pvp-v3-elite.json
python3 tool/benchmark_multiplayer.py elite-balance --seconds 245 --balance-versions 2 3 --map-ids 4 \
  --focus 10000031 10000058 10000064 10000082 10000093 10000114 --output /tmp/pvp-v3-pk-snow.json
```

## Second PvP balance pass

Version 2 adjusts 26 tanks relative to version 1. Hulk's passive regeneration falls from 6% to 3.5% of max HP every three seconds, and each rage heal falls from 3% to 2%. Dracula's spells heal for 65% of the prior amount. Medusa's petrification stacks last 3.2 seconds, and her snake charges recharge in 6.5 seconds before cooldown modifiers. [PvP stat adjustments](../bangbangclient/server/tank_pvp_balance.py)

The two versions were compared over 4,368 matched bot duels per version, with 24 opponents per tank, both spawn sides, and tank levels 1 and 6. The standard deviation of duel scores fell from 21.29 to 18.75 percentage points. The count below 20% fell from seven to three, and the count above 80% fell from nine to one.

| Tank | Version 1 | Version 2 |
|---|---:|---:|
| Hulk | 90.1% | 68.2% |
| Dracula | 88.0% | 75.5% |
| Ghost Rider | 82.3% | 69.8% |
| Star Lord | 22.9% | 34.4% |
| Medusa | 7.3% | 14.6% |

Medusa averaged 29.7% of her team's tank damage in the three seeded 5v5 rooms she appeared in, up from 26.5% in version 1. This sample measures damage share across those rosters. The duel and team benchmarks used base loadouts and bot play.

```sh
python3 tool/benchmark_tanks.py duels --balance-version 1 --opponents 24 --output /tmp/bb-duels-v1.json.gz
python3 tool/benchmark_tanks.py duels --balance-version 2 --opponents 24 --output /tmp/bb-duels-v2.json.gz
```

## Navigation performance follow-up

The navigator now caches static movement edges and invalidates them when map objects change. It also caps the off-grid recovery search at 384 queue pops. The normal movement executor still checks live obstacles, water, and vehicle spacing.

The same 30 seeded 5v5 rooms and rosters ran with the tuned build. All 30 completed without exceptions or tank HP violations. Timings cover one arena at a time on the arm64 Python backend. Both the navigation and tank changes are present in the full comparison.

| Metric | Baseline | Tuned build |
|---|---:|---:|
| Arena ticks | 132,807 | 134,656 |
| Median tick | 0.91 ms | 0.80 ms |
| p95 tick | 9.27 ms | 8.00 ms |
| p99 tick | 24.32 ms | 17.05 ms |
| Worst tick | 275.41 ms | 159.70 ms |
| Ticks over 20 ms | 1,899 (1.43%) | 964 (0.72%) |

All 182 scripted-input cases and 30 backend tests passed. The input pass sent 54,600 requests with 7,577 nonempty responses and zero exceptions.

Three shorter replays used the original tank stats in both builds to isolate navigation. The replays covered the windows around the three worst baseline frames.

| Stress case | p99 before | p99 after | Ticks over budget before → after |
|---:|---:|---:|---:|
| 20 | 30.38 ms | 16.24 ms | 18 → 7 |
| 9 | 22.82 ms | 18.36 ms | 12 → 10 |
| 2 | 30.35 ms | 27.46 ms | 60 → 43 |

## Matched replay scores for all tanks

| Tank | ID | Before | After | Change |
|---|---:|---:|---:|---:|
| Dracula | 10000057 | 96.9% | 92.2% | -4.7 pp |
| Hulk | 10000034 | 94.5% | 89.8% | -4.7 pp |
| Pegasus | 10000035 | 90.6% | 89.1% | -1.6 pp |
| Ông già Noel | 10000054 | 84.4% | 88.3% | +3.9 pp |
| Tào Tháo | 10000091 | 87.5% | 87.5% | +0.0 pp |
| Ghost Rider | 10000038 | 90.6% | 85.9% | -4.7 pp |
| Hồ Lô | 10000037 | 89.1% | 84.4% | -4.7 pp |
| Sasuke | 10000093 | 85.9% | 82.8% | -3.1 pp |
| Chopper | 10000029 | 78.1% | 81.2% | +3.1 pp |
| Triệu Vân | 10000067 | 87.5% | 78.1% | -9.4 pp |
| Ngưu Ma Vương | 10000103 | 76.6% | 78.1% | +1.6 pp |
| Mikasa | 10000078 | 81.2% | 76.6% | -4.7 pp |
| Thạch Thần | 10000109 | 69.5% | 75.8% | +6.2 pp |
| Hoa Mộc Lan | 10000099 | 76.6% | 73.4% | -3.1 pp |
| Thiên Thần | 10000061 | 71.9% | 71.9% | +0.0 pp |
| Tư Mã Ý | 10000098 | 73.4% | 71.9% | -1.6 pp |
| Night Wing | 10000114 | 79.7% | 71.9% | -7.8 pp |
| Ichigo | 10000064 | 73.4% | 70.3% | -3.1 pp |
| Ngộ Không | 10000036 | 70.3% | 68.8% | -1.6 pp |
| Minion | 10000060 | 68.8% | 68.8% | +0.0 pp |
| Daredevil | 10000115 | 67.2% | 68.8% | +1.6 pp |
| Aquaman | 10000110 | 67.2% | 67.2% | +0.0 pp |
| Kakashi | 10000055 | 68.0% | 64.8% | -3.1 pp |
| Athena | 10000085 | 69.5% | 64.8% | -4.7 pp |
| Điêu Thuyền | 10000074 | 64.1% | 64.1% | +0.0 pp |
| Lữ Bố | 10000075 | 60.9% | 64.1% | +3.1 pp |
| Kirito | 10000096 | 64.1% | 64.1% | +0.0 pp |
| Thợ Săn Thời Gian | 10000050 | 62.5% | 62.5% | +0.0 pp |
| Saitama | 10000102 | 60.9% | 62.5% | +1.6 pp |
| Nữ Thần Thời Gian | 10000113 | 60.2% | 62.5% | +2.3 pp |
| Deadpool | 10000070 | 59.4% | 60.9% | +1.6 pp |
| Groot | 10000002 | 60.2% | 59.4% | -0.8 pp |
| Bò Cạp Độc | 10000069 | 59.4% | 59.4% | +0.0 pp |
| Optimus Prime | 10000062 | 56.2% | 57.8% | +1.6 pp |
| Natsu | 10000090 | 59.4% | 57.8% | -1.6 pp |
| Magneto | 10000097 | 54.7% | 56.2% | +1.6 pp |
| Superman | 10000053 | 52.3% | 55.5% | +3.1 pp |
| Sơn Tinh | 10000051 | 59.4% | 54.7% | -4.7 pp |
| Phượng Hoàng Lửa | 10000059 | 54.7% | 54.7% | +0.0 pp |
| Thủy Tinh | 10000079 | 54.7% | 54.7% | +0.0 pp |
| Gia Cát Lượng | 10000084 | 53.1% | 54.7% | +1.6 pp |
| Panda | 10000003 | 53.9% | 53.1% | -0.8 pp |
| Zoro | 10000077 | 34.4% | 51.6% | +17.2 pp |
| Elsa | 10000106 | 51.6% | 51.6% | +0.0 pp |
| Người Sói | 10000040 | 50.8% | 50.0% | -0.8 pp |
| Quan Vũ | 10000056 | 50.0% | 50.0% | +0.0 pp |
| Dương Tiễn | 10000087 | 39.1% | 48.4% | +9.4 pp |
| Falcon | 10000104 | 48.4% | 48.4% | +0.0 pp |
| Edwina Knight | 10000066 | 49.2% | 47.7% | -1.6 pp |
| Bọt Biển | 10000045 | 48.4% | 46.9% | -1.6 pp |
| Tiên Cá | 10000065 | 50.0% | 46.9% | -3.1 pp |
| Black Panther | 10000100 | 45.3% | 45.3% | +0.0 pp |
| Pea Shooter | 10000033 | 43.8% | 43.8% | +0.0 pp |
| Luffy | 10000046 | 51.6% | 43.8% | -7.8 pp |
| Hades | 10000092 | 46.9% | 43.8% | -3.1 pp |
| Spider Man | 10000008 | 43.8% | 42.2% | -1.6 pp |
| Dark Knight | 10000030 | 35.9% | 42.2% | +6.2 pp |
| Thor | 10000039 | 43.8% | 42.2% | -1.6 pp |
| Kurumi | 10000095 | 48.4% | 42.2% | -6.2 pp |
| Lạc Long Quân | 10000094 | 42.2% | 40.6% | -1.6 pp |
| Chu Du | 10000112 | 42.2% | 40.6% | -1.6 pp |
| Joker | 10000071 | 35.9% | 37.5% | +1.6 pp |
| Songoku | 10000042 | 36.7% | 36.7% | +0.0 pp |
| Doctor Strange | 10000083 | 32.8% | 35.9% | +3.1 pp |
| Hikari | 10000107 | 35.9% | 35.9% | +0.0 pp |
| Kiếm Thần | 10000081 | 39.1% | 34.4% | -4.7 pp |
| Cửu Vĩ Hồ | 10000086 | 39.1% | 34.4% | -4.7 pp |
| Pikachu | 10000047 | 29.7% | 32.8% | +3.1 pp |
| Bí Ngô Vương | 10000052 | 32.8% | 32.8% | +0.0 pp |
| Hỏa Thần | 10000105 | 14.1% | 32.8% | +18.8 pp |
| Tsubasa | 10000111 | 20.3% | 32.8% | +12.5 pp |
| Thạch Sanh | 10000063 | 32.8% | 31.2% | -1.6 pp |
| Kaneki - Ghoul | 10000076 | 28.9% | 31.2% | +2.3 pp |
| Thánh Gióng | 10000043 | 35.2% | 30.5% | -4.7 pp |
| Teddy Bear | 10000032 | 15.6% | 28.1% | +12.5 pp |
| Gilgamesh | 10000088 | 29.7% | 28.1% | -1.6 pp |
| Shadowblade | 10000108 | 32.8% | 28.1% | -4.7 pp |
| Apocalypse | 10000072 | 28.1% | 26.6% | -1.6 pp |
| Gundam | 10000019 | 23.4% | 25.0% | +1.6 pp |
| Baymax | 10000073 | 28.1% | 25.0% | -3.1 pp |
| Iron Man | 10000001 | 20.3% | 17.2% | -3.1 pp |
| Sát thủ | 10000048 | 20.3% | 17.2% | -3.1 pp |
| Transformer | 10000049 | 20.3% | 17.2% | -3.1 pp |
| Na Tra | 10000082 | 14.1% | 17.2% | +3.1 pp |
| Star Lord | 10000089 | 4.7% | 17.2% | +12.5 pp |
| Sniper | 10000101 | 18.0% | 16.4% | -1.6 pp |
| Legolas | 10000041 | 14.1% | 15.6% | +1.6 pp |
| Naruto | 10000044 | 21.9% | 15.6% | -6.2 pp |
| Doraemon | 10000080 | 17.2% | 14.1% | -3.1 pp |
| Captain | 10000031 | 14.1% | 12.5% | -1.6 pp |
| Medusa | 10000058 | 0.0% | 10.9% | +10.9 pp |
