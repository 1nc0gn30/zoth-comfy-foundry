# Zoth Comfy Cloud Asset Foundry (`zoth-comfy` v1.1.0)

Zero-dependency Python CLI & workflow library connecting your Zoth web projects to **Comfy Cloud** (`https://cloud.comfy.org`) and **Comfy Partner Nodes** (FLUX.2 Pro, FLUX.1 Kontext, Partner Video Loops) — zero local GPU VRAM required.

## Quick Setup (1 Minute)

1. Generate your API key at **https://platform.comfy.org/profile/api-keys**
2. Save it locally (`chmod 600 ~/.config/zoth/comfy.env`, never committed to git):
   ```bash
   zoth-comfy auth "<YOUR_COMFY_API_KEY>"
   zoth-comfy status
   ```

## Built-In UI & Brand Presets

| Preset | Purpose | Est. Cost |
| :--- | :--- | :--- |
| `hero-specimen` | 3D obsidian/gold/glass hero artwork (`1440×810`, FLUX.2 Pro) | ~6.3–12.7 credits |
| `product-packshot` | Locked-lighting studio packshots for Hatch/Hush/POD (`1024×1024`, FLUX.2 Pro) | ~6.3 credits |
| `brand-relight` | Image-to-image relight & style transfer (FLUX.1 Kontext Pro) | ~8.4 credits |
| `hero-loop` | Subtle 1080p looping hero video backdrop | ~30–90 credits |
| `ui-texture-tile` | Seamless dark obsidian / warm alabaster tactile surface texture (`1024×1024`, FLUX.2 Pro) for CSS layers | ~6.3 credits |
| `og-social-card` | High-craft `1200×630` OpenGraph / Twitter Card hero banner (FLUX.2 Pro) for Netlify sites | ~6.3 credits |

## Usage Examples

```bash
# Preview resolved workflow JSON without spending credits
zoth-comfy render hero-specimen --prompt "Brushed obsidian geometric prism, warm gold rim light" --dry-run

# Generate a ready-to-run 3-item Hatch/Hush/POD packshot batch manifest
zoth-comfy manifest-init --out manifest.json --preset product-packshot
zoth-comfy batch manifest.json --out-dir ./public/assets/products/ --dry-run

# Render a hero asset directly into a site repo
zoth-comfy render hero-specimen \
  --prompt "Sculptural obsidian and antique bronze cube, subtle studio key light, #0b0b10 backdrop" \
  --width 1440 --height 810 --seed 42 \
  --out ~/NullAITech/nullai2026/public/assets/hero-specimen.png

# Batch-render consistent multi-SKU product packshots
zoth-comfy batch manifest.json --workflow product-packshot --out-dir ./public/assets/products/

# Run any custom ComfyUI workflow exported via "Save (API Format)"
zoth-comfy render ./my_workflow_api.json --prompt "Studio glass totem" --out ./out.png
```

## Tests

```bash
pytest -v tests/test_comfy_foundry.py
```

Engineered by Neal Frazier Tech (@1nc0gn30) • NullAI Platform  
☕ [Buy Us a Coffee](https://buy.stripe.com/3cIfZg27PdKo2D64Ocfw40X) • ◎ Solana Tip: `GG2eQbVh8ut1BK6j1A2tz7pSySdLpD38BgyEhGcxdXoK`
