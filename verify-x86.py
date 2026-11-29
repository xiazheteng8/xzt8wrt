"""Boot the actual BIOS/ext4 x86 image and exercise management and networking."""
import argparse
import base64
import gzip
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile

from plugin_support import full_selection, packages


def digest(stream):
    return hashlib.file_digest(stream, 'sha256').hexdigest()


def extract(output, artifacts, profile):
    if artifacts:
        manifest = json.loads((artifacts / 'profiles.json').read_text())
        image = next(i for i in manifest['profiles']['generic']['images']
                     if i['type'] == 'combined' and i['name'].endswith('-ext4-combined.img.gz'))
        path = artifacts / image['name']
        with path.open('rb') as stream:
            if digest(stream) != image['sha256']:
                raise ValueError('Built image checksum mismatch')
        with gzip.open(path, 'rb') as source:
            shutil.copyfileobj(source, output)
        return
    index = json.loads(Path('docs/downloads.json').read_text())
    suffixes = (f'-x86-generic-{profile}.zip', f'-x86-generic-{profile}-img-bios-ext4.zip')
    asset = next(a for r in index['releases'] for a in r['assets'] if a['name'].endswith(suffixes))
    with urllib.request.urlopen(asset['browser_download_url'], timeout=60) as source, open('firmware.zip', 'wb') as archive:
        shutil.copyfileobj(source, archive)
    with open('firmware.zip', 'rb') as archive:
        if asset['digest'] != 'sha256:' + digest(archive):
            raise ValueError('Published asset checksum mismatch')
    print('Verified published asset: ' + asset['name'], flush=True)
    with zipfile.ZipFile('firmware.zip') as archive:
        name = next(n for n in archive.namelist() if n.endswith(('-ext4-combined.img.gz', 'bios-ext4.img.gz')))
        with archive.open(name) as compressed, gzip.GzipFile(fileobj=compressed) as source:
            shutil.copyfileobj(source, output)


