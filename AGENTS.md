# BangBangClient agent instructions

Open `~/Downloads/bangbangclient` in Codex or Antigravity. The parent Git root is `Downloads`, and this project is untracked there. Scope searches, tools, and Git commands to this workspace. Use `git status --short -- .` and compare edits against pre-edit copies.

## Find the right code

- [Godot client](bangbangclient/client_godot) owns UI, battle presentation, and networking. Start with `project.godot`, `game_client.gd`, `settings.gd`, or the relevant `ui/`, `battle/`, or `net/` file.
- [Python server](bangbangclient/server) owns game state. HTTP enters through `app.py`, TCP through `sixcube_server.py`, auth through `auth_store.py`, and persistence through `storage.py`. Trace combat in `battle_runtime.py` and the relevant `*_actions.py`.
- [Tests](bangbangclient/tests) contains the Python tests and Godot E2E harness.

Trace entry points, callers, and tests before editing. Use bounded Gortex lookups scoped to BangBangClient or targeted `rg` and exact source ranges. Use the [workflow](doc/agent-workflow.md) for compact checks and isolated runs.

## Implementation

- Keep changes direct. Reuse helpers, atlases, serializers, and caches. Keep opcodes, IDs, costs, and filters in sync across client and server. Preserve unrelated work.
- Validate opcodes, payload lengths and ranges, sessions, ownership, prices, quantities, and prerequisites on the server. Derive rewards and unlocks from server state. Parameterize SQL, enforce asset path containment, and keep credentials out of output.
- Use `BEGIN IMMEDIATE` for wallet, stamina, inventory, and progression read-modify-write operations. Validate inside the transaction. Reuse pooled or thread-local connections, preserve thresholded session renewal, and keep reads free of writes and checkpoints.
- Reuse asset caching, ETags, and compression. Avoid redundant broadcasts. Reuse textures and JSON from `asset_pack.gd`.
- Guard Godot deferred callbacks with `is_instance_valid(...)`, handle late replies, and allow asset loads to complete before effect timeouts. Free temporary nodes, disconnect signals, and bound per-match effects and logs.
- Close server sockets, files, and cursors. Retire finished match and room state. Bound caches and queues.

## Verification

Use temporary or copied databases and separate runtime state and admin-key paths. Run Godot E2E only on explicit request. Follow the [verification workflow](doc/agent-workflow.md#verification) and report actual results.
