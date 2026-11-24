import http.server
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import comfy_foundry as cf


def test_all_workflow_presets_valid_json():
    expected_presets = {
        "hero-specimen",
        "product-packshot",
        "brand-relight",
        "hero-loop",
        "ui-texture-tile",
        "og-social-card",
    }
    assert set(cf.PRESET_META.keys()) == expected_presets
    assert len(cf.PRESET_META) == 6
    for name, meta in cf.PRESET_META.items():
        wf = cf.load_workflow(name)
        assert isinstance(wf, dict) and len(wf) >= 2
        for _node_id, node in wf.items():
            assert "class_type" in node and "inputs" in node

    tile = cf.load_workflow("ui-texture-tile")
    assert tile["1"]["class_type"] == "Flux2ProImageNode"
    assert tile["1"]["inputs"]["width"] == 1024
    assert tile["1"]["inputs"]["height"] == 1024

    og = cf.load_workflow("og-social-card")
    assert og["1"]["class_type"] == "Flux2ProImageNode"
    assert og["1"]["inputs"]["width"] == 1200
    assert og["1"]["inputs"]["height"] == 630


def test_inject_workflow_params():
    wf = cf.load_workflow("hero-specimen")
    out = cf.inject_workflow_params(wf, prompt="Custom obsidian prism", seed=999, width=1280, height=720)
    assert out["1"]["inputs"]["prompt"] == "Custom obsidian prism"
    assert out["1"]["inputs"]["seed"] == 999
    assert out["1"]["inputs"]["width"] == 1280
    assert out["1"]["inputs"]["height"] == 720
    # Original template unchanged
    assert wf["1"]["inputs"]["seed"] == 42


def test_save_and_load_api_key_permissions(tmp_path, monkeypatch):
    env_file = tmp_path / "comfy.env"
    monkeypatch.setattr(cf, "ENV_FILE", env_file)
    monkeypatch.delenv("COMFY_API_KEY", raising=False)
    monkeypatch.delenv("COMFY_CLOUD_API_KEY", raising=False)
    cf.save_api_key("test_key_12345", env_path=env_file)
    mode = stat.S_IMODE(os.stat(env_file).st_mode)
    assert mode == 0o600
    assert cf.load_api_key() == "test_key_12345"


def test_end_to_end_mock_comfy_cloud_client(tmp_path):
    received_headers = {}
    png_bytes = b"\x89PNG\r\n\x1a\nMOCK_PNG_BYTES"

    class MockComfyHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            received_headers["X-API-Key"] = self.headers.get("X-API-Key")
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            assert "prompt" in body
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"prompt_id": "job-abc-123"}).encode("utf-8"))

        def do_GET(self):
            if self.path == "/api/history/job-abc-123":
                payload = {
                    "job-abc-123": {
                        "status": {"completed": True, "status_str": "success"},
                        "outputs": {
                            "2": {"images": [{"filename": "hero.png", "subfolder": "", "type": "output"}]}
                        },
                    }
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
            elif self.path.startswith("/api/view?"):
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                self.wfile.write(png_bytes)
            else:
                self.send_response(404)
                self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockComfyHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        client = cf.ComfyCloudClient("secret-test-key", base_url=f"http://127.0.0.1:{port}")
        wf = cf.inject_workflow_params(cf.load_workflow("hero-specimen"), prompt="Test hero")
        pid = client.submit_prompt(wf)
        assert pid == "job-abc-123"
        assert received_headers["X-API-Key"] == "secret-test-key"
        hist = client.poll_history(pid, poll_interval=0.05, max_wait=5.0)
        out_file = tmp_path / "hero.png"
        saved = client.download_outputs(hist, out_file)
        assert saved == [out_file]
        assert out_file.read_bytes() == png_bytes
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_help_status_presets_and_dry_run():
    for args in (
        ["--help"],
        ["--version"],
        ["status", "--json"],
        ["presets", "--json"],
        ["render", "hero-specimen", "--prompt", "Obsidian coin", "--seed", "7", "--dry-run"],
        ["render", "ui-texture-tile", "--prompt", "Obsidian grain tile", "--seed", "11", "--dry-run"],
        ["render", "og-social-card", "--prompt", "Netlify OG hero", "--seed", "12", "--dry-run"],
    ):
        res = subprocess.run(
            [sys.executable, str(ROOT / "comfy_foundry.py"), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        if "--json" in args or "--dry-run" in args:
            parsed = json.loads(res.stdout)
            assert isinstance(parsed, dict)
            if args[0] == "presets":
                assert len(parsed) == 6


def test_manifest_init_and_batch_dry_run(tmp_path):
    manifest_path = tmp_path / "packshots.json"
    out_dir = tmp_path / "rendered"

    init_res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "comfy_foundry.py"),
            "manifest-init",
            "--out",
            str(manifest_path),
            "--preset",
            "product-packshot",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert init_res.returncode == 0, init_res.stderr
    assert manifest_path.exists()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["version"] == cf.__version__
    assert manifest["default_workflow"] == "product-packshot"
    assert len(manifest["items"]) == 3
    for item in manifest["items"]:
        assert item["workflow"] == "product-packshot"
        assert item["filename"].endswith(".png")
        assert len(item["prompt"]) > 20

    batch_res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "comfy_foundry.py"),
            "batch",
            str(manifest_path),
            "--out-dir",
            str(out_dir),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert batch_res.returncode == 0, batch_res.stderr
    plan_payload = json.loads(batch_res.stdout)
    assert plan_payload["dry_run"] is True
    assert plan_payload["count"] == 3
    assert len(plan_payload["plan"]) == 3
    for entry in plan_payload["plan"]:
        assert entry["workflow"] == "product-packshot"
        assert entry["filename"].startswith(str(out_dir))
        assert len(entry["prompt"]) > 20
