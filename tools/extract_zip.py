"""Extract an untrusted zip into a fresh directory under safe ASCII names.

Usage: python -I extract_zip.py <archive.zip> <new_empty_outdir>

Original (possibly non-ASCII) file names are recorded in manifest.json.
"""
import json
import pathlib
import sys
import zipfile

sys.stdout.reconfigure(encoding="utf-8")


def real_name(zi: zipfile.ZipInfo) -> str:
    if zi.flag_bits & 0x800:  # UTF-8 flag set: name is already correct
        return zi.filename
    raw = zi.filename.encode("cp437", errors="replace")
    for enc in ("gbk", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return zi.filename


def main() -> None:
    zpath, outdir = sys.argv[1], pathlib.Path(sys.argv[2])
    outdir.mkdir(parents=True, exist_ok=False)
    manifest = []
    with zipfile.ZipFile(zpath) as zf:
        for idx, zi in enumerate(zf.infolist()):
            if zi.is_dir():
                continue
            suffix = pathlib.PureWindowsPath(zi.filename).suffix.lower() or ".bin"
            safe = f"part_{idx}{suffix}"
            # Only regular file names are honoured; never follow member paths.
            data = zf.read(zi)
            (outdir / safe).write_bytes(data)
            manifest.append(
                {"safe_name": safe, "original_name": real_name(zi), "bytes": len(data)}
            )
    (outdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for m in manifest:
        print(f"{m['safe_name']:14s} {m['bytes']:>10d}  {m['original_name']}")


if __name__ == "__main__":
    main()
