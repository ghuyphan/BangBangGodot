<h1 align="center">BangBangGodot</h1>

<p align="center">
  <img src="doc/media/readme-cover.jpg" alt="Tank Ghost logo beside tanks trading fire on a battlefield" width="960">
</p>

<p align="center">
  <strong>Tank Ghost</strong> is a tank battler with a Godot client and a Python game server.
  Fight in multiplayer arenas, clear campaign stages, and upgrade your tanks in the garage.
</p>

<p align="center">
  <a href="#play-locally"><strong>Play locally</strong></a> &nbsp;·&nbsp;
  <a href="#restore-the-server-assets">Restore assets</a> &nbsp;·&nbsp;
  <a href="doc/agent-workflow.md">Developer guide</a>
</p>

## From the lobby

| **Đấu Trường · PvP Arena** | **Phụ Bản · PvE Missions** |
| :--- | :--- |
| ![PvP Arena card from the Tank Ghost lobby](bangbangclient/client_godot/assets/ui/lobby/card_pvp.png) | ![PvE Missions card from the Tank Ghost lobby](bangbangclient/client_godot/assets/ui/lobby/card_pve.png) |
| Create or join a room to battle other players. | Fight AI enemies and progress through campaign chapters. |

## Play locally

The included launcher runs on **macOS** with **Godot 4.7** and **Python 3.12+**.

1. [Restore the server assets](#restore-the-server-assets).
2. Copy an existing game database to `bangbangclient/data/bangbang.sqlite3`. The launcher requires it on first run. The database is stored outside Git.
3. Start the server and client together from the repository root.

   ```sh
   ./bangbangclient/Choi_Godot.command
   ```

If Godot is installed outside `/Applications` and is unavailable on `PATH`, set `GODOT_BIN` to the executable path.

## Restore the server assets

Download the three archives and `SHA256SUMS` from the [server asset release](https://github.com/ghuyphan/BangBangGodot/releases/tag/server-assets-v1). Save all four files in the repository root, then verify and extract them.

```sh
shasum -a 256 -c SHA256SUMS &&
  tar -xzf server-assets.tar.gz &&
  tar -xzf server-effects.tar.gz &&
  tar -xzf server-versioned-assets.tar.gz
```

The archives restore `bangbangclient/server/public/godot/`.

## Explore the code

- [Godot client](bangbangclient/client_godot/) handles the lobby, garage, battle presentation, and client networking.
- [Python server](bangbangclient/server/) handles accounts, multiplayer rooms, combat rules, and persistence.
- [Tests](bangbangclient/tests/) contains Python tests and the Godot end-to-end harness. The [developer guide](doc/agent-workflow.md) covers isolated runs and verification.
