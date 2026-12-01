"""Boot the actual BIOS/ext4 x86 image and exercise management and networking."""
import argparse
from contextlib import contextmanager, nullcontext
import gzip
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import subprocess
import tempfile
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


@contextmanager
def lan_fixture(multi=False):
    upstream, client = (f'xzt-{role}-{os.getpid()}' for role in ('up', 'client'))
    namespaces = []
    server = None
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)

        def ip(*args):
            subprocess.run(['ip', *args], check=True)

        try:
            for namespace in (upstream, client):
                ip('netns', 'add', namespace)
                namespaces.append(namespace)
                ip('-n', namespace, 'link', 'set', 'lo', 'up')
            ip('-n', upstream, 'link', 'add', 'br0', 'type', 'bridge')
            ip('-n', upstream, 'link', 'set', 'br0', 'up')
            for address in ('192.168.11.254/24', '198.18.0.1/32'):
                ip('-n', upstream, 'addr', 'add', address, 'dev', 'br0')
            ip('netns', 'exec', upstream, 'ip', 'tuntap', 'add', 'dev', 'tap0', 'mode', 'tap')
            ip('-n', client, 'link', 'add', 'eth0', 'type', 'veth', 'peer', 'name', 'peer0', 'netns', upstream)
            for interface in ('tap0', 'peer0'):
                ip('-n', upstream, 'link', 'set', interface, 'master', 'br0')
                ip('-n', upstream, 'link', 'set', interface, 'up')
            ip('-n', client, 'addr', 'add', '192.168.11.100/24', 'dev', 'eth0')
            ip('-n', client, 'link', 'set', 'eth0', 'up')
            ip('-n', client, 'route', 'add', 'default', 'via', '192.168.11.1' if multi else '192.168.11.2')
            (root / 'client-forwarding').write_text('xzt8wrt forwarded and NATed the client\n')
            with (root / 'http.log').open('w+') as http_log:
                server = subprocess.Popen(['ip', 'netns', 'exec', upstream, 'python3', '-u', '-m',
                    'http.server', '18081', '--bind', '198.18.0.1', '--directory', folder],
                    stdout=http_log, stderr=subprocess.STDOUT, text=True)
                yield upstream, client, root / 'http.log'
        finally:
            try:
                if server is not None:
                    server.terminate()
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
            finally:
                for namespace in reversed(namespaces):
                    subprocess.run(['ip', 'netns', 'del', namespace], check=False)


def check_client(fixture, multi=False):
    _, client, http_log = fixture
    route = subprocess.check_output(['ip', '-n', client, 'route', 'get', '198.18.0.1'], text=True)
    gateway = '192.168.11.1' if multi else '192.168.11.2'
    if 'via ' + gateway not in route:
        raise RuntimeError('Client bypassed the guest instead of using it as its gateway')
    prefix = ['ip', 'netns', 'exec', client]
    body = subprocess.check_output([*prefix, 'curl', '-fsS', '--noproxy', '*', '--max-time', '5',
        '--retry', '6', '--retry-all-errors', 'http://198.18.0.1:18081/client-forwarding'], text=True)
    if body != 'xzt8wrt forwarded and NATed the client\n':
        raise RuntimeError('Client HTTP response did not match the upstream fixture')
    requests = [line for line in http_log.read_text().splitlines() if 'GET /client-forwarding' in line]
    if not requests or (not multi and not requests[-1].startswith(gateway + ' ')):
        raise RuntimeError('Upstream did not observe the gateway as the NAT source')
    # Full images can still be starting services, and netifd has just reloaded
    # the LAN. Give dnsmasq time to bind its sockets before failing the image.
    deadline = time.monotonic() + 45
    while True:
        answer = subprocess.run([*prefix, 'dig', '+short', '+time=2', '+tries=1',
            '@' + gateway, 'xzt8.wrt', 'A'], text=True, capture_output=True, check=False)
        if answer.returncode == 0 and answer.stdout.split() == [gateway]:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError('Client DNS did not resolve the new management address: '
                               + (answer.stdout + answer.stderr).strip())
        time.sleep(2)
    result = 'MULTI_PORT_LAN_WAN_DHCP_FORWARDING_PASSED' if multi else 'SINGLE_LAN_CLIENT_FORWARDING_NAT_DNS_PASSED'
    print(result, flush=True)


