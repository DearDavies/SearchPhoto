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

# ====== 本脚本用于手动/定时上报局域网地址到 Cloudflare Worker ======

def _resolve_config_path() -> str:
    """
    函数名：_resolve_config_path
    功能作用：按优先级寻找 config.txt 的实际路径，兼容 exe 打包后的目录。
    参数意义：无
    返回值：配置文件路径（可能不存在，用于后续报错提示）。
    """
    # 依次尝试：exe 所在目录、脚本所在目录、当前工作目录
    candidates = []
    if getattr(sys, "frozen", False):
        # 打包为 exe 后，优先从 exe 目录读取配置
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, "config.txt"))
    # 源码运行时的脚本目录
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.txt"))
    # 用户可能从其他目录启动，尝试当前工作目录
    candidates.append(os.path.join(os.getcwd(), "config.txt"))
    # 找到第一个存在的配置文件
    for path in candidates:
        if os.path.isfile(path):
            return path
    # 全部不存在时返回第一个候选，用于抛出更友好的错误
    return candidates[0]


CONFIG_PATH = _resolve_config_path()


def _strip_quotes(value: str) -> str:
    """
    函数名：_strip_quotes
    功能作用：去掉配置值两端的引号（单引号或双引号）。
    参数意义：
      - value: 原始字符串值（可能为空或带引号）。
    返回值：去掉引号后的字符串。
    """
    # 统一转成字符串并去掉首尾空格
    value = (value or "").strip()
    # 仅当首尾引号成对出现时才剥离
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1].strip()
    return value


def _load_config(path: str) -> tuple[str, str, int]:
    """
    函数名：_load_config
    功能作用：读取并解析 config.txt 的上报相关配置。
    参数意义：
      - path: 配置文件路径。
    返回值：(update_url, token, port)。
    """
    # 关闭插值，避免意外解析
    parser = configparser.ConfigParser(interpolation=None)
    # 配置文件不存在直接报错
    if not os.path.isfile(path):
        raise FileNotFoundError(f"配置文件不存在：{path}")
    # 以 UTF-8 读取配置文件
    parser.read(path, encoding="utf-8")
    if "config" not in parser:
        raise ValueError("配置文件缺少 [config] 段")
    cfg = parser["config"]
    # 提取 Worker 上报配置
    update_url = _strip_quotes(cfg.get("WORKER_UPDATE_URL", "")).strip()
    token = _strip_quotes(cfg.get("WORKER_TOKEN", "")).strip()
    port = cfg.getint("PORT", fallback=8080)
    return update_url, token, port


def _get_lan_ip() -> str:
    """
    函数名：_get_lan_ip
    功能作用：获取当前机器在局域网内的 IPv4 地址。
    参数意义：无
    返回值：局域网 IP；获取失败返回空字符串。
    """
    # 通过 UDP 伪连接获取本机出口网卡 IP
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("1.1.1.1", 80))
        ip = sock.getsockname()[0]
    except OSError:
        ip = ""
    finally:
        sock.close()
    # 过滤本地回环地址
    if ip and not ip.startswith("127."):
        return ip
    # 兜底：使用主机名解析
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except OSError:
        ip = ""
    if ip and not ip.startswith("127."):
        return ip
    return ""


def _post_update(update_url: str, token: str, ip: str, port: int) -> tuple[int, str]:
    """
    函数名：_post_update
    功能作用：向 Worker 发送上报请求。
    参数意义：
      - update_url: Worker /update 接口地址。
      - token: 鉴权令牌（可为空）。
      - ip: 当前局域网 IP。
      - port: 服务端口。
    返回值：(HTTP 状态码, 响应文本)。
    """
    # 组装 Worker 期望的 JSON 结构
    payload = {
        "ip": ip,
        "port": port,
        "url": f"http://{ip}:{port}/",
        "hostname": socket.gethostname(),
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }
    # 序列化并编码为 UTF-8
    data = json.dumps(payload).encode("utf-8")
    # 设置请求头并注入鉴权令牌
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Auth-Token"] = token
    # 发起 POST 请求
    req = urllib.request.Request(update_url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        return resp.status, body


def _run_once(config_path: str) -> int:
    """
    函数名：_run_once
    功能作用：执行一次上报流程（读取配置、取 IP、POST）。
    参数意义：
      - config_path: 配置文件路径。
    返回值：0 表示成功，非 0 表示失败。
    """
    # 读取配置
    update_url, token, port = _load_config(config_path)
    if not update_url:
        print("[错误] WORKER_UPDATE_URL 为空，请先配置。")
        return 2
    # 获取局域网 IP
    ip = _get_lan_ip()
    if not ip:
        print("[错误] 未获取到局域网 IP。")
        return 2
    try:
        # 执行上报请求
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
    """
    函数名：main
    功能作用：解析命令行参数并启动上报（一次或循环）。
    参数意义：无（从命令行读取）。
    返回值：进程退出码。
    """
    parser = argparse.ArgumentParser(description="上报局域网地址到 Cloudflare Worker。")
    parser.add_argument("--config", default=CONFIG_PATH, help="配置文件路径（默认 config.txt）")
    parser.add_argument("--interval", type=int, default=0, help="循环间隔秒数（0 表示只执行一次）")
    args = parser.parse_args()
    if args.interval <= 0:
        return _run_once(args.config)
    # 间隔循环上报
    while True:
        _run_once(args.config)
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
