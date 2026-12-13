<div align="center">

# Zoth Comfy Cloud Asset Foundry

Zero-dependency Python CLI that connects Zoth web, mobile, and OS projects to Comfy Cloud (`https://cloud.comfy.org`) and Comfy Partner Nodes, with no local GPU VRAM required.

[![version](https://img.shields.io/badge/version-1.2.0-blue?style=flat-square)](comfy_foundry.py)
[![python](https://img.shields.io/badge/python-3.8%2B_stdlib_only-green?style=flat-square)](comfy_foundry.py)
[![license](https://img.shields.io/badge/license-MIT-lightgrey?style=flat-square)](#license)
[![deps](https://img.shields.io/badge/dependencies-zero-orange?style=flat-square)](comfy_foundry.py)

</div>

| | | | |
| :--- | :--- | :--- | :--- |
| **Version:** 1.2.0 | **Presets:** 8 workflow JSON files in `workflows/` | **Dependencies:** none (Python standard library only) | **Base URL:** `https://cloud.comfy.org` (override with `COMFY_BASE_URL`) |

## 30-Second Quickstart

1. Generate an API key at **https://platform.comfy.org/profile/api-keys**
2. Save it locally (`chmod 600 ~/.config/zoth/comfy.env`, never committed to git) and verify reachability. Prefer stdin or the environment so the key never appears in `ps` output:

```bash
printf '%s' "$COMFY_API_KEY" | zoth-comfy auth -
# ...or: zoth-comfy auth "<YOUR_COMFY_API_KEY>"
zoth-comfy status
zoth-comfy verify --json
```

```bash
# Preview a resolved workflow JSON without spending credits
zoth-comfy render mobile-app-icon --prompt "Obsidian squircle emblem with brushed gold monolith" --dry-run
```

## How It Works

```mermaid
flowchart LR
    A["API key<br/>COMFY_API_KEY or ~/.config/zoth/comfy.env"] --> B["zoth-comfy render / batch<br/>comfy_foundry.py"]
    B --> C["POST /api/prompt<br/>cloud.comfy.org"]
    C --> D["GET /api/history/{prompt_id}<br/>poll until outputs ready"]
    D --> E["GET /api/view<br/>download to --out"]
    E --> F["zoth-comfy gallery<br/>standalone index.html"]
```

## CLI & API Reference

| Command / Route | Purpose |
| :--- | :--- |
| `zoth-comfy status [--json]` | Show configured key source (`env`/`file`/`none`), base URL, and built-in presets |
| `zoth-comfy verify [--json] [--timeout 8]` | Check API key presence and validate against Comfy Cloud without echoing secrets |
| `zoth-comfy auth <KEY>` | Persist API key to `~/.config/zoth/comfy.env` (`chmod 600`); use `-` to read from stdin, or omit to use `$COMFY_API_KEY` |
| `zoth-comfy presets [--json]` | List all 8 workflow presets with credit estimates |
| `zoth-comfy render <preset\|path> --prompt ... [--dry-run]` | Execute or dry-run a single Comfy Cloud workflow; options: `--negative`, `--seed`, `--width`, `--height`, `--image-url`, `--out` (default `output.png`), `--poll-interval` (default `2.0`), `--max-wait` (default `300.0`) |
| `zoth-comfy batch <manifest.json> [--out-dir ./out] [--dry-run]` | Render each item in a batch manifest; options: `--workflow` (default `product-packshot`), `--seed` (default `42`) |
| `zoth-comfy manifest-init [--out manifest.json] [--preset ...]` | Scaffold a ready-to-run 3-item batch manifest JSON (default preset: `product-packshot`) |
| `zoth-comfy gallery [--out outputs] [--json]` | Scan rendered images/videos/dry-run JSON manifests and emit a standalone dark-gold Obsidian `index.html` contact sheet |
| `POST /api/prompt` | Submit an API-format workflow; returns `prompt_id` |
| `GET /api/history/{prompt_id}` | Poll job status and output file list |
| `GET /api/view?filename=&subfolder=&type=` | Download a rendered file |
| `GET /api/user`, `GET /api/queue` | Endpoints probed by `verify` (in order) |

## Built-In UI & Brand Presets (8)

| Preset | Purpose | Dimensions | Est. Cost |
| :--- | :--- | :--- | :--- |
| `hero-specimen` | 3D obsidian/gold/glass hero artwork (FLUX.2 Pro) | `1440×810` | ~6.3–12.7 credits |
| `product-packshot` | Locked-lighting studio packshots for Hatch/Hush/POD (FLUX.2 Pro) | `1024×1024` | ~6.3 credits |
| `brand-relight` | Image-to-image relight & style transfer (FLUX.1 Kontext Pro) | Source | ~8.4 credits |
| `hero-loop` | Subtle 1080p looping hero video backdrop (Partner Video Node) | `1920×1080` | ~30–90 credits |
| `ui-texture-tile` | Seamless dark obsidian / warm alabaster tactile surface texture for CSS layers | `1024×1024` | ~6.3 credits |
| `og-social-card` | OpenGraph / Twitter Card hero banner for Netlify sites | `1200×630` | ~6.3 credits |
| `mobile-app-icon` | Squircle-safe Obsidian + Warm Gold emblem artwork for Zoth Bot OS / APKs / PWAs | `1024×1024` | ~6.3 credits |
| `isometric-diorama` | Architectural isometric 3D diorama specimen for Zoth Civilization / Zoth Studio v2 cards | `1344×768` | ~6.3–9.5 credits |

## Usage Examples

```bash
# Verify Comfy Cloud API credentials (safe for CI/scripts, never echoes secrets)
zoth-comfy verify --json

# Preview resolved workflow JSON without spending credits
zoth-comfy render mobile-app-icon --prompt "Obsidian squircle emblem with brushed gold monolith" --dry-run
zoth-comfy render isometric-diorama --prompt "Isometric obsidian sovereign compute citadel, warm gold accents" --dry-run

# Build an offline-ready dark-gold Obsidian contact-sheet gallery from outputs/
zoth-comfy gallery --out outputs --json

# Generate a ready-to-run 3-item Hatch/Hush/POD packshot batch manifest
zoth-comfy manifest-init --out manifest.json --preset product-packshot
zoth-comfy batch manifest.json --out-dir ./public/assets/products/ --dry-run

# Render a hero asset directly into a site repo
zoth-comfy render hero-specimen \
  --prompt "Sculptural obsidian and antique bronze cube, subtle studio key light, #0b0b10 backdrop" \
  --width 1440 --height 810 --seed 42 \
  --out ~/NullAITech/nullai2026/public/assets/hero-specimen.png

# Run any custom ComfyUI workflow exported via "Save (API Format)"
zoth-comfy render ./my_workflow_api.json --prompt "Studio glass totem" --out ./out.png
```

## Tests

```bash
/opt/zothos-ai-env/bin/pytest -v tests/test_comfy_foundry.py
```

> Note: the suite includes mock-HTTP end-to-end tests that bind `127.0.0.1`; in sandboxed or proxy-only shells those two cases return `502` from the egress proxy while the remaining 11 pass.

## Repository Layout

<details>
<summary>Click to expand</summary>

```
zoth-comfy-foundry/
├── comfy_foundry.py          # CLI + client (prog: zoth-comfy, v1.2.0)
├── README.md
├── workflows/                # 8 API-format preset graphs
│   ├── hero-specimen.json
│   ├── product-packshot.json
│   ├── brand-relight.json
│   ├── hero-loop.json
│   ├── ui-texture-tile.json
│   ├── og-social-card.json
│   ├── mobile-app-icon.json
│   └── isometric-diorama.json
└── tests/
    └── test_comfy_foundry.py # 13 tests (presets, auth, verify, gallery, batch)
```

Key paths: key file `~/.config/zoth/comfy.env` (`chmod 600`) · key env vars `COMFY_API_KEY` / `COMFY_CLOUD_API_KEY` · base URL override `COMFY_BASE_URL` · default render output `output.png` · default batch dir `./out` · gallery input/output dir `outputs/` with generated `index.html`.

</details>

## License

MIT — Engineered by Neal Frazier Tech (@1nc0gn30) • NullAI Platform ([nullai.tech](https://nullai.tech) · [1nc0gn30/zoth-comfy-foundry](https://github.com/1nc0gn30/zoth-comfy-foundry))

☕ [Buy Us a Coffee](https://buy.stripe.com/3cIfZg27PdKo2D64Ocfw40X) • ◎ Solana Tip: `GG2eQbVh8ut1BK6j1A2tz7pSySdLpD38BgyEhGcxdXoK`