def wizard_command(snapshot):
    configs = {key: val['values'] for key, val in snapshot.items()}
    net, dhcp, fw, dns = (configs[key] for key in ('network', 'dhcp', 'firewall', 'smartdns'))
    lan = net['lan']
    def sections(data, kind):
        return [{**value, '.name': key} for key, value in data.items() if value.get('.type') == kind]

    bridge = next((d for d in sections(net, 'device') if d.get('name') == lan.get('device')
                   and d.get('type') == 'bridge'), None)
    names = bridge.get('ports') if bridge else lan.get('device') or lan.get('ifname')
    if isinstance(names, str):
        names = names.split()
    if not names or len(names) != 1:
        raise ValueError(f'Expected one physical LAN port, got {names}')
    data = {'names': names, 'snapshot': {
        'lan': lan, 'bridge': bridge, 'wan': net['wan'], 'wan6': net['wan6'],
        'zones': sections(fw, 'zone'), 'dnsmasq': sections(dhcp, 'dnsmasq')[0],
        'smartdns': next(iter(sections(dns, 'smartdns')), None),
    }}
    operations = json.loads(subprocess.check_output(
        ['node', 'test-setup-wizard.js', '--single-lan-plan'], input=json.dumps(data), text=True))
    lines = ['set -ex']
    for action, package, section, option, *values in operations:
        path = f'{package}.{section}.{option}'
        if action == 'add':
            lines.append(shlex.join(['uci', 'set', f'{package}.{option}={section}']))
        elif action == 'unset' or isinstance(values[0], list):
            lines.append(shlex.join(['uci', '-q', 'delete', path]) + ' || true')
            if values:
                lines.extend(shlex.join(['uci', 'add_list', f'{path}={value}']) for value in values[0])
        else:
            lines.append(shlex.join(['uci', 'set', f'{path}={values[0]}']))
    zones = data['snapshot']['zones']
    lan_zone = next(z['.name'] for z in zones if z.get('name') == 'lan')
    wan_zone = next(z['.name'] for z in zones if z.get('name') == 'wan')
    return '\n'.join(lines) + f"""
uci commit
/etc/init.d/network reload
/etc/init.d/firewall restart
/etc/init.d/smartdns restart
/etc/init.d/dnsmasq restart
/etc/init.d/odhcpd restart
sleep 5
ip route | grep 'default via 192.168.11.254'
test "$(uci get dhcp.lan.ignore)" = 1
for option in ra dhcpv6 ndp; do test "$(uci get dhcp.lan.$option)" = disabled; done
for section in wan wan6; do
 test "$(uci get network.$section.auto)" = 0
 test -z "$(uci -q get network.$section.device)"
done
test "$(uci get firewall.{lan_zone}.masq)" = 1
test "$(uci get firewall.{lan_zone}.forward)" = ACCEPT
if uci -q get firewall.{wan_zone}.network | grep -qw lan; then
 echo 'WAN firewall zone still owns LAN'
 exit 1
fi
test -z "$(uci -q get firewall.{wan_zone}.device)"
test "$(cat /proc/sys/net/ipv4/ip_forward)" = 1
test "$(cat /proc/sys/net/ipv4/conf/all/send_redirects)" = 0
test "$(cat /proc/sys/net/ipv4/conf/{names[0]}/send_redirects)" = 0
test "$(cat /proc/sys/net/ipv4/conf/all/accept_redirects)" = 0
"""