def verify(full, required_packages):
    class Fixture(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'xzt8wrt-network-ok\n'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(('127.0.0.1', 18081), Fixture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    command = [
        'qemu-system-x86_64', '-accel', 'tcg', '-m', '1024', '-smp', '2',
        '-drive', 'file=firmware.img,format=raw,if=virtio',
        '-netdev', 'user,id=n0,net=192.168.11.0/24,host=192.168.11.254,dns=192.168.11.253',
        '-device', 'virtio-net-pci,netdev=n0', '-nographic', '-monitor', 'none', '-no-reboot',
    ]
    vm = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log = open('boot.log', 'wb')
    buffer = b''
    prompt = rb'root@[^\r\n]+:[^\r\n]*#'

    def send(value):
        vm.stdin.write(value.encode())
        vm.stdin.flush()

    def wait(pattern, timeout, activate=False):
        nonlocal buffer
        deadline = time.monotonic() + timeout
        last_enter = 0
        while time.monotonic() < deadline:
            if activate and time.monotonic() - last_enter > 5:
                send('\n')
                last_enter = time.monotonic()
            if not select.select([vm.stdout], [], [], 1)[0]:
                continue
            data = os.read(vm.stdout.fileno(), 65536)
            if not data:
                raise RuntimeError('VM exited')
            log.write(data)
            log.flush()
            print(data.decode(errors='replace'), end='', flush=True)
            buffer += data
            match = re.search(pattern, buffer)
            if match:
                buffer = b''
                return match
        raise TimeoutError(pattern)

    try:
        wait(prompt, 240, activate=True)
        script='''set -ex
sleep 15
cat /etc/banner
grep -q 'BE FREE AND UNAFRAID' /etc/banner
grep -q 'xzt8wrt / ImmortalWrt' /etc/banner
case "$(uci -q get network.lan.ipaddr)" in 192.168.11.1|192.168.11.1/24) ;; *) echo WRONG_DEFAULT_IP; exit 1;; esac
test -s /www/luci-static/resources/view/xzt8wrt/setup.js
test -s /usr/share/luci/menu.d/luci-app-xzt8wrt-setup.json
test -s /usr/share/rpcd/acl.d/luci-app-xzt8wrt-setup.json
ready=0
for attempt in $(seq 1 90); do
 if curl -sS --connect-timeout 1 --max-time 2 http://127.0.0.1/ -o /dev/null; then ready=1;break;fi
 sleep 2
done
if [ "$ready" != 1 ]; then logread | tail -100;ps w;ls -l /etc/rc.d;exit 1;fi
curl -fsS -c /tmp/xzt-cookie -b /tmp/xzt-cookie -d 'luci_username=root&luci_password=' -L http://127.0.0.1/cgi-bin/luci/admin/setup -o /tmp/setup-page
grep -Eq 'xzt8wrt[./]setup' /tmp/setup-page
nslookup xzt8.wrt 127.0.0.1
uci set network.lan.gateway=192.168.11.254
uci -q delete network.lan.dns || true
uci add_list network.lan.dns=192.168.11.253
uci set dhcp.lan.ignore=1
uci commit network
uci commit dhcp
/etc/init.d/network reload
sleep 10
ip route
ip route | grep 'default via 192.168.11.254'
curl -fvS --connect-timeout 5 --max-time 15 http://192.168.11.254:18081/ -o /tmp/network-page
grep -q xzt8wrt-network-ok /tmp/network-page
nslookup example.com 192.168.11.253
echo BOOT_BRANDING_WIZARD_DEFAULT_IP_SINGLE_NIC_PASSED
'''
        if full:
            names = ' '.join(required_packages)
            script += f"""for package in {names}; do
 if command -v apk >/dev/null; then
   apk info -e "$package"
 else
   opkg status "$package" | grep -q 'Status: .* installed'
 fi
done
for service in openclash mosdns https-dns-proxy omcproxy openlist socat passwall passwall2 shadowsocksr; do
 if [ -x "/etc/init.d/$service" ] && "/etc/init.d/$service" enabled; then
   echo "Unexpected enabled service: $service"
   exit 1
 fi
done
"""
        encoded = base64.b64encode(script.encode()).decode()
        send("rm -f /tmp/xzt-boot.b64\n")
        wait(prompt, 30)
        for offset in range(0, len(encoded), 160):
            send("printf '%s' '"+encoded[offset:offset + 160]+"' >> /tmp/xzt-boot.b64\n")
            wait(prompt, 30)
        send("base64 -d /tmp/xzt-boot.b64 > /tmp/xzt-check; sh /tmp/xzt-check; printf '\\nXZT_RESULT:%s\\n' \"$?\"\n")
        result = wait(rb'\r?\nXZT_RESULT:(\d+)\r?\n', 300)
        if result.group(1) != b'0':
            raise RuntimeError('Guest validation failed')
    finally:
        vm.terminate()
        try:
            vm.wait(timeout=10)
        except subprocess.TimeoutExpired:
            vm.kill()
            vm.wait()
        log.close()
        server.shutdown()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--artifacts', type=Path)
    parser.add_argument('--profile', choices=['lite', 'full'], default='lite')
    args = parser.parse_args()
    with open('firmware.img', 'wb') as output:
        extract(output, args.artifacts, args.profile)
    subprocess.run(['qemu-img', 'resize', '-f', 'raw', 'firmware.img', '+512M'], check=True)
    full = args.profile == 'full' and args.artifacts is not None
    infrastructure = ['docker', 'dockerd', 'luci-app-dockerman', 'luci-app-openvpn',
                      'luci-app-pbr', 'luci-app-sqm', 'luci-proto-wireguard']
    verify(full, sorted(set(packages(full_selection()) + infrastructure)) if full else [])


if __name__ == '__main__':
    main()
