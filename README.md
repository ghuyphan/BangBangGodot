# BangBangGodot

Godot game client and Python server. See the [project workflow](doc/agent-workflow.md) for local checks.

## Server assets

Download the three archives and `SHA256SUMS` from the [server asset release](https://github.com/ghuyphan/BangBangGodot/releases/tag/server-assets-v1). Put them in the repository root, then verify and extract them.

```sh
shasum -a 256 -c SHA256SUMS &&
  tar -xzf server-assets.tar.gz &&
  tar -xzf server-effects.tar.gz &&
  tar -xzf server-versioned-assets.tar.gz
```

The archives restore `bangbangclient/server/public/godot/`.
