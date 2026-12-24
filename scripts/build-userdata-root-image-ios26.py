#!/usr/bin/env python3
"""Build the Ace 3V userdata root image for the iPhone 17,2 iOS 26.5.2 23F84 profile.

Layout (all offsets from the first byte of userdata, little-endian):
    0x000000  SHNGROOT v2 manifest block (4096 bytes), zero padded to 1 MiB
    ....      window "OS"           raw APFS container, 1 MiB aligned
    ....      window "SystemOS"     raw APFS container, 1 MiB aligned
    ....      object "OS.vroot"     OS signed-policy block hash table (32 bytes per 4 KiB block)
    ....      object "SystemOS.vroot"
The kernel reads the header-only owner policies from kernel.macho.vroot and loads the two hash
tables from these userdata objects (NativeUfs::policyTableLba).

This script only builds an image; it never writes to a device.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024 * 1024


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(8 * MIB), b''):
            digest.update(chunk)
    return digest.hexdigest()


def align_up(value, align=MIB):
    return (value + align - 1) // align * align


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--os-image', type=Path, required=True)
    parser.add_argument('--systemos-image', type=Path, required=True)
    parser.add_argument('--policies', type=Path, required=True, help='directory holding OS/ and SystemOS/ policy dirs')
    parser.add_argument('--profile', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'build/userdata-root-ios26/userdata-root.img')
    parser.add_argument('--userdata-bytes', type=int, default=(0x3a773fa - 0x3d82ec + 1) * 4096)
    args = parser.parse_args()

    import tomllib
    profile = tomllib.loads(args.profile.read_text())
    root = profile['root']
    policy = {}
    for name, image, component, uuid_key, sha_key in (
        ('OS', args.os_image, 'os', 'os_volume_uuid', 'os_image_sha256'),
        ('SystemOS', args.systemos_image, 'systemos', 'systemos_volume_uuid', 'systemos_image_sha256'),
    ):
        directory = args.policies / name
        record = json.loads((directory / 'manifest.json').read_text())
        hashes = directory / 'hashes.bin'
        if record['image_bytes'] != image.stat().st_size:
            raise SystemExit(f'{name}: image size differs from the signed policy record')
        if record['image_sha256'] != root[sha_key]:
            raise SystemExit(f'{name}: image digest differs from the OS profile')
        if record['volume_uuid'] != root[uuid_key]:
            raise SystemExit(f'{name}: volume UUID differs from the OS profile')
        if hashlib.sha256(hashes.read_bytes()).hexdigest() != record['hash_table_sha256']:
            raise SystemExit(f'{name}: hash table digest differs from the policy record')
        policy[name] = (image, record, hashes)

    layout = []
    cursor = MIB
    for name in ('OS', 'SystemOS'):
        image, record, hashes = policy[name]
        layout.append((name, 'window', cursor, image, record['image_sha256'], hashes))
        cursor = align_up(cursor + image.stat().st_size)
    for name in ('OS', 'SystemOS'):
        image, record, hashes = policy[name]
        layout.append((name + '.vroot', 'object', cursor, hashes, record['hash_table_sha256'], None))
        cursor = align_up(cursor + hashes.stat().st_size)
    image_bytes = cursor
    if image_bytes > args.userdata_bytes:
        raise SystemExit(f'Refusing: image {image_bytes} exceeds userdata {args.userdata_bytes}')

    args.output.parent.mkdir(parents=True, exist_ok=True)
    manifest = bytearray(4096)
    manifest[0:8] = b'SHNGROOT'
    struct.pack_into('<IIQ', manifest, 8, 2, len(layout), image_bytes)
    for index, (name, kind, offset, source, digest_hex, hashes) in enumerate(layout):
        if len(name.encode()) >= 32:
            raise SystemExit('name too long')
        struct.pack_into('<32sQQII32s40s', manifest, 24 + 128 * index, name.encode(), offset,
                         source.stat().st_size, 4096 if kind == 'object' else 512,
                         3 if kind == 'object' else 1, bytes.fromhex(digest_hex), bytes(40))
    manifest[4064:4096] = hashlib.sha256(bytes(manifest[:4064])).digest()

    with args.output.open('wb') as out:
        out.truncate(image_bytes)
        out.seek(0)
        out.write(manifest)
        for name, kind, offset, source, digest_hex, hashes in layout:
            out.seek(offset)
            digest = hashlib.sha256()
            with source.open('rb') as stream:
                while data := stream.read(8 * MIB):
                    out.write(data)
                    digest.update(data)
            if digest.hexdigest() != digest_hex:
                raise SystemExit(f'{name}: copied bytes differ from the recorded digest')
            print(f'{name}: {source.stat().st_size} bytes at {offset:#x} sha256 {digest_hex}')
        out.flush()
        import os
        os.fsync(out.fileno())

    report = {
        'image': str(args.output),
        'image_bytes': image_bytes,
        'manifest_sha256': hashlib.sha256(bytes(manifest)).hexdigest(),
        'entries': [
            {'name': name, 'kind': kind, 'offset': offset, 'size': source.stat().st_size, 'sha256': digest_hex}
            for name, kind, offset, source, digest_hex, _ in layout
        ],
        'userdata_bytes': args.userdata_bytes,
        'profile': str(args.profile),
        'flash_command': f'fastboot flash userdata {args.output.name}',
    }
    args.output.with_suffix('.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()