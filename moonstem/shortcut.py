"""Start-menu and desktop shortcuts for Moonstem Studio, with its own icon.

`python -m moonstem shortcut` creates them; `python -m moonstem shortcut --remove` deletes them.

The icon is drawn here in plain Python, no image library: the Moonstem mark (a crescent moon on a
stem) is rasterised with supersampling (each pixel is the average of 4x4 sub-samples, which gives
smooth edges), encoded as PNG by hand (zlib + chunk checksums), and packed into an .ico file, which
is just a small directory of the same picture at several sizes.
"""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

NAME = "Moonstem Studio"
SIZES = (16, 24, 32, 48, 64, 256)
GOLD = (243, 210, 122)       # moonlight, the Studio's data hue
TILE = (11, 12, 14)          # the night ground


# ------------------------------------------------------------------------------- drawing the mark
# the stem: a gentle curve (quadratic Bezier) from the moon's lowest point down to an offset root
_STEM = [((1 - t) ** 2 * 15.5 + 2 * (1 - t) * t * 16.4 + t * t * 11.6,
          (1 - t) ** 2 * 20.5 + 2 * (1 - t) * t * 25.6 + t * t * 27.6) for t in [i / 40 for i in range(41)]]


def _near_stem(x: float, y: float, half: float = 1.05) -> bool:
    return any((x - sx) ** 2 + (y - sy) ** 2 <= half ** 2 for sx, sy in _STEM)


def _mark_coverage(x: float, y: float) -> tuple[float, float]:
    """Is this point (in the 32x32 mark space) gold? Returns (gold, hole). Same shapes as the SVG
    mark in the Studio: a crescent moon opening up-right, a curved stem from its lowest point, a root."""
    in_outer = (x - 15.5) ** 2 + (y - 12.5) ** 2 <= 9.6 ** 2
    in_cut = (x - 20.6) ** 2 + (y - 8.4) ** 2 <= 8.2 ** 2
    crescent = in_outer and not in_cut
    root = (x - 11.4) ** 2 + (y - 27.7) ** 2 <= 2.3 ** 2
    stem = 19.5 <= y <= 28.5 and 9 <= x <= 18 and _near_stem(x, y)
    return (1.0 if (crescent or stem or root) else 0.0), 0.0


def _rounded_tile(x: float, y: float, size: float, radius: float) -> bool:
    cx = min(max(x, radius), size - radius)
    cy = min(max(y, radius), size - radius)
    return (x - cx) ** 2 + (y - cy) ** 2 <= radius ** 2


def render(size: int, samples: int = 4) -> bytes:
    """RGBA pixels of the app icon at `size`: the gold mark on a dark rounded tile."""
    out = bytearray()
    radius = size * 0.22
    scale = 32 / (size * 0.80)                 # the mark fills 80% of the tile
    offset = size * 0.10
    for py in range(size):
        for px in range(size):
            tile = gold = 0.0
            for sy in range(samples):
                for sx in range(samples):
                    x, y = px + (sx + 0.5) / samples, py + (sy + 0.5) / samples
                    if not _rounded_tile(x, y, size, radius):
                        continue
                    tile += 1
                    g, hole = _mark_coverage((x - offset) * scale, (y - offset) * scale)
                    gold += g if not hole else 0
            n = samples * samples
            a, g = tile / n, gold / n
            if a == 0:
                out += b"\0\0\0\0"
                continue
            mix = g / a                            # share of the visible tile that is gold
            rgb = [round(TILE[i] * (1 - mix) + GOLD[i] * mix) for i in range(3)]
            out += bytes(rgb + [round(a * 255)])
    return bytes(out)


def png(size: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\0" + rgba[y * size * 4:(y + 1) * size * 4] for y in range(size))   # filter byte 0 per row
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def write_icon(path: Path) -> Path:
    images = [(s, png(s, render(s))) for s in SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for s, data in images:
        entries += struct.pack("<BBBBHHII", 0 if s >= 256 else s, 0 if s >= 256 else s, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        blobs += data
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entries + blobs)
    return path


def icon_path() -> Path:
    return Path.home() / ".moonstem" / "moonstem.ico"


# ------------------------------------------------------------------------------- shortcuts
def _folders() -> list[Path]:
    start = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    desktop = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                             capture_output=True, text=True, timeout=30).stdout.strip()
    return [start] + ([Path(desktop)] if desktop else [])


def create() -> list[Path]:
    if os.name != "nt":
        raise RuntimeError("shortcuts are only made on Windows; run `python -m moonstem studio`")
    ico = write_icon(icon_path())
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe   # no console window
    made = []
    for folder in _folders():
        lnk = folder / f"{NAME}.lnk"
        ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:MS_LNK); "
              "$s.TargetPath = $env:MS_EXE; $s.Arguments = '-m moonstem studio'; "
              "$s.WorkingDirectory = $env:USERPROFILE; $s.IconLocation = $env:MS_ICO + ',0'; "
              "$s.Description = 'Moonstem Studio: your AI memory map'; $s.Save()")
        env = {**os.environ, "MS_LNK": str(lnk), "MS_EXE": str(quiet), "MS_ICO": str(ico)}   # no quoting games
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and lnk.exists():
            made.append(lnk)
    return made


def remove() -> list[Path]:
    gone = []
    for folder in _folders():
        lnk = folder / f"{NAME}.lnk"
        if lnk.exists():
            lnk.unlink()
            gone.append(lnk)
    return gone


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--remove" in argv:
        for p in remove():
            print(f"✓ removed {p}")
        return 0
    made = create()
    for p in made:
        print(f"✓ {p}")
    if not made:
        print("✗ couldn't create shortcuts")
        return 1
    print(f"Icon: {icon_path()}. Open Moonstem Studio from the Start menu or your desktop.")
    return 0
