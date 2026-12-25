#!/usr/bin/env python3
"""Carve the UEFI firmware volume (FD) out of a boot partition dump.

The gts7xlwifi UEFI tree is a separate, unpublished repository, so `build firmware` cannot run
here. The tablet already has that firmware on its boot partition, and `bootimg` only needs the
volume as a file plus its load address and length -- it never compiles it. This script recovers
both from a dump.

Accepted inputs, in the order they are tried:
  * an Android boot image ("ANDROID!" magic): kernel is BootShim + the firmware volume, either
    gzipped or raw;
  * a raw BootShim blob produced outside a boot image (starts with b _start, magic at 0x38);
  * a bare firmware volume (starts with an EFI_FIRMWARE_VOLUME_HEADER).

Two facts make the recovery exact rather than heuristic:
  * BootShim fills the ARM64 image header with text_offset = FD base and image_size = shim + FD
    (scripts/unixnu/bootimg.py asserts the same equality before it compresses), so the header
    names the load address and the total length;
  * an EFI firmware volume stores its own length at +0x20, so the FvLength decides the split
    between the shim and the volume without guessing a shim size.

Usage (TWRP, after `dd if=/dev/block/by-name/boot of=/sdcard/boot.img`):
  python3 scripts/carve-uefi-fd.py boot.img -o fd/GTS7XLWIFI_UPSTREAM.fd
"""
import argparse
import gzip
import hashlib
import json
import struct
import sys
from pathlib import Path

ANDROID_MAGIC = b'ANDROID!'
GZIP_MAGIC = b'\x1f\x8b'
ARM64_MAGIC = b'ARM\x64'
# EFI_FIRMWARE_VOLUME_HEADER: 16 zero bytes, the file-system GUID, then FvLength (8) and the
# signature '_FVH' at 0x28. Both FFS2 and FFS3 are accepted because the board tree may use either.
FFS2_GUID = bytes.fromhex('78e5c49c3d8a1c4f9935896185c32dd3')
FFS3_GUID = bytes.fromhex('7ac07353cb3dca4dbd6f1e9689e7349a')
FV_HEADER = 0x48


def find_fv(blob):
    """Return (offset, length) of the first firmware volume in blob."""
    at = blob.find(b'_FVH')
    while at != -1:
        start = at - 0x28
        if start >= 0:
            header = blob[start:start + 0x30]
            guid = header[0x10:0x20]
            if header[:0x10] == bytes(0x10) and guid in (FFS2_GUID, FFS3_GUID):
                length = struct.unpack_from('<Q', header, 0x20)[0]
                if length >= FV_HEADER and start + length <= len(blob):
                    return start, length
        at = blob.find(b'_FVH', at + 4)
    return None


def find_shim_header(blob):
    """Return (base, total) from the ARM64 image header BootShim writes, or None."""
    at = blob.find(ARM64_MAGIC)
    while at != -1:
        start = at - 0x38
        if start >= 0 and start + 0x40 <= len(blob):
            text_offset, image_size = struct.unpack_from('<QQ', blob, start + 0x08)
            if 0 < image_size <= len(blob) - start:
                return text_offset, image_size, start
        at = blob.find(ARM64_MAGIC, at + 4)
    return None


def decode_os_version(value):
    """Split the v0/v3 os_version field into (a.b.c, yyyy-mm)."""
    if not value:
        return None
    a, b, c = (value >> 25) & 0x7f, (value >> 18) & 0x7f, (value >> 11) & 0x7f
    year = 2000 + ((value >> 4) & 0x7f)
    month = value & 0xf
    return f'{a}.{b}.{c}', f'{year}-{month:02d}'


def boot_image_kernel(data):
    """Return (kernel blob, facts) of an Android boot image, or (None, None) when data is not one."""
    if data[:8] != ANDROID_MAGIC:
        return None, None
    version = struct.unpack_from('<I', data, 40)[0]
    page = 4096
    facts = {'header_version': version}
    if version >= 3:
        kernel_size, ramdisk_size, encoded, header_size = struct.unpack_from('<4I', data, 8)
        start = page * max(1, -(-header_size // page))
        facts.update(header_bytes=header_size, kernel_bytes=kernel_size, ramdisk_bytes=ramdisk_size)
    else:
        kernel_size, kernel_addr, ramdisk_size, ramdisk_addr, second_size, _, tags, header_page, _, encoded = \
            struct.unpack_from('<10I', data, 8)
        page = header_page or page
        start = page
        facts.update(page_size=page, kernel_address=kernel_addr, ramdisk_address=ramdisk_addr,
                     tags_address=tags, second_bytes=second_size)
    decoded = decode_os_version(encoded)
    if decoded is not None:
        facts['os_version'] = {'os_version': decoded[0], 'os_patch_level': decoded[1],
                               'encoded': f'0x{encoded:08x}'}
    return data[start:start + kernel_size], facts


def decode_kernel(kernel):
    if kernel[:2] != GZIP_MAGIC:
        return kernel, 'raw'
    return gzip.decompress(kernel), 'gzip'


def carve(data):
    kernel, image_facts = boot_image_kernel(data)
    source = 'boot-image'
    if kernel is not None:
        kernel, encoding = decode_kernel(kernel)
        source = f'boot-image/{encoding}'
    else:
        kernel, encoding = decode_kernel(data)
        if encoding == 'gzip':
            source = 'bare/gzip'
        else:
            source = 'bare/raw'
    volume = find_fv(kernel)
    if volume is None:
        raise SystemExit('no EFI firmware volume (_FVH) in this dump; is it really the boot partition?')
    offset, length = volume
    fd = kernel[offset:offset + length]
    # The volume header must describe exactly the bytes that follow it.
    stored = struct.unpack_from('<Q', fd, 0x20)[0]
    if stored != length:
        raise SystemExit(f'FvLength {stored:#x} disagrees with the carved size {length:#x}')
    header = find_shim_header(kernel)
    base = None
    if header is not None:
        base, total, _ = header
        if total != offset + length:
            # BootShim appends the volume directly, so image_size must end where the FD ends.
            raise SystemExit(f'the ARM64 header total {total:#x} does not end at the firmware volume ({offset + length:#x})')
    facts = {'source': source, 'base': base, 'size': length, 'shim_bytes': offset,
             'sha256': hashlib.sha256(fd).hexdigest(), 'encoding': encoding}
    if image_facts is not None:
        # These are what Resources/Configs/<board>.toml has to repeat, so hand them over measured.
        facts['carrier_boot_image'] = image_facts
    return fd, facts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('dump', type=Path, help='boot partition dump or a boot image file')
    parser.add_argument('-o', '--output', type=Path, help='where to write the firmware volume')
    parser.add_argument('--json', type=Path, help='also write the recovered facts as JSON')
    args = parser.parse_args(argv)

    data = args.dump.read_bytes()
    fd, facts = carve(data)
    out = args.output
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(fd)
        facts['output'] = str(out)
    text = json.dumps(facts, indent=2)
    if args.json:
        args.json.write_text(text + '\n')
    print(text)
    if facts['base'] is not None:
        print(f"\n[bootimg] --fd {out or '-'} is {facts['size']:#x} bytes; "
              f"Resources/Configs/gts7xlwifi-upstream.toml must say base = {facts['base']:#x}, size = {facts['size']:#x}",
              file=sys.stderr)
    else:
        print(f"\n[bootimg] the firmware volume is {facts['size']:#x} bytes but no ARM64 header was found, "
              "so the load address has to come from the UEFI tree", file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
