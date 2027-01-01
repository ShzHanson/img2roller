"""Validation-contract tests for img2roller.contracts (no Blender needed).

The job JSON is read by the Blender side as plain data: hand-edited files can
carry NaN / Infinity (Python's json accepts both) and relative paths, and the
geometry must stay buildable.  These tests pin down what ``validate()`` and
``read_json()`` refuse.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from img2roller import contracts

#: an absolute output path that never has to exist for validate() to pass;
#: built from the system temp dir so it is absolute on every platform
ABS_STL = str(Path(tempfile.gettempdir()).resolve() / "img2roller_contract_fixtures" / "out.stl")


def job(**overrides) -> contracts.JobSpec:
    """Valid minimal JobSpec (absolute paths); override fields via kwargs."""
    fields = dict(
        name="job",
        body=contracts.BodySpec(),
        relief=contracts.ReliefSpec(),
        components=[contracts.Component(outer=[(0.0, 0.0), (10.0, 0.0), (10.0, 8.0)])],
        pattern_center=(0.0, 0.0),
        outputs=contracts.Outputs(stl=ABS_STL),
        relief_mesh=None,
        ink_rgb=None,
    )
    fields.update(overrides)
    return contracts.JobSpec(**fields)


def test_abs_stl_fixture_is_absolute() -> None:
    """ABS_STL must stay absolute on every platform (validate() requires it)."""
    assert Path(ABS_STL).is_absolute()


# ------------------------------------------------------------------- defaults


def test_default_specs_validate() -> None:
    contracts.BodySpec().validate()
    contracts.ReliefSpec().validate()
    job().validate()


def test_default_geometry_stays_buildable() -> None:
    """The validated defaults are the documented sample-roller geometry."""
    body = contracts.BodySpec()
    assert body.top_radius == body.radius + body.relief_height
    assert 64 <= body.segments <= 20_000
    assert body.relief_height < body.radius
    assert body.relief_height + contracts.ReliefSpec().sink < body.top_radius


# --------------------------------------------------- BodySpec dimension checks


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("length", float("nan")),
        ("radius", float("inf")),
        ("bore_radius", float("nan")),
        ("relief_height", float("-inf")),
        ("neck_end", float("nan")),
        ("lip_end", float("inf")),
    ],
)
def test_body_rejects_non_finite(field: str, value: float) -> None:
    body = contracts.BodySpec(**{field: value})
    with pytest.raises(ValueError, match="must be finite"):
        body.validate()


@pytest.mark.parametrize("segments", [-720, 0, 63, 20_001, 100_000])
def test_body_rejects_segments_out_of_range(segments: int) -> None:
    body = contracts.BodySpec(segments=segments)
    with pytest.raises(ValueError, match="segments"):
        body.validate()


@pytest.mark.parametrize("segments", [64, 20_000])
def test_body_allows_segment_boundaries(segments: int) -> None:
    contracts.BodySpec(segments=segments).validate()


@pytest.mark.parametrize(
    "relief_height",
    [contracts.REFERENCE_RADIUS, contracts.REFERENCE_RADIUS + 1.0],
)
def test_body_rejects_relief_height_ge_radius(relief_height: float) -> None:
    body = contracts.BodySpec(relief_height=relief_height)
    with pytest.raises(ValueError, match="relief_height"):
        body.validate()


# ------------------------------------------------------------------ ReliefSpec


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sink": float("nan")},
        {"sink": float("-inf")},
        {"max_edge": float("inf")},
        {"max_edge": float("nan")},
    ],
)
def test_relief_rejects_non_finite(kwargs: dict) -> None:
    with pytest.raises(ValueError, match="must be finite"):
        contracts.ReliefSpec(**kwargs).validate()


# -------------------------------------------------------------------- JobSpec


def test_job_rejects_sink_reaching_top_radius() -> None:
    """relief_height + sink must stay below the ink surface radius.

    Default body: 0.42 + 25.0 >= 24.905 -> the shells would poke past it.
    """
    spec = job(relief=contracts.ReliefSpec(sink=25.0))
    with pytest.raises(ValueError, match="must be smaller"):
        spec.validate()


@pytest.mark.parametrize(
    "overrides",
    [
        {"outputs": contracts.Outputs(stl="relative/out.stl")},
        {"outputs": contracts.Outputs(stl=ABS_STL, blend="relative/out.blend")},
        {"outputs": contracts.Outputs(stl=ABS_STL, previews=["relative/p.png"])},
        {"relief_mesh": "relative/relief.npy"},
    ],
)
def test_job_rejects_relative_paths(overrides: dict) -> None:
    spec = job(**overrides)
    with pytest.raises(ValueError, match="must be an absolute path"):
        spec.validate()


def test_job_allows_absolute_secondary_paths(tmp_path) -> None:
    """blend / previews / relief_mesh validate as absolute paths even when the
    files do not exist yet (existence is checked later, when they are used)."""
    spec = job(
        outputs=contracts.Outputs(
            stl=ABS_STL,
            blend=str(tmp_path / "out.blend"),
            previews=[str(tmp_path / "p1.png"), str(tmp_path / "p2.png")],
        ),
        relief_mesh=str(tmp_path / "relief.npy"),
    )
    spec.validate()


def test_read_json_rejects_nan_in_body(tmp_path) -> None:
    """A hand-edited job.json with NaN survives json round-tripping and must be
    refused by read_json (the very path the Blender job takes)."""
    data = job().to_dict()
    data["body"]["length"] = float("nan")
    path = tmp_path / "nan.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="must be finite"):
        contracts.JobSpec.read_json(path)


# ----------------------------------------------------------------- round trip


def test_job_round_trips_through_json_with_ink(tmp_path) -> None:
    """write_json -> read_json preserves every field, ink_rgb included."""
    original = job(
        name="roundtrip",
        body=contracts.BodySpec(length=80.0, radius=30.0, segments=128),
        relief=contracts.ReliefSpec(sink=0.2, max_edge=1.0),
        components=[
            contracts.Component(
                outer=[(0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (0.0, 8.0)], area_mm2=96.0
            ),
            contracts.Component(
                outer=[(20.0, -6.0), (32.0, -6.0), (32.0, 6.0), (20.0, 6.0)],
                holes=[[(23.0, -3.0), (26.0, -3.0), (26.0, 0.0), (23.0, 0.0)]],
                area_mm2=120.0,
            ),
        ],
        pattern_center=(15.0, -3.5),
        outputs=contracts.Outputs(
            stl=str(tmp_path / "out.stl"),
            blend=str(tmp_path / "out.blend"),
            previews=[str(tmp_path / "p1.png"), str(tmp_path / "p2.png")],
            orientation="flat",
        ),
        relief_mesh=str(tmp_path / "relief.npy"),
        ink_rgb=(29, 56, 110),
    )
    original.validate()

    path = tmp_path / "job.json"
    original.write_json(path)
    loaded = contracts.JobSpec.read_json(path)

    assert loaded == original
    assert loaded.ink_rgb == (29, 56, 110)
    assert type(loaded.ink_rgb) is tuple
    assert loaded.body == original.body
    assert loaded.relief == original.relief
    assert loaded.outputs == original.outputs
    assert loaded.pattern_center == (15.0, -3.5)
    assert [c.area_mm2 for c in loaded.components] == [96.0, 120.0]
    assert loaded.components[1].holes == [[(23.0, -3.0), (26.0, -3.0), (26.0, 0.0), (23.0, 0.0)]]


def test_ink_rgb_rejects_bad_values(tmp_path) -> None:
    """ink_rgb must be three ints in 0..255 or None."""
    for bad in ((300, 0, 0), (1, 2), (1.5, 2, 3), (1, 2, "3"), "navy"):
        spec = job(ink_rgb=bad)
        with pytest.raises(ValueError, match="ink_rgb"):
            spec.validate()


# ----------------------------------------------------------------- HandleSpec


@pytest.mark.parametrize("rib_height", [-0.1, 0.61, float("nan"), float("inf")])
def test_handle_rib_height_out_of_range_is_rejected(rib_height: float) -> None:
    """NaN / inf slip past a plain range check (every comparison is False), so
    validate() has to look for them explicitly."""
    with pytest.raises(ValueError, match="rib_height"):
        contracts.HandleSpec(rib_height=rib_height).validate()


@pytest.mark.parametrize("rib_height", [0.0, 0.25, 0.6])
def test_handle_rib_height_boundaries_are_accepted(rib_height: float) -> None:
    contracts.HandleSpec(rib_height=rib_height).validate()


def test_handle_default_rib_height() -> None:
    """The default sits in the middle of the accepted range, at 0.25 mm."""
    assert contracts.DEFAULT_RIB_HEIGHT == 0.25
    assert contracts.RIB_HEIGHT_MAX == 0.6
    assert contracts.HandleSpec().rib_height == contracts.DEFAULT_RIB_HEIGHT
    contracts.HandleSpec().validate()


def test_job_validates_the_handle_spec() -> None:
    """JobSpec.validate() forwards to HandleSpec.validate()."""
    spec = job(handle=contracts.HandleSpec(rib_height=0.61), outputs=_handle_outputs())
    with pytest.raises(ValueError, match="rib_height"):
        spec.validate()


# ---------------------------------------------------------- handle file paths

#: absolute handle paths for the tests, built next to ABS_STL; the files never
#: have to exist for validate() to pass
_HANDLE_DIR = Path(ABS_STL).parent
HANDLE_STLS = [str(_HANDLE_DIR / "打印滚筒把1.stl"), str(_HANDLE_DIR / "打印滚筒把2.stl")]
ASSEMBLED_PNG = str(_HANDLE_DIR / "assembled.png")
PIN_STL = str(_HANDLE_DIR / "pin.stl")


def _handle_outputs(**overrides) -> contracts.Outputs:
    """Outputs with stl plus both handle paths; override any field via kwargs."""
    fields = dict(stl=ABS_STL, handles=list(HANDLE_STLS))
    fields.update(overrides)
    return contracts.Outputs(**fields)


@pytest.mark.parametrize(
    "handles",
    [
        ["relative/a.stl"],
        list(HANDLE_STLS[:1]) + ["relative/b.stl"],  # the second entry is checked too
    ],
)
def test_job_rejects_relative_handle_paths(handles: list) -> None:
    spec = job(handle=contracts.HandleSpec(), outputs=contracts.Outputs(stl=ABS_STL, handles=handles))
    with pytest.raises(ValueError, match=r"outputs\.handles\[\d+\] must be an absolute path"):
        spec.validate()


def test_job_allows_absolute_handle_paths() -> None:
    """handles / assembled_preview / pin_stl validate like the other output paths:
    absolute is enough, the files do not have to exist yet."""
    spec = job(
        handle=contracts.HandleSpec(rib_height=0.4),
        outputs=contracts.Outputs(
            stl=ABS_STL, handles=HANDLE_STLS, assembled_preview=ASSEMBLED_PNG
        ),
        pin_stl=PIN_STL,
    )
    spec.validate()
    assert spec.outputs.handles == HANDLE_STLS


@pytest.mark.parametrize(
    ("overrides", "label"),
    [
        ({"outputs": contracts.Outputs(stl=ABS_STL, assembled_preview="relative/p.png")}, "assembled_preview"),
        ({"pin_stl": "relative/pin.stl"}, "pin_stl"),
    ],
)
def test_job_rejects_relative_preview_and_pin_paths(overrides: dict, label: str) -> None:
    spec = job(**overrides)
    with pytest.raises(ValueError, match=f"{label} must be an absolute path"):
        spec.validate()


# ----------------------------------------------------- handle / outputs consistency


def test_job_rejects_handle_paths_without_handle_spec() -> None:
    """outputs.handles set but handle=None: the job would name files it never writes."""
    spec = job(outputs=_handle_outputs())
    with pytest.raises(ValueError, match="must be set together"):
        spec.validate()


def test_job_rejects_handle_spec_without_handle_paths() -> None:
    """handle set but outputs.handles empty: the Blender job would have nowhere to write."""
    spec = job(handle=contracts.HandleSpec(), outputs=contracts.Outputs(stl=ABS_STL))
    with pytest.raises(ValueError, match="must be set together"):
        spec.validate()


def test_job_without_handles_stays_valid_with_defaults() -> None:
    """The new optional fields change nothing for a job that builds no handles."""
    spec = job()
    spec.validate()
    assert spec.handle is None and spec.pin_stl is None
    assert spec.outputs.handles == [] and spec.outputs.assembled_preview is None
    # positional construction of Outputs is unaffected by the two new fields
    assert contracts.Outputs("x").handles == []
    assert contracts.Outputs("x").assembled_preview is None


# ----------------------------------------------------------- round trip, legacy


def test_job_round_trips_through_json_with_handles(tmp_path) -> None:
    """handle, both handle paths, assembled_preview and pin_stl survive
    write_json -> read_json."""
    original = job(
        handle=contracts.HandleSpec(rib_height=0.4),
        outputs=contracts.Outputs(
            stl=str(tmp_path / "out.stl"),
            handles=[str(tmp_path / "打印滚筒把1.stl"), str(tmp_path / "打印滚筒把2.stl")],
            assembled_preview=str(tmp_path / "assembled.png"),
        ),
        pin_stl=str(tmp_path / "pin.stl"),
    )
    original.validate()

    path = tmp_path / "job.json"
    original.write_json(path)
    loaded = contracts.JobSpec.read_json(path)

    assert loaded == original
    assert loaded.handle == original.handle == contracts.HandleSpec(rib_height=0.4)
    assert loaded.pin_stl == original.pin_stl
    assert loaded.outputs.handles == original.outputs.handles
    assert loaded.outputs.assembled_preview == original.outputs.assembled_preview
    # the file really carries the new keys (to_dict needs no change: asdict does it)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["handle"] == {"rib_height": 0.4}
    assert data["pin_stl"] == str(tmp_path / "pin.stl")
    assert data["outputs"]["handles"] == original.outputs.handles
    assert data["outputs"]["assembled_preview"] == original.outputs.assembled_preview


def test_from_dict_accepts_a_job_json_without_the_handle_keys(tmp_path) -> None:
    """A job.json written before the handles existed has no ``handle`` /
    ``pin_stl`` / ``outputs.handles`` / ``outputs.assembled_preview`` and must
    still parse -- that is what an old debug/job.json looks like."""
    data = job().to_dict()
    assert data["handle"] is None and data["outputs"]["handles"] == []  # the keys we strip below
    for key in ("handle", "pin_stl"):
        del data[key]
    for key in ("handles", "assembled_preview"):
        del data["outputs"][key]

    loaded = contracts.JobSpec.from_dict(data)
    assert loaded.handle is None
    assert loaded.pin_stl is None
    assert loaded.outputs.handles == []
    assert loaded.outputs.assembled_preview is None
    assert loaded == job()

    # the same text through read_json, the path the Blender job takes
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert contracts.JobSpec.read_json(path) == job()


def test_from_dict_accepts_a_hand_written_legacy_job() -> None:
    """Same guarantee for a minimal job dict typed by hand, not derived from to_dict()."""
    legacy = {
        "name": "legacy",
        "body": {"length": 78.0, "radius": 24.485, "relief_height": 0.42},
        "relief": {"sink": 0.1, "max_edge": 0.8},
        "components": [{"outer": [[0.0, 0.0], [10.0, 0.0], [10.0, 8.0]], "holes": [], "area_mm2": 0.0}],
        "pattern_center": [0.0, 0.0],
        "outputs": {"stl": ABS_STL, "blend": None, "previews": [], "orientation": "upright"},
        "relief_mesh": None,
        "ink_rgb": None,
    }
    loaded = contracts.JobSpec.from_dict(legacy)
    assert loaded.handle is None and loaded.pin_stl is None
    assert loaded.outputs.handles == [] and loaded.outputs.assembled_preview is None
    assert loaded.body.radius == 24.485
