"""Convert verified x86 disk images without rebuilding or altering firmware."""
from contextlib import ExitStack
import gzip
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def convert(input_dir, output):
    output.mkdir(parents=True, exist_ok=True)
    count = 0
    for manifest in input_dir.rglob('profiles.json'):
        metadata = json.loads(manifest.read_text())
        if metadata.get('target') != 'x86/64':
            continue
        directory = manifest.parent
        source = json.loads((directory / 'source.json').read_text())
        custom = json.loads((directory / 'custom-build.json').read_text()) if (directory / 'custom-build.json').is_file() else None
        flavor = 'custom-' + custom['signature'] if custom else directory.name.rsplit('-', 1)[-1]
        if not custom and flavor not in ('full', 'lite'):
            raise ValueError('Unknown x86 firmware profile')
        images = [i for i in metadata['profiles']['generic']['images']
                  if i['type'] in ('combined', 'combined-efi') and i['name'].endswith('.img.gz')]
        variants = {}
        for item in images:
            boot = 'uefi' if item['type'] == 'combined-efi' else 'bios'
            filesystem = item.get('filesystem') or ('squashfs' if 'squashfs' in item['name'] else 'ext4')
            variant = boot, filesystem
            if variant in variants:
                raise ValueError(f'Duplicate x86 disk image variant: {variant}')
            variants[variant] = item
        if set(variants) != {(boot, fs) for boot in ('bios', 'uefi') for fs in ('ext4', 'squashfs')}:
            raise ValueError('Both BIOS and UEFI are required for ext4 and SquashFS')

        prefix = f"xzt8wrt-{source['version']}-x86-generic-{flavor}"
        with tempfile.TemporaryDirectory(dir=output) as temporary:
            temp = pathlib.Path(temporary)
            raw_bundle = output / f'{prefix}.zip'
            # Normal build packaging already contains the four verified physical images.
            formats = ['qcow2', 'vmdk', 'vdi', 'vhdx']
            if not raw_bundle.is_file():
                formats.insert(0, 'img')
            sums = {fmt: [] for fmt in formats}
            with ExitStack() as stack:
                archives = {
                    fmt: stack.enter_context(zipfile.ZipFile(
                        temp / f'{prefix}{"" if fmt == "img" else "-" + fmt}.zip',
                        'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1))
                    for fmt in formats
                }
                for (boot, fs), item in sorted(variants.items()):
                    image = (directory / item['name']).resolve()
                    if not image.is_relative_to(directory.resolve()) or file_hash(image) != item['sha256']:
                        raise ValueError('Invalid source IMG checksum or path')
                    raw = temp / 'disk.img'
                    with gzip.open(image, 'rb') as compressed, raw.open('wb') as uncompressed:
                        shutil.copyfileobj(compressed, uncompressed)
                    for fmt, archive in archives.items():
                        name = f'{boot}-{fs}.{fmt}' + ('.gz' if fmt == 'img' else '')
                        destination = image if fmt == 'img' else temp / name
                        if fmt != 'img':
                            args = ['qemu-img', 'convert', '-f', 'raw', '-O', fmt]
                            if fmt == 'vmdk':
                                args += ['-o', 'subformat=streamOptimized']
                            subprocess.run([*args, str(raw), str(destination)], check=True)
                            subprocess.run(['qemu-img', 'compare', '-f', 'raw', '-F', fmt, str(raw), str(destination)], check=True)
                        archive.write(destination, name)
                        sums[fmt].append(file_hash(destination) + '  ' + name)
                        if fmt != 'img':
                            destination.unlink()
                    raw.unlink()
                for fmt, archive in archives.items():
                    for name in ('source.json', '.config', 'requested.config', 'kernel-version.json', 'kernel-source.json',
                                 'source-patches.diff', 'legacy-build-metadata.json', 'custom-build.json',
                                 'full-plugins.json', 'xzt8wrt-build.json'):
                        if (directory / name).is_file():
                            archive.write(directory / name, name)
                    archive.writestr('SHA256SUMS', '\n'.join(sums[fmt]) + '\n')
                    archive.writestr('使用说明.txt',
                        f'{fmt.upper()} 固件包。解压后按虚拟机或设备的 BIOS / UEFI 启动方式，'
                        '以及所需的 ext4 / SquashFS 文件系统选择其中一份镜像。\n')
            for path in temp.glob('*.zip'):
                if path.stat().st_size >= 2 * 1024**3:
                    raise ValueError('Grouped asset exceeds the GitHub Release asset limit: ' + path.name)
                path.replace(output / path.name)
                count += 1
    if count:
        for path in output.glob('*-x86-*.zip'):
            if path.stat().st_size >= 2 * 1024**3:
                raise ValueError('Grouped asset exceeds the GitHub Release asset limit: ' + path.name)
        (output / 'SHA256SUMS').write_text('\n'.join(file_hash(p) + '  ' + p.name for p in sorted(output.glob('*.zip'))) + '\n')
    print(f'Generated {count} verified virtual disk download bundles')


if __name__ == '__main__':
    convert(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
