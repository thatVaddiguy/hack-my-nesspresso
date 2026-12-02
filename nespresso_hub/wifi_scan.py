"""Find Nespresso machines on the local Wi-Fi / LAN.

Wi-Fi capable Nespresso machines (e.g. Vertuo Next, Vertuo Lattissima,
some Vertuo Pop/Creatista variants) use Wi-Fi to reach the Nespresso cloud,
and BLE for local pairing/control. No local Wi-Fi API is publicly documented,
so this scanner *finds* them and fingerprints what they expose:

  1. mDNS / Bonjour browse  (every advertised service type)
  2. SSDP / UPnP M-SEARCH
  3. Ping sweep of the local /24 + ARP table read (IP -> MAC -> hostname)
  4. Small TCP port probe on every live host

A host is flagged as a likely Nespresso when its hostname, mDNS name,
SSDP headers or HTTP banner mention nespresso / vertuo / NES-, or when you
pass its MAC with --mac.

Run on a computer connected to the same Wi-Fi as the machine:

    python -m nespresso_hub.wifi_scan            # auto-detect subnet
    python -m nespresso_hub.wifi_scan --subnet 192.168.1.0/24 --json out.json
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import re
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass, field

KEYWORDS = re.compile(r"nespresso|vertuo|lattissima|creatista|nes[-_]|nestle", re.I)
PROBE_PORTS = [80, 443, 1883, 5353, 8080, 8443, 8883, 49152]


@dataclass
class Host:
    ip: str
    mac: str | None = None
    hostname: str | None = None
    mdns: list[str] = field(default_factory=list)
    ssdp: list[str] = field(default_factory=list)
    open_ports: list[int] = field(default_factory=list)
    http_banner: str | None = None
    likely_nespresso: bool = False
    reasons: list[str] = field(default_factory=list)


def local_subnet() -> ipaddress.IPv4Network:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    finally:
        s.close()
    return ipaddress.ip_network(f"{ip}/24", strict=False)


async def ping(ip: str) -> bool:
    flag = ["-n", "1", "-w", "500"] if sys.platform == "win32" else ["-c", "1", "-W", "1"]
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping", *flag, ip, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
        return await proc.wait() == 0
    except FileNotFoundError:  # no ping binary: fall back to a TCP touch
        results = await asyncio.gather(*(tcp_open(ip, p, 0.4) for p in (80, 443, 8080)))
        return any(results)


def read_arp_table() -> dict[str, str]:
    """IP -> MAC from the OS neighbour table."""
    out = ""
    for cmd in (["ip", "neigh"], ["arp", "-a"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
            if out:
                break
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    table: dict[str, str] = {}
    for line in out.splitlines():
        ip = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
        mac = re.search(r"([0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2}", line)
        if ip and mac:
            table[ip.group(1)] = mac.group(0).replace("-", ":").lower()
    return table


async def tcp_open(ip: str, port: int, timeout: float = 0.6) -> bool:
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def http_banner(ip: str, port: int) -> str | None:
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(ip, port), 1.5)
        w.write(f"GET / HTTP/1.0\r\nHost: {ip}\r\n\r\n".encode())
        await w.drain()
        data = await asyncio.wait_for(r.read(600), 2)
        w.close()
        return data.decode(errors="replace")
    except (OSError, asyncio.TimeoutError):
        return None


def ssdp_search(timeout: float = 3.0) -> dict[str, list[str]]:
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\nMX: 2\r\nST: ssdp:all\r\n\r\n'
    ).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(timeout)
    sock.sendto(msg, ("239.255.255.250", 1900))
    found: dict[str, list[str]] = {}
    try:
        while True:
            data, (ip, _) = sock.recvfrom(4096)
            lines = [l for l in data.decode(errors="replace").splitlines()
                     if l.upper().startswith(("SERVER", "ST:", "LOCATION", "USN"))]
            found.setdefault(ip, []).extend(lines)
    except socket.timeout:
        pass
    finally:
        sock.close()
    return found


def mdns_browse(timeout: float = 4.0) -> dict[str, list[str]]:
    try:
        from zeroconf import ServiceBrowser, Zeroconf, ZeroconfServiceTypes
    except ImportError:
        print("  (zeroconf not installed; skipping mDNS)")
        return {}
    types = ZeroconfServiceTypes.find(timeout=timeout)
    zc = Zeroconf()
    found: dict[str, list[str]] = {}

    class L:
        def add_service(self, zc_, type_, name):
            info = zc_.get_service_info(type_, name, 1500)
            if info:
                for addr in info.parsed_addresses():
                    props = {k.decode(errors="replace"): (v or b"").decode(errors="replace")
                             for k, v in (info.properties or {}).items()}
                    found.setdefault(addr, []).append(f"{name} {info.server} {props}")
        update_service = remove_service = lambda *a: None

    browsers = [ServiceBrowser(zc, t, L()) for t in types]
    import time; time.sleep(timeout)
    for b in browsers:
        b.cancel()
    zc.close()
    return found


async def scan(subnet: ipaddress.IPv4Network, macs: set[str]) -> list[Host]:
    print(f"[1/4] mDNS browse ...")
    mdns = await asyncio.to_thread(mdns_browse)
    print(f"[2/4] SSDP search ...")
    ssdp = await asyncio.to_thread(ssdp_search)
    print(f"[3/4] Ping sweep {subnet} ...")
    ips = [str(i) for i in subnet.hosts()]
    alive = await asyncio.gather(*(ping(i) for i in ips))
    live = {ip for ip, ok in zip(ips, alive) if ok} | set(mdns) | set(ssdp)
    arp = read_arp_table()
    live |= {ip for ip in arp if ipaddress.ip_address(ip) in subnet}
    print(f"      {len(live)} live hosts")

    print(f"[4/4] Port probe + fingerprint ...")
    hosts: list[Host] = []

    async def probe(ip: str) -> Host:
        h = Host(ip=ip, mac=arp.get(ip), mdns=mdns.get(ip, []), ssdp=ssdp.get(ip, []))
        try:
            h.hostname = (await asyncio.to_thread(socket.gethostbyaddr, ip))[0]
        except OSError:
            pass
        opens = await asyncio.gather(*(tcp_open(ip, p) for p in PROBE_PORTS))
        h.open_ports = [p for p, ok in zip(PROBE_PORTS, opens) if ok]
        for p in (80, 8080):
            if p in h.open_ports:
                h.http_banner = await http_banner(ip, p)
                break
        for label, text in (("hostname", h.hostname), ("mdns", " ".join(h.mdns)),
                            ("ssdp", " ".join(h.ssdp)), ("http", h.http_banner)):
            if text and KEYWORDS.search(text):
                h.reasons.append(f"{label} matches '{KEYWORDS.search(text).group(0)}'")
        if h.mac and h.mac in macs:
            h.reasons.append("MAC matches --mac")
        h.likely_nespresso = bool(h.reasons)
        return h

    hosts = await asyncio.gather(*(probe(ip) for ip in sorted(live, key=ipaddress.ip_address)))
    return list(hosts)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--subnet", help="CIDR to sweep, default: your /24")
    ap.add_argument("--mac", action="append", default=[],
                    help="Known MAC of your machine (Nespresso app > Machine > Info, or router DHCP list)")
    ap.add_argument("--json", help="Write full results to this file")
    ap.add_argument("--all", action="store_true", help="Print every host, not only matches")
    a = ap.parse_args()
    subnet = ipaddress.ip_network(a.subnet) if a.subnet else local_subnet()
    hosts = asyncio.run(scan(subnet, {m.lower() for m in a.mac}))

    hits = [h for h in hosts if h.likely_nespresso]
    print(f"\n=== {len(hits)} likely Nespresso machine(s) on {subnet} ===")
    for h in (hosts if a.all else hits):
        flag = "☕" if h.likely_nespresso else "  "
        print(f"{flag} {h.ip:15} {h.mac or '?':17} {h.hostname or '-':30} ports={h.open_ports}")
        for r in h.reasons:
            print(f"      - {r}")
    if not hits:
        print("None identified by name. Re-run with --all and look for an unknown device,\n"
              "or pass --mac from your router's DHCP client list. Most Nespresso machines are\n"
              "Bluetooth-only locally - run `python -m nespresso_hub.ble_scan` too.")
    if a.json:
        with open(a.json, "w") as f:
            json.dump([asdict(h) for h in hosts], f, indent=2)
        print(f"Saved {a.json}")


if __name__ == "__main__":
    main()
