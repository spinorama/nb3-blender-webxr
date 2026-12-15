"""
Blender 4.2 - 5.3+ Track A Cubemap Multi-Layer Spatial Exporter
---------------------------------------------------------------
Exports any Blender interior into a Quest 3 WebXR Track A bundle:
  bundles/<bundle_name>/
    manifest.json
    nodes/<node_id>/
      combined/<face>.png       (Full room render -> Flat 360 baseline + NB3 conditioning input)
      shell_rgb/<face>.png      (Layer 0: Unoccluded background shell with 01_Foreground hidden)
      shell_depth/<face>.png    (Layer 0: 16-bit RG-packed planar Z-depth in meters, 0.15m - 25.0m)
      shell_normal/<face>.png   (Layer 0: World/camera surface normals)
      fg_rgba/<face>.png        (Layer 1: Transparent RGBA foreground cutout with 00_Shell holdout)
      fg_depth/<face>.png       (Layer 1: 16-bit RG-packed planar Z-depth for foreground layer)

Convention:
  - Put walls/floor/ceiling/windows/exterior in collection '00_Shell'
  - Put high-parallax furniture/pendants/islands in collection '01_Foreground'
  - Place one or more Empty objects named 'XR_Node_*' at standing eye height (Z = 1.60m).
    (If no 'XR_Node_*' empty exists, exports from the active camera XY at Z = 1.60m.)
    (If no '01_Foreground' collection exists, exports a single-layer depth shell ready for
     Nano Banana 3 Layer Decomposition!)
"""

import json
import math
import os
import shutil
import tempfile
import bpy
import numpy as np


# Exact Blender Z-up -> Three.js Y-up right-handed cubemap camera orientations.
# Each face uses a 90 deg square perspective camera looking outward from the node center.
CUBEMAP_FACES = [
    ("nz", (math.pi / 2.0, 0.0, 0.0)),            # Front  (Three -Z = Blender +Y)
    ("px", (math.pi / 2.0, 0.0, -math.pi / 2.0)), # Right  (Three +X = Blender +X)
    ("pz", (math.pi / 2.0, 0.0, math.pi)),        # Back   (Three +Z = Blender -Y)
    ("nx", (math.pi / 2.0, 0.0, math.pi / 2.0)),  # Left   (Three -X = Blender -X)
    ("py", (math.pi, 0.0, 0.0)),                  # Up     (Three +Y = Blender +Z)
    ("ny", (0.0, 0.0, 0.0)),                      # Down   (Three -Y = Blender -Z)
]


def find_layer_collection(layer_col, name):
    if layer_col.collection.name == name:
        return layer_col
    for child in layer_col.children:
        found = find_layer_collection(child, name)
        if found is not None:
            return found
    return None


def save_rgba_array_as_png(arr_rgba_0_1, out_path):
    """Save HxWx4 float32 [0..1] array (top-to-bottom or bottom-to-top Blender image layout) as lossless PNG."""
    h, w, _ = arr_rgba_0_1.shape
    img = bpy.data.images.new("_tmp_export_png", width=w, height=h, alpha=True, float_buffer=False)
    try:
        img.colorspace_settings.name = "Non-Color"
    except Exception:
        pass
    flat = np.clip(arr_rgba_0_1, 0.0, 1.0).astype(np.float32).ravel()
    img.pixels.foreach_set(flat)
    img.filepath_raw = out_path
    img.file_format = "PNG"
    # Save directly without view-transform color management mangling data channels
    scene = bpy.context.scene
    old_format = scene.render.image_settings.file_format
    old_mode = scene.render.image_settings.color_mode
    old_depth = scene.render.image_settings.color_depth
    old_comp = scene.render.image_settings.compression
    try:
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.color_depth = "8"
        scene.render.image_settings.compression = 15
        img.save()
    finally:
        scene.render.image_settings.file_format = old_format
        scene.render.image_settings.color_mode = old_mode
        scene.render.image_settings.color_depth = old_depth
        scene.render.image_settings.compression = old_comp
        bpy.data.images.remove(img)