def verify(full, required_packages, fixture=None, *, multi=False, require_auto=False):
    class Fixture(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'xzt8wrt-network-ok\n'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = None
    if fixture is None:
        server = http.server.HTTPServer(('127.0.0.1', 18081), Fixture)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    prefix = ['ip', 'netns', 'exec', fixture[0]] if fixture else []
    network = ('tap,id=n0,ifname=tap0,script=no,downscript=no' if fixture else
               'user,id=n0,net=192.168.11.0/24,host=192.168.11.254,dns=192.168.11.253')
    command = [
        *prefix, 'qemu-system-x86_64', '-accel', 'tcg', '-m', '1024', '-smp', '2',
        '-drive', 'file=firmware.img,format=raw,if=virtio',
        '-netdev', network,
        '-device', 'virtio-net-pci,netdev=n0',
        '-snapshot', '-nographic', '-monitor', 'none', '-no-reboot',
    ]
    if multi:
        command += ['-netdev', 'user,id=n1,net=172.31.60.0/24,host=172.31.60.2',
                    '-device', 'virtio-net-pci,netdev=n1']
    vm = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log = open('boot-multi.log' if multi else 'boot.log', 'wb')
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
                buffer = buffer[match.end():]
                return match
        raise TimeoutError(pattern)

    def run_guest(script, output=None):
        data = script.encode()
        send(": > /tmp/xzt-check\n")
        wait(prompt, 30)
        for offset in range(0, len(data), 48):
            escaped = ''.join(f'\\0{byte:03o}' for byte in data[offset:offset + 48])
            send(f"printf '%b' '{escaped}' >> /tmp/xzt-check\n")
            wait(prompt, 30)
        send("test -s /tmp/xzt-check && sh /tmp/xzt-check; printf '\\nXZT_RESULT:%s\\n' \"$?\"\n")
        status = rb'\r?\nXZT_RESULT:(\d+)\r?\n'
        found = None
        if output:
            first = wait(output + b'|' + status, 300)
            found = first.group(1)
            if found is None:
                raise RuntimeError('Guest could not emit the UCI snapshot')
        result = wait(status, 300)
        if result.group(1) != b'0':
            raise RuntimeError('Guest validation failed')
        wait(prompt, 30)
        return found

    def verify_client_connection():
        try:
            check_client(fixture, multi=multi)
        except (RuntimeError, subprocess.CalledProcessError):
            _, client, http_log = fixture
            subprocess.run(['ip', '-n', client, 'neigh', 'show'], check=False)
            print(http_log.read_text(), flush=True)
            run_guest(r'''set -x
ip -4 addr
ip -4 route
ip neigh
sysctl net.ipv4.ip_forward net.ipv4.conf.all.send_redirects net.bridge.bridge-nf-call-iptables
nft -a list ruleset
for command in iptables iptables-legacy iptables-nft; do
 if command -v "$command" >/dev/null; then
  "$command" -S
  "$command" -t nat -S
 fi
done
netstat -lntup
ubus call service list '{"name":"dnsmasq"}'
uci show dhcp | grep -E '\.(@dnsmasq|lan)'
cat /tmp/xzt8wrt.hosts
nslookup -type=A xzt8.wrt 127.0.0.1
logread | grep -Ei 'firewall|fw4|dockerd|iptables|dnsmasq|smartdns|adguard|xzt8wrt' | tail -120
curl -v --noproxy '*' --max-time 5 http://198.18.0.1:18081/client-forwarding
:
''')
            raise

    try:
        wait(prompt, 240, activate=True)
        script = f'multi={int(multi)}\nrequire_auto={int(require_auto)}\n' + r'''set -ex
sleep 15
cat /etc/banner
grep -q 'BE FREE AND UNAFRAID' /etc/banner
grep -q 'xzt8wrt / ImmortalWrt' /etc/banner
auto=0
if grep -q auto-x86-topology-v1 /etc/xzt8wrt-build.json; then auto=1; fi
if [ "$require_auto" = 1 ]; then test "$auto" = 1; fi
expected=192.168.11.1
if [ "$auto" = 1 ] && [ "$multi" = 0 ]; then expected=192.168.11.2; fi
case "$(uci -q get network.lan.ipaddr)" in "$expected"|"$expected/24") ;; *) echo WRONG_DEFAULT_IP; exit 1;; esac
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
'''
        direct_test = '''uci set network.lan.gateway=192.168.11.254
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
        snapshot_script = r'''
wan_zone=$(uci show firewall | sed -n "s/^firewall\.\(.*\)\.name='wan'$/\1/p")
test -n "$wan_zone"
lan_device=$(uci -q get network.lan.device || uci -q get network.lan.ifname)
test -n "$lan_device"
uci set network.wan=interface
uci set "network.wan.device=$lan_device"
uci set network.wan6=interface
uci set "network.wan6.device=$lan_device"
uci add_list "firewall.$wan_zone.network=lan"
uci add_list "firewall.$wan_zone.device=$lan_device"
uci commit network
uci commit firewall
snapshot() {
 printf '{'
 for config in network dhcp firewall smartdns; do
   [ "$config" = network ] || printf ','
   printf '"%s":' "$config"
   ubus call uci get "{\"config\":\"$config\"}" || return 1
 done
 printf '}'
}
snapshot >/tmp/xzt-config.json
set +x
printf 'XZT_CONFIG_START\n'
cat /tmp/xzt-config.json
printf '\nXZT_CONFIG_END\n'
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
        if full and require_auto:
            script += r'''test -x /usr/libexec/qemu-ga/shutdown
test -x /usr/libexec/open-vm-tools/shutdown
test "$(readlink /sbin/shutdown)" = /usr/libexec/qemu-ga/shutdown
/usr/bin/node --version
'''
        if multi:
            run_guest(script + r'''test "$(uci get network.wan.proto)" = dhcp
wan=$(uci get network.wan.device)
bridge=$(uci show network | sed -n "s/^network\.\(.*\)\.name='br-lan'$/\1/p" | head -n 1)
lan_ports=$(uci get "network.$bridge.ports")
test -n "$lan_ports"
if printf '%s\n' "$lan_ports" | tr ' ' '\n' | grep -Fxq "$wan"; then exit 1; fi
test "$(uci -q get dhcp.lan.ignore || echo 0)" = 0
wan_zone=$(uci show firewall | sed -n "s/^firewall\.\(.*\)\.name='wan'$/\1/p")
test "$(uci get "firewall.$wan_zone.masq")" = 1
ready=0
for attempt in $(seq 1 30); do
 if ip route | grep -q 'default via 172.31.60.2'; then ready=1; break; fi
 sleep 1
done
test "$ready" = 1
ip -4 addr show dev "$wan" | grep 'inet 172.31.60.'
''')
            verify_client_connection()
        elif fixture:
            run_guest(script + r'''if [ "$auto" = 1 ]; then
 test "$(uci get dhcp.lan.ignore)" = 1
 for option in ra dhcpv6 ndp; do test "$(uci get "dhcp.lan.$option")" = disabled; done
 test -z "$(uci -q get network.wan.device)"
 test -z "$(uci -q get network.wan6.device)"
 test -z "$(uci -q get network.lan.gateway)"
 if [ "$require_auto" = 1 ]; then
  test "$(uci get network.lan.device)" = eth0
  test ! -e /sys/class/net/eth0/master
 fi
 lan_zone=$(uci show firewall | sed -n "s/^firewall\.\(.*\)\.name='lan'$/\1/p")
 test "$(uci get "firewall.$lan_zone.forward")" = ACCEPT
 test "$(uci get "firewall.$lan_zone.masq")" = 1
 uci set network.lan.gateway=192.168.11.254
 uci commit network
 /etc/init.d/network reload
 sleep 5
 ip route | grep 'default via 192.168.11.254'
fi
''')
            if require_auto:
                verify_client_connection()
            snapshot = run_guest('set -ex\n' + snapshot_script,
                                 rb'\r?\nXZT_CONFIG_START\r?\n([\s\S]+?)\r?\nXZT_CONFIG_END\r?\n')
            run_guest(wizard_command(json.loads(snapshot)))
            verify_client_connection()
        else:
            run_guest(script + direct_test)
    finally:
        vm.terminate()
        try:
            vm.wait(timeout=10)
        except subprocess.TimeoutExpired:
            vm.kill()
            vm.wait()
        log.close()
        if server is not None:
            server.shutdown()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--artifacts', type=Path)
    parser.add_argument('--single-lan', action='store_true')
    parser.add_argument('--expect-auto-topology', action='store_true',
                        help='Require first-boot auto mode and also test two attached ports')
    parser.add_argument('--profile', choices=['lite', 'full'], default='lite')
    args = parser.parse_args()
    with open('firmware.img', 'wb') as output:
        extract(output, args.artifacts, args.profile)
    subprocess.run(['qemu-img', 'resize', '-f', 'raw', 'firmware.img', '+512M'], check=True)
    full = args.profile == 'full' and args.artifacts is not None
    infrastructure = ['docker', 'dockerd', 'luci-app-dockerman', 'luci-app-openvpn',
                      'luci-app-pbr', 'luci-app-sqm', 'luci-proto-wireguard']
    required_packages = sorted(set(packages(full_selection()) + infrastructure)) if full else []
    fixture = lan_fixture() if args.single_lan or args.expect_auto_topology else nullcontext()
    with fixture as network:
        verify(full, required_packages, network, require_auto=args.expect_auto_topology)
    if args.expect_auto_topology:
        with lan_fixture(multi=True) as network:
            verify(full, required_packages, network, multi=True, require_auto=True)


if __name__ == '__main__':
    main()
