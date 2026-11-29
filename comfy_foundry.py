#!/usr/bin/env python3
"""
Zoth Comfy Cloud Asset Foundry — Zero-dependency CLI & Python client for Comfy Cloud API.
Submits API-format ComfyUI workflows (FLUX.2 Pro, Kontext, Video Loops) to https://cloud.comfy.org
using X-API-Key, polls execution status, verifies credentials, saves assets into web project
directories, and builds standalone Obsidian contact-sheet galleries.
"""

import argparse
import html
import json
import os
import stat
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__version__ = "1.2.0"

ROOT_DIR = Path(__file__).resolve().parent
WORKFLOWS_DIR = ROOT_DIR / "workflows"
DEFAULT_BASE_URL = "https://cloud.comfy.org"
ENV_FILE = Path.home() / ".config" / "zoth" / "comfy.env"
API_KEYS_URL = "https://platform.comfy.org/profile/api-keys"
STRIPE_COFFEE_URL = "https://buy.stripe.com/3cIfZg27PdKo2D64Ocfw40X"
SOLANA_TIP_ADDRESS = "GG2eQbVh8ut1BK6j1A2tz7pSySdLpD38BgyEhGcxdXoK"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov"}
SENSITIVE_FIELD_NAMES = {
    "api_key",
    "apikey",
    "x-api-key",
    "x_api_key",
    "comfy_api_key",
    "comfy_cloud_api_key",
    "token",
    "access_token",
    "secret",
    "password",
    "authorization",
}

PRESET_META = {
    "hero-specimen": {
        "file": "hero-specimen.json",
        "desc": "Art-directed 3D obsidian/gold/glass hero specimen (FLUX.2 Pro, 16:9 or 1:1)",
        "est_credits": "~6.3–12.7 credits/run (~$0.03–$0.06)",
    },
    "product-packshot": {
        "file": "product-packshot.json",
        "desc": "Locked-lighting studio e-commerce packshot for Hatch/Hush/POD catalogs (FLUX.2 Pro)",
        "est_credits": "~6.3 credits/run (~$0.03)",
    },
    "brand-relight": {
        "file": "brand-relight.json",
        "desc": "FLUX.1 Kontext Pro image-to-image relight & brand aesthetic transfer",
        "est_credits": "~8.4 credits/run (~$0.04)",
    },
    "hero-loop": {
        "file": "hero-loop.json",
        "desc": "Ambient 1080p UI hero video loop workflow template (Partner Video Node)",
        "est_credits": "~30–90 credits/run (~$0.14–$0.43)",
    },
    "ui-texture-tile": {
        "file": "ui-texture-tile.json",
        "desc": "Seamless dark obsidian / warm alabaster tactile surface texture (1024×1024, FLUX.2 Pro) for CSS background layers",
        "est_credits": "~6.3 credits/run (~$0.03)",
    },
    "og-social-card": {
        "file": "og-social-card.json",
        "desc": "High-craft 1200×630 OpenGraph / Twitter Card hero banner (FLUX.2 Pro) for Netlify production sites",
        "est_credits": "~6.3 credits/run (~$0.03)",
    },
    "mobile-app-icon": {
        "file": "mobile-app-icon.json",
        "desc": "Squircle-safe Obsidian + Warm Gold mobile app icon emblem (1024×1024, FLUX.2 Pro) for Zoth Bot OS / APKs / PWAs",
        "est_credits": "~6.3 credits/run (~$0.03)",
    },
    "isometric-diorama": {
        "file": "isometric-diorama.json",
        "desc": "Architectural isometric 3D diorama specimen (1344×768, FLUX.2 Pro) for Zoth Civilization / Zoth Studio v2 cards",
        "est_credits": "~6.3–9.5 credits/run (~$0.03–$0.05)",
    },
}


def load_api_key() -> Optional[str]:
    for key_name in ("COMFY_API_KEY", "COMFY_CLOUD_API_KEY"):
        val = os.environ.get(key_name, "").strip()
        if val:
            return val
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in ("COMFY_API_KEY", "COMFY_CLOUD_API_KEY"):
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    return None


def detect_key_source() -> str:
    for key_name in ("COMFY_API_KEY", "COMFY_CLOUD_API_KEY"):
        if os.environ.get(key_name, "").strip():
            return "env"
    if ENV_FILE.exists() and load_api_key():
        return "file"
    return "none"


def save_api_key(api_key: str, env_path: Optional[Path] = None) -> Path:
    if env_path is None:
        env_path = ENV_FILE
    cleaned = api_key.strip()
    if not cleaned or len(cleaned) > 512 or any(c.isspace() or ord(c) < 32 for c in cleaned):
        raise ValueError("refusing to store an empty, oversized, or whitespace-bearing API key")
    env_path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic 0600 from birth: no umask window where the key is world-readable.
    fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f'COMFY_API_KEY="{cleaned}"\n')
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    os.chmod(env_path, stat.S_IRUSR | stat.S_IWUSR)
    return env_path


def redact_secret(text: str, secret: Optional[str] = None) -> str:
    cleaned = str(text)
    candidates: List[str] = []
    if secret:
        candidates.append(secret)
    for key_name in ("COMFY_API_KEY", "COMFY_CLOUD_API_KEY"):
        env_val = os.environ.get(key_name, "").strip()
        if env_val:
            candidates.append(env_val)
    for cand in candidates:
        if cand and cand in cleaned:
            cleaned = cleaned.replace(cand, "[REDACTED]")
    return cleaned


def sanitize_metadata(obj: Any, secret: Optional[str] = None) -> Any:
    if isinstance(obj, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).strip().lower() in SENSITIVE_FIELD_NAMES:
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = sanitize_metadata(v, secret=secret)
        return sanitized
    if isinstance(obj, list):
        return [sanitize_metadata(item, secret=secret) for item in obj]
    if isinstance(obj, str):
        return redact_secret(obj, secret=secret)
    return obj


def load_workflow(preset_or_path: str) -> Dict[str, Any]:
    if preset_or_path in PRESET_META:
        wf_path = WORKFLOWS_DIR / PRESET_META[preset_or_path]["file"]
    else:
        wf_path = Path(preset_or_path).expanduser()
    if not wf_path.exists():
        raise FileNotFoundError(f"Workflow not found: {wf_path}")
    return json.loads(wf_path.read_text(encoding="utf-8"))


