#!/usr/bin/env python3
"""
Zoth Comfy Cloud Asset Foundry — Zero-dependency CLI & Python client for Comfy Cloud API.
Submits API-format ComfyUI workflows (FLUX.2 Pro, Kontext, Video Loops) to https://cloud.comfy.org
using X-API-Key, polls execution status, and saves assets directly into web project directories.
"""

import argparse
import json
import os
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

__version__ = "1.1.0"

ROOT_DIR = Path(__file__).resolve().parent
WORKFLOWS_DIR = ROOT_DIR / "workflows"
DEFAULT_BASE_URL = "https://cloud.comfy.org"
ENV_FILE = Path.home() / ".config" / "zoth" / "comfy.env"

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


def save_api_key(api_key: str, env_path: Path = ENV_FILE) -> Path:
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text(f'COMFY_API_KEY="{api_key.strip()}"\n', encoding="utf-8")
    os.chmod(env_path, stat.S_IRUSR | stat.S_IWUSR)
    return env_path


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
    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE_URL, timeout: int = 30):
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
            err_body = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"Comfy Cloud HTTP {exc.code} on {method} {path}: {err_body}") from exc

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
                stem = out_path.stem if not out_path.is_dir() else Path(item["filename"]).stem
                ext = Path(item["filename"]).suffix or ".png"
                dest = target_dir / (f"{stem}_{idx}{ext}" if not out_path.is_dir() else item["filename"])
            dest.write_bytes(raw if isinstance(raw, bytes) else bytes(raw))
            saved.append(dest)
        return saved


def cmd_status(args: argparse.Namespace) -> int:
    key = load_api_key()
    base_url = os.environ.get("COMFY_BASE_URL", DEFAULT_BASE_URL)
    info = {
        "version": __version__,
        "configured": bool(key),
        "key_source": "env" if (os.environ.get("COMFY_API_KEY") or os.environ.get("COMFY_CLOUD_API_KEY")) else ("file" if ENV_FILE.exists() else "none"),
        "env_file": str(ENV_FILE),
        "base_url": base_url,
        "presets": list(PRESET_META.keys()),
        "api_keys_url": "https://platform.comfy.org/profile/api-keys",
    }
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print(f"Comfy Cloud Foundry v{__version__} | base={base_url}")
        print(f"  API Key   : {'CONFIGURED (' + info['key_source'] + ')' if key else 'MISSING — run: zoth-comfy auth <key>'}")
        print(f"  Key URL   : {info['api_keys_url']}")
        print(f"  Presets   : {', '.join(info['presets'])}")
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    path = save_api_key(args.api_key)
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
        print("Error: COMFY_API_KEY not set. Get a key at https://platform.comfy.org/profile/api-keys and run:\n  zoth-comfy auth <your-key>", file=sys.stderr)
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

    sp = sub.add_parser("auth", help="Save Comfy Cloud API key to ~/.config/zoth/comfy.env (chmod 600)")
    sp.add_argument("api_key")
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
