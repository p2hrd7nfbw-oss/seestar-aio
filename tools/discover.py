r"""Find Alpaca devices (your Seestar) on the local network. Standard library only.

Run:   py tools\discover.py            (default 8 s listen time)
       py tools\discover.py --timeout 15
       py tools\discover.py --address 192.168.1.50:32323   (skip discovery, query directly)

Read-only: it only listens and asks each device to describe itself. It never moves the telescope.
"""
import argparse, json, socket, sys, urllib.request

DISCOVERY_PORT = 32227
MESSAGE = b"alpacadiscovery1"


def broadcast_addresses():
    """Broadcast on every local IPv4 interface, since one broadcast can leave the wrong adapter."""
    addrs = {"255.255.255.255"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                addrs.add(ip.rsplit(".", 1)[0] + ".255")  # assumes /24, typical for home networks
    except OSError:
        pass
    return sorted(addrs)


def discover(timeout):
    found = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.5)
    targets = broadcast_addresses()
    print(f"Broadcasting to: {', '.join(targets)}  (listening {timeout:g} s)")
    import time
    end = time.time() + timeout
    next_send = 0
    while time.time() < end:
        if time.time() >= next_send:  # resend every 2 s, UDP can drop
            for a in targets:
                try:
                    sock.sendto(MESSAGE, (a, DISCOVERY_PORT))
                except OSError:
                    pass
            next_send = time.time() + 2
        try:
            data, (ip, _) = sock.recvfrom(1024)
            port = json.loads(data.decode()).get("AlpacaPort")
            if port:
                found[f"{ip}:{port}"] = True
        except socket.timeout:
            continue
        except (ValueError, OSError):
            continue
    return list(found)


def get(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode())


def describe(addr):
    print(f"\n== {addr} ==")
    try:
        d = get(f"http://{addr}/management/v1/description")["Value"]
        print(f"Server: {d.get('ServerName')}  by {d.get('Manufacturer')}  v{d.get('ManufacturerVersion')}  ({d.get('Location')})")
        devs = get(f"http://{addr}/management/v1/configureddevices")["Value"]
        for dev in devs:
            print(f"  - {dev.get('DeviceType'):<10} #{dev.get('DeviceNumber')}  {dev.get('DeviceName')}")
        return True
    except Exception as e:
        print(f"  could not read device info: {e}")
        return False


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=float, default=8)
    ap.add_argument("--address", help="ip:port to query directly")
    a = ap.parse_args()
    if a.address and ":" not in a.address:
        sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "backend"))
        from alpaca_addr import resolve
        a.address = resolve(a.address)
    addrs = [a.address] if a.address else discover(a.timeout)
    if not addrs:
        print("\nNo Alpaca devices found. Check: Seestar powered on and in station mode, same Wi-Fi as this PC,\n"
              "Windows Firewall allowing Python on private networks, and try --timeout 15.")
        sys.exit(1)
    print(f"\nFound {len(addrs)} Alpaca server(s).")
    for addr in addrs:
        describe(addr)
    print("\nPut the ip:port you want into config.json as \"alpaca_address\" and set \"mode\": \"alpaca\".")
