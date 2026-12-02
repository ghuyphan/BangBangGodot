# BangBangClient development workflow

Run these commands from the BangBangClient workspace root. The project is untracked in the parent `Downloads` Git repo. Use `git status --short -- .` and compare existing files with pre-edit copies using `git diff --no-index`.

## Codex and Antigravity

Both clients use the root [AGENTS.md](../AGENTS.md). Open BangBangClient itself as the workspace. Use Gortex for bounded symbol, caller, or test lookups when its results point inside this workspace. Use scoped `rg` and read exact ranges when the graph is unavailable or the question needs source verification.

For noisy non-interactive checks, use [the log runner](../tool/run_check.py). It retains stdout and stderr in a temporary log, prints a bounded tail, and returns the check's exit status. Each completed check prunes logs older than 24 hours and keeps up to eight logs or 64 MiB. The current log and logs completed in the past minute are kept for follow-up even when they exceed those limits. Search the printed log path for specific failures. Use `rtk gain --project --text` to verify whether your client records shell filtering. Use `rtk bypass <command>` if its summary is unusable.

## Local runs

The live save is `bangbangclient/data/bangbang.sqlite3`. Use temporary databases or copies for development checks. Pass a separate database, state directory, and admin-key path for an isolated server.

- For normal play, run `./bangbangclient/Choi_Godot.command`. The launcher checks `/Applications/Godot.app` and `godot` on PATH. If Godot is installed elsewhere, set `GODOT_BIN` to its executable. For this workstation's Downloads install, use `GODOT_BIN="$HOME/Downloads/Godot.app/Contents/MacOS/Godot" ./bangbangclient/Choi_Godot.command`.
- For the normal server alone, run `python3 bangbangclient/server/portable_launcher.py --no-browser`. For an isolated run, also pass `--database <copy.sqlite3> --state-dir <tmp-state> --admin-key <tmp-key>`.
- The launcher selects loopback HTTP and TCP ports starting at `19083` and `49119`. Read `ready.json` in the selected state directory for actual ports and the PID. The normal state directory is `bangbangclient/runtime/state/`.
- For custom ports or debug logging, run `app.py` with a copied `BB_DATABASE` and `--bind 127.0.0.1 --local-only --offline-assets`. Stop your own server with Ctrl+C or signal its verified PID before restarting.

## Where backend changes belong

- Add Godot HTTP endpoints in `godot_api.py` and legacy profile endpoints in `profile_http.py`. Keep HTTP request handling, static assets, and server startup in `app.py`.
- Add features to the module that owns their game rules. `sixcube_server.py` owns connection state and dispatch. `gate_battle.py` handles local battle commands, `gate_rooms.py` handles local room commands, and `gate_progression.py` handles progression opcodes. Share native frame layouts through `native_protocol.py` and lobby packet layouts through `lobby_protocol.py`.
- Give each write one transaction owner. Use `storage.py` for profile setting keys and storage. Keep shop and inventory prices, rewards, and receipts in their feature modules. `confirmation_protocol.py` owns their common request envelope and signatures.
- Keep shared simulation rules in `battle_runtime.py` and tank-specific rules in the relevant action module. Use `combat_protocol.py` for battle packets and `battle_persistence.py` for snapshots.
- Keep PvE encounter rules in the chapter controllers and shared spawn operations in `pve_spawn_queue.py`. `pve_stamina.py` owns stamina charges and `pve_progress.py` owns progression and rewards. `world_checkpoint.py` saves solo battle state and settles rewards in the same transaction.

## Verification

- If server or test Python changes, run `python3 -m py_compile bangbangclient/server/*.py bangbangclient/tests/*.py`.
- Run relevant unit and integration checks and targeted Godot checks for affected client behavior. The Python suite copies the save into a temporary directory. Run it with bounded output.

  ```sh
  python3 tool/run_check.py -- python3 -m unittest discover -s bangbangclient/tests -p 'test_*.py'
  ```

- Run the Godot E2E harness only when explicitly requested. Use `python3 bangbangclient/tests/run_e2e.py headless` or `E2E_SHOT_DIR=<tmp-shots> python3 bangbangclient/tests/run_e2e.py render`. The harness treats arguments such as `--help` as run modes.
- Require zero E2E failures. Check the server log for unexpected HTTP 404s or missing XML. For rendered runs, use a fresh temporary screenshot directory and inspect clipping, empty panels, overlapping text, and missing effects.
- Report actual checks and blockers. Resolve relevant failures before calling work complete.
