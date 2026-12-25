#!/usr/bin/env python3
"""Print the userdata geometry a `[userdata]` section needs, read from a GPT dump.

`unixnu build userdata` sizes the partition from board.toml `[userdata] first_lba / last_lba`
in 4096-byte blocks, and docs/.vitepress/device-records/dagu.toml is explicit that these are
measured on the unit and never copied from another board. This script measures them from a GPT
dump instead of asking someone to read numbers off a partition table.

Dump (TWRP, read-only):
  dd if=/dev/block/sda of=/sdcard/gpt.bin bs=512 count=64
  # or, per LUN: /dev/block/sdb, /dev/block/sdc ...

`dd bs=512` only sets the byte granularity of the copy; it does not rename the GPT's logical
blocks. A UFS LUN usually uses 4096-byte logical blocks, so the LBA size is detected by trying
the candidates and keeping the one whose header CRC validates -- assuming 512 would silently
read the entry array from the wrong offset.
"""
import argparse
import binascii
import json
import struct
import sys
import uuid
from pathlib import Path

GPT_MAGIC = b'EFI PART'
HEADER_SIZE = 92
# GPT type GUIDs are stored little-endian in their first three fields, so the byte order below is
# the on-disk order, not the textual one.
LINUX_DATA = bytes.fromhex('af3dc60f838472478e793d69d8477de4')


def parse_header(data, sector, lba_bytes):
    """Return (entry_lba, count, entry_size, header_lba_bytes) from the GPT header at `sector`."""
    base = sector * lba_bytes
    header = data[base:base + HEADER_SIZE]
    if header[:8] != GPT_MAGIC:
        raise ValueError(f'no EFI PART signature at LBA {sector}')
    header_size = struct.unpack_from('<I', header, 12)[0]
    crc, stored = struct.unpack_from('<I', header, 16)[0], None
    # The header CRC covers header_size bytes with the CRC field zeroed.
    raw = bytearray(data[base:base + header_size])
    struct.pack_into('<I', raw, 16, 0)
    stored = binascii.crc32(bytes(raw)) & 0xffffffff
    entry_lba = struct.unpack_from('<Q', header, 72)[0]
    count, entry_size = struct.unpack_from('<II', header, 80)
    return {'entry_lba': entry_lba, 'count': count, 'entry_size': entry_size,
            'header_size': header_size, 'crc_ok': crc == stored,
            'first_usable': struct.unpack_from('<Q', header, 40)[0],
            'last_usable': struct.unpack_from('<Q', header, 48)[0]}


def entries(data, header, lba_bytes):
    table = header['entry_lba'] * lba_bytes
    for index in range(header['count']):
        at = table + index * header['entry_size']
        entry = data[at:at + header['entry_size']]
        if len(entry) < 128 or entry[:16] == bytes(16):
            continue
        first, last, attrs = struct.unpack_from('<QQQ', entry, 32)
        name = entry[56:128].decode('utf-16-le').split('\x00')[0]
        yield {'index': index, 'type': str(uuid.UUID(bytes_le=entry[:16])),
               'uuid': str(uuid.UUID(bytes_le=entry[16:32])), 'name': name,
               'first_lba': first, 'last_lba': last, 'attrs': attrs}


def detect(data, explicit):
    """Return (lba_bytes, header) for the LBA size whose header CRC validates."""
    candidates = [explicit] if explicit else [512, 4096, 2048, 1024]
    seen = []
    for lba_bytes in candidates:
        try:
            header = parse_header(data, 1, lba_bytes)
        except (ValueError, struct.error):
            continue
        seen.append((lba_bytes, header['crc_ok'], header['entry_size']))
        # A valid header CRC is the only self-check the format offers, and an entry size that is
        # not a power of two means the header itself was read from the wrong offset.
        if header['crc_ok'] and header['entry_size'] >= 128:
            return lba_bytes, header
    raise SystemExit(f'no GPT header with a valid CRC at any of {candidates}; tried: {seen}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('dump', type=Path, help='GPT dump starting at LBA 0')
    parser.add_argument('--lba-bytes', type=int, default=0,
                        help='GPT logical block size; 0 detects it (default 0)')
    parser.add_argument('--block-bytes', type=int, default=4096, help='board.toml lba_bytes (default 4096)')
    parser.add_argument('--name', default='userdata', help='partition name to measure (default userdata)')
    parser.add_argument('--json', type=Path, help='write the result as JSON')
    args = parser.parse_args(argv)

    data = args.dump.read_bytes()
    lba_bytes, header = detect(data, args.lba_bytes)
    table = list(entries(data, header, lba_bytes))
    wanted = [entry for entry in table if entry['name'].lower() == args.name.lower()]
    if not wanted:
        names = ', '.join(sorted({entry['name'] for entry in table if entry['name']})) or '(none)'
        raise SystemExit(f'no partition named {args.name!r} in this GPT; it has: {names}')
    entry = wanted[0]
    rounded = False
    if lba_bytes == args.block_bytes:
        first, last = entry['first_lba'], entry['last_lba']
    elif args.block_bytes % lba_bytes:
        raise SystemExit(f'{args.block_bytes}-byte blocks are not a multiple of the {lba_bytes}-byte GPT LBA')
    else:
        ratio = args.block_bytes // lba_bytes
        if entry['first_lba'] % ratio:
            raise SystemExit(f'userdata starts at LBA {entry["first_lba"]}, which is not aligned to '
                             f'{args.block_bytes}-byte blocks; the geometry cannot be expressed in '
                             'board.toml lba_bytes without moving the partition')
        first = entry['first_lba'] // ratio
        # Floor the end: a partition that stops inside a block must never be written past.
        last = entry['last_lba'] // ratio
        rounded = last * ratio != entry['last_lba']
    facts = {'name': entry['name'], 'partition_uuid': entry['uuid'], 'type': entry['type'],
             'first_lba': first, 'last_lba': last, 'lba_bytes': args.block_bytes,
             'blocks': last - first + 1, 'bytes': (last - first + 1) * args.block_bytes,
             'gpt_lba_bytes': lba_bytes, 'gpt_header_crc_ok': header['crc_ok'],
             'last_lba_rounded_down': rounded,
             'gpt_extent': {'first_lba': entry['first_lba'], 'last_lba': entry['last_lba']},
             'partitions': [{'name': e['name'], 'first_lba': e['first_lba'], 'last_lba': e['last_lba']}
                            for e in table if e['name']]}
    print(json.dumps(facts, indent=2))
    if args.json:
        args.json.write_text(json.dumps(facts, indent=2) + '\n')
    if rounded:
        print('note: the GPT end falls inside a block and was rounded down', file=sys.stderr)
    print(f"\n[userdata]\nfirst_lba = {first}\nlast_lba = {last}\nlba_bytes = {args.block_bytes}", file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
