"""Render STL parts with Blender in background mode (no GUI, no auto-exec).

Usage:
  blender -b --factory-startup --disable-autoexec -P render_parts.py -- <out_dir> <stl> [<stl> ...]

Each part gets a turntable of Workbench renders (perspective) plus a row of
all parts laid out side by side.
"""
import math
import pathlib
import sys

import bpy
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1 :]
out_dir = pathlib.Path(argv[0])
out_dir.mkdir(parents=True, exist_ok=True)
paths = argv[1:]


def reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "SINGLE"
    scene.display.shading.single_color = (0.75, 0.78, 0.85)
    scene.display.shading.show_cavity = True
    scene.display.shading.cavity_type = "BOTH"
    scene.display.shading.show_shadows = True
    scene.render.film_transparent = False
    scene.world = bpy.data.worlds.new("W")
    scene.world.color = (0.12, 0.12, 0.13)
    scene.view_settings.view_transform = "Standard"


def import_stl(path: str):
    before = set(bpy.data.objects)
    bpy.ops.wm.stl_import(filepath=path)
    return [o for o in bpy.data.objects if o not in before]


def add_camera(target: Vector, distance: float, azimuth: float, elevation: float, name: str):
    cam_data = bpy.data.cameras.new(name)
    cam_data.lens = 50
    cam = bpy.data.objects.new(name, cam_data)
    bpy.context.scene.collection.objects.link(cam)
    d = math.radians(azimuth)
    e = math.radians(elevation)
    offset = Vector((math.cos(e) * math.cos(d), math.cos(e) * math.sin(d), math.sin(e))) * distance
    cam.location = target + offset
    direction = target - cam.location
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return cam


def render(cam, out_path: pathlib.Path, res=(1280, 960)) -> None:
    scene = bpy.context.scene
    scene.camera = cam
    scene.render.resolution_x, scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(out_path)
    bpy.ops.render.render(write_still=True)


def bounds(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


for path in paths:
    reset_scene()
    objs = import_stl(path)
    lo, hi = bounds(objs)
    center = (lo + hi) / 2
    diag = (hi - lo).length
    print(f"[render] {pathlib.Path(path).name} size={tuple(round(v, 3) for v in (hi - lo))} "
          f"center={tuple(round(v, 3) for v in center)}")
    stem = pathlib.Path(path).stem
    views = {
        "iso": (35, 30),
        "front": (270, 0),
        "top": (0, 89),
        "side": (0, 0),
        "back": (90, 0),
    }
    for name, (az, el) in views.items():
        cam = add_camera(center, diag * 1.5, az, el, f"cam_{name}")
        render(cam, out_dir / f"{stem}__{name}.png")
