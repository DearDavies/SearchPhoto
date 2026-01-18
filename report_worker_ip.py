# -*- coding: utf-8 -*-
import argparse
import configparser
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

def _resolve_config_path() -> str:
    candidates = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, "config.txt"))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.txt"))
    candidates.append(os.path.join(os.getcwd(), "config.txt"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return candidates[0]


CONFIG_PATH = _resolve_config_path()


def _strip_quotes(value: str) -> str:
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1].strip()
    return value


def _load_config(path: str) -> tuple[str, str, int]:
    parser = configparser.ConfigParser(interpolation=None)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"配置文件不存在：{path}")
    parser.read(path, encoding="utf-8")
    if "config" not in parser:
        raise ValueError("配置文件缺少 [config] 段")
    cfg = parser["config"]
    update_url = _strip_quotes(cfg.get("WORKER_UPDATE_URL", "")).strip()
    token = _strip_quotes(cfg.get("WORKER_TOKEN", "")).strip()
    port = cfg.getint("PORT", fallback=8080)
    return update_url, token, port


def _get_lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("1.1.1.1", 80))
        ip = sock.getsockname()[0]
    except OSError:
        ip = ""
    finally:
        sock.close()
    if ip and not ip.startswith("127."):
        return ip
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except OSError:
        ip = ""
    if ip and not ip.startswith("127."):
        return ip
    return ""


def _post_update(update_url: str, token: str, ip: str, port: int) -> tuple[int, str]:
    payload = {
        "ip": ip,
        "port": port,
        "url": f"http://{ip}:{port}/",
        "hostname": socket.gethostname(),
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Auth-Token"] = token
    req = urllib.request.Request(update_url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        return resp.status, body


def _run_once(config_path: str) -> int:
    update_url, token, port = _load_config(config_path)
    if not update_url:
        print("[错误] WORKER_UPDATE_URL 为空，请先配置。")
        return 2
    ip = _get_lan_ip()
    if not ip:
        print("[错误] 未获取到局域网 IP。")
        return 2
    try:
        status, body = _post_update(update_url, token, ip, port)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"[错误] 上报失败：HTTP {exc.code} {body}")
        return 1
    except urllib.error.URLError as exc:
        print(f"[错误] 上报失败：{exc}")
        return 1
    print(f"[成功] 已上报：{ip}:{port} -> {update_url} ({status})")
    if body:
        print(body.strip())
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Report LAN address to Cloudflare Worker.")
    parser.add_argument("--config", default=CONFIG_PATH, help="Path to config.txt")
    parser.add_argument("--interval", type=int, default=0, help="Repeat interval in seconds (0 = once)")
    args = parser.parse_args()
    if args.interval <= 0:
        return _run_once(args.config)
    while True:
        _run_once(args.config)
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
