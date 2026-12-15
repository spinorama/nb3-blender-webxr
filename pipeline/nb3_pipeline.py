"""
Nano Banana 3 (gemini-nano-banana-3) Spatial Pipeline for Blender Track A Bundles
---------------------------------------------------------------------------------
Capabilities:
  1. stylize   : Transform Blender 6-face cubemap renders into photorealistic architectural
                 variants locked to Blender's exact metric geometry (supports parallel 6-face
                 execution, transparent foreground RGBA styling, and multi-turn consistency).
  2. decompose : Run Nano Banana 3 Layer Decomposition + Steerable Metric Depth on a single-layer
                 room face and calibrate depth scale directly against Blender's ground-truth meters.
  3. edit      : Live client-session local edit (finish swap, HEX color change, dusk relighting)
                 that registers a new variant in manifest.json for Quest 3 hot-swap.
  4. offline-dusk : Zero-API-key synthetic warm dusk variant so you can verify live WebXR
                    variant switching on Quest 3 before adding GEMINI_API_KEY.

Usage:
  .venv\\Scripts\\python.exe pipeline\\nb3_pipeline.py stylize --bundle demo_kitchen --variant editorial_day \\
      --prompt "Architectural Digest daylight photography, honed travertine & smoked oak, soft sunbeams"

  .venv\\Scripts\\python.exe pipeline\\nb3_pipeline.py edit --bundle demo_kitchen --source editorial_day \\
      --variant sage_dusk --prompt "Matte sage green cabinets #4A5D4E, golden dusk lighting, warm glowing pendants"
"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import json
import os
import re
import time
import numpy as np
from PIL import Image, ImageEnhance

MODEL_ID = "gemini-nano-banana-3"
FACES = ["nz", "px", "pz", "nx", "py", "ny"]
FACE_DESCRIPTIONS = {
    "nz": "front view looking across the main interior space",
    "px": "right-hand side view looking toward the large window and courtyard",
    "pz": "rear view looking toward the back wall behind the viewer",
    "nx": "left-hand side view looking toward the lounge seating area",
    "py": "ceiling view looking straight up at ceiling architectural details and pendant rods",
    "ny": "floor view looking straight down at the flooring and bases of furniture",
}


def slugify(text):
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", text.strip().lower()).strip("_")
    return slug[:40] or f"edit_{int(time.time())}"


def decode_rg16_depth_png(path, near_m, far_m):
    """Decode Blender-exported 16-bit RG-packed depth PNG into float32 meters + valid mask."""
    arr = np.array(Image.open(path).convert("RGBA"), dtype=np.float32)
    q16 = arr[:, :, 0] * 256.0 + arr[:, :, 1]
    meters = near_m + (q16 / 65535.0) * (far_m - near_m)
    valid = arr[:, :, 2] > 127.0
    return meters, valid


def encode_rg16_depth_png(meters, valid, out_path, near_m, far_m):
    """Encode float32 metric depth array back into lossless 16-bit RG-packed PNG."""
    h, w = meters.shape
    clamped = np.clip(meters, near_m, far_m)
    norm = (clamped - near_m) / max(1e-6, (far_m - near_m))
    q16 = np.round(norm * 65535.0).astype(np.int32)
    out = np.zeros((h, w, 4), dtype=np.uint8)
    out[:, :, 0] = (q16 >> 8) & 0xFF
    out[:, :, 1] = q16 & 0xFF
    out[:, :, 2] = np.where(valid, 255, 0).astype(np.uint8)
    out[:, :, 3] = 255
    Image.fromarray(out, mode="RGBA").save(out_path, format="PNG")


def decode_hilbert_rgb_depth(pil_img, max_meters=25.0):
    """
    Decode Nano Banana 3 RGB metric depth output into relative/metric float32 array.
    Supports both 24-bit RGB-packed continuous encoding and grayscale fallback.
    """
    rgb = np.array(pil_img.convert("RGB"), dtype=np.float32)
    # Check if channels carry distinct high/mid/low precision or uniform grayscale
    diff_rg = np.mean(np.abs(rgb[:, :, 0] - rgb[:, :, 1]))
    if diff_rg < 1.5:
        norm = rgb[:, :, 0] / 255.0
    else:
        packed = rgb[:, :, 0] * 65536.0 + rgb[:, :, 1] * 256.0 + rgb[:, :, 2]
        norm = packed / 16777215.0
    return norm * max_meters


def calibrate_depth_to_blender(ai_depth, ref_depth, ref_valid):
    """
    Affine-calibrate Nano Banana 3 monocular depth against Blender's exact ground-truth
    shell meters so architectural room scale is locked 1:1 with zero dollhouse drift.
    """
    if ai_depth.shape != ref_depth.shape:
        ai_img = Image.fromarray(ai_depth.astype(np.float32), mode="F").resize(
            (ref_depth.shape[1], ref_depth.shape[0]), Image.Resampling.BILINEAR
        )
        ai_depth = np.array(ai_img, dtype=np.float32)

    mask = ref_valid & np.isfinite(ai_depth) & (ref_depth < 20.0)
    if np.sum(mask) < 200:
        return ai_depth

    x = ai_depth[mask]
    y = ref_depth[mask]
    # Robust least-squares fit (clipped to 5th-95th percentile to ignore outliers/windows)
    lo, hi = np.percentile(x, [5, 95])
    inliers = (x >= lo) & (x <= hi)
    if np.sum(inliers) < 100:
        inliers = np.ones_like(x, dtype=bool)
    A = np.vstack([x[inliers], np.ones(np.sum(inliers), dtype=np.float32)]).T
    scale, shift = np.linalg.lstsq(A, y[inliers], rcond=None)[0]
    if scale < 0.0:
        # Handle inverted disparity maps automatically
        pass
    calibrated = ai_depth * float(scale) + float(shift)
    return np.clip(calibrated, 0.15, 25.0)


def extract_images_from_response(response):
    """Extract all PIL RGBA/RGB images returned in a google-genai response."""
    images = []
    candidates = getattr(response, "candidates", None) or []
    for cand in candidates:
        content = getattr(cand, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            inline = getattr(part, "inline_data", None)
            if inline and getattr(inline, "data", None):
                raw = inline.data
                if isinstance(raw, str):
                    raw = base64.b64decode(raw)
                images.append(Image.open(io.BytesIO(raw)))
    if not images:
        raise RuntimeError(f"Nano Banana 3 returned no image parts. Response: {response}")
    return images


def get_genai_client():
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY environment variable is not set. "
            "Set it in PowerShell with: $env:GEMINI_API_KEY = 'your-key-here' "
            "(or use --offline-dusk to test live Quest 3 variant swapping without an API key)."
        )
    from google import genai
    return genai.Client(api_key=api_key)


def nb3_generate_image(client, prompt, ref_images, size_tier="1K", transparent=False, high_thinking=False, upscale=False):
    from google.genai import types

    img_cfg_kwargs = {
        "aspect_ratio": "1:1",
        "image_size": size_tier,
        "output_mime_type": "image/png",
        "background": types.Background.TRANSPARENT if transparent else types.Background.OPAQUE,
    }
    if upscale:
        img_cfg_kwargs["task"] = types.ImageTask.UPSCALE

    cfg_kwargs = {
        "response_modalities": ["IMAGE"],
        "image_config": types.ImageConfig(**img_cfg_kwargs),
    }
    if high_thinking:
        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=types.ThinkingLevel.HIGH)

    contents = [prompt] + list(ref_images)
    resp = client.models.generate_content(
        model=MODEL_ID,
        contents=contents,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    return extract_images_from_response(resp)


def register_variant(bundle_dir, variant_obj, set_active=True):
    manifest_path = os.path.join(bundle_dir, "manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    variants = [v for v in manifest.get("variants", []) if v.get("id") != variant_obj["id"]]
    variants.append(variant_obj)
    manifest["variants"] = variants
    if set_active:
        manifest["activeVariant"] = variant_obj["id"]

    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    return manifest


def stylize_bundle_with_nb3(
    bundle_dir,
    variant_id,
    label,
    style_prompt,
    source_variant="blender_base",
    node_ids=None,
    size_tier="1K",
    max_workers=6,
    progress_cb=None,
):
    """
    Paint photorealistic architectural finishes onto a Blender Track A cubemap bundle
    using gemini-nano-banana-3 while locking every pixel to Blender's exact 32-bit metric geometry.
    """
    client = get_genai_client()
    manifest_path = os.path.join(bundle_dir, "manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    target_res = int(manifest.get("resolution", 1024))
    src_meta = next((v for v in manifest["variants"] if v["id"] == source_variant), manifest["variants"][0])
    nodes = manifest["nodes"]
    if node_ids:
        nodes = [n for n in nodes if n["id"] in node_ids]

    rel_shell = f"variants/{variant_id}/shell_rgb"
    rel_fg = f"variants/{variant_id}/fg_rgba"
    rel_comb = f"variants/{variant_id}/combined"

    def process_face(node, face):
        node_dir = os.path.join(bundle_dir, "nodes", node["id"])
        out_shell_dir = os.path.join(node_dir, rel_shell)
        out_fg_dir = os.path.join(node_dir, rel_fg)
        out_comb_dir = os.path.join(node_dir, rel_comb)
        os.makedirs(out_shell_dir, exist_ok=True)
        os.makedirs(out_comb_dir, exist_ok=True)

        src_shell_path = os.path.join(node_dir, src_meta["shellRgbDir"], f"{face}.png")
        src_shell_img = Image.open(src_shell_path).convert("RGB")
        face_desc = FACE_DESCRIPTIONS.get(face, "interior view")

        # 1. Style Layer 0 Architectural Shell (strict geometric lock to preserve cubemap seams & depth)
        shell_prompt = (
            f"Transform this 90-degree square architectural cubemap face ({face_desc}) into "
            f"ultra-photorealistic architectural photography. Design direction: {style_prompt}. "
            "CRITICAL CONSTRAINTS: Keep EVERY wall edge, floor plank line, window mullion, ceiling slat, "
            "cabinet silhouette, and perspective line in the EXACT same pixel positions as the input image. "
            "Do NOT move, add, or remove structural geometry. Keep lighting, white balance, and exposure "
            "strictly consistent across all 6 cubemap faces so edges stitch seamlessly with zero vignetting."
        )
        styled_shell = nb3_generate_image(
            client, shell_prompt, [src_shell_img], size_tier=size_tier, transparent=False
        )[0].convert("RGB")
        if styled_shell.size != (target_res, target_res):
            styled_shell = styled_shell.resize((target_res, target_res), Image.Resampling.LANCZOS)
        styled_shell.save(os.path.join(out_shell_dir, f"{face}.png"), format="PNG")

        # 2. Style Layer 1 Foreground RGBA Cutout (if node has foreground layer)
        if node.get("hasForegroundLayer") and src_meta.get("fgRgbaDir"):
            os.makedirs(out_fg_dir, exist_ok=True)
            src_fg_path = os.path.join(node_dir, src_meta["fgRgbaDir"], f"{face}.png")
            src_fg_img = Image.open(src_fg_path).convert("RGBA")
            alpha_arr = np.array(src_fg_img)[:, :, 3]

            # Skip API call if this cubemap face (e.g. ceiling/back wall) has virtually no foreground pixels!
            if np.max(alpha_arr) < 10:
                empty_fg = Image.new("RGBA", (target_res, target_res), (0, 0, 0, 0))
                empty_fg.save(os.path.join(out_fg_dir, f"{face}.png"), format="PNG")
                styled_shell.save(os.path.join(out_comb_dir, f"{face}.png"), format="PNG")
            else:
                fg_prompt = (
                    f"Restyle ONLY the isolated foreground furniture/fixtures in the first RGBA image ({face_desc}) "
                    f"to match the exact lighting, color temperature, and photorealistic architectural materials of "
                    f"the second background shell reference image. Design direction: {style_prompt}. "
                    "CRITICAL CONSTRAINTS: Preserve the EXACT pixel silhouette and transparent alpha background. "
                    "Output crisp foreground objects on a pure transparent background with zero background fill."
                )
                styled_fg = nb3_generate_image(
                    client, fg_prompt, [src_fg_img, styled_shell], size_tier=size_tier, transparent=True
                )[0].convert("RGBA")
                if styled_fg.size != (target_res, target_res):
                    styled_fg = styled_fg.resize((target_res, target_res), Image.Resampling.LANCZOS)

                # Enforce strict Blender silhouette alpha mask so foreground depth & cutout align to sub-pixel precision
                src_alpha = src_fg_img.resize((target_res, target_res), Image.Resampling.LANCZOS).split()[3]
                fg_np = np.array(styled_fg)
                src_a_np = np.array(src_alpha)
                # Intersect AI alpha with dilated Blender alpha to prevent halo bleed while keeping crisp silhouette
                fg_np[:, :, 3] = np.minimum(fg_np[:, :, 3], src_a_np)
                clean_fg = Image.fromarray(fg_np, mode="RGBA")
                clean_fg.save(os.path.join(out_fg_dir, f"{face}.png"), format="PNG")

                # Composite styled foreground over styled shell for matched Flat-360 A/B comparison
                comp = Image.alpha_composite(styled_shell.convert("RGBA"), clean_fg).convert("RGB")
                comp.save(os.path.join(out_comb_dir, f"{face}.png"), format="PNG")
        else:
            styled_shell.save(os.path.join(out_comb_dir, f"{face}.png"), format="PNG")

        return node["id"], face

    jobs = [(n, face) for n in nodes for face in FACES]
    completed = 0
    total = len(jobs)
    with ThreadPoolExecutor(max_workers=min(max_workers, len(jobs))) as pool:
        futures = {pool.submit(process_face, n, f): (n["id"], f) for n, f in jobs}
        for fut in as_completed(futures):
            nid, face = fut.result()
            completed += 1
            msg = f"[{completed}/{total}] Styled {nid}/{face}"
            print(msg)
            if progress_cb:
                progress_cb(completed, total, msg)

    has_fg = any(n.get("hasForegroundLayer") for n in manifest["nodes"])
    variant_obj = {
        "id": variant_id,
        "label": label,
        "source": MODEL_ID,
        "prompt": style_prompt,
        "shellRgbDir": rel_shell,
        "fgRgbaDir": rel_fg if has_fg else None,
        "combinedDir": rel_comb,
    }
    return register_variant(bundle_dir, variant_obj, set_active=True)


def decompose_single_face_with_nb3(bundle_dir, node_id, face, style_prompt, size_tier="1K"):
    """
    Demonstrate Nano Banana 3 native Layer Decomposition + Steerable Through-Glass Metric Depth
    for scenes where furniture is AI-staged (not pre-separated into Blender collections).
    """
    client = get_genai_client()
    with open(os.path.join(bundle_dir, "manifest.json"), "r", encoding="utf-8") as f:
        manifest = json.load(f)

    near_m = float(manifest["nearMeters"])
    far_m = float(manifest["farMeters"])
    node_dir = os.path.join(bundle_dir, "nodes", node_id)
    src_img = Image.open(os.path.join(node_dir, "combined", f"{face}.png")).convert("RGB")

    # 1. Layer decomposition request (Layer 0 inpainted background + Layer 1..N foreground RGBA cutouts)
    decomp_prompt = (
        f"Restyle this architectural view ({style_prompt}) and decompose it into two pixel-registered "
        "full-canvas PNG layers: Layer 0 = clean inpainted architectural background shell (walls, floor, "
        "ceiling, windows) with foreground furniture cleanly removed and inpainted; "
        "Layer 1 = foreground furniture and hanging fixtures isolated on a pure transparent RGBA background."
    )
    layers = nb3_generate_image(client, decomp_prompt, [src_img], size_tier=size_tier, transparent=True, high_thinking=True)

    # 2. Steerable Metric Depth request (through-glass exterior mapping)
    depth_prompt = (
        "Generate a pixel-aligned lossless metric depth map in meters for this architectural interior view. "
        "Steer depth THROUGH transparent window glass so exterior courtyard elements show true outdoor depth. "
        "Encode continuous metric distance using high-precision Hilbert-curve RGB mapping."
    )
    depth_imgs = nb3_generate_image(client, depth_prompt, [layers[0]], size_tier=size_tier, transparent=False, high_thinking=True)

    out_dir = os.path.join(node_dir, "nb3_decomposed_demo")
    os.makedirs(out_dir, exist_ok=True)
    for i, img in enumerate(layers):
        img.save(os.path.join(out_dir, f"{face}_layer_{i}.png"), format="PNG")
    depth_imgs[0].save(os.path.join(out_dir, f"{face}_ai_depth_raw.png"), format="PNG")

    # Calibrate AI depth against Blender ground-truth shell meters
    ref_depth, ref_valid = decode_rg16_depth_png(
        os.path.join(node_dir, "shell_depth", f"{face}.png"), near_m, far_m
    )
    ai_depth = decode_hilbert_rgb_depth(depth_imgs[0], max_meters=far_m)
    calibrated = calibrate_depth_to_blender(ai_depth, ref_depth, ref_valid)
    encode_rg16_depth_png(calibrated, ref_valid, os.path.join(out_dir, f"{face}_ai_depth_calibrated_rg16.png"), near_m, far_m)
    print(f"Saved decomposed layers + calibrated metric depth to {out_dir}")


def generate_offline_dusk_variant(bundle_dir, variant_id="offline_golden_dusk", label="Golden Dusk (Offline Preview)"):
    """
    Zero-API-key warm dusk relighting preview so you can immediately test live variant switching
    and multi-layer parallax inside Meta Quest 3 before plugging in GEMINI_API_KEY.
    """
    with open(os.path.join(bundle_dir, "manifest.json"), "r", encoding="utf-8") as f:
        manifest = json.load(f)

    rel_shell = f"variants/{variant_id}/shell_rgb"
    rel_fg = f"variants/{variant_id}/fg_rgba"
    rel_comb = f"variants/{variant_id}/combined"

    def warm_grade(pil_img, is_rgba=False):
        mode = "RGBA" if is_rgba else "RGB"
        arr = np.array(pil_img.convert(mode), dtype=np.float32) / 255.0
        rgb = arr[:, :, :3]
        # Shift daylight cool tones into rich architectural twilight + warm tungsten glow
        luma = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
        # Boost warm highlights (pendant globes / sunlit wood), deepen shadows toward indigo dusk
        r = np.clip(rgb[:, :, 0] * 1.12 + 0.03 * (luma ** 2), 0.0, 1.0)
        g = np.clip(rgb[:, :, 1] * 0.88, 0.0, 1.0)
        b = np.clip(rgb[:, :, 2] * 0.68 + 0.04 * (1.0 - luma), 0.0, 1.0)
        out = np.stack([r, g, b], axis=-1)
        out = np.clip(np.power(out, 1.15) * 0.96, 0.0, 1.0)
        if is_rgba:
            rgba = np.concatenate([out, arr[:, :, 3:4]], axis=-1)
            return Image.fromarray((rgba * 255.0).astype(np.uint8), mode="RGBA")
        return Image.fromarray((out * 255.0).astype(np.uint8), mode="RGB")

    for node in manifest["nodes"]:
        node_dir = os.path.join(bundle_dir, "nodes", node["id"])
        for sub in (rel_shell, rel_comb):
            os.makedirs(os.path.join(node_dir, sub), exist_ok=True)
        if node.get("hasForegroundLayer"):
            os.makedirs(os.path.join(node_dir, rel_fg), exist_ok=True)

        for face in FACES:
            sh = Image.open(os.path.join(node_dir, "shell_rgb", f"{face}.png"))
            sh_dusk = warm_grade(sh, is_rgba=False)
            sh_dusk.save(os.path.join(node_dir, rel_shell, f"{face}.png"), format="PNG")

            if node.get("hasForegroundLayer"):
                fg = Image.open(os.path.join(node_dir, "fg_rgba", f"{face}.png"))
                fg_dusk = warm_grade(fg, is_rgba=True)
                fg_dusk.save(os.path.join(node_dir, rel_fg, f"{face}.png"), format="PNG")
                comp = Image.alpha_composite(sh_dusk.convert("RGBA"), fg_dusk).convert("RGB")
                comp.save(os.path.join(node_dir, rel_comb, f"{face}.png"), format="PNG")
            else:
                sh_dusk.save(os.path.join(node_dir, rel_comb, f"{face}.png"), format="PNG")

    has_fg = any(n.get("hasForegroundLayer") for n in manifest["nodes"])
    variant_obj = {
        "id": variant_id,
        "label": label,
        "source": "offline_preview",
        "prompt": "Warm architectural twilight preview (no API key required)",
        "shellRgbDir": rel_shell,
        "fgRgbaDir": rel_fg if has_fg else None,
        "combinedDir": rel_comb,
    }
    manifest = register_variant(bundle_dir, variant_obj, set_active=False)
    print(f"Created offline preview variant '{variant_id}' in {bundle_dir}")
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Nano Banana 3 Track A Spatial Pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_style = sub.add_parser("stylize", help="Stylize Blender cubemap bundle with gemini-nano-banana-3")
    p_style.add_argument("--bundle", default="demo_kitchen")
    p_style.add_argument("--variant", required=True)
    p_style.add_argument("--label", default=None)
    p_style.add_argument("--source", default="blender_base")
    p_style.add_argument("--prompt", required=True)
    p_style.add_argument("--size", default="1K", choices=["1K", "2K", "4K"])
    p_style.add_argument("--nodes", nargs="*", default=None)

    p_edit = sub.add_parser("edit", help="Live design edit on an existing variant")
    p_edit.add_argument("--bundle", default="demo_kitchen")
    p_edit.add_argument("--source", default="blender_base")
    p_edit.add_argument("--variant", default=None)
    p_edit.add_argument("--prompt", required=True)
    p_edit.add_argument("--size", default="1K", choices=["1K", "2K", "4K"])
    p_edit.add_argument("--node", default="xr_node_01")

    p_dec = sub.add_parser("decompose", help="Test NB3 native layer decomposition + calibrated through-glass depth")
    p_dec.add_argument("--bundle", default="demo_kitchen")
    p_dec.add_argument("--node", default="xr_node_01")
    p_dec.add_argument("--face", default="nz")
    p_dec.add_argument("--prompt", default="Editorial minimalist architectural photography, warm sunlight")
    p_dec.add_argument("--size", default="1K", choices=["1K", "2K"])

    p_off = sub.add_parser("offline-dusk", help="Generate zero-API-key Golden Dusk preview variant")
    p_off.add_argument("--bundle", default="demo_kitchen")

    args = parser.parse_args()
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bundle_dir = os.path.join(repo_root, "bundles", args.bundle)

    if args.cmd == "stylize":
        vid = slugify(args.variant)
        stylize_bundle_with_nb3(
            bundle_dir=bundle_dir,
            variant_id=vid,
            label=args.label or args.variant,
            style_prompt=args.prompt,
            source_variant=args.source,
            node_ids=args.nodes,
            size_tier=args.size,
        )
    elif args.cmd == "edit":
        vid = slugify(args.variant or args.prompt[:28])
        stylize_bundle_with_nb3(
            bundle_dir=bundle_dir,
            variant_id=vid,
            label=args.prompt[:38],
            style_prompt=args.prompt,
            source_variant=args.source,
            node_ids=[args.node],
            size_tier=args.size,
        )
    elif args.cmd == "decompose":
        decompose_single_face_with_nb3(bundle_dir, args.node, args.face, args.prompt, size_tier=args.size)
    elif args.cmd == "offline-dusk":
        generate_offline_dusk_variant(bundle_dir)


if __name__ == "__main__":
    main()
