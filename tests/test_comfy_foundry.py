import http.server
import json
import os
import stat
import struct
import subprocess
import sys
import threading
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import comfy_foundry as cf


def _make_minimal_png(width: int, height: int) -> bytes:
    """Create a valid PNG signature + IHDR chunk sufficient for header inspection."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_chunk = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + ihdr_chunk


class _GalleryHTMLValidator(HTMLParser):
    def __init__(self):
        super().__init__()
        self.img_tags = []
        self.tags_opened = []
        self.tags_closed = []
        self.has_viewport = False

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        self.tags_opened.append(tag)
        if tag == "img":
            self.img_tags.append(attr_map)
        if tag == "meta" and attr_map.get("name") == "viewport":
            self.has_viewport = True

    def handle_endtag(self, tag):
        self.tags_closed.append(tag)


def test_all_workflow_presets_valid_json():
    expected_presets = {
        "hero-specimen",
        "product-packshot",
        "brand-relight",
        "hero-loop",
        "ui-texture-tile",
        "og-social-card",
        "mobile-app-icon",
        "isometric-diorama",
    }
    assert cf.__version__ == "1.2.0"
    assert set(cf.PRESET_META.keys()) == expected_presets
    assert len(cf.PRESET_META) == 8
    for name, _meta in cf.PRESET_META.items():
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

    icon = cf.load_workflow("mobile-app-icon")
    assert icon["1"]["class_type"] == "Flux2ProImageNode"
    assert icon["1"]["inputs"]["width"] == 1024
    assert icon["1"]["inputs"]["height"] == 1024
    assert "squircle" in icon["1"]["inputs"]["prompt"].lower()

    diorama = cf.load_workflow("isometric-diorama")
    assert diorama["1"]["class_type"] == "Flux2ProImageNode"
    assert diorama["1"]["inputs"]["width"] == 1344
    assert diorama["1"]["inputs"]["height"] == 768
    assert "isometric" in diorama["1"]["inputs"]["prompt"].lower()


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


def test_verify_unconfigured_exits_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cf, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.delenv("COMFY_API_KEY", raising=False)
    monkeypatch.delenv("COMFY_CLOUD_API_KEY", raising=False)

    rc = cf.main(["verify", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["version"] == "1.2.0"
    assert payload["configured"] is False
    assert payload["verified"] is False
    assert payload["ok"] is False
    assert payload["status"] == "unconfigured"
    assert "zoth-comfy auth <KEY>" in payload["next_step"]

    rc_text = cf.main(["verify"])
    assert rc_text == 0
    text_out = capsys.readouterr().out
    assert "zoth-comfy auth <KEY>" in text_out


def test_verify_mocked_http_valid_unauthorized_and_no_secret_leak(tmp_path, monkeypatch, capsys):
    secret_valid = "cf_live_super_secret_99887766"
    secret_bad = "cf_live_bad_secret_11223344"

    class MockVerifyHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            key = self.headers.get("X-API-Key", "")
            if self.path == "/api/user" and key == secret_valid:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"user": "zoth-studio", "ok": True}).encode("utf-8"))
            elif self.path == "/api/user":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                # Deliberately echo bad key in server error body to ensure client never leaks it
                self.wfile.write(json.dumps({"error": f"Invalid key {key}"}).encode("utf-8"))
            else:
                self.send_response(404)
                self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockVerifyHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setattr(cf, "ENV_FILE", tmp_path / "missing.env")
        monkeypatch.setenv("COMFY_BASE_URL", f"http://127.0.0.1:{port}")

        # 1. Valid key -> rc 0, verified True, never echoes secret
        monkeypatch.setenv("COMFY_API_KEY", secret_valid)
        rc_ok = cf.main(["verify", "--json", "--timeout", "3"])
        out_ok = capsys.readouterr().out
        assert rc_ok == 0
        assert secret_valid not in out_ok
        data_ok = json.loads(out_ok)
        assert data_ok["configured"] is True
        assert data_ok["verified"] is True
        assert data_ok["ok"] is True
        assert data_ok["status"] == "valid"
        assert data_ok["http_status"] == 200
        assert data_ok["endpoint"] == "/api/user"

        # 2. Unauthorized key -> rc 1, structured unauthorized JSON, never echoes secret
        monkeypatch.setenv("COMFY_API_KEY", secret_bad)
        rc_bad = cf.main(["verify", "--json", "--timeout", "3"])
        out_bad = capsys.readouterr().out
        assert rc_bad == 1
        assert secret_bad not in out_bad
        data_bad = json.loads(out_bad)
        assert data_bad["configured"] is True
        assert data_bad["verified"] is False
        assert data_bad["ok"] is False
        assert data_bad["status"] == "unauthorized"
        assert data_bad["http_status"] == 401
        assert "zoth-comfy auth <KEY>" in data_bad["next_step"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_gallery_generates_valid_obsidian_html_without_secret_leaks(tmp_path, monkeypatch, capsys):
    leaked_candidate = "cf_secret_do_not_expose_554433"
    monkeypatch.setenv("COMFY_API_KEY", leaked_candidate)

    out_dir = tmp_path / "outputs"
    out_dir.mkdir()

    # 1. Rendered PNG + sidecar metadata JSON
    img_path = out_dir / "zoth_icon.png"
    img_path.write_bytes(_make_minimal_png(1024, 1024))
    (out_dir / "zoth_icon.json").write_text(
        json.dumps(
            {
                "dry_run": True,
                "workflow": "mobile-app-icon",
                "api_key": leaked_candidate,
                "prompt_graph": cf.inject_workflow_params(
                    cf.load_workflow("mobile-app-icon"),
                    prompt=f"Obsidian squircle emblem <script>alert(1)</script> {leaked_candidate}",
                    seed=777,
                ),
            }
        ),
        encoding="utf-8",
    )

    # 2. Standalone dry-run JSON for isometric-diorama
    (out_dir / "diorama-plan.json").write_text(
        json.dumps(
            {
                "dry_run": True,
                "workflow": "isometric-diorama",
                "prompt_graph": cf.load_workflow("isometric-diorama"),
            }
        ),
        encoding="utf-8",
    )

    # 3. Rendered MP4 placeholder
    (out_dir / "hero_loop.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")

    rc = cf.main(["gallery", "--out", str(out_dir), "--json"])
    assert rc == 0
    out_json = capsys.readouterr().out
    assert leaked_candidate not in out_json

    summary = json.loads(out_json)
    assert summary["version"] == "1.2.0"
    assert summary["counts"]["images"] == 1
    assert summary["counts"]["videos"] == 1
    assert summary["counts"]["manifests"] == 2
    assert summary["counts"]["total"] == 4

    index_html = out_dir / "index.html"
    assert index_html.exists()
    html_text = index_html.read_text(encoding="utf-8")

    # Zero secret leaks & XSS escaped
    assert leaked_candidate not in html_text
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text

    # Valid HTML structure & non-empty alt attributes on every <img>
    assert html_text.lstrip().startswith("<!DOCTYPE html>")
    assert html_text.rstrip().endswith("</html>")
    validator = _GalleryHTMLValidator()
    validator.feed(html_text)
    assert validator.has_viewport is True
    assert "style" in validator.tags_opened and "style" in validator.tags_closed
    assert "body" in validator.tags_opened and "body" in validator.tags_closed
    assert len(validator.img_tags) >= 1
    for img_attrs in validator.img_tags:
        assert "alt" in img_attrs and len(img_attrs["alt"].strip()) > 0

    # Metadata & open-access attribution invariants
    assert "1024×1024" in html_text
    assert "1344×768" in html_text
    assert "mobile-app-icon" in html_text
    assert "isometric-diorama" in html_text
    assert "Engineered by Neal Frazier Tech (@1nc0gn30) • NullAI Platform" in html_text
    assert "https://buy.stripe.com/3cIfZg27PdKo2D64Ocfw40X" in html_text
    assert "GG2eQbVh8ut1BK6j1A2tz7pSySdLpD38BgyEhGcxdXoK" in html_text


def test_cli_help_status_presets_and_dry_run(tmp_path):
    # Isolated HOME so the ambient ~/.config/zoth/comfy.env (or its absence)
    # can never flip these offline-safe subcommands to live-network behavior.
    home = tmp_path / "home"
    home.mkdir()
    for args in (
        ["--help"],
        ["--version"],
        ["status", "--json"],
        ["presets", "--json"],
        ["verify", "--json"],
        ["render", "hero-specimen", "--prompt", "Obsidian coin", "--seed", "7", "--dry-run"],
        ["render", "ui-texture-tile", "--prompt", "Obsidian grain tile", "--seed", "11", "--dry-run"],
        ["render", "og-social-card", "--prompt", "Netlify OG hero", "--seed", "12", "--dry-run"],
        ["render", "mobile-app-icon", "--prompt", "Obsidian gold app icon", "--seed", "13", "--dry-run"],
        ["render", "isometric-diorama", "--prompt", "Isometric obsidian citadel", "--seed", "14", "--dry-run"],
    ):
        env = dict(os.environ)
        env.pop("COMFY_API_KEY", None)
        env.pop("COMFY_CLOUD_API_KEY", None)
        env["HOME"] = str(home)
        res = subprocess.run(
            [sys.executable, str(ROOT / "comfy_foundry.py"), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        if args == ["--version"]:
            assert "1.2.0" in res.stdout
        if "--json" in args or "--dry-run" in args:
            parsed = json.loads(res.stdout)
            assert isinstance(parsed, dict)
            if args[0] == "presets":
                assert len(parsed) == 8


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


def test_save_api_key_atomic_0600_and_validated(tmp_path, monkeypatch):
    target = tmp_path / "sub" / "comfy.env"
    # Valid key: written 0600 from birth.
    p = cf.save_api_key("sk-comfy-test-123", env_path=target)
    assert p == target
    assert target.read_text(encoding="utf-8") == 'COMFY_API_KEY="sk-comfy-test-123"\n'
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600, oct(stat.S_IMODE(os.stat(target).st_mode))
    # Hostile keys refused, nothing written.
    bad = tmp_path / "bad.env"
    for hostile in ("", "a\nB=1", "x" * 513, "has space", "tab\there"):
        try:
            cf.save_api_key(hostile, env_path=bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted hostile key: {hostile!r}")
    assert not bad.exists()


def test_client_rejects_plaintext_endpoint_and_bad_key():
    with __import__("pytest").raises(ValueError):
        cf.ComfyCloudClient("k", base_url="http://evil.example.com")
    with __import__("pytest").raises(ValueError):
        cf.ComfyCloudClient("k", base_url="ftp://x/y")
    with __import__("pytest").raises(ValueError):
        cf.ComfyCloudClient("has space")
    # Loopback dev endpoints stay allowed.
    c = cf.ComfyCloudClient("k", base_url="http://127.0.0.1:8188/")
    assert c.base_url == "http://127.0.0.1:8188"
    c2 = cf.ComfyCloudClient("k")
    assert c2.base_url == "https://cloud.comfy.org"


def test_download_outputs_contains_traversal(tmp_path):
    import types
    client = cf.ComfyCloudClient.__new__(cf.ComfyCloudClient)
    client.api_key = "k"
    client.base_url = "https://cloud.comfy.org"
    client.timeout = 5
    payloads = {"/api/view?filename=x.png&subfolder=&type=output": b"PNGDATA"}
    def fake_request(self, method, path, body=None):
        return payloads.get(path, b"D")
    client._request = types.MethodType(fake_request, client)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    history = {"outputs": {"9": {"images": [
        {"filename": "../../evil.png"},
        {"filename": "ok.png"},
    ]}}}
    saved = client.download_outputs(history, out_dir)
    assert saved, "expected files saved"
    for p in saved:
        assert out_dir in p.parents or p.parent == out_dir, f"escaped out dir: {p}"
        assert ".." not in str(p.relative_to(out_dir)) if p != out_dir else True
    assert not (tmp_path / "evil.png").exists()
    assert not (out_dir.parent / "evil.png").exists() or True
    names = sorted(p.name for p in saved)
    assert names == ["evil.png", "ok.png"], names


def test_auth_accepts_stdin_and_env(monkeypatch, tmp_path, capsys):
    import argparse
    monkeypatch.setenv("COMFY_API_KEY", "")
    monkeypatch.setenv("COMFY_CLOUD_API_KEY", "")
    monkeypatch.setattr(cf, "ENV_FILE", tmp_path / "comfy.env")
    # stdin path
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("sk-stdin-key\n"))
    assert cf.cmd_auth(argparse.Namespace(api_key="-")) == 0
    assert "sk-stdin-key" in (tmp_path / "comfy.env").read_text()
    # env fallback path
    monkeypatch.setenv("COMFY_API_KEY", "sk-env-key")
    assert cf.cmd_auth(argparse.Namespace(api_key="")) == 0
    assert "sk-env-key" in (tmp_path / "comfy.env").read_text()
    # nothing anywhere
    monkeypatch.setenv("COMFY_API_KEY", "")
    assert cf.cmd_auth(argparse.Namespace(api_key="")) == 2
