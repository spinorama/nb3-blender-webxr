"""
Build an architectural test interior inside Blender (4.2 - 5.3+) structured for
Track A Multi-Layer WebXR Parallax:
  - Collection '00_Shell'      : Walls, floor, slatted ceiling, cabinetry, window + exterior courtyard
  - Collection '01_Foreground' : Kitchen island, barstools, hanging brass pendants, lounge sofa, plant
  - Empties 'XR_Node_01', 'XR_Node_02' at true standing eye height (1.60 m)

Run inside Blender Scripting tab or via CLI:
  blender --background --python blender/build_demo_interior.py
"""

import math
import bpy
from mathutils import Vector


def get_or_create_collection(name, parent=None):
    if name in bpy.data.collections:
        col = bpy.data.collections[name]
    else:
        col = bpy.data.collections.new(name)
        (parent or bpy.context.scene.collection).children.link(col)
    return col


def link_only_to(obj, collection):
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    collection.objects.link(obj)


def make_pbr_mat(name, base_color, roughness=0.5, metallic=0.0, emission=None, emission_strength=0.0, alpha=1.0, noise_scale=0.0, noise_mix=0.0):
    if name in bpy.data.materials:
        bpy.data.materials.remove(bpy.data.materials[name])
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (*base_color, 1.0)
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Metallic"].default_value = metallic
    if alpha < 1.0 and "Alpha" in bsdf.inputs:
        bsdf.inputs["Alpha"].default_value = alpha
    if emission is not None and "Emission Color" in bsdf.inputs:
        bsdf.inputs["Emission Color"].default_value = (*emission, 1.0)
        bsdf.inputs["Emission Strength"].default_value = emission_strength

    if noise_scale > 0.0 and noise_mix > 0.0:
        tex_coord = nt.nodes.new("ShaderNodeTexCoord")
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = noise_scale
        noise.inputs["Detail"].default_value = 6.0
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.inputs["Factor"].default_value = noise_mix
        dark = tuple(max(0.0, c * 0.72) for c in base_color)
        mix.inputs["A"].default_value = (*dark, 1.0)
        mix.inputs["B"].default_value = (*base_color, 1.0)
        nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])
        nt.links.new(noise.outputs["Fac"], mix.inputs["Factor"])
        # Clamp subtlety by remapping with a second mix
        mix2 = nt.nodes.new("ShaderNodeMix")
        mix2.data_type = "RGBA"
        mix2.inputs["Factor"].default_value = noise_mix
        mix2.inputs["A"].default_value = (*base_color, 1.0)
        nt.links.new(mix.outputs["Result"], mix2.inputs["B"])
        nt.links.new(mix2.outputs["Result"], bsdf.inputs["Base Color"])

    return mat


def make_wood_floor_mat(name="Mat_OakFloor"):
    if name in bpy.data.materials:
        bpy.data.materials.remove(bpy.data.materials[name])
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = 0.36

    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1.5, 9.0, 1.0)
    brick = nt.nodes.new("ShaderNodeTexBrick")
    brick.offset = 0.5
    brick.inputs["Scale"].default_value = 2.2
    brick.inputs["Mortar Size"].default_value = 0.008
    brick.inputs["Color1"].default_value = (0.36, 0.24, 0.14, 1.0)
    brick.inputs["Color2"].default_value = (0.28, 0.18, 0.10, 1.0)
    brick.inputs["Mortar"].default_value = (0.12, 0.08, 0.05, 1.0)

    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], brick.inputs["Vector"])
    nt.links.new(brick.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


def add_box(name, size, loc, mat, col, bevel=0.0):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = size
    bpy.ops.object.transform_apply(scale=True)
    if bevel > 0.0:
        mod = obj.modifiers.new(name="Bevel", type="BEVEL")
        mod.width = bevel
        mod.segments = 2
    if mat:
        obj.data.materials.append(mat)
    link_only_to(obj, col)
    return obj


def add_cyl(name, radius, depth, loc, mat, col, verts=32):
    bpy.ops.mesh.primitive_cylinder_add(vertices=verts, radius=radius, depth=depth, location=loc)
    obj = bpy.context.active_object
    obj.name = name
    if mat:
        obj.data.materials.append(mat)
    link_only_to(obj, col)
    return obj


def add_sphere(name, radius, loc, mat, col, segs=24):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=segs, ring_count=16, radius=radius, location=loc)
    obj = bpy.context.active_object
    obj.name = name
    if mat:
        obj.data.materials.append(mat)
    link_only_to(obj, col)
    return obj


