# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a deterministic Blender 5.x Extension ZIP with Python 3.11+."""

import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

root = Path(__file__).resolve().parent
src = root / "takeyourspace"
manifest = tomllib.loads((src / "blender_manifest.toml").read_text("utf-8"))
slug = manifest["name"].replace(" ", "-")
output = root / "dist" / f"{slug}-{manifest['version']}.zip"
output.parent.mkdir(exist_ok=True)
with ZipFile(output, "w") as z:
    for p in sorted(src.rglob("*")):
        if p.is_file() and (p.suffix == ".py" or p.name == "blender_manifest.toml"):
            info = ZipInfo(p.relative_to(src).as_posix())
            info.external_attr = 0o100644 << 16
            z.writestr(info, p.read_bytes(), compress_type=ZIP_DEFLATED)
    lic_info = ZipInfo("LICENSE")
    lic_info.external_attr = 0o100644 << 16
    z.writestr(lic_info, (root / "LICENSE").read_bytes(), compress_type=ZIP_DEFLATED)
print(output)
