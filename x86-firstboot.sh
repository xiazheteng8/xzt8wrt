#!/bin/sh
# Runs after OpenWrt loads NIC drivers and generates the stock UCI files.
set -eu
fresh="/tmp/xzt8wrt-fresh-x86-network"
[ -e "$fresh" ] || exit 0

# Use real wired interfaces, including virtio and USB Ethernet. Ignore bridges,
# tunnels, Wi-Fi and interfaces created by software.
set --
for path in /sys/class/net/*; do
    [ -e "$path/device" ] && [ "$(cat "$path/type")" = 1 ] || continue
    [ ! -d "$path/wireless" ] && [ ! -e "$path/phy80211" ] || continue
    set -- "$@" "${path##*/}"
done
[ "$#" -gt 0 ] || exit 0

# If the board declares a WAN, keep its labelled multi-port mapping.
if [ "$#" -gt 1 ] && [ -n "$(uci -q get network.wan.device || true)" ]; then
    rm -f "$fresh"
    exit 0
fi

lan_bridge="$(uci show network | sed -n "s/^network\.\(.*\)\.name='br-lan'$/\1/p" | head -n 1)"
if [ "$#" -gt 1 ]; then
    if [ -z "$lan_bridge" ]; then
        lan_bridge=xzt_lan_bridge
        uci set "network.$lan_bridge=device"
        uci set "network.$lan_bridge.name=br-lan"
        uci set "network.$lan_bridge.type=bridge"
    fi
    uci set network.lan.device=br-lan
    uci -q delete "network.$lan_bridge.ports" || true
    first_lan="$1"
    wan="$2"
    shift 2
    for port in "$first_lan" "$@"; do uci add_list "network.$lan_bridge.ports=$port"; done
    uci set network.wan=interface
    uci set "network.wan.device=$wan"
    uci set network.wan.proto=dhcp
    uci set network.wan6=interface
    uci set network.wan6.device=@wan
    uci set network.wan6.proto=dhcpv6
    uci commit network
    rm -f "$fresh"
    exit 0
fi

lan_zone="$(uci show firewall | sed -n "s/^firewall\.\(.*\)\.name='lan'$/\1/p" | head -n 1)"
wan_zone="$(uci show firewall | sed -n "s/^firewall\.\(.*\)\.name='wan'$/\1/p" | head -n 1)"
[ -n "$lan_zone" ]
# With one wired port the LAN needs no bridge. Routing directly through the
# port avoids bridge netfilter changing same-port NAT when Docker is installed.
if [ -n "$lan_bridge" ]; then uci delete "network.$lan_bridge"; fi
uci set "network.lan.device=$1"
uci -q delete network.lan.ipaddr || true
uci add_list network.lan.ipaddr=192.168.11.2/24
for section in wan wan6; do uci -q delete "network.$section" || true; done
uci -q delete network.lan.ip6assign || true
uci set dhcp.lan.ignore=1
for option in ra dhcpv6 ndp; do uci set "dhcp.lan.$option=disabled"; done
uci set "firewall.$lan_zone.forward=ACCEPT"
uci set "firewall.$lan_zone.masq=1"
if [ -n "$wan_zone" ]; then
    uci -q delete "firewall.$wan_zone.network" || true
    uci -q delete "firewall.$wan_zone.device" || true
fi
for config in network dhcp firewall; do uci commit "$config"; done
rm -f "$fresh"
