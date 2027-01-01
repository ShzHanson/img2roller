"""Render the assembled stamp of a finished run (roller + the two handles + pin).

Usage (Blender background script):
  blender -b --factory-startup --disable-autoexec --gpu-backend opengl -P tools/render_handles.py -- <输出目录> <输出png> [宽度] [高度]

Reads <输出目录>/debug/job.json, imports the roller STL it names
(``outputs.stl``, already in its print pose), builds the two handle halves
with the same code the job uses (``blender_job.build_handle``) and hands
everything to ``blender_job.render_assembled_preview``: the roller is grey,
the handles orange (male) and blue (female), the reference pin red when
``job.pin_stl`` exists, placed with ``assembly_matrix`` / ``pin_matrix`` and
shot with the job's orthographic camera.  One frame is rendered at the given
size (default 1600x1200) and checked like the job's previews; a frame that
does not pass is retried at the job's smaller preview sizes.  Exit code 1 when
no acceptable frame came out, 2 on a usage error.  Used for README pictures
and acceptance, so the result looks exactly like the job's own
``preview_assembled.png``.
"""
import pathlib
import sys

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
if len(argv) < 2:
    print(__doc__)
    sys.exit(2)
out_dir = pathlib.Path(argv[0]).resolve()
png = pathlib.Path(argv[1]).resolve()
width = int(argv[2]) if len(argv) > 2 else 1600
height = int(argv[3]) if len(argv) > 3 else 1200

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

import bpy  # noqa: E402

from img2roller import blender_job as bj, contracts, handles  # noqa: E402


def main() -> int:
    try:
        return render()
    except Exception as exc:  # a traceback alone would still let Blender exit 0
        import traceback
        traceback.print_exc()
        print(f"RENDER_FAILED {type(exc).__name__}: {exc}")
        return 1


def render() -> int:
    job = contracts.JobSpec.read_json(out_dir / "debug" / "job.json")
    if job.handle is None:
        job.handle = contracts.HandleSpec()  # the run built no handles; fit the default ones anyway
    if not job.pin_stl or not pathlib.Path(job.pin_stl).is_file():
        # the job.json of a run without assets carries no pin: look next to the project
        candidate = pathlib.Path(__file__).resolve().parents[1] / "assets" / "pin.stl"
        job.pin_stl = str(candidate) if candidate.is_file() else None

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    # the roller exactly as exported (print pose = scene coordinates)
    before = set(bpy.data.objects)
    bpy.ops.wm.stl_import(filepath=job.outputs.stl)
    fresh = [o for o in bpy.data.objects if o not in before]
    if not fresh:
        print(f"RENDER_FAILED roller STL imported nothing: {job.outputs.stl}")
        return 1
    roller = fresh[0]

    dims = handles.dimensions(job.body)
    handle_objs = {side: bj.build_handle(side, dims, job.handle) for side in handles.SIDES}

    png.parent.mkdir(parents=True, exist_ok=True)
    job.outputs.assembled_preview = str(png)
    # a frame that fails the check is retried at the job's smaller preview
    # sizes, but only those with the requested aspect ratio (the framing is
    # computed for it)
    aspect = width / height
    sizes = ((width, height),) + tuple(
        s for s in bj._PREVIEW_SIZES if s[0] < width and abs(s[0] / s[1] - aspect) < 1e-9
    )
    entry = bj.render_assembled_preview(scene, job, roller, handle_objs, sizes)
    for o in handle_objs.values():
        bpy.data.objects.remove(o, do_unlink=True)
    if not entry["ok"]:
        print(f"RENDER_FAILED {entry.get('reason')}")
        return 1
    print(f"RENDER_OK {entry['path']} {entry['resolution'][0]}x{entry['resolution'][1]} attempts={entry['attempts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
