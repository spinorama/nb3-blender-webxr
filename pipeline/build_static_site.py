"""
Build Static GitHub Pages Site (docs/) with WebP Color Compression + Lossless 16-bit PNG Depth
----------------------------------------------------------------------------------------------
Shrinks the Quest 3 + Mobile + Desktop web bundle ~8x (from ~48 MB raw PNGs down to ~4-6 MB)
while keeping 16-bit RG-packed metric depth maps 100% lossless PNG!

Run:
  .venv\\Scripts\\python.exe pipeline\\build_static_site.py
"""

import json
import os
import shutil
from PIL import Image

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(REPO_ROOT, "web")
BUNDLES_DIR = os.path.join(REPO_ROOT, "bundles")
DOCS_DIR = os.path.join(REPO_ROOT, "docs")


def copy_color_as_webp(src_dir, dst_dir, has_alpha=False, quality=90):
    os.makedirs(dst_dir, exist_ok=True)
    for fn in os.listdir(src_dir):
        if not fn.lower().endswith(".png"):
            continue
        stem = os.path.splitext(fn)[0]
        src_path = os.path.join(src_dir, fn)
        dst_path = os.path.join(dst_dir, f"{stem}.webp")
        img = Image.open(src_path)
        if has_alpha:
            img = img.convert("RGBA")
            img.save(dst_path, format="WEBP", quality=92, method=5, exact=True)
        else:
            img = img.convert("RGB")
            img.save(dst_path, format="WEBP", quality=quality, method=5)


def copy_lossless_depth(src_dir, dst_dir):
    os.makedirs(dst_dir, exist_ok=True)
    for fn in os.listdir(src_dir):
        if not fn.lower().endswith(".png"):
            continue
        src_path = os.path.join(src_dir, fn)
        dst_path = os.path.join(dst_dir, fn)
        # Re-save with maximum lossless PNG compression (exact bit-identical depth values!)
        Image.open(src_path).save(dst_path, format="PNG", optimize=True, compress_level=9)


def build_docs(bundle_name="demo_kitchen"):
    if os.path.exists(DOCS_DIR):
        shutil.rmtree(DOCS_DIR)
    os.makedirs(DOCS_DIR, exist_ok=True)

    # Copy static web app (index.html, viewer.js, shaders.js, vendor/)
    for item in ("index.html", "viewer.js", "shaders.js", "vendor"):
        src = os.path.join(WEB_DIR, item)
        dst = os.path.join(DOCS_DIR, item)
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)

    # Disable Jekyll on GitHub Pages
    with open(os.path.join(DOCS_DIR, ".nojekyll"), "w", encoding="utf-8") as f:
        f.write("")

    # Package bundle with WebP color + lossless PNG depth
    src_bundle = os.path.join(BUNDLES_DIR, bundle_name)
    dst_bundle = os.path.join(DOCS_DIR, "bundles", bundle_name)
    os.makedirs(dst_bundle, exist_ok=True)

    with open(os.path.join(src_bundle, "manifest.json"), "r", encoding="utf-8") as f:
        manifest = json.load(f)

    for node in manifest["nodes"]:
        nid = node["id"]
        src_node = os.path.join(src_bundle, "nodes", nid)
        dst_node = os.path.join(dst_bundle, "nodes", nid)

        # Always copy lossless 16-bit RG depth maps
        copy_lossless_depth(os.path.join(src_node, "shell_depth"), os.path.join(dst_node, "shell_depth"))
        if node.get("hasForegroundLayer"):
            copy_lossless_depth(os.path.join(src_node, "fg_depth"), os.path.join(dst_node, "fg_depth"))

        # Compress every variant's color layers to crisp WebP
        for var in manifest["variants"]:
            for key, is_rgba in (("shellRgbDir", False), ("combinedDir", False), ("fgRgbaDir", True)):
                rel = var.get(key)
                if not rel:
                    continue
                src_sub = os.path.join(src_node, rel)
                dst_sub = os.path.join(dst_node, rel)
                if os.path.isdir(src_sub):
                    copy_color_as_webp(src_sub, dst_sub, has_alpha=is_rgba)

    manifest["colorExt"] = "webp"
    with open(os.path.join(dst_bundle, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    # Report total static site size
    total_bytes = 0
    file_count = 0
    for root, _, files in os.walk(DOCS_DIR):
        for fn in files:
            total_bytes += os.path.getsize(os.path.join(root, fn))
            file_count += 1

    print(f"Built static GitHub Pages site in {DOCS_DIR}")
    print(f"Total: {file_count} files, {total_bytes / (1024 * 1024):.2f} MB (Quest 3 + Mobile ready!)")


if __name__ == "__main__":
    build_docs("demo_kitchen")
