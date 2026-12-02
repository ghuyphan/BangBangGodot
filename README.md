# BangBangGodot

![BangBangGodot splash art showing tanks in battle](bangbangclient/client_godot/assets/boot/splash.png)

**A Godot tank battler with a Python game server.** Join a PvP room or take on PvE missions, then gear up in the garage.

[Play locally](#play-locally) · [Download server assets](#server-assets) · [Developer workflow](doc/agent-workflow.md)

## Game modes

| PvP Arena | PvE Missions |
| :--- | :--- |
| ![PvP Arena card from the game lobby](bangbangclient/client_godot/assets/ui/lobby/card_pvp.png) | ![PvE Missions card from the game lobby](bangbangclient/client_godot/assets/ui/lobby/card_pve.png) |
| Battle other players in multiplayer rooms. | Fight AI enemies and progress through campaign chapters. |

## Play locally

1. On macOS, install Godot and Python 3.12 or newer. The client project targets Godot 4.7.
2. Restore the [server assets](#server-assets) and place an existing game database at `bangbangclient/data/bangbang.sqlite3`. The launcher requires this database, which is stored outside Git.
3. From the repository root, run the local launcher.

   ```sh
   ./bangbangclient/Choi_Godot.command
   ```

The launcher starts the local Python server and opens the Godot client. If Godot is installed in a custom location, set `GODOT_BIN` to its executable path.

## Server assets

Download the three archives and `SHA256SUMS` from the [server asset release](https://github.com/ghuyphan/BangBangGodot/releases/tag/server-assets-v1). Put them in the repository root, then verify and extract them.

```sh
shasum -a 256 -c SHA256SUMS &&
  tar -xzf server-assets.tar.gz &&
  tar -xzf server-effects.tar.gz &&
  tar -xzf server-versioned-assets.tar.gz
```

The archives restore `bangbangclient/server/public/godot/`.

## Project layout

| Path | Contents |
| :--- | :--- |
| [Godot client](bangbangclient/client_godot/) | Lobby, garage, battle UI, and client networking |
| [Python server](bangbangclient/server/) | Accounts, multiplayer rooms, combat rules, and persistence |
| [Tests](bangbangclient/tests/) | Python tests and the Godot E2E harness |
| [Developer workflow](doc/agent-workflow.md) | Local setup, isolated runs, and verification commands |
