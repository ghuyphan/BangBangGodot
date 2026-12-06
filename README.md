<h1 align="center">BangBangGodot</h1>

<p align="center">
  <img src="doc/media/readme-cover.jpg" alt="Tank Ghost logo and tanks exchanging fire on a battlefield" width="960">
</p>

<p align="center">
  <strong>Pick a tank, take it into the arena, and bring it back to the garage for an upgrade.</strong><br>
  Tank Ghost pairs a Godot client with a Python game server you can run on your Mac.
</p>

<p align="center">
  <a href="#get-playing-on-macos"><strong>Get playing on macOS →</strong></a> &nbsp;·&nbsp;
  <a href="https://github.com/ghuyphan/BangBangGodot/releases/tag/server-assets-v2">Game asset downloads</a> &nbsp;·&nbsp;
  <a href="doc/agent-workflow.md">Developer guide</a>
</p>

## Choose your fight

| Đấu Trường · PvP Arena | Phụ Bản · PvE Missions |
| :--- | :--- |
| ![PvP Arena lobby card](bangbangclient/client_godot/assets/ui/lobby/card_pvp.png) | ![PvE Missions lobby card](bangbangclient/client_godot/assets/ui/lobby/card_pve.png) |
| Create or join a multiplayer room and put your tank build up against other players. | Take on AI enemies, clear campaign stages, and work your way through the chapters. |

Between battles, visit the garage to switch tanks, upgrade them, and customize your build with crystals and skins.

## Get playing on macOS

**Before you download** · You’ll need Godot 4.7 and Python 3.12 or newer. The public release includes the game assets and a starter database for a fresh install.

### 1. Clone and download the game files

The download is about **2 GB**. Run this in Terminal to fetch the release files, verify their checksums, and extract them.

```sh
git clone https://github.com/ghuyphan/BangBangGodot.git
cd BangBangGodot

(
  set -eu
  release=https://github.com/ghuyphan/BangBangGodot/releases/download/server-assets-v2
  for file in SHA256SUMS server-assets.tar.gz server-effects.tar.gz server-versioned-assets.tar.gz; do
    curl --fail --location --retry 3 --output "$file" "$release/$file"
  done

  shasum -a 256 -c SHA256SUMS
  for archive in server-assets.tar.gz server-effects.tar.gz server-versioned-assets.tar.gz; do
    tar -xzf "$archive"
  done
)
```

The extracted files go into `bangbangclient/server/public/godot/`. For a manual download, grab the three asset archives and `SHA256SUMS` from the [server asset release](https://github.com/ghuyphan/BangBangGodot/releases/tag/server-assets-v2).

### 2. Add your save and import the client

If you already have a compatible save, place a **copy** at `bangbangclient/data/bangbang.sqlite3`. For a fresh install, run the following from the repository root. It preserves an existing save.

```sh
(
  set -eu
  save=bangbangclient/data/bangbang.sqlite3
  if [ ! -e "$save" ]; then
    release=https://github.com/ghuyphan/BangBangGodot/releases/download/server-assets-v2
    for file in starter-bangbang.sqlite3 starter-bangbang.sqlite3.sha256; do
      curl --fail --location --retry 3 --output "$file" "$release/$file"
    done
    shasum -a 256 -c starter-bangbang.sqlite3.sha256
    mkdir -p bangbangclient/data
    cp -n starter-bangbang.sqlite3 "$save"
  fi
)
```

In Godot’s Project Manager, import `bangbangclient/client_godot/project.godot`. Open it once, let the asset import finish, then close the editor.

### 3. Launch Tank Ghost

From the repository root, run:

```sh
./bangbangclient/Choi_Godot.command
```

The launcher starts the local Python server and opens the game. Create a local account or sign in, then choose **Phụ Bản** for PvE or **Đấu Trường** for PvP.

<p align="center">
  <img src="doc/media/local-sign-in.jpg" alt="Actual Tank Ghost sign-in screen rendered by the Godot client" width="700">
</p>

<details>
<summary><strong>Troubleshooting first launch</strong></summary>

- **Godot is installed somewhere else.** Point the launcher at its executable, for example `GODOT_BIN="$HOME/Downloads/Godot.app/Contents/MacOS/Godot" ./bangbangclient/Choi_Godot.command`.
- **The launcher reports a missing database.** Check the filename and location. The expected path is `bangbangclient/data/bangbang.sqlite3`.
- **An asset checksum fails.** Download that archive again before extracting it.

</details>

## Explore the project

| Where | What lives there |
| :--- | :--- |
| [Godot client](bangbangclient/client_godot/) | Lobby, garage, battle rendering, and client networking |
| [Python server](bangbangclient/server/) | Accounts, rooms, combat simulation, and saved progress |
| [Tests](bangbangclient/tests/) | Backend tests and the Godot test harness |
| [Developer guide](doc/agent-workflow.md) | Isolated server runs, development workflow, and verification |