def inject_workflow_params(
    workflow: Dict[str, Any],
    prompt: Optional[str] = None,
    negative: Optional[str] = None,
    seed: Optional[int] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    image_url: Optional[str] = None,
) -> Dict[str, Any]:
    wf = json.loads(json.dumps(workflow))
    for _node_id, node in wf.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        title = str(node.get("_meta", {}).get("title", "")).lower()
        if prompt is not None:
            if "prompt" in inputs and isinstance(inputs["prompt"], str):
                inputs["prompt"] = prompt
            elif "text" in inputs and isinstance(inputs["text"], str) and "negative" not in title:
                inputs["text"] = prompt
        if negative is not None and "negative" in title and "text" in inputs:
            inputs["text"] = negative
        if seed is not None and "seed" in inputs:
            inputs["seed"] = int(seed)
        if width is not None and "width" in inputs:
            inputs["width"] = int(width)
        if height is not None and "height" in inputs:
            inputs["height"] = int(height)
        if image_url is not None and "image_url" in inputs:
            inputs["image_url"] = image_url
    return wf


class ComfyCloudClient:
    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE_URL, timeout: float = 30.0):
        if not api_key or len(api_key) > 512 or any(c.isspace() for c in api_key):
            raise ValueError("refusing an empty, oversized, or whitespace-bearing API key")
        try:
            parts = urllib.parse.urlparse(base_url)
        except Exception:
            raise ValueError(f"refusing unparseable Comfy endpoint: {base_url!r}")
        host = (parts.hostname or "").lower()
        # Pin to TLS except loopback dev endpoints — COMFY_BASE_URL is env-set
        # and must not silently downgrade the key transport to cleartext.
        if parts.scheme != "https" and host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"refusing non-HTTPS Comfy endpoint: {base_url!r}")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"X-API-Key": self.api_key, "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                ct = resp.headers.get("Content-Type", "")
                if "application/json" in ct or raw.startswith((b"{", b"[")):
                    return json.loads(raw.decode("utf-8"))
                return raw
        except urllib.error.HTTPError as exc:
            err_body = redact_secret(exc.read().decode("utf-8", errors="replace")[:400], self.api_key)
            raise RuntimeError(f"Comfy Cloud HTTP {exc.code} on {method} {path}: {err_body}") from exc

    def verify_auth(self, endpoints: Tuple[str, ...] = ("/api/user", "/api/queue")) -> Dict[str, Any]:
        last_result: Optional[Dict[str, Any]] = None
        for idx, endpoint in enumerate(endpoints):
            url = f"{self.base_url}{endpoint}"
            headers = {"X-API-Key": self.api_key, "Accept": "application/json"}
            req = urllib.request.Request(url, headers=headers, method="GET")
            started = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    _ = resp.read(2048)
                    latency_ms = round((time.monotonic() - started) * 1000.0, 1)
                    code = int(getattr(resp, "status", 200) or 200)
                    return {
                        "verified": True,
                        "ok": True,
                        "status": "valid",
                        "endpoint": endpoint,
                        "http_status": code,
                        "latency_ms": latency_ms,
                        "message": f"Comfy Cloud credentials verified via {endpoint} (HTTP {code}).",
                    }
            except urllib.error.HTTPError as exc:
                latency_ms = round((time.monotonic() - started) * 1000.0, 1)
                code = int(exc.code)
                if code == 404 and idx + 1 < len(endpoints):
                    continue
                if code in (401, 403):
                    return {
                        "verified": False,
                        "ok": False,
                        "status": "unauthorized",
                        "endpoint": endpoint,
                        "http_status": code,
                        "latency_ms": latency_ms,
                        "message": redact_secret(
                            f"Comfy Cloud rejected the configured API key on {endpoint} (HTTP {code}).",
                            self.api_key,
                        ),
                        "next_step": "zoth-comfy auth <KEY>",
                    }
                last_result = {
                    "verified": False,
                    "ok": False,
                    "status": "error",
                    "endpoint": endpoint,
                    "http_status": code,
                    "latency_ms": latency_ms,
                    "message": redact_secret(
                        f"Comfy Cloud returned HTTP {code} on {endpoint}.",
                        self.api_key,
                    ),
                }
                return last_result
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                latency_ms = round((time.monotonic() - started) * 1000.0, 1)
                reason = getattr(exc, "reason", exc)
                return {
                    "verified": False,
                    "ok": False,
                    "status": "error",
                    "endpoint": endpoint,
                    "http_status": None,
                    "latency_ms": latency_ms,
                    "message": redact_secret(
                        f"Unable to reach Comfy Cloud at {self.base_url}{endpoint}: {reason}",
                        self.api_key,
                    ),
                }
        return last_result or {
            "verified": False,
            "ok": False,
            "status": "error",
            "endpoint": endpoints[-1] if endpoints else None,
            "http_status": None,
            "latency_ms": None,
            "message": "Verification failed without a response from Comfy Cloud.",
        }

    def submit_prompt(self, workflow: Dict[str, Any], client_id: str = "zoth-comfy-foundry") -> str:
        res = self._request("POST", "/api/prompt", {"prompt": workflow, "client_id": client_id})
        prompt_id = res.get("prompt_id") or res.get("id")
        if not prompt_id:
            raise RuntimeError(f"No prompt_id returned by Comfy Cloud: {res}")
        return str(prompt_id)

    def poll_history(self, prompt_id: str, poll_interval: float = 2.0, max_wait: float = 300.0) -> Dict[str, Any]:
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            data = self._request("GET", f"/api/history/{urllib.parse.quote(prompt_id)}")
            if isinstance(data, dict) and prompt_id in data:
                entry = data[prompt_id]
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    raise RuntimeError(f"Comfy Cloud job {prompt_id} failed: {status}")
                if entry.get("outputs") or status.get("completed", False):
                    return entry
            time.sleep(poll_interval)
        raise TimeoutError(f"Comfy Cloud job {prompt_id} timed out after {max_wait}s")

    def download_outputs(self, history_entry: Dict[str, Any], out_path: Path) -> List[Path]:
        saved: List[Path] = []
        outputs = history_entry.get("outputs", {})
        files: List[Dict[str, Any]] = []
        for _node_id, node_out in outputs.items():
            for bucket in ("images", "videos", "gifs"):
                for item in node_out.get(bucket, []):
                    files.append(item)
        if not files:
            return saved
        out_path.parent.mkdir(parents=True, exist_ok=True)
        for idx, item in enumerate(files):
            # Server-supplied filenames are untrusted path components: strip
            # directories so a hostile payload can never escape out_path.
            safe_name = Path(str(item.get("filename", f"asset_{idx}.png"))).name or f"asset_{idx}.png"
            qs = urllib.parse.urlencode(
                {
                    "filename": item["filename"],
                    "subfolder": item.get("subfolder", ""),
                    "type": item.get("type", "output"),
                }
            )
            raw = self._request("GET", f"/api/view?{qs}")
            if len(files) == 1 and not out_path.is_dir():
                dest = out_path
            else:
                target_dir = out_path if out_path.is_dir() else out_path.parent
                stem = out_path.stem if not out_path.is_dir() else Path(safe_name).stem
                ext = Path(safe_name).suffix or ".png"
                dest = target_dir / (f"{stem}_{idx}{ext}" if not out_path.is_dir() else safe_name)
            dest.write_bytes(raw if isinstance(raw, bytes) else bytes(raw))
            saved.append(dest)
        return saved