def pack_depth_meters_to_rg_png(depth_hw, valid_mask_hw, out_path, near_m, far_m):
    """
    Pack 32-bit float planar metric depth [near_m..far_m] into a lossless 8-bit/ch RGBA PNG:
      R = high byte (0..255)
      G = low byte  (0..255)  -> 65,535 levels (~0.38 mm precision across 25 m!)
      B = valid mask (255 = valid geometry, 0 = sky/empty)
      A = 255
    """
    h, w = depth_hw.shape
    clamped = np.clip(depth_hw, near_m, far_m)
    norm = (clamped - near_m) / max(1e-6, (far_m - near_m))
    q16 = np.round(norm * 65535.0).astype(np.int32)
    hi = ((q16 >> 8) & 0xFF).astype(np.float32) / 255.0
    lo = (q16 & 0xFF).astype(np.float32) / 255.0
    valid = np.where(valid_mask_hw, 1.0, 0.0).astype(np.float32)

    rgba = np.ones((h, w, 4), dtype=np.float32)
    rgba[:, :, 0] = hi
    rgba[:, :, 1] = lo
    rgba[:, :, 2] = valid
    rgba[:, :, 3] = 1.0
    save_rgba_array_as_png(rgba, out_path)


def pack_normal_to_png(normal_hw3, out_path):
    """Pack world/camera normals [-1..1] into [0..1] RGB PNG."""
    h, w, _ = normal_hw3.shape
    n = normal_hw3.copy()
    lengths = np.linalg.norm(n, axis=2, keepdims=True)
    n = np.where(lengths > 1e-5, n / np.maximum(lengths, 1e-5), np.array([0.0, 0.0, 1.0], dtype=np.float32))
    rgba = np.ones((h, w, 4), dtype=np.float32)
    rgba[:, :, :3] = np.clip(n * 0.5 + 0.5, 0.0, 1.0)
    save_rgba_array_as_png(rgba, out_path)


def load_exr_as_numpy(exr_path):
    img = bpy.data.images.load(exr_path, check_existing=False)
    try:
        w, h = img.size[0], img.size[1]
        c = img.channels
        arr = np.empty(w * h * c, dtype=np.float32)
        img.pixels.foreach_get(arr)
        return arr.reshape((h, w, c))
    finally:
        bpy.data.images.remove(img)


def setup_compositor_exr_outputs(scene, tmp_dir):
    """
    Create a temporary Blender 5.x (or 4.x fallback) compositor node tree that writes
    32-bit Float EXR Depth and Normal files on every render call.
    """
    is_blender_5 = hasattr(scene, "compositing_node_group")
    old_group = scene.compositing_node_group if is_blender_5 else None
    old_use_nodes = getattr(scene, "use_nodes", False)

    if is_blender_5:
        ng = bpy.data.node_groups.new("_XR_Cubemap_Exporter_Comp", "CompositorNodeTree")
        scene.compositing_node_group = ng
    else:
        scene.use_nodes = True
        ng = scene.node_tree
        ng.nodes.clear()

    rl = ng.nodes.new("CompositorNodeRLayers")

    # Separate File Output nodes (cleanest across Blender 5.3 + 4.x)
    def make_exr_output(prefix, socket_type, pass_name):
        fo = ng.nodes.new("CompositorNodeOutputFile")
        if hasattr(fo.format, "media_type"):
            fo.format.media_type = "IMAGE"
        fo.format.file_format = "OPEN_EXR"
        fo.format.color_depth = "32"
        if hasattr(fo, "directory"):
            fo.directory = tmp_dir
            fo.file_name = prefix
            fo.file_output_items.clear()
            fo.file_output_items.new(socket_type, pass_name)
        else:
            fo.base_path = tmp_dir
            fo.file_slots.clear()
            fo.file_slots.new(prefix)
        ng.links.new(rl.outputs[pass_name], fo.inputs[0])
        return fo

    make_exr_output("depth_", "FLOAT", "Depth")
    make_exr_output("normal_", "VECTOR", "Normal")

    # Also wire Composite output in 4.x if needed
    if not is_blender_5:
        comp = ng.nodes.new("CompositorNodeComposite")
        ng.links.new(rl.outputs["Image"], comp.inputs["Image"])

    return (is_blender_5, ng, old_group, old_use_nodes)


