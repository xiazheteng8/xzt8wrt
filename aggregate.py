"""Publish changed firmware groups; past successful assets remain downloadable."""
import datetime
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import uuid

import release_features

ROOT = pathlib.Path(__file__).resolve().parent
KEYS = {'x86/full', 'x86/lite', 'rockchip/full', 'rockchip/lite', 'filogic/lite'}


def key_for_asset(name, devices):
    for device in devices:
        platform = device['platform']
        for profile in ('full', 'lite'):
            stem = f"-{platform}-{device['id']}-{profile}"
            if name.endswith(stem + '.zip'):
                return platform + '/' + profile
            if platform == 'x86' and re.search(
                re.escape(stem) + r'-(qcow2|vmdk|vdi|vhdx)\.zip$', name
            ):
                return platform + '/' + profile
    return None


def already_published(repo, source_run):
    if not source_run:
        return set()
    result = set()
    pages = json.loads(subprocess.check_output([
        'gh', 'api', '--paginate', '--slurp', f'repos/{repo}/releases'
    ]))
    marker = f'<!-- xzt8wrt-source-run:{source_run} -->'
    for page in pages:
        for release in page:
            if release['draft'] or marker not in (release.get('body') or ''):
                continue
            with tempfile.TemporaryDirectory() as temp:
                subprocess.run(['gh', 'release', 'download', release['tag_name'], '--repo', repo,
                                '--pattern', 'kernel-state.json', '--dir', temp], check=True)
                result.update(json.loads((pathlib.Path(temp) / 'kernel-state.json').read_text()))
    return result


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def publish(directory):
    repo = os.environ['GH_REPO']
    source_run = os.environ['SOURCE_RUN']
    if not re.fullmatch(r'[0-9]+', source_run):
        raise ValueError('Invalid source run ID')
    state_file = directory / 'kernel-state.json'
    incoming = json.loads(state_file.read_text())
    devices = json.loads((ROOT / 'docs/release-devices.json').read_text())['devices']
    assets = {path: key_for_asset(path.name, devices) for path in sorted(directory.glob('*.zip'))}
    keys = incoming.keys() & KEYS & set(assets.values())
    pending = keys - already_published(repo, source_run)
    if not pending:
        print('此构建没有尚未发布的固定固件。')
        return
    state = {key: incoming[key] for key in sorted(pending)}
    paths = [path for path, key in assets.items() if key in pending]
    state_file.write_text(json.dumps(state, indent=2) + '\n')
    sums = directory / 'SHA256SUMS'
    sums.write_text(''.join(checksum(path) + '  ' + path.name + '\n' for path in paths))

    kernels = sorted({value['fingerprint'] for value in state.values()})
    if not all(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+', kernel) for kernel in kernels):
        raise ValueError('Invalid compiled kernel version')
    local = datetime.timezone(datetime.timedelta(hours=8))
    timestamp = datetime.datetime.now(local).strftime('%Y%m%d-%H%M%S')
    scope = '_'.join(key.replace('/', '-') for key in state)
    tag = '_'.join(kernels) + '-' + timestamp + '-' + uuid.uuid4().hex[:4]
    labels = {'full': '高大全版', 'lite': '精简版'}
    names = [' '.join((platform, labels[profile])) for platform, profile in (key.split('/') for key in state)]
    title = 'xzt8wrt｜' + ' / '.join(names) + '｜内核 ' + ', '.join(kernels)
    lines = [
        f'<!-- xzt8wrt-source-run:{source_run} -->', '',
        '# 本次更新', '',
        '| 平台 / 版本 | 内核 | 下载入口 |',
        '| --- | --- | --- |',
    ]
    for key, value in state.items():
        platform, profile = key.split('/')
        device = next(d for d in devices if d['platform'] == platform)
        link = f'https://{repo.split("/")[0]}.github.io/{repo.split("/")[1]}/?device={device["id"]}&profile={profile}'
        lines.append(f'| {key} | {value["fingerprint"]} | [固件工坊]({link}) |')
    lines += [
        '', f'[构建记录](https://github.com/{repo}/actions/runs/{source_run})',
        '', '每个 x86 版本按格式提供 IMG、QCOW2、VMDK、VDI、VHDX 各一个包。'
        ' 解压后按 BIOS / UEFI 和 ext4 / SquashFS 选择一份镜像，并核对 SHA256。',
        '固件工坊会查找各型号最近成功的构建。ARM 机型请核对型号及引导布局。',
        '', *release_features.render_features(state),
    ]
    notes = directory / '发行说明.md'
    notes.write_text('\n'.join(lines) + '\n')
    subprocess.run(['gh', 'release', 'create', tag, '--repo', repo, '--target', 'main', '--draft',
                    '--title', title, '--notes-file', str(notes)], check=True)
    subprocess.run(['gh', 'release', 'upload', tag, '--repo', repo,
                    *map(str, paths), str(sums), str(state_file)], check=True)
    subprocess.run(['gh', 'release', 'edit', tag, '--repo', repo,
                    '--draft=false', '--latest'], check=True)
    url = f'https://github.com/{repo}/releases/tag/{tag}'
    print(url)
    result = subprocess.run([sys.executable, str(ROOT / 'release-support.py'), 'index'])
    if result.returncode:
        print('下载索引更新失败，固件已发布，可直接访问 Releases。')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            summary.write(f'已发布 {scope} — [{tag}]({url})\n')


if __name__ == '__main__':
    publish(pathlib.Path(sys.argv[1]))
