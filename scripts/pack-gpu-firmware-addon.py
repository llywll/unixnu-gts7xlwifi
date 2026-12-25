#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pack this tablet's proprietary firmware into the GPU addon (NGPUADD2) that the
kernel image embeds (package/T970GpuAddon.S) and installs into the mounted Data
volume at /private/var/ngpu/<name> before the addon mounts (kern_exec.c).

Layout is exactly UniXNU scripts/make-gpu-addon.py / addon-add-dir.py:
  "NGPUADD2", u32 count, u32 0, u64 total; per file u32 name bytes (with NUL),
  u32 mode, u64 size, u64 packed size, name padded to 8, zlib(9) padded to 8.

The addon paths are relative to /private/var/ngpu (see
UniXNU patches/xnu/zzy-native-gpu-addon-mount.patch: snprintf(..., "/private/var/ngpu/%s", name)).
Firmware paths match the readers:
  package/T970WifiStack.cpp  kFirmwareRoot = /private/var/ngpu/firmware/qca6390/
  package/T970Bluetooth.cpp  /private/var/ngpu/firmware/qca6390/
  package/T970Adsp.cpp       /private/var/ngpu/firmware/adsp/adsp.mbn
  package/T970Sensors.cpp    /private/var/ngpu/firmware/slpi/slpi.mbn

Note: this packs ONLY the firmware, into gpu-firmware.addon (a fragment, NOT the
.cache/firmware/gpu/gpu.addon that scripts/build-adreno650.py embeds). A complete
GPU addon additionally carries the owner-built NativeAdrenoMetal.bundle,
adrenoprobed and its launchd plists from UniXNU scripts/make-gpu-addon.py (which
needs the macOS/Xcode plugin build). Do NOT put a firmware-only addon at
gpu.addon: build-adreno650.py would embed it verbatim and silently drop the Metal
plugin. Merge the fragment into the full addon on the build host with:

  python3 <UniXNU>/scripts/addon-add-dir.py full.addon gpu.addon \\
      --addon gpu-firmware.addon

Usage: python3 scripts/pack-gpu-firmware-addon.py [--out FILE] [--check]
"""
import hashlib
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FW = ROOT / '.cache/firmware'
OUT = FW / 'gpu/gpu-firmware.addon'

# addon path -> local firmware file
FILES = {
    'firmware/qca6390/amss20.bin':  'wifi/qca6390/amss20.bin',
    'firmware/qca6390/m3.bin':      'wifi/qca6390/m3.bin',
    'firmware/qca6390/bdwlan.elf':  'wifi/qca6390/bdwlan.elf',
    'firmware/qca6390/bdwlan.e05':  'wifi/qca6390/bdwlan.e05',
    'firmware/qca6390/bdwlan.elf1': 'wifi/qca6390/bdwlan.elf1',
    'firmware/qca6390/bdwlan.elf2': 'wifi/qca6390/bdwlan.elf2',
    'firmware/qca6390/regdb.bin':   'wifi/qca6390/regdb.bin',
    'firmware/qca6390/htbtfw20.tlv': 'bt/htbtfw20.tlv',
    'firmware/qca6390/htnv20.bin':   'bt/htnv20.bin',
    'firmware/adsp/adsp.mbn':       'adsp/adsp.mbn',
    'firmware/slpi/slpi.mbn':       'slpi/slpi.mbn',
}


def pad(b):
    return b + bytes(-len(b) % 8)


def build():
    body = b''
    names = []
    for name, rel in sorted(FILES.items()):
        src = FW / rel
        if not src.is_file():
            raise SystemExit(f'missing firmware: {src}')
        data = src.read_bytes()
        raw = name.encode() + b'\0'
        assert len(raw) <= 160 and not name.startswith('/') and '..' not in name.split('/')
        packed = zlib.compress(data, 9)
        body += struct.pack('<IIQQ', len(raw), 0o644, len(data), len(packed)) + pad(raw) + pad(packed)
        names.append((name, len(data), len(packed), hashlib.sha256(data).hexdigest()))
    return b'NGPUADD2' + struct.pack('<IIQ', len(names), 0, 24 + len(body)) + body, names


def verify(blob):
    """Round-trip the format the way UniXNU addon-add-dir.py reads it."""
    assert blob[:8] == b'NGPUADD2', 'bad magic'
    count, _, total = struct.unpack('<IIQ', blob[8:24])
    assert total == len(blob), (total, len(blob))
    at, out = 24, []
    for _ in range(count):
        plen, mode, size, packed = struct.unpack_from('<IIQQ', blob, at)
        at += 24
        name = blob[at:at + plen - 1].decode()
        at += (plen + 7) & ~7
        data = zlib.decompress(blob[at:at + packed])
        assert len(data) == size
        at += (packed + 7) & ~7
        out.append((name, mode, size, hashlib.sha256(data).hexdigest()))
    assert at == len(blob), (at, len(blob))
    return out


def main():
    out = OUT
    if '--out' in sys.argv:
        out = Path(sys.argv[sys.argv.index('--out') + 1])
    blob, names = build()
    got = {n: (mode, size, h) for n, mode, size, h in verify(blob)}
    for name, size, packed, h in names:
        mode, rsize, rh = got[name]
        assert mode == 0o644 and rsize == size and rh == h, name
        print(f'0644 {size:>10} {packed:>10} {h[:16]} {name}')
    if '--check' in sys.argv:
        ok = out.is_file() and out.read_bytes() == blob
        print(('MATCH' if ok else 'DIFF ') + ' ' + str(out))
        sys.exit(0 if ok else 1)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)
    print(f'{out}: {len(names)} files, {len(blob)} bytes, sha256 {hashlib.sha256(blob).hexdigest()}')


if __name__ == '__main__':
    main()