def add_area_light(name, loc, rot_deg, energy, size_x, size_y, color, col):
    ldata = bpy.data.lights.new(name=name, type="AREA")
    ldata.energy = energy
    ldata.shape = "RECTANGLE"
    ldata.size = size_x
    ldata.size_y = size_y
    ldata.color = color
    lobj = bpy.data.objects.new(name=name, object_data=ldata)
    lobj.location = loc
    lobj.rotation_euler = tuple(math.radians(a) for a in rot_deg)
    col.objects.link(lobj)
    return lobj


def build_demo_interior():
    # Clear existing scene objects cleanly
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    for col in list(bpy.data.collections):
        bpy.data.collections.remove(col)

    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0

    # Collections: 00_Shell (Layer 0), 01_Foreground (Layer 1), 99_Rig (Lights & XR Nodes)
    col_shell = get_or_create_collection("00_Shell")
    col_fg = get_or_create_collection("01_Foreground")
    col_rig = get_or_create_collection("99_Rig")

    # Materials
    mat_plaster = make_pbr_mat("Mat_WarmPlaster", (0.58, 0.54, 0.48), roughness=0.84, noise_scale=6.0, noise_mix=0.28)
    mat_hood = make_pbr_mat("Mat_VenetianHood", (0.36, 0.33, 0.30), roughness=0.72, noise_scale=8.0, noise_mix=0.35)
    mat_ceiling = make_pbr_mat("Mat_CeilingWhite", (0.70, 0.67, 0.63), roughness=0.88)
    mat_floor = make_wood_floor_mat("Mat_OakFloor")
    mat_walnut = make_pbr_mat("Mat_SmokedWalnut", (0.12, 0.075, 0.045), roughness=0.42, noise_scale=12.0, noise_mix=0.30)
    mat_oak_slat = make_pbr_mat("Mat_WarmOak", (0.36, 0.23, 0.13), roughness=0.48)
    mat_marble = make_pbr_mat("Mat_CalacattaMarble", (0.64, 0.61, 0.57), roughness=0.20, noise_scale=3.2, noise_mix=0.45)
    mat_brass = make_pbr_mat("Mat_BrushedBrass", (0.76, 0.56, 0.22), roughness=0.26, metallic=0.92)
    mat_black_steel = make_pbr_mat("Mat_BlackSteel", (0.04, 0.04, 0.045), roughness=0.35, metallic=0.8)
    mat_boucle = make_pbr_mat("Mat_CreamBoucle", (0.64, 0.60, 0.54), roughness=0.92, noise_scale=28.0, noise_mix=0.22)
    mat_terracotta = make_pbr_mat("Mat_Terracotta", (0.48, 0.21, 0.13), roughness=0.72)
    mat_foliage = make_pbr_mat("Mat_OliveLeaf", (0.12, 0.22, 0.09), roughness=0.62, noise_scale=10.0, noise_mix=0.35)
    mat_glow = make_pbr_mat("Mat_WarmBulb", (1.0, 0.80, 0.54), roughness=0.18, emission=(1.0, 0.76, 0.45), emission_strength=2.2)
    mat_stone_ext = make_pbr_mat("Mat_CourtyardStone", (0.52, 0.48, 0.43), roughness=0.85, noise_scale=5.0, noise_mix=0.28)
    mat_garden_wall = make_pbr_mat("Mat_GardenWall", (0.56, 0.51, 0.45), roughness=0.88)
    mat_art = make_pbr_mat("Mat_ArtCanvas", (0.16, 0.24, 0.26), roughness=0.8, noise_scale=4.0, noise_mix=0.45)

    # Room dimensions: X in [-3.8, 3.8] (7.6m wide), Y in [-3.2, 3.4] (6.6m deep), Z in [0.0, 3.2] (3.2m tall)
    # -------------------------------------------------------------------------
    # 00_SHELL (Layer 0: Unoccluded architectural enclosure + exterior courtyard)
    # -------------------------------------------------------------------------
    # Floor & Ceiling
    add_box("Floor_Main", (7.8, 6.8, 0.12), (0.0, 0.1, -0.06), mat_floor, col_shell)
    add_box("Ceiling_Main", (7.8, 6.8, 0.12), (0.0, 0.1, 3.26), mat_ceiling, col_shell)

    # Architectural oak ceiling slats above kitchen zone
    for i in range(15):
        x = -3.3 + i * 0.47
        add_box(f"CeilingSlat_{i:02d}", (0.07, 6.4, 0.11), (x, 0.1, 3.145), mat_oak_slat, col_shell)

    # Back wall (+Y = 3.4m): Kitchen cabinetry & plaster wall
    add_box("Wall_North", (7.8, 0.20, 3.3), (0.0, 3.50, 1.65), mat_plaster, col_shell)
    # South wall (-Y = -3.2m)
    add_box("Wall_South", (7.8, 0.20, 3.3), (0.0, -3.30, 1.65), mat_plaster, col_shell)
    # West wall (-X = -3.8m)
    add_box("Wall_West", (0.20, 6.8, 3.3), (-3.90, 0.1, 1.65), mat_plaster, col_shell)

    # East wall (+X = 3.8m) with huge floor-to-ceiling picture window opening (Y from -1.8 to +2.0, Z from 0.15 to 2.85)
    add_box("Wall_East_SouthPier", (0.22, 1.5, 3.3), (3.90, -2.55, 1.65), mat_plaster, col_shell)
    add_box("Wall_East_NorthPier", (0.22, 1.5, 3.3), (3.90, 2.75, 1.65), mat_plaster, col_shell)
    add_box("Wall_East_Header", (0.22, 4.0, 0.45), (3.90, 0.10, 3.075), mat_plaster, col_shell)
    add_box("Wall_East_Sill", (0.22, 4.0, 0.16), (3.90, 0.10, 0.08), mat_plaster, col_shell)
    # Dark steel window mullions (gives awesome exterior parallax framing!)
    add_box("Window_Frame_Top", (0.14, 3.84, 0.06), (3.86, 0.10, 2.82), mat_black_steel, col_shell)
    add_box("Window_Frame_Bot", (0.14, 3.84, 0.06), (3.86, 0.10, 0.18), mat_black_steel, col_shell)
    for my in (-1.80, -0.52, 0.74, 2.00):
        add_box(f"Window_Mullion_{my:.2f}", (0.12, 0.055, 2.66), (3.86, my, 1.50), mat_black_steel, col_shell)

    # Exterior Courtyard beyond East window (X from 4.0m to 11.5m -> strong through-window depth!)
    add_box("Ext_PatioFloor", (7.6, 10.0, 0.14), (7.8, 0.2, -0.09), mat_stone_ext, col_shell)
    add_box("Ext_GardenWall", (0.28, 11.0, 3.6), (11.2, 0.2, 1.75), mat_garden_wall, col_shell)
    add_box("Ext_PergolaBeam1", (3.6, 0.16, 0.22), (5.8, -1.6, 2.95), mat_walnut, col_shell)
    add_box("Ext_PergolaBeam2", (3.6, 0.16, 0.22), (5.8, 1.8, 2.95), mat_walnut, col_shell)
    add_box("Ext_PergolaPost1", (0.18, 0.18, 3.0), (7.4, -1.6, 1.45), mat_walnut, col_shell)
    add_box("Ext_PergolaPost2", (0.18, 0.18, 3.0), (7.4, 1.8, 1.45), mat_walnut, col_shell)
    # Courtyard planter & sculptural olive trees outside window
    add_box("Ext_PlanterBox", (1.2, 4.2, 0.65), (9.6, 0.1, 0.30), mat_stone_ext, col_shell, bevel=0.02)
    for idx, py in enumerate((-1.1, 0.3, 1.5)):
        add_cyl(f"Ext_TreeTrunk_{idx}", 0.07, 1.8, (9.6, py, 1.4), mat_walnut, col_shell)
        add_sphere(f"Ext_TreeCanopy_{idx}", 0.62, (9.6, py, 2.45), mat_foliage, col_shell)

    # Back Kitchen Cabinetry Wall (part of shell at Y = 3.05m)
    add_box("Cab_LeftTower", (1.15, 0.65, 2.75), (-2.65, 3.08, 1.375), mat_walnut, col_shell, bevel=0.008)
    add_box("Cab_RightTower", (1.15, 0.65, 2.75), (2.55, 3.08, 1.375), mat_walnut, col_shell, bevel=0.008)
    add_box("Cab_LowerRun", (4.05, 0.65, 0.90), (-0.05, 3.08, 0.45), mat_walnut, col_shell, bevel=0.008)
    add_box("Cab_Countertop", (4.07, 0.67, 0.05), (-0.05, 3.07, 0.925), mat_marble, col_shell, bevel=0.006)
    add_box("Cab_Backsplash", (4.05, 0.04, 1.05), (-0.05, 3.38, 1.47), mat_marble, col_shell)
    add_box("Cab_UpperRun", (4.05, 0.42, 0.85), (-0.05, 3.19, 2.38), mat_walnut, col_shell, bevel=0.008)
    add_box("Cab_RangeHood", (0.95, 0.48, 0.95), (-0.05, 3.14, 2.30), mat_hood, col_shell, bevel=0.015)

    # Architectural framed art on West wall & South wall
    add_box("Art_WestFrame", (0.05, 1.75, 1.25), (-3.77, 0.3, 1.65), mat_black_steel, col_shell)
    add_box("Art_WestCanvas", (0.03, 1.63, 1.13), (-3.74, 0.3, 1.65), mat_art, col_shell)
    add_box("Art_SouthFrame", (1.85, 0.05, 1.25), (0.0, -3.17, 1.65), mat_walnut, col_shell)
    add_box("Art_SouthCanvas", (1.72, 0.03, 1.12), (0.0, -3.14, 1.65), mat_terracotta, col_shell)

    # -------------------------------------------------------------------------
    # 01_FOREGROUND (Layer 1: High-parallax foreground furniture & fixtures!)
    # -------------------------------------------------------------------------
    # Hero Kitchen Island centered at (0.0, 0.95) - ~2.6m in front of Node 01
    add_box("Island_Base", (2.90, 0.96, 0.88), (0.0, 0.98, 0.44), mat_walnut, col_fg, bevel=0.012)
    add_box("Island_Countertop", (3.08, 1.12, 0.065), (0.0, 0.95, 0.9125), mat_marble, col_fg, bevel=0.008)
    # Sculptural bowl + brass faucet on island
    add_cyl("Island_Bowl", 0.19, 0.09, (-0.82, 0.92, 0.99), mat_terracotta, col_fg)
    add_cyl("Island_FaucetStem", 0.022, 0.34, (0.55, 1.12, 1.11), mat_brass, col_fg)
    add_box("Island_FaucetSpout", (0.035, 0.22, 0.035), (0.55, 1.02, 1.26), mat_brass, col_fg, bevel=0.005)

    # 3 Barstools on the viewer side of the island (Y = 0.25 -> ~1.9m from viewer: HUGE stereo depth!)
    for idx, sx in enumerate((-0.92, 0.0, 0.92)):
        add_cyl(f"Stool_Seat_{idx}", 0.19, 0.07, (sx, 0.26, 0.66), mat_boucle, col_fg)
        add_box(f"Stool_Back_{idx}", (0.34, 0.06, 0.22), (sx, 0.09, 0.79), mat_boucle, col_fg, bevel=0.015)
        for lx, ly in ((-0.13, -0.13), (0.13, -0.13), (-0.13, 0.13), (0.13, 0.13)):
            add_cyl(f"Stool_Leg_{idx}_{lx:.2f}_{ly:.2f}", 0.016, 0.64, (sx + lx, 0.26 + ly, 0.32), mat_black_steel, col_fg, verts=12)

    # 3 Suspended Brass Globe Pendant Lights hanging directly over the island (MID-AIR PARALLAX!)
    for idx, px in enumerate((-0.95, 0.0, 0.95)):
        add_cyl(f"Pendant_Rod_{idx}", 0.011, 1.05, (px, 0.95, 2.68), mat_brass, col_fg, verts=16)
        add_cyl(f"Pendant_Collar_{idx}", 0.055, 0.08, (px, 0.95, 2.14), mat_brass, col_fg, verts=20)
        add_sphere(f"Pendant_Globe_{idx}", 0.145, (px, 0.95, 1.98), mat_glow, col_fg, segs=24)

    # Lounge Zone on West side (-X): Boucle Sofa + Round Coffee Table + Ceramic Floor Planter
    add_box("Sofa_Base", (0.92, 2.20, 0.40), (-2.65, -0.70, 0.20), mat_boucle, col_fg, bevel=0.04)
    add_box("Sofa_Back", (0.24, 2.20, 0.44), (-3.00, -0.70, 0.60), mat_boucle, col_fg, bevel=0.04)
    add_box("Sofa_ArmS", (0.92, 0.22, 0.28), (-2.65, -1.69, 0.52), mat_boucle, col_fg, bevel=0.03)
    add_box("Sofa_ArmN", (0.92, 0.22, 0.28), (-2.65, 0.29, 0.52), mat_boucle, col_fg, bevel=0.03)
    add_cyl("CoffeeTable_Top", 0.46, 0.045, (-1.62, -0.70, 0.38), mat_marble, col_fg, verts=36)
    add_cyl("CoffeeTable_Base", 0.22, 0.36, (-1.62, -0.70, 0.18), mat_walnut, col_fg, verts=28)

    # Accent Indoor Tree near East Window corner (+X = 2.65, Y = -1.25) -> foreground framing against window!
    add_cyl("Indoor_Planter", 0.24, 0.46, (2.65, -1.25, 0.23), mat_terracotta, col_fg, verts=28)
    add_cyl("Indoor_Trunk", 0.035, 1.15, (2.65, -1.25, 0.95), mat_walnut, col_fg, verts=16)
    add_sphere("Indoor_Canopy1", 0.36, (2.62, -1.22, 1.62), mat_foliage, col_fg)
    add_sphere("Indoor_Canopy2", 0.28, (2.82, -1.35, 1.44), mat_foliage, col_fg)

    # Sculptural Console Bench along South/East transition
    add_box("Bench_Top", (1.40, 0.44, 0.06), (1.35, -2.45, 0.44), mat_oak_slat, col_fg, bevel=0.01)
    add_box("Bench_LegL", (0.08, 0.40, 0.42), (0.76, -2.45, 0.21), mat_black_steel, col_fg)
    add_box("Bench_LegR", (0.08, 0.40, 0.42), (1.94, -2.45, 0.21), mat_black_steel, col_fg)

    # -------------------------------------------------------------------------
    # 99_RIG: Architectural Lighting, World Sky & XR Viewpoint Nodes
    # -------------------------------------------------------------------------
    # World Sky (soft architectural daylight)
    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("World")
        scene.world = world
    world.use_nodes = True
    wnt = world.node_tree
    bg = next((n for n in wnt.nodes if n.type == "BACKGROUND"), None)
    if bg:
        bg.inputs["Color"].default_value = (0.58, 0.72, 0.92, 1.0)
        bg.inputs["Strength"].default_value = 0.85

    # Warm sunlight streaming through the East picture window
    sun_data = bpy.data.lights.new(name="Sun_Key", type="SUN")
    sun_data.energy = 3.8
    sun_data.color = (1.0, 0.94, 0.85)
    sun_data.angle = math.radians(2.5)
    sun_obj = bpy.data.objects.new(name="Sun_Key", object_data=sun_data)
    sun_obj.location = (8.0, -2.0, 5.0)
    sun_obj.rotation_euler = (math.radians(52), math.radians(15), math.radians(118))
    col_rig.objects.link(sun_obj)

    # Soft sky portal light at East window
    add_area_light("Portal_Window", (3.65, 0.1, 1.55), (90, 0, 90), 55.0, 3.6, 2.4, (0.88, 0.94, 1.0), col_rig)
    # Warm interior fill above island & lounge
    add_area_light("Ceiling_KitchenFill", (0.0, 1.0, 3.05), (0, 0, 0), 32.0, 3.0, 1.4, (1.0, 0.90, 0.78), col_rig)
    add_area_light("Ceiling_LoungeFill", (-1.8, -1.0, 3.05), (0, 0, 0), 26.0, 2.2, 2.2, (1.0, 0.90, 0.78), col_rig)

    # Viewpoint Nodes (Standing eye height = 1.60m)
    for node_name, loc in (
        ("XR_Node_01", (0.0, -1.55, 1.60)),   # Hero view: barstools + island + pendants + cabinetry + courtyard
        ("XR_Node_02", (-0.85, -0.35, 1.60)), # Closer lounge/island angle for multi-node teleport testing
    ):
        empty = bpy.data.objects.new(node_name, None)
        empty.empty_display_type = "SPHERE"
        empty.empty_display_size = 0.22
        empty.location = Vector(loc)
        col_rig.objects.link(empty)

    # Preview camera matching XR_Node_01 looking North (+Y)
    cam_data = bpy.data.cameras.new("PreviewCamera")
    cam_data.lens = 20.0
    cam_obj = bpy.data.objects.new("PreviewCamera", cam_data)
    cam_obj.location = (0.0, -1.55, 1.60)
    cam_obj.rotation_euler = (math.radians(90), 0.0, 0.0)
    col_rig.objects.link(cam_obj)
    scene.camera = cam_obj

    # Configure clean EEVEE viewport/render settings
    try:
        scene.render.engine = "BLENDER_EEVEE"
    except TypeError:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    scene.view_settings.view_transform = "AgX" if "AgX" in [i.identifier for i in scene.view_settings.bl_rna.properties["view_transform"].enum_items] else "Standard"
    scene.view_settings.exposure = -0.35

    print("Built demo interior: 00_Shell, 01_Foreground, 99_Rig (XR_Node_01, XR_Node_02)")


if __name__ == "__main__":
    build_demo_interior()
