"""Turn a bare IP (no port) into ip:port by asking that one device over Alpaca discovery."""
import json, socket


def resolve(address, timeout=4.0):
    """Turn a scope address into 'host:port'. An address that already has a port (or is empty) is returned as is; otherwise the scope is searched for on the local network for up to `timeout` seconds."""
    if not address or ":" in address:
        return address
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.5)
    import time
    end = time.time() + timeout
    try:
        while time.time() < end:
            sock.sendto(b"alpacadiscovery1", (address, 32227))  # unicast to the one device
            try:
                data, _ = sock.recvfrom(1024)
                port = json.loads(data.decode()).get("AlpacaPort")
                if port:
                    return f"{address}:{port}"
            except (socket.timeout, ValueError):
                continue
    finally:
        sock.close()
    raise RuntimeError(f"{address} did not answer Alpaca discovery. Is the Seestar on and in station mode? "
                       f"Or put the full ip:port in config.json.")
