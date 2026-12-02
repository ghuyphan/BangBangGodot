#!/usr/bin/env python3
"""Run isolated backend + Godot client E2E test suite (headless or rendered)."""
from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GODOT = Path("/Users/huyphan/Downloads/Godot.app/Contents/MacOS/Godot")
GODOT = Path(os.environ.get("GODOT_BIN", str(DEFAULT_GODOT)))


def check_http_endpoints(base_url: str) -> None:
    """Verify HTTP routes required by the Godot client return 200 valid payloads."""
    checks = [
        ("/health", "application/json", lambda b: json.loads(b)["ok"] is True),
        ("/cLeagueList.php?noCache=1", "xml", lambda b: b"<query" in b),
        ("/cMysticBallRank.php?p=0", "json", lambda b: isinstance(json.loads(b).get("datas"), list)),
        ("/awardquery.php", "xml", lambda b: b"<query" in b and b"<row" in b),
        ("/getCharSendMail.php?char=test", "json", lambda b: isinstance(json.loads(b), list)),
        ("/goodsshopquery.php?gt=3&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b),
        ("/goodsshopquery.php?gt=9&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b),
        ("/goodsshopquery.php?gt=1&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b and b"<row" in b and b"2200003" in b),
        ("/goodsshopquery.php?gt=2&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b and b"<row" in b),
        ("/goodsshopquery.php?gt=4&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b and b"<row" in b and b"2600008" in b),
        ("/goodsshopquery.php?gt=5&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b and b"<row" in b),
        ("/goodsshopquery.php?gt=6&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b and b"<row" in b),
        ("/goodsshopquery.php?gt=7&st=1&p=0&r=10000", "xml", lambda b: b'amount="' in b and b'amount="0"' not in b and b"<row" in b),
        ("/goodsshopquickquery.php?tid=3000148", "xml", lambda b: b'amount="1"' in b and b"3000148" in b),
        ("/goodsshopquickquery.php?tid=2600008", "xml", lambda b: b'amount="1"' in b and b"2600008" in b),
        ("/goodsshopquickquery.php?tid=2801060", "xml", lambda b: b'amount="1"' in b and b"2801060" in b),
        ("/cguildranklist.php?p=0", "json", lambda b: len(json.loads(b).get("list", json.loads(b).get("datas", []))) > 0 or isinstance(json.loads(b), (dict, list))),
        ("/ctoppowertanklist.php?p=0", "json", lambda b: len(json.loads(b)) > 0),
        ("/crankquery.php?rt=10&p=0", "json", lambda b: len(json.loads(b).get("rank", [])) > 0),
        ("/crankquery.php?rt=7&p=0", "json", lambda b: len(json.loads(b).get("rank", [])) > 0),
        ("/crankquery.php?rt=8&p=0", "json", lambda b: len(json.loads(b).get("rank", [])) > 0),
        ("/crankquery.php?rt=6&p=0", "json", lambda b: len(json.loads(b).get("rank", [])) > 0),
        ("/cchallengerankquery.php?p=0", "json", lambda b: len(json.loads(b).get("datas", [])) > 0),
        ("/xml/ActivityTemplate_table.xml", "xml", lambda b: b"<entry>" in b),
        ("/xml/ItemConvertTemplate_table.xml", "xml", lambda b: b"<entry>" in b),
        ("/xml/SystemTip_table.xml", "xml", lambda b: b"<entry>" in b),
        ("/reputation.xml", "xml", lambda b: b"<reputation" in b and b'score="' in b),
        ("/territory/map.txt", "text/plain", lambda b: b"TMAP1" in b),
        ("/tri-an.xml", "xml", lambda b: b'visible="0"' in b),
        ("/capi/normalshopquery.php", "json", lambda b: len(json.loads(b).get("offers", [])) > 0),
    ]
    for path, expect_type, validator in checks:
        url = f"{base_url}{path}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            assert resp.status == 200, f"{path} status={resp.status}"
            ctype = resp.headers.get("Content-Type", "").lower()
            assert expect_type in ctype, f"{path} unexpected Content-Type={ctype}"
            body = resp.read()
            assert validator(body), f"{path} validation failed on body={body[:120]!r}"
    print(f"[PY E2E] All {len(checks)} HTTP endpoint assertions passed")


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "headless"
    shot_dir = os.environ.get("E2E_SHOT_DIR", "")
    if mode == "render" and shot_dir:
        out_dir = Path(shot_dir)
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="bb_e2e_") as tmp:
        tmp_path = Path(tmp)
        db_copy = tmp_path / "bangbang.sqlite3"
        src = sqlite3.connect(str(ROOT / "data" / "bangbang.sqlite3"))
        dst = sqlite3.connect(str(db_copy))
        src.backup(dst)
        dst.close()
        src.close()

        state_dir = tmp_path / "state"
        admin_key = tmp_path / "admin_buff.key"

        srv_cmd = [
            sys.executable,
            str(ROOT / "server" / "portable_launcher.py"),
            "--no-browser",
            "--database", str(db_copy),
            "--state-dir", str(state_dir),
            "--admin-key", str(admin_key),
        ]
        srv = subprocess.Popen(
            srv_cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        try:
            ready_file = state_dir / "ready.json"
            for _ in range(120):
                if srv.poll() is not None:
                    out = srv.stdout.read()
                    print("Server exited prematurely:\n", out)
                    return 1
                if ready_file.is_file():
                    break
                time.sleep(0.25)
            else:
                print("Server did not become ready in time")
                return 1

            ready = json.loads(ready_file.read_text("utf-8"))
            print("[PY E2E] Test server ready:", ready)
            check_http_endpoints(ready["url"])

            env = os.environ.copy()
            env["BB_ORIGIN"] = ready["url"]
            env["BB_LOGIN_HOST"] = "127.0.0.1"
            env["BB_LOGIN_PORT"] = str(ready["native_port"])
            if shot_dir:
                env["E2E_SHOT_DIR"] = shot_dir

            if mode == "headless":
                godot_cmd = [
                    str(GODOT), "--headless",
                    "--path", str(ROOT / "client_godot"),
                    "--script", str(Path(__file__).resolve().with_name("e2e_client.gd")),
                ]
            else:
                godot_cmd = [
                    str(GODOT), "--rendering-driver", "opengl3", "--audio-driver", "Dummy",
                    "--path", str(ROOT / "client_godot"),
                    "--script", str(Path(__file__).resolve().with_name("e2e_client.gd")),
                ]
            proc = subprocess.Popen(
                godot_cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
            )
            out_lines: list[str] = []
            deadline = time.monotonic() + 240.0
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    print(line, end="", flush=True)
                    out_lines.append(line)
                    if time.monotonic() > deadline:
                        raise subprocess.TimeoutExpired(godot_cmd, 240)
                returncode = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
                print(f"\n[PY E2E] Godot timed out after 240s; captured {len(out_lines)} lines")
                returncode = 124
            res_stdout = "".join(out_lines)
            srv.send_signal(signal.SIGTERM)
            try:
                srv_out, _ = srv.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv_out, _ = srv.communicate(timeout=5)
            bad_http = [
                line for line in srv_out.splitlines()
                if ('" 404 ' in line or 'Missing XML fallback' in line) and 'favicon.ico' not in line
            ]
            if bad_http:
                print(f"[PY E2E] Unexpected HTTP 404 / missing XML responses ({len(bad_http)}):")
                for line in bad_http[:30]:
                    print("  ", line)
            passed_summary = "[E2E] Failures: 0" in res_stdout and "[E2E] === E2E SUMMARY ===" in res_stdout
            if returncode != 0 or not passed_summary or bad_http:
                print("[SERVER LOG TAIL]\n" + "\n".join(srv_out.splitlines()[-60:]))
                return returncode if returncode != 0 else 1
            return 0
        finally:
            srv.send_signal(signal.SIGTERM)
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
                srv.wait()


if __name__ == "__main__":
    raise SystemExit(main())