def _format_bytes(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


def probe_image_dimensions(path: Path) -> Optional[Tuple[int, int]]:
    """Zero-dependency header probe for PNG, GIF, WebP, and JPEG dimensions."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 10:
        return None
    # PNG
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return (int(w), int(h)) if w > 0 and h > 0 else None
    # GIF
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        return (int(w), int(h)) if w > 0 and h > 0 else None
    # WebP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X":
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return (w, h)
        if chunk == b"VP8 " and len(data) >= 30:
            w, h = struct.unpack("<HH", data[26:30])
            return (w & 0x3FFF, h & 0x3FFF)
        if chunk == b"VP8L" and len(data) >= 25:
            bits = struct.unpack("<I", data[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return (w, h)
    # JPEG
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 4 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 7 <= n:
                    h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                    return (int(w), int(h)) if w > 0 and h > 0 else None
                break
            if seg_len < 2:
                break
            i += seg_len
    return None


def _extract_graph_fields(graph: Dict[str, Any]) -> Dict[str, Any]:
    prompt_val: Optional[str] = None
    width_val: Optional[int] = None
    height_val: Optional[int] = None
    seed_val: Optional[int] = None
    for _nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        title = str(node.get("_meta", {}).get("title", "")).lower()
        if prompt_val is None:
            if isinstance(inputs.get("prompt"), str) and inputs["prompt"].strip():
                prompt_val = inputs["prompt"].strip()
            elif isinstance(inputs.get("text"), str) and inputs["text"].strip() and "negative" not in title:
                prompt_val = inputs["text"].strip()
        if width_val is None and isinstance(inputs.get("width"), int):
            width_val = inputs["width"]
        if height_val is None and isinstance(inputs.get("height"), int):
            height_val = inputs["height"]
        if seed_val is None and isinstance(inputs.get("seed"), int):
            seed_val = inputs["seed"]
    return {
        "prompt": prompt_val,
        "width": width_val,
        "height": height_val,
        "seed": seed_val,
    }


def _extract_manifest_info(raw_data: Any, secret: Optional[str] = None) -> Dict[str, Any]:
    data = sanitize_metadata(raw_data, secret=secret)
    info: Dict[str, Any] = {
        "workflow": None,
        "prompt": "",
        "width": None,
        "height": None,
        "seed": None,
        "item_count": None,
        "manifest_type": "json",
    }
    if not isinstance(data, dict):
        return info

    if data.get("dry_run") and isinstance(data.get("prompt_graph"), dict):
        info["manifest_type"] = "dry-run"
        info["workflow"] = str(data.get("workflow") or "workflow")
        gf = _extract_graph_fields(data["prompt_graph"])
        info["prompt"] = gf["prompt"] or ""
        info["width"] = gf["width"]
        info["height"] = gf["height"]
        info["seed"] = gf["seed"]
        return info

    if data.get("dry_run") and isinstance(data.get("plan"), list):
        plan = data["plan"]
        info["manifest_type"] = "batch-dry-run"
        info["item_count"] = len(plan)
        if plan and isinstance(plan[0], dict):
            info["workflow"] = str(plan[0].get("workflow") or "batch")
            prompts = [str(p.get("prompt", "")).strip() for p in plan if isinstance(p, dict) and p.get("prompt")]
            info["prompt"] = " | ".join(prompts[:2])
        return info

    if isinstance(data.get("items"), list):
        items = data["items"]
        info["manifest_type"] = "batch-manifest"
        info["item_count"] = len(items)
        info["workflow"] = str(data.get("default_workflow") or "batch")
        if items and isinstance(items[0], dict):
            info["width"] = items[0].get("width") if isinstance(items[0].get("width"), int) else None
            info["height"] = items[0].get("height") if isinstance(items[0].get("height"), int) else None
            info["seed"] = items[0].get("seed") if isinstance(items[0].get("seed"), int) else None
            prompts = [str(i.get("prompt", "")).strip() for i in items if isinstance(i, dict) and i.get("prompt")]
            info["prompt"] = " | ".join(prompts[:2])
        return info

    # Direct workflow JSON or sidecar metadata dict
    if isinstance(data.get("prompt"), str):
        info["prompt"] = data["prompt"].strip()
        info["workflow"] = str(data.get("workflow")) if data.get("workflow") else None
        info["width"] = data.get("width") if isinstance(data.get("width"), int) else None
        info["height"] = data.get("height") if isinstance(data.get("height"), int) else None
        info["seed"] = data.get("seed") if isinstance(data.get("seed"), int) else None
        return info

    gf = _extract_graph_fields(data)
    if any(gf.values()):
        info["manifest_type"] = "workflow"
        info["prompt"] = gf["prompt"] or ""
        info["width"] = gf["width"]
        info["height"] = gf["height"]
        info["seed"] = gf["seed"]
    return info


def scan_gallery_assets(out_dir: Path) -> List[Dict[str, Any]]:
    secret = load_api_key()
    items: List[Dict[str, Any]] = []
    if not out_dir.exists():
        return items

    all_files: List[Path] = []
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(out_dir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if path.name.lower() == "index.html" and len(rel_parts) == 1:
            continue
        all_files.append(path)

    # Pre-parse JSON manifests/sidecars keyed by (parent, stem)
    sidecar_meta: Dict[Tuple[Path, str], Dict[str, Any]] = {}
    parsed_json_files: Dict[Path, Dict[str, Any]] = {}
    for path in all_files:
        if path.suffix.lower() != ".json":
            continue
        try:
            raw_obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw_obj = {}
        meta = _extract_manifest_info(raw_obj, secret=secret)
        parsed_json_files[path] = meta
        sidecar_meta[(path.parent, path.stem)] = meta

    for path in all_files:
        ext = path.suffix.lower()
        rel_path = path.relative_to(out_dir).as_posix()
        size_bytes = path.stat().st_size
        size_human = _format_bytes(size_bytes)

        if ext in IMAGE_EXTENSIONS:
            dims = probe_image_dimensions(path)
            sc = sidecar_meta.get((path.parent, path.stem), {})
            w = dims[0] if dims else sc.get("width")
            h = dims[1] if dims else sc.get("height")
            dim_str = f"{w}×{h}" if (w and h) else "—"
            prompt_text = redact_secret(sc.get("prompt") or "", secret)
            alt_parts = [f"Rendered asset {path.name}"]
            if dim_str != "—":
                alt_parts.append(dim_str)
            if prompt_text:
                alt_parts.append(prompt_text[:120])
            items.append(
                {
                    "kind": "image",
                    "name": path.name,
                    "rel_path": rel_path,
                    "size_bytes": size_bytes,
                    "size_human": size_human,
                    "width": w,
                    "height": h,
                    "dimensions": dim_str,
                    "workflow": sc.get("workflow") or "rendered-image",
                    "prompt": prompt_text,
                    "seed": sc.get("seed"),
                    "item_count": None,
                    "alt": " — ".join(alt_parts),
                }
            )
        elif ext in VIDEO_EXTENSIONS:
            sc = sidecar_meta.get((path.parent, path.stem), {})
            w = sc.get("width")
            h = sc.get("height")
            dim_str = f"{w}×{h}" if (w and h) else "Video"
            items.append(
                {
                    "kind": "video",
                    "name": path.name,
                    "rel_path": rel_path,
                    "size_bytes": size_bytes,
                    "size_human": size_human,
                    "width": w,
                    "height": h,
                    "dimensions": dim_str,
                    "workflow": sc.get("workflow") or "hero-loop",
                    "prompt": redact_secret(sc.get("prompt") or "", secret),
                    "seed": sc.get("seed"),
                    "item_count": None,
                    "alt": f"Rendered video {path.name}",
                }
            )
        elif ext == ".json":
            meta = parsed_json_files.get(path, {})
            w = meta.get("width")
            h = meta.get("height")
            dim_str = f"{w}×{h}" if (w and h) else (f"{meta['item_count']} items" if meta.get("item_count") else "Manifest")
            items.append(
                {
                    "kind": "manifest",
                    "name": path.name,
                    "rel_path": rel_path,
                    "size_bytes": size_bytes,
                    "size_human": size_human,
                    "width": w,
                    "height": h,
                    "dimensions": dim_str,
                    "workflow": meta.get("workflow") or meta.get("manifest_type") or "manifest",
                    "prompt": redact_secret(meta.get("prompt") or "", secret),
                    "seed": meta.get("seed"),
                    "item_count": meta.get("item_count"),
                    "alt": f"Dry-run manifest {path.name}",
                }
            )

    return items


def render_gallery_html(items: List[Dict[str, Any]], out_dir: Path) -> str:
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    img_count = sum(1 for it in items if it["kind"] == "image")
    vid_count = sum(1 for it in items if it["kind"] == "video")
    man_count = sum(1 for it in items if it["kind"] == "manifest")

    cards_html: List[str] = []
    for item in items:
        kind = item["kind"]
        name_esc = html.escape(item["name"], quote=True)
        rel_esc = html.escape(item["rel_path"], quote=True)
        workflow_esc = html.escape(str(item.get("workflow") or kind), quote=True)
        dims_esc = html.escape(str(item.get("dimensions") or "—"), quote=True)
        size_esc = html.escape(str(item.get("size_human") or ""), quote=True)
        prompt_raw = str(item.get("prompt") or "").strip()
        prompt_esc = html.escape(prompt_raw, quote=True) if prompt_raw else "No prompt metadata attached."
        alt_esc = html.escape(str(item.get("alt") or f"Asset {item['name']}"), quote=True)
        seed_pill = (
            f'<span class="pill pill-muted">seed {html.escape(str(item["seed"]), quote=True)}</span>'
            if item.get("seed") is not None
            else ""
        )

        if kind == "image":
            media_block = (
                f'<button type="button" class="media-trigger" data-src="{rel_esc}" data-title="{name_esc}" '
                f'data-meta="{dims_esc} · {workflow_esc}" aria-label="Preview {name_esc}">'
                f'<img src="{rel_esc}" alt="{alt_esc}" loading="lazy" />'
                f"</button>"
            )
            badge_label = "IMAGE"
        elif kind == "video":
            media_block = (
                f'<div class="media-video-wrap">'
                f'<video controls muted loop playsinline preload="metadata" aria-label="{alt_esc}">'
                f'<source src="{rel_esc}" />'
                f"</video></div>"
            )
            badge_label = "VIDEO"
        else:
            count_note = (
                f'<div class="manifest-count">{int(item["item_count"])} queued items</div>'
                if item.get("item_count") is not None
                else ""
            )
            media_block = (
                f'<div class="manifest-preview">'
                f'<div class="manifest-eyebrow">DRY-RUN / MANIFEST SPEC</div>'
                f'<div class="manifest-dims">{dims_esc}</div>'
                f"{count_note}"
                f'<a class="manifest-link" href="{rel_esc}" target="_blank" rel="noopener noreferrer">Inspect JSON ↗</a>'
                f"</div>"
            )
            badge_label = "MANIFEST"

        cards_html.append(
            f"""      <article class="card" data-kind="{kind}">
        <div class="card-media">
          <span class="kind-badge kind-{kind}">{badge_label}</span>
          {media_block}
        </div>
        <div class="card-body">
          <div class="card-head">
            <h2 class="card-title" title="{rel_esc}">{name_esc}</h2>
            <span class="card-size">{size_esc}</span>
          </div>
          <div class="meta-pills">
            <span class="pill pill-gold">{workflow_esc}</span>
            <span class="pill">{dims_esc}</span>
            {seed_pill}
          </div>
          <p class="card-prompt">{prompt_esc}</p>
        </div>
      </article>"""
        )

    if not cards_html:
        cards_html.append(
            """      <section class="empty-state" aria-label="Empty gallery">
        <h2>No rendered assets or dry-run manifests found yet</h2>
        <p>Generate a dry-run manifest or render an asset into this directory, then re-run <code>zoth-comfy gallery</code>.</p>
        <pre><code>zoth-comfy render mobile-app-icon --prompt "Obsidian and brushed gold emblem" --dry-run &gt; outputs/icon-dry-run.json
zoth-comfy gallery --out outputs</code></pre>
      </section>"""
        )

    dir_label = html.escape(out_dir.name or str(out_dir), quote=True)
    cards_joined = "\n".join(cards_html)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Zoth Comfy Foundry — Contact Sheet ({dir_label})</title>
  <style>
    :root {{
      --bg: #08080c;
      --surface: #111118;
      --surface-elevated: #171722;
      --border: rgba(212, 175, 55, 0.22);
      --border-strong: rgba(212, 175, 55, 0.48);
      --gold: #d4af37;
      --gold-soft: #ead08a;
      --ink: #f4f1ea;
      --muted: #a19e95;
      --radius: 14px;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background:
        radial-gradient(1200px 600px at 85% -10%, rgba(212, 175, 55, 0.11), transparent 60%),
        radial-gradient(900px 500px at 10% 10%, rgba(212, 175, 55, 0.06), transparent 55%),
        var(--bg);
      color: var(--ink);
      font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      line-height: 1.5;
      min-height: 100vh;
      overflow-x: hidden;
    }}
    .wrap {{
      width: 100%;
      max-width: 1360px;
      margin: 0 auto;
      padding: 28px 20px 48px;
    }}
    .topbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: flex-end;
      justify-content: space-between;
      gap: 18px;
      padding-bottom: 22px;
      border-bottom: 1px solid var(--border);
    }}
    .brand-eyebrow {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      letter-spacing: 0.12em;
      text-transform: uppercase;
      color: var(--gold-soft);
      margin-bottom: 6px;
    }}
    .version-tag {{
      border: 1px solid var(--border-strong);
      background: rgba(212, 175, 55, 0.12);
      color: var(--gold-soft);
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
    }}
    h1 {{
      margin: 0;
      font-size: clamp(1.5rem, 3vw, 2.25rem);
      font-weight: 700;
      letter-spacing: -0.02em;
      color: var(--ink);
    }}
    .subtitle {{
      margin: 6px 0 0;
      color: var(--muted);
      font-size: 0.94rem;
    }}
    .stats {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
    }}
    .stat {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 14px;
      min-width: 84px;
    }}
    .stat-num {{
      display: block;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 1.15rem;
      font-weight: 700;
      color: var(--gold-soft);
    }}
    .stat-lbl {{
      display: block;
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--muted);
    }}
    .controls {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin: 22px 0;
    }}
    .filters {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .filter-btn {{
      appearance: none;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--muted);
      padding: 9px 15px;
      min-height: 44px;
      border-radius: 999px;
      font-size: 0.85rem;
      font-weight: 600;
      cursor: pointer;
      transition: border-color 160ms ease, color 160ms ease, background 160ms ease;
    }}
    .filter-btn:hover,
    .filter-btn.active {{
      border-color: var(--gold);
      color: var(--bg);
      background: linear-gradient(135deg, var(--gold-soft), var(--gold));
    }}
    .timestamp {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.78rem;
      color: var(--muted);
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr));
      gap: 20px;
    }}
    .card {{
      background: linear-gradient(180deg, var(--surface-elevated), var(--surface));
      border: 1px solid var(--border);
      border-radius: var(--radius);
      overflow: hidden;
      display: flex;
      flex-direction: column;
      transition: transform 180ms ease, border-color 180ms ease;
    }}
    .card:hover {{
      transform: translateY(-2px);
      border-color: var(--border-strong);
    }}
    .card.hidden {{ display: none; }}
    .card-media {{
      position: relative;
      aspect-ratio: 16 / 10;
      background: #060609;
      border-bottom: 1px solid var(--border);
      overflow: hidden;
      display: flex;
      align-items: center;
      justify-content: center;
    }}
    .kind-badge {{
      position: absolute;
      top: 10px;
      left: 10px;
      z-index: 2;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 10px;
      letter-spacing: 0.1em;
      padding: 4px 8px;
      border-radius: 6px;
      background: rgba(8, 8, 12, 0.86);
      border: 1px solid var(--border-strong);
      color: var(--gold-soft);
    }}
    .media-trigger {{
      appearance: none;
      border: 0;
      padding: 0;
      margin: 0;
      width: 100%;
      height: 100%;
      background: transparent;
      cursor: zoom-in;
      display: block;
    }}
    .media-trigger img {{
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }}
    .media-video-wrap {{
      width: 100%;
      height: 100%;
      display: flex;
      align-items: center;
      justify-content: center;
    }}
    .media-video-wrap video {{
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }}
    .manifest-preview {{
      width: 100%;
      height: 100%;
      padding: 24px 18px 18px;
      display: flex;
      flex-direction: column;
      justify-content: center;
      align-items: flex-start;
      gap: 8px;
      background:
        repeating-linear-gradient(
          -45deg,
          rgba(212, 175, 55, 0.04),
          rgba(212, 175, 55, 0.04) 8px,
          transparent 8px,
          transparent 16px
        ),
        #0a0a10;
    }}
    .manifest-eyebrow {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 11px;
      letter-spacing: 0.1em;
      color: var(--muted);
    }}
    .manifest-dims {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 1.35rem;
      font-weight: 700;
      color: var(--gold-soft);
    }}
    .manifest-count {{
      font-size: 0.85rem;
      color: var(--ink);
    }}
    .manifest-link {{
      margin-top: 4px;
      color: var(--gold);
      font-size: 0.85rem;
      text-decoration: none;
      border-bottom: 1px solid rgba(212, 175, 55, 0.45);
    }}
    .manifest-link:hover {{ color: var(--gold-soft); }}
    .card-body {{
      padding: 15px 16px 18px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      flex: 1;
    }}
    .card-head {{
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
    }}
    .card-title {{
      margin: 0;
      font-size: 0.98rem;
      font-weight: 600;
      color: var(--ink);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .card-size {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.75rem;
      color: var(--muted);
      flex-shrink: 0;
    }}
    .meta-pills {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .pill {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.72rem;
      padding: 3px 8px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: rgba(255, 255, 255, 0.03);
      color: var(--ink);
    }}
    .pill-gold {{
      border-color: var(--border-strong);
      background: rgba(212, 175, 55, 0.14);
      color: var(--gold-soft);
    }}
    .pill-muted {{ color: var(--muted); }}
    .card-prompt {{
      margin: 0;
      font-size: 0.84rem;
      color: var(--muted);
      display: -webkit-box;
      -webkit-line-clamp: 4;
      -webkit-box-orient: vertical;
      overflow: hidden;
      word-break: break-word;
    }}
    .empty-state {{
      grid-column: 1 / -1;
      background: var(--surface);
      border: 1px dashed var(--border-strong);
      border-radius: var(--radius);
      padding: 32px 24px;
    }}
    .empty-state h2 {{ margin: 0 0 8px; font-size: 1.15rem; color: var(--gold-soft); }}
    .empty-state p {{ margin: 0 0 14px; color: var(--muted); }}
    .empty-state pre {{
      margin: 0;
      padding: 14px;
      border-radius: 10px;
      background: #07070b;
      border: 1px solid var(--border);
      overflow-x: auto;
      font-size: 0.82rem;
      color: var(--gold-soft);
    }}
    .lightbox {{
      position: fixed;
      inset: 0;
      background: rgba(5, 5, 9, 0.92);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 20px;
      z-index: 50;
    }}
    .lightbox.open {{ display: flex; }}
    .lightbox-inner {{
      max-width: min(94vw, 1120px);
      max-height: 92vh;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .lightbox-inner img {{
      max-width: 100%;
      max-height: 78vh;
      object-fit: contain;
      border-radius: 10px;
      border: 1px solid var(--border-strong);
      background: #060609;
    }}
    .lightbox-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      color: var(--ink);
      font-size: 0.9rem;
    }}
    .lightbox-close {{
      appearance: none;
      border: 1px solid var(--border-strong);
      background: var(--surface-elevated);
      color: var(--gold-soft);
      border-radius: 8px;
      padding: 8px 14px;
      min-height: 44px;
      cursor: pointer;
      font-weight: 600;
    }}
    footer {{
      margin-top: 44px;
      padding-top: 22px;
      border-top: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      gap: 10px;
      color: var(--muted);
      font-size: 0.84rem;
    }}
    .footer-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }}
    footer a {{
      color: var(--gold-soft);
      text-decoration: none;
    }}
    footer a:hover {{ text-decoration: underline; }}
    .support-bar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 12px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.78rem;
    }}
    .coffee-link {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 8px 14px;
      min-height: 40px;
      border-radius: 999px;
      border: 1px solid var(--border-strong);
      background: rgba(212, 175, 55, 0.14);
      color: var(--gold-soft);
      font-weight: 600;
    }}
    .solana-code {{
      padding: 6px 10px;
      border-radius: 8px;
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--ink);
      word-break: break-all;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div>
        <div class="brand-eyebrow">
          <span>Zoth Comfy Cloud Asset Foundry</span>
          <span class="version-tag">v{__version__}</span>
        </div>
        <h1>Obsidian Asset Contact Sheet</h1>
        <p class="subtitle">Directory: <code>{dir_label}</code> · Standalone zero-dependency gallery</p>
      </div>
      <div class="stats" aria-label="Asset totals">
        <div class="stat"><span class="stat-num">{len(items)}</span><span class="stat-lbl">Total</span></div>
        <div class="stat"><span class="stat-num">{img_count}</span><span class="stat-lbl">Images</span></div>
        <div class="stat"><span class="stat-num">{vid_count}</span><span class="stat-lbl">Videos</span></div>
        <div class="stat"><span class="stat-num">{man_count}</span><span class="stat-lbl">Manifests</span></div>
      </div>
    </header>

    <div class="controls">
      <div class="filters" role="group" aria-label="Filter assets by type">
        <button type="button" class="filter-btn active" data-filter="all">All ({len(items)})</button>
        <button type="button" class="filter-btn" data-filter="image">Images ({img_count})</button>
        <button type="button" class="filter-btn" data-filter="video">Videos ({vid_count})</button>
        <button type="button" class="filter-btn" data-filter="manifest">Manifests ({man_count})</button>
      </div>
      <span class="timestamp">Generated {generated_at}</span>
    </div>

    <main class="grid" id="asset-grid">
{cards_joined}
    </main>

    <footer>
      <div class="footer-row">
        <span>Engineered by Neal Frazier Tech (@1nc0gn30) • NullAI Platform</span>
        <span>
          <a href="https://github.com/1nc0gn30/zoth-comfy-foundry" target="_blank" rel="noopener noreferrer">GitHub</a>
          ·
          <a href="https://nullai.tech" target="_blank" rel="noopener noreferrer">nullai.tech</a>
        </span>
      </div>
      <div class="support-bar">
        <a class="coffee-link" href="{STRIPE_COFFEE_URL}" target="_blank" rel="noopener noreferrer">☕ Buy Us a Coffee</a>
        <a class="solana-code" href="solana:{SOLANA_TIP_ADDRESS}">◎ Solana Tip: {SOLANA_TIP_ADDRESS}</a>
      </div>
    </footer>
  </div>

  <div class="lightbox" id="lightbox" role="dialog" aria-modal="true" aria-label="Image preview">
    <div class="lightbox-inner">
      <img id="lightbox-img" src="" alt="Expanded asset preview" />
      <div class="lightbox-bar">
        <span id="lightbox-caption"></span>
        <button type="button" class="lightbox-close" id="lightbox-close">Close (Esc)</button>
      </div>
    </div>
  </div>

  <script>
    (function () {{
      var buttons = document.querySelectorAll('.filter-btn');
      var cards = document.querySelectorAll('.card');
      buttons.forEach(function (btn) {{
        btn.addEventListener('click', function () {{
          var target = btn.getAttribute('data-filter');
          buttons.forEach(function (b) {{ b.classList.remove('active'); }});
          btn.classList.add('active');
          cards.forEach(function (card) {{
            var kind = card.getAttribute('data-kind');
            if (target === 'all' || kind === target) {{
              card.classList.remove('hidden');
            }} else {{
              card.classList.add('hidden');
            }}
          }});
        }});
      }});

      var lb = document.getElementById('lightbox');
      var lbImg = document.getElementById('lightbox-img');
      var lbCap = document.getElementById('lightbox-caption');
      var lbClose = document.getElementById('lightbox-close');

      document.querySelectorAll('.media-trigger').forEach(function (trigger) {{
        trigger.addEventListener('click', function () {{
          var src = trigger.getAttribute('data-src') || '';
          var title = trigger.getAttribute('data-title') || '';
          var meta = trigger.getAttribute('data-meta') || '';
          lbImg.setAttribute('src', src);
          lbImg.setAttribute('alt', title || 'Expanded asset preview');
          lbCap.textContent = title + (meta ? ' · ' + meta : '');
          lb.classList.add('open');
        }});
      }});

      function closeLb() {{
        lb.classList.remove('open');
        lbImg.setAttribute('src', '');
      }}
      lbClose.addEventListener('click', closeLb);
      lb.addEventListener('click', function (ev) {{
        if (ev.target === lb) closeLb();
      }});
      document.addEventListener('keydown', function (ev) {{
        if (ev.key === 'Escape' && lb.classList.contains('open')) closeLb();
      }});
    }})();
  </script>
</body>
</html>
"""


def cmd_status(args: argparse.Namespace) -> int:
    key = load_api_key()
    key_source = detect_key_source()
    base_url = os.environ.get("COMFY_BASE_URL", DEFAULT_BASE_URL)
    info = {
        "version": __version__,
        "configured": bool(key),
        "key_source": key_source,
        "env_file": str(ENV_FILE),
        "base_url": base_url,
        "presets": list(PRESET_META.keys()),
        "api_keys_url": API_KEYS_URL,
    }
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print(f"Comfy Cloud Foundry v{__version__} | base={base_url}")
        print(f"  API Key   : {'CONFIGURED (' + info['key_source'] + ')' if key else 'MISSING — run: zoth-comfy auth <key>'}")
        print(f"  Key URL   : {info['api_keys_url']}")
        print(f"  Presets   : {', '.join(info['presets'])}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    key = load_api_key()
    key_source = detect_key_source()
    base_url = os.environ.get("COMFY_BASE_URL", DEFAULT_BASE_URL)
    if not key:
        payload: Dict[str, Any] = {
            "version": __version__,
            "configured": False,
            "verified": False,
            "ok": False,
            "status": "unconfigured",
            "key_source": "none",
            "env_file": str(ENV_FILE),
            "base_url": base_url,
            "endpoint": None,
            "http_status": None,
            "latency_ms": None,
            "message": "Comfy Cloud API key is not configured.",
            "next_step": "zoth-comfy auth <KEY>",
            "api_keys_url": API_KEYS_URL,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Comfy Cloud Verify v{__version__} | UNCONFIGURED")
            print(f"  Base URL  : {base_url}")
            print(f"  Next Step : zoth-comfy auth <KEY>")
            print(f"  Key URL   : {API_KEYS_URL}")
        return 0

    client = ComfyCloudClient(key, base_url=base_url, timeout=args.timeout)
    check = client.verify_auth()
    payload = {
        "version": __version__,
        "configured": True,
        "verified": bool(check.get("verified")),
        "ok": bool(check.get("ok")),
        "status": check.get("status", "error"),
        "key_source": key_source,
        "env_file": str(ENV_FILE),
        "base_url": base_url,
        "endpoint": check.get("endpoint"),
        "http_status": check.get("http_status"),
        "latency_ms": check.get("latency_ms"),
        "message": redact_secret(str(check.get("message", "")), key),
    }
    if check.get("next_step"):
        payload["next_step"] = check["next_step"]

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        state_label = "VERIFIED" if payload["ok"] else payload["status"].upper()
        print(f"Comfy Cloud Verify v{__version__} | {state_label}")
        print(f"  Base URL  : {base_url} (key_source={key_source})")
        print(f"  Endpoint  : {payload['endpoint']} (http={payload['http_status']}, latency={payload['latency_ms']}ms)")
        print(f"  Detail    : {payload['message']}")
        if payload.get("next_step"):
            print(f"  Next Step : {payload['next_step']}")
    return 0 if payload["ok"] else 1


def cmd_auth(args: argparse.Namespace) -> int:
    raw = args.api_key
    if raw == "-":
        # Read from stdin so the key never appears in `ps` output.
        raw = sys.stdin.read().strip()
    elif not raw:
        raw = os.environ.get("COMFY_API_KEY", "").strip() or os.environ.get("COMFY_CLOUD_API_KEY", "").strip()
    if not raw:
        print("Error: no API key given. Use `auth -` (stdin), `auth <key>`, or set COMFY_API_KEY.", file=sys.stderr)
        return 2
    try:
        path = save_api_key(raw)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(f"Saved Comfy Cloud API key (chmod 600) -> {path}")
    return 0


def cmd_presets(args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps(PRESET_META, indent=2))
        return 0
    for name, meta in PRESET_META.items():
        print(f"  {name:18s} {meta['est_credits']:34s} {meta['desc']}")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    wf = load_workflow(args.workflow)
    wf = inject_workflow_params(
        wf,
        prompt=args.prompt,
        negative=args.negative,
        seed=args.seed,
        width=args.width,
        height=args.height,
        image_url=args.image_url,
    )
    if args.dry_run:
        print(json.dumps({"dry_run": True, "workflow": args.workflow, "out": args.out, "prompt_graph": wf}, indent=2))
        return 0
    api_key = load_api_key()
    if not api_key:
        print(f"Error: COMFY_API_KEY not set. Get a key at {API_KEYS_URL} and run:\n  zoth-comfy auth <your-key>", file=sys.stderr)
        return 2
    client = ComfyCloudClient(api_key, base_url=os.environ.get("COMFY_BASE_URL", DEFAULT_BASE_URL))
    prompt_id = client.submit_prompt(wf)
    print(f"Submitted job {prompt_id} -> polling Comfy Cloud...")
    history = client.poll_history(prompt_id, poll_interval=args.poll_interval, max_wait=args.max_wait)
    saved = client.download_outputs(history, Path(args.out))
    print(json.dumps({"prompt_id": prompt_id, "saved": [str(p) for p in saved]}, indent=2))
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    items = manifest.get("items", manifest) if isinstance(manifest, dict) else manifest
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.dry_run:
        plan = []
        for idx, item in enumerate(items):
            preset = item.get("workflow", args.workflow)
            fname = item.get("filename", f"asset_{idx:03d}.png")
            plan.append({"filename": str(out_dir / fname), "workflow": preset, "prompt": item.get("prompt", "")})
        print(json.dumps({"dry_run": True, "count": len(plan), "plan": plan}, indent=2))
        return 0
    api_key = load_api_key()
    if not api_key:
        print("Error: COMFY_API_KEY not set. Run: zoth-comfy auth <your-key>", file=sys.stderr)
        return 2
    client = ComfyCloudClient(api_key, base_url=os.environ.get("COMFY_BASE_URL", DEFAULT_BASE_URL))
    results = []
    for idx, item in enumerate(items):
        wf = inject_workflow_params(
            load_workflow(item.get("workflow", args.workflow)),
            prompt=item.get("prompt"),
            seed=item.get("seed", args.seed),
            width=item.get("width"),
            height=item.get("height"),
            image_url=item.get("image_url"),
        )
        pid = client.submit_prompt(wf)
        hist = client.poll_history(pid)
        dest = out_dir / item.get("filename", f"asset_{idx:03d}.png")
        saved = client.download_outputs(hist, dest)
        results.append({"prompt_id": pid, "saved": [str(p) for p in saved]})
    print(json.dumps({"count": len(results), "results": results}, indent=2))
    return 0


def cmd_gallery(args: argparse.Namespace) -> int:
    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    items = scan_gallery_assets(out_dir)
    index_path = out_dir / "index.html"
    html_doc = render_gallery_html(items, out_dir)
    index_path.write_text(html_doc, encoding="utf-8")

    counts = {
        "total": len(items),
        "images": sum(1 for it in items if it["kind"] == "image"),
        "videos": sum(1 for it in items if it["kind"] == "video"),
        "manifests": sum(1 for it in items if it["kind"] == "manifest"),
    }
    payload = {
        "version": __version__,
        "out_dir": str(out_dir),
        "index_html": str(index_path),
        "counts": counts,
        "items": items,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Generated Obsidian contact-sheet gallery -> {index_path} "
            f"({counts['total']} assets: {counts['images']} images, {counts['videos']} videos, {counts['manifests']} manifests)"
        )
    return 0


def build_example_manifest(preset: str = "product-packshot") -> Dict[str, Any]:
    return {
        "version": __version__,
        "default_workflow": preset,
        "items": [
            {
                "filename": "hatch-obsidian-sound-lamp.png",
                "workflow": preset,
                "seed": 101,
                "width": 1024,
                "height": 1024,
                "prompt": "Minimalist Hatch-style bedside acoustic sound lamp in matte obsidian ceramic with brushed bronze ring, centered on warm alabaster seamless paper #faf9f5, softbox top-left studio lighting, crisp contact shadow, commercial e-commerce packshot, zero text, zero watermark",
            },
            {
                "filename": "hush-alabaster-diffuser.png",
                "workflow": preset,
                "seed": 102,
                "width": 1024,
                "height": 1024,
                "prompt": "Minimalist Hush-style sculpted warm alabaster stone aroma diffuser vessel with subtle fluted ridges, centered on warm ivory seamless sweep #faf9f5, soft directional studio key light, realistic tactile ceramic finish, e-commerce product packshot, zero text, zero watermark",
            },
            {
                "filename": "pod-heavyweight-studio-tote.png",
                "workflow": preset,
                "seed": 103,
                "width": 1024,
                "height": 1024,
                "prompt": "Heavyweight organic charcoal canvas POD studio tote bag with subtle woven texture, structured upright front three-quarter view centered on warm alabaster paper #faf9f5, soft diffused studio lighting, crisp stitching detail, commercial catalog packshot, zero text, zero logo",
            },
        ],
    }


def cmd_manifest_init(args: argparse.Namespace) -> int:
    manifest = build_example_manifest(preset=args.preset)
    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(manifest['items'])}-item batch manifest (preset={args.preset}) -> {out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="zoth-comfy", description="Zoth Comfy Cloud Asset Foundry CLI")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("status", help="Show Comfy Cloud config & preset status")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("verify", help="Verify Comfy Cloud API key configuration and endpoint reachability")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--timeout", type=float, default=8.0, help="HTTP timeout in seconds (default: 8.0)")
    sp.set_defaults(func=cmd_verify)

    sp = sub.add_parser("auth", help="Save Comfy Cloud API key to ~/.config/zoth/comfy.env (chmod 600)")
    sp.add_argument("api_key", nargs="?", default="", help="API key, '-' to read from stdin, or omit to use $COMFY_API_KEY")
    sp.set_defaults(func=cmd_auth)

    sp = sub.add_parser("presets", help="List built-in Comfy Cloud UI/asset workflow presets")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_presets)

    sp = sub.add_parser("render", help="Run a Comfy Cloud preset or API workflow JSON")
    sp.add_argument("workflow", help=f"Preset name ({', '.join(PRESET_META.keys())}) or path to workflow_api.json")
    sp.add_argument("--prompt", required=True)
    sp.add_argument("--negative", default=None)
    sp.add_argument("--seed", type=int, default=None)
    sp.add_argument("--width", type=int, default=None)
    sp.add_argument("--height", type=int, default=None)
    sp.add_argument("--image-url", default=None)
    sp.add_argument("--out", default="output.png")
    sp.add_argument("--poll-interval", type=float, default=2.0)
    sp.add_argument("--max-wait", type=float, default=300.0)
    sp.add_argument("--dry-run", action="store_true", help="Print resolved workflow JSON without calling Comfy Cloud")
    sp.set_defaults(func=cmd_render)

    sp = sub.add_parser("batch", help="Batch-render a JSON manifest of consistent SKUs/assets")
    sp.add_argument("manifest", help="Path to JSON manifest with items: [{filename, prompt, seed?}]")
    sp.add_argument("--workflow", default="product-packshot")
    sp.add_argument("--out-dir", default="./out")
    sp.add_argument("--seed", type=int, default=42)
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_batch)

    sp = sub.add_parser("gallery", help="Build a standalone dark-gold Obsidian HTML contact sheet for rendered outputs")
    sp.add_argument("--out", default="outputs", help="Outputs directory to scan and write index.html into (default: outputs)")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_gallery)

    sp = sub.add_parser("manifest-init", help="Write a ready-to-run 3-item Hatch/Hush/POD batch manifest JSON")
    sp.add_argument("--out", default="manifest.json", help="Output path for generated manifest JSON (default: manifest.json)")
    sp.add_argument("--preset", default="product-packshot", choices=list(PRESET_META.keys()), help="Workflow preset assigned to items (default: product-packshot)")
    sp.set_defaults(func=cmd_manifest_init)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