def teardown_compositor(scene, state):
    is_blender_5, ng, old_group, old_use_nodes = state
    if is_blender_5:
        scene.compositing_node_group = old_group
        if ng and ng.name in bpy.data.node_groups:
            bpy.data.node_groups.remove(ng)
    else:
        scene.use_nodes = old_use_nodes


def find_latest_exr(tmp_dir, prefix):
    matches = [f for f in os.listdir(tmp_dir) if f.startswith(prefix) and f.lower().endswith(".exr")]
    if not matches:
        raise FileNotFoundError(f"Expected EXR with prefix '{prefix}' in {tmp_dir}; found: {os.listdir(tmp_dir)}")
    matches.sort(key=lambda fn: os.path.getmtime(os.path.join(tmp_dir, fn)), reverse=True)
    return os.path.join(tmp_dir, matches[0])


def clear_dir_files(d):
    for f in os.listdir(d):
        p = os.path.join(d, f)
        if os.path.isfile(p):
            os.remove(p)


def export_bundle(
    output_root,
    bundle_name="demo_kitchen",
    resolution=1024,
    near_m=0.15,
    far_m=25.0,
    eevee_samples=16,
    eye_height_fallback=1.60,
):
    scene = bpy.context.scene
    vl = bpy.context.view_layer

    bundle_dir = os.path.join(output_root, bundle_name)
    os.makedirs(bundle_dir, exist_ok=True)

    # Discover XR nodes
    node_objs = sorted([o for o in scene.objects if o.name.startswith("XR_Node_")], key=lambda o: o.name)
    if not node_objs:
        # Fallback to active camera XY at eye height
        ref_loc = scene.camera.location if scene.camera else (0.0, 0.0, eye_height_fallback)
        tmp_empty = bpy.data.objects.new("XR_Node_01", None)
        tmp_empty.location = (ref_loc[0], ref_loc[1], eye_height_fallback)
        scene.collection.objects.link(tmp_empty)
        node_objs = [tmp_empty]
        created_fallback_node = True
    else:
        created_fallback_node = False

    lc_shell = find_layer_collection(vl.layer_collection, "00_Shell")
    lc_fg = find_layer_collection(vl.layer_collection, "01_Foreground")
    has_fg_layer = (lc_shell is not None) and (lc_fg is not None)

    # Save previous scene settings to restore cleanly
    prev = {
        "camera": scene.camera,
        "res_x": scene.render.resolution_x,
        "res_y": scene.render.resolution_y,
        "res_pct": scene.render.resolution_percentage,
        "film_transparent": scene.render.film_transparent,
        "file_format": scene.render.image_settings.file_format,
        "color_mode": scene.render.image_settings.color_mode,
        "color_depth": scene.render.image_settings.color_depth,
        "use_pass_z": vl.use_pass_z,
        "use_pass_normal": vl.use_pass_normal,
        "use_compositing": scene.render.use_compositing,
        "samples": getattr(scene.eevee, "taa_render_samples", 64) if hasattr(scene, "eevee") else 64,
    }

    # Temporary cubemap camera
    cam_data = bpy.data.cameras.new("_XR_CubeCam")
    cam_data.type = "PERSP"
    cam_data.lens_unit = "FOV"
    cam_data.angle = math.pi / 2.0  # Exact 90.0 degrees
    cam_data.sensor_fit = "AUTO"
    cam_data.clip_start = 0.05
    cam_data.clip_end = 100.0
    cam_obj = bpy.data.objects.new("_XR_CubeCam", cam_data)
    scene.collection.objects.link(cam_obj)

    tmp_dir = tempfile.mkdtemp(prefix="xr_cubemap_exr_")
    comp_state = None
    manifest_nodes = []

    try:
        scene.camera = cam_obj
        scene.render.resolution_x = resolution
        scene.render.resolution_y = resolution
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_depth = "8"
        scene.render.use_compositing = True
        vl.use_pass_z = True
        vl.use_pass_normal = True
        if hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = eevee_samples

        comp_state = setup_compositor_exr_outputs(scene, tmp_dir)

        for node_obj in node_objs:
            node_id = node_obj.name.lower()
            node_dir = os.path.join(bundle_dir, "nodes", node_id)
            sub_dirs = ["combined", "shell_rgb", "shell_depth", "shell_normal"]
            if has_fg_layer:
                sub_dirs += ["fg_rgba", "fg_depth"]
            for sd in sub_dirs:
                os.makedirs(os.path.join(node_dir, sd), exist_ok=True)

            bx, by, bz = node_obj.location
            cam_obj.location = (bx, by, bz)
            print(f"[XR Export] Node {node_id} at Blender ({bx:.2f}, {by:.2f}, {bz:.2f}) ...")

            for face_name, euler_xyz in CUBEMAP_FACES:
                cam_obj.rotation_euler = euler_xyz

                # --- Pass 1: Combined Full Room (Flat 360 baseline & NB3 clay/style input) ---
                if has_fg_layer:
                    lc_shell.exclude = False
                    lc_shell.holdout = False
                    lc_fg.exclude = False
                    lc_fg.holdout = False
                scene.render.film_transparent = False
                scene.render.image_settings.color_mode = "RGB"
                scene.render.filepath = os.path.join(node_dir, "combined", f"{face_name}.png")
                clear_dir_files(tmp_dir)
                bpy.ops.render.render(write_still=True)

                if not has_fg_layer:
                    # Single-layer room: combined IS Layer 0 shell
                    shutil.copyfile(
                        os.path.join(node_dir, "combined", f"{face_name}.png"),
                        os.path.join(node_dir, "shell_rgb", f"{face_name}.png"),
                    )
                    d_arr = load_exr_as_numpy(find_latest_exr(tmp_dir, "depth_"))[:, :, 0]
                    n_arr = load_exr_as_numpy(find_latest_exr(tmp_dir, "normal_"))[:, :, :3]
                    valid = (d_arr > near_m * 0.5) & (d_arr < far_m * 1.5) & np.isfinite(d_arr)
                    pack_depth_meters_to_rg_png(d_arr, valid, os.path.join(node_dir, "shell_depth", f"{face_name}.png"), near_m, far_m)
                    pack_normal_to_png(n_arr, os.path.join(node_dir, "shell_normal", f"{face_name}.png"))
                    continue

                # --- Pass 2: Layer 0 Architectural Shell ONLY (01_Foreground hidden = clean background!) ---
                lc_fg.exclude = True
                lc_shell.exclude = False
                lc_shell.holdout = False
                scene.render.film_transparent = False
                scene.render.image_settings.color_mode = "RGB"
                scene.render.filepath = os.path.join(node_dir, "shell_rgb", f"{face_name}.png")
                clear_dir_files(tmp_dir)
                bpy.ops.render.render(write_still=True)

                shell_d = load_exr_as_numpy(find_latest_exr(tmp_dir, "depth_"))[:, :, 0]
                shell_n = load_exr_as_numpy(find_latest_exr(tmp_dir, "normal_"))[:, :, :3]
                shell_valid = (shell_d > near_m * 0.5) & (shell_d < far_m * 1.5) & np.isfinite(shell_d)
                # Clamp infinite sky behind windows to far_m so the mesh stays closed cleanly
                shell_d_clean = np.where(shell_valid, shell_d, far_m)
                pack_depth_meters_to_rg_png(shell_d_clean, shell_valid, os.path.join(node_dir, "shell_depth", f"{face_name}.png"), near_m, far_m)
                pack_normal_to_png(shell_n, os.path.join(node_dir, "shell_normal", f"{face_name}.png"))

                # --- Pass 3: Layer 1 Foreground RGBA Cutout (00_Shell set as Holdout!) ---
                lc_fg.exclude = False
                lc_fg.holdout = False
                lc_shell.exclude = False
                lc_shell.holdout = True
                scene.render.film_transparent = True
                scene.render.image_settings.color_mode = "RGBA"
                scene.render.filepath = os.path.join(node_dir, "fg_rgba", f"{face_name}.png")
                clear_dir_files(tmp_dir)
                bpy.ops.render.render(write_still=True)

                fg_d = load_exr_as_numpy(find_latest_exr(tmp_dir, "depth_"))[:, :, 0]
                fg_rgba_arr = load_exr_as_numpy(os.path.join(node_dir, "fg_rgba", f"{face_name}.png"))
                fg_alpha = fg_rgba_arr[:, :, 3] if fg_rgba_arr.shape[2] >= 4 else np.ones_like(fg_d)
                # Holdout collections still write to EEVEE's Z-pass, so mask strictly by fg_rgba alpha!
                fg_valid = (
                    (fg_alpha > 0.05)
                    & (fg_d > near_m * 0.5)
                    & (fg_d < far_m * 0.99)
                    & np.isfinite(fg_d)
                )
                fg_d_clean = np.where(fg_valid, fg_d, far_m)
                pack_depth_meters_to_rg_png(fg_d_clean, fg_valid, os.path.join(node_dir, "fg_depth", f"{face_name}.png"), near_m, far_m)

            # Convert Blender (x, y, z) -> Three.js (x, z, -y)
            manifest_nodes.append({
                "id": node_id,
                "label": node_obj.name.replace("_", " "),
                "positionThree": [round(float(bx), 4), round(float(bz), 4), round(float(-by), 4)],
                "eyeHeight": round(float(bz), 4),
                "hasForegroundLayer": has_fg_layer,
            })

        manifest_path = os.path.join(bundle_dir, "manifest.json")
        # Preserve any existing NB3 variants if re-exporting geometry
        existing_variants = []
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    old_m = json.load(f)
                    existing_variants = [v for v in old_m.get("variants", []) if v.get("id") != "blender_base"]
            except Exception:
                pass

        variants = [
            {
                "id": "blender_base",
                "label": "Blender Base (EEVEE)",
                "source": "blender",
                "shellRgbDir": "shell_rgb",
                "fgRgbaDir": "fg_rgba" if has_fg_layer else None,
                "combinedDir": "combined",
            }
        ] + existing_variants

        manifest = {
            "bundleName": bundle_name,
            "resolution": resolution,
            "nearMeters": near_m,
            "farMeters": far_m,
            "depthEncoding": "rg16_planar_z",
            "faces": [f[0] for f in CUBEMAP_FACES],
            "nodes": manifest_nodes,
            "variants": variants,
            "activeVariant": "blender_base",
        }
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

        print(f"[XR Export] SUCCESS! Wrote bundle to: {bundle_dir}")
        return bundle_dir

    finally:
        if has_fg_layer:
            lc_shell.exclude = False
            lc_shell.holdout = False
            lc_fg.exclude = False
            lc_fg.holdout = False
        if comp_state is not None:
            teardown_compositor(scene, comp_state)
        scene.camera = prev["camera"]
        scene.render.resolution_x = prev["res_x"]
        scene.render.resolution_y = prev["res_y"]
        scene.render.resolution_percentage = prev["res_pct"]
        scene.render.film_transparent = prev["film_transparent"]
        scene.render.image_settings.file_format = prev["file_format"]
        scene.render.image_settings.color_mode = prev["color_mode"]
        scene.render.image_settings.color_depth = prev["color_depth"]
        scene.render.use_compositing = prev["use_compositing"]
        vl.use_pass_z = prev["use_pass_z"]
        vl.use_pass_normal = prev["use_pass_normal"]
        if hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = prev["samples"]
        bpy.data.objects.remove(cam_obj, do_unlink=True)
        bpy.data.cameras.remove(cam_data)
        if created_fallback_node:
            bpy.data.objects.remove(node_objs[0], do_unlink=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    # Default export path relative to this repository
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    export_bundle(
        output_root=os.path.join(repo_root, "bundles"),
        bundle_name="demo_kitchen",
        resolution=1024,
        near_m=0.15,
        far_m=25.0,
        eevee_samples=16,
    )
