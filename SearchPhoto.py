# photo_lookup_everything.py
# 手机网页按单号查：底单 jpeg/jpg + 人脸 png
# 查找引擎：Everything SDK (Everything64.dll)
#
# 重要：Everything 必须在后台运行（否则 IPC 错误）:contentReference[oaicite:5]{index=5}

import os
import threading
import ctypes
import re
import configparser
import json
import hashlib
import socket
import http.client
import urllib.error
import urllib.request
import subprocess
import sys
import time
import webbrowser
from datetime import date, datetime, timezone
from ctypes import wintypes
from flask import Flask, request, Response, abort, send_file

# ====== 常用正则（用于解析日期、时间和文件名中的索引）======
# 形如 2024-01-16 / 2024.1.16 / 2024/1/16
DATE_RE_SEP = re.compile(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})")
# 形如 20240116
DATE_RE_COMPACT = re.compile(r"(\d{4})(\d{2})(\d{2})")
# 形如 08:30 或 08:30:15
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
# 文件名前缀索引：(1)xxx 或 [1]xxx
LEADING_INDEX_RE = re.compile(r"^\((\d+)\)")
LEADING_INDEX_RE2 = re.compile(r"^\[(\d+)\]")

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


def _parse_bool(value: str, default: bool = False) -> bool:
    """
    函数名：_parse_bool
    功能作用：将字符串解析为布尔值，解析失败时返回默认值。
    参数意义：
      - value: 原始字符串值（允许为空或带引号）。
      - default: 解析失败时的默认值。
    返回值：布尔值。
    """
    text = _strip_quotes(value).strip().lower()
    if text in ("1", "true", "yes", "y", "on"):
        return True
    if text in ("0", "false", "no", "n", "off"):
        return False
    return default


def _parse_manifest_size(value) -> int | None:
    """
    函数名：_parse_manifest_size
    功能作用：解析 manifest.json 中的 size 字段，兼容数字与带分隔符的字符串。
    参数意义：
      - value: 原始 size 值（可能为数字、字符串或 None）。
    返回值：解析后的整数大小；无法解析时返回 None。
    """
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        # 允许出现逗号/空格/下划线等分隔符
        text = value.strip().replace(",", "").replace(" ", "").replace("_", "")
        if text.isdigit():
            return int(text)
    return None


def _parse_version_parts(version: str) -> list[int]:
    """
    函数名：_parse_version_parts
    功能作用：将版本号字符串解析为数字列表，用于比较大小。
    参数意义：
      - version: 版本号字符串（例如 "0.5.2"）。
    返回值：版本号数字列表（例如 [0, 5, 2]）。
    """
    # 提取所有数字片段，忽略非数字字符
    parts = re.findall(r"\d+", version or "")
    if not parts:
        return [0]
    return [int(part) for part in parts]


def _compare_versions(current: str, remote: str) -> int:
    """
    函数名：_compare_versions
    功能作用：比较当前版本与远端版本大小。
    参数意义：
      - current: 当前版本号字符串。
      - remote: 远端版本号字符串。
    返回值：1 表示当前版本更大，0 表示相等，-1 表示远端版本更大。
    """
    left = _parse_version_parts(current)
    right = _parse_version_parts(remote)
    # 对齐长度，缺位按 0 处理
    max_len = max(len(left), len(right))
    left += [0] * (max_len - len(left))
    right += [0] * (max_len - len(right))
    # 逐段比较
    for a, b in zip(left, right):
        if a > b:
            return 1
        if a < b:
            return -1
    return 0


def _sanitize_version_for_filename(version: str) -> str:
    """
    函数名：_sanitize_version_for_filename
    功能作用：将版本号清洗为可用于文件名的字符串。
    参数意义：
      - version: 版本号字符串。
    返回值：清洗后的文件名安全字符串。
    """
    safe = re.sub(r"[^0-9A-Za-z._-]", "_", version or "").strip("_")
    return safe or "unknown"


def _fetch_update_manifest(url: str) -> dict | None:
    """
    函数名：_fetch_update_manifest
    功能作用：从指定地址拉取并解析 manifest.json。
    参数意义：
      - url: manifest.json 的访问地址。
    返回值：解析后的字典；失败返回 None。
    """
    try:
        headers = {"User-Agent": f"SearchPhoto/{APP_VERSION}"}
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(body)
        if not isinstance(data, dict):
            print("[警告] manifest.json 格式无效：根节点不是对象。")
            return None
        return data
    except Exception as exc:
        print(f"[警告] 获取 manifest.json 失败：{exc}")
        return None


def _download_update_package(url: str, dest_path: str) -> tuple[int, str] | None:
    """
    函数名：_download_update_package
    功能作用：下载更新包并计算 SHA256 校验值。
    参数意义：
      - url: 下载地址。
      - dest_path: 目标保存路径。
    返回值： (文件大小, sha256)；失败返回 None。
    """
    try:
        headers = {"User-Agent": f"SearchPhoto/{APP_VERSION}"}
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=30) as resp:
            hasher = hashlib.sha256()
            total_size = 0
            # 以二进制方式写入本地文件
            with open(dest_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    hasher.update(chunk)
                    total_size += len(chunk)
        return total_size, hasher.hexdigest()
    except Exception as exc:
        print(f"[警告] 下载更新包失败：{exc}")
        try:
            if os.path.exists(dest_path):
                os.remove(dest_path)
        except Exception:
            pass
        return None


def _unique_backup_path(base_path: str) -> str:
    """
    函数名：_unique_backup_path
    功能作用：生成不冲突的备份文件路径。
    参数意义：
      - base_path: 期望的备份路径。
    返回值：不存在冲突的备份路径。
    """
    if not os.path.exists(base_path):
        return base_path
    timestamp = time.strftime("%Y%m%d%H%M%S")
    root, ext = os.path.splitext(base_path)
    candidate = f"{root}_{timestamp}{ext}"
    if not os.path.exists(candidate):
        return candidate
    # 仍冲突时追加序号
    for i in range(1, 100):
        candidate = f"{root}_{timestamp}_{i}{ext}"
        if not os.path.exists(candidate):
            return candidate
    return candidate


def _build_subprocess_env() -> dict:
    """
    函数名：_build_subprocess_env
    功能作用：构造子进程环境变量，清理 PyInstaller 注入的环境项。
    参数意义：无
    返回值：环境变量字典。
    """
    env = os.environ.copy()
    remove_exact = {"PYTHONHOME", "PYTHONPATH", "_MEIPASS", "_MEIPASS2"}
    # 清理 PyInstaller 相关变量，避免子进程误用父进程解包目录
    for key in list(env.keys()):
        key_upper = key.upper()
        if key_upper in remove_exact or key_upper.startswith("PYI_") or key_upper.startswith("_PYI_"):
            env.pop(key, None)
    return env


def _start_new_version(exe_path: str) -> None:
    """
    函数名：_start_new_version
    功能作用：启动新的可执行文件版本。
    参数意义：
      - exe_path: 新版本可执行文件路径。
    返回值：无
    """
    try:
        subprocess.Popen([exe_path], cwd=os.path.dirname(exe_path), env=_build_subprocess_env())
    except Exception as exc:
        print(f"[警告] 启动新版本失败：{exc}")


def _apply_update_files(new_path: str, target_path: str, backup_path: str) -> None:
    """
    函数名：_apply_update_files
    功能作用：替换旧版本文件并启动新版本。
    参数意义：
      - new_path: 已下载的新版本文件路径。
      - target_path: 当前程序可执行文件路径。
      - backup_path: 旧版本备份文件路径。
    返回值：无
    """
    if not os.path.isfile(new_path):
        print("[警告] 更新文件不存在，取消更新。")
        return
    # 反复尝试，等待旧进程释放文件占用
    for attempt in range(1, 31):
        final_backup = None
        try:
            if os.path.isfile(target_path):
                final_backup = _unique_backup_path(backup_path)
                os.replace(target_path, final_backup)
            os.replace(new_path, target_path)
            print("[信息] 更新完成，正在启动新版本。")
            _start_new_version(target_path)
            return
        except PermissionError:
            time.sleep(0.5)
        except Exception as exc:
            # 若替换过程中出现异常，尽量恢复旧版本
            if final_backup and os.path.isfile(final_backup) and not os.path.isfile(target_path):
                try:
                    os.replace(final_backup, target_path)
                except Exception:
                    pass
            print(f"[警告] 更新替换失败（第 {attempt} 次）：{exc}")
            time.sleep(0.5)
    print("[警告] 更新替换失败：请手动重启或重新下载。")


def _run_update_mode() -> bool:
    """
    函数名：_run_update_mode
    功能作用：处理 --apply-update 参数模式，执行更新替换流程。
    参数意义：无
    返回值：True 表示已进入更新模式，False 表示正常启动流程。
    """
    if "--apply-update" not in sys.argv:
        return False
    try:
        idx = sys.argv.index("--apply-update")
        new_path = sys.argv[idx + 1]
        target_path = sys.argv[idx + 2]
        backup_path = sys.argv[idx + 3]
    except Exception:
        print("[警告] 更新参数不完整，取消更新。")
        return True
    _apply_update_files(new_path, target_path, backup_path)
    return True


def _check_and_apply_update() -> bool:
    """
    函数名：_check_and_apply_update
    功能作用：检查更新并在需要时下载、替换并重启新版本。
    参数意义：无
    返回值：True 表示已触发更新流程，False 表示继续正常启动。
    """
    if not AUTO_UPDATE:
        return False
    if not UPDATE_MANIFEST_URL:
        print("[警告] 未配置 UPDATE_MANIFEST_URL，跳过自动更新。")
        return False
    if not getattr(sys, "frozen", False):
        print("[信息] 当前为源码运行，跳过自动更新。")
        return False

    manifest = _fetch_update_manifest(UPDATE_MANIFEST_URL)
    if not manifest:
        return False

    remote_version = str(manifest.get("version") or "").strip()
    if not remote_version:
        print("[警告] manifest.json 缺少 version 字段。")
        return False

    if _compare_versions(APP_VERSION, remote_version) >= 0:
        print("[信息] 已是最新版本，无需更新。")
        return False

    download_url = str(manifest.get("url") or "").strip()
    expected_sha256 = str(manifest.get("sha256") or "").strip().lower()
    expected_size = _parse_manifest_size(manifest.get("size"))
    if not download_url:
        print("[警告] manifest.json 缺少 url 字段。")
        return False
    if not expected_sha256:
        print("[警告] manifest.json 缺少 sha256 字段。")
        return False

    exe_dir = os.path.dirname(sys.executable)
    new_path = os.path.join(exe_dir, "SearchPhoto.new.exe")
    target_path = sys.executable
    backup_name = f"SearchPhoto_旧版本_{_sanitize_version_for_filename(APP_VERSION)}.exe.backup"
    backup_path = os.path.join(exe_dir, backup_name)

    print(f"[信息] 发现新版本：{remote_version}，开始下载更新包。")
    result = _download_update_package(download_url, new_path)
    if not result:
        return False
    total_size, sha256 = result

    if expected_size is not None and total_size != expected_size:
        print(f"[警告] 更新包大小不匹配：期望 {expected_size}，实际 {total_size}。")
        try:
            os.remove(new_path)
        except Exception:
            pass
        return False

    if sha256.lower() != expected_sha256:
        print("[警告] 更新包校验失败：SHA256 不匹配。")
        try:
            os.remove(new_path)
        except Exception:
            pass
        return False

    print("[信息] 更新包校验通过，准备替换并重启。")
    try:
        subprocess.Popen(
            [sys.executable, "--apply-update", new_path, target_path, backup_path],
            cwd=exe_dir,
            env=_build_subprocess_env(),
        )
    except Exception as exc:
        print(f"[警告] 启动更新进程失败：{exc}")
        return False
    os._exit(0)

def _parse_exts(value: str) -> set[str]:
    """
    函数名：_parse_exts
    功能作用：解析扩展名列表字符串为小写集合。
    参数意义：
      - value: 形如 "jpeg, jpg jpe" 的字符串。
    返回值：扩展名集合（小写、去重）。
    """
    # 允许逗号/空格混用分隔
    parts = re.split(r"[,\s]+", value or "")
    # 过滤空字符串并统一转小写
    return {part.strip().lower() for part in parts if part.strip()}


def _load_config(path: str) -> dict:
    """
    函数名：_load_config
    功能作用：读取并解析 config.txt，将配置项转为程序可用的数据结构。
    参数意义：
      - path: 配置文件路径。
    返回值：配置字典（含目录、端口、扩展名、鉴权与 Worker 信息）。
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

    def required(key: str) -> str:
        """
        函数名：required
        功能作用：读取必填配置项，若为空则抛出异常。
        参数意义：
          - key: 配置项名称。
        返回值：非空的配置值。
        """
        # 读取并去除引号/空格
        value = _strip_quotes(cfg.get(key, "")).strip()
        if not value:
            raise ValueError(f"配置项 {key} 不能为空")
        return value

    # 读取并校验基础配置项
    root_dir = required("ROOT_DIR")
    everything_dll = required("EVERYTHING_DLL")
    # 非必填配置项设定默认值
    port = cfg.getint("PORT", fallback=8080)
    min_no_len = cfg.getint("MIN_NO_LEN", fallback=4)
    # 扩展名列表转为集合
    slip_exts = _parse_exts(_strip_quotes(cfg.get("SLIP_EXTS", "jpeg,jpg,jpe")))
    face_exts = _parse_exts(_strip_quotes(cfg.get("FACE_EXTS", "png")))
    # 为空时给出明确错误
    if not slip_exts:
        raise ValueError("配置项 SLIP_EXTS 不能为空")
    if not face_exts:
        raise ValueError("配置项 FACE_EXTS 不能为空")
    # 可选的 Basic Auth 配置
    basic_auth_user = _strip_quotes(cfg.get("BASIC_AUTH_USER", ""))
    basic_auth_pass = _strip_quotes(cfg.get("BASIC_AUTH_PASS", ""))
    # 可选的 Worker 上报配置
    worker_update_url = _strip_quotes(cfg.get("WORKER_UPDATE_URL", "")).strip()
    worker_token = _strip_quotes(cfg.get("WORKER_TOKEN", "")).strip()
    # Worker 上报重试配置（允许为空或非法时使用默认值）
    worker_retry_times = cfg.getint("WORKER_RETRY_TIMES", fallback=5)
    worker_retry_interval_seconds = cfg.getint("WORKER_RETRY_INTERVAL_SECONDS", fallback=2)
    worker_prompt_timeout_seconds = cfg.getint("WORKER_PROMPT_TIMEOUT_SECONDS", fallback=10)
    if worker_retry_times <= 0:
        worker_retry_times = 5
    if worker_retry_interval_seconds <= 0:
        worker_retry_interval_seconds = 2
    if worker_prompt_timeout_seconds <= 0:
        worker_prompt_timeout_seconds = 10
    # 开机自启动开关（默认关闭）
    auto_start = _parse_bool(cfg.get("AUTO_START", "false"), default=False)
    # 自动更新开关与 manifest 地址（默认关闭/为空）
    auto_update = _parse_bool(cfg.get("AUTO_UPDATE", "false"), default=False)
    update_manifest_url = _strip_quotes(cfg.get("UPDATE_MANIFEST_URL", "")).strip()

    # 打包为统一字典输出
    return {
        "ROOT_DIR": root_dir,
        "EVERYTHING_DLL": everything_dll,
        "PORT": port,
        "MIN_NO_LEN": min_no_len,
        "SLIP_EXTS": slip_exts,
        "FACE_EXTS": face_exts,
        "BASIC_AUTH_USER": basic_auth_user,
        "BASIC_AUTH_PASS": basic_auth_pass,
        "WORKER_UPDATE_URL": worker_update_url,
        "WORKER_TOKEN": worker_token,
        "WORKER_RETRY_TIMES": worker_retry_times,
        "WORKER_RETRY_INTERVAL_SECONDS": worker_retry_interval_seconds,
        "WORKER_PROMPT_TIMEOUT_SECONDS": worker_prompt_timeout_seconds,
        "AUTO_START": auto_start,
        "AUTO_UPDATE": auto_update,
        "UPDATE_MANIFEST_URL": update_manifest_url,
    }


# ====== 配置加载（程序启动时执行一次）======
_CONFIG = _load_config(CONFIG_PATH)
# 目录与端口
ROOT_DIR = _CONFIG["ROOT_DIR"]
EVERYTHING_DLL = _CONFIG["EVERYTHING_DLL"]
PORT = _CONFIG["PORT"]
MIN_NO_LEN = _CONFIG["MIN_NO_LEN"]
# 扩展名集合
SLIP_EXTS = _CONFIG["SLIP_EXTS"]
FACE_EXTS = _CONFIG["FACE_EXTS"]
# 访问控制配置
BASIC_AUTH_USER = _CONFIG["BASIC_AUTH_USER"]
BASIC_AUTH_PASS = _CONFIG["BASIC_AUTH_PASS"]
# Worker 上报配置
WORKER_UPDATE_URL = _CONFIG["WORKER_UPDATE_URL"]
WORKER_TOKEN = _CONFIG["WORKER_TOKEN"]
WORKER_RETRY_TIMES = _CONFIG["WORKER_RETRY_TIMES"]
WORKER_RETRY_INTERVAL_SECONDS = _CONFIG["WORKER_RETRY_INTERVAL_SECONDS"]
WORKER_PROMPT_TIMEOUT_SECONDS = _CONFIG["WORKER_PROMPT_TIMEOUT_SECONDS"]
# Worker 局域网 IP 定时检测间隔（秒）
WORKER_IP_CHECK_INTERVAL_SECONDS = 60
# 开机自启动开关
AUTO_START = _CONFIG["AUTO_START"]
# 自动更新配置
AUTO_UPDATE = _CONFIG["AUTO_UPDATE"]
UPDATE_MANIFEST_URL = _CONFIG["UPDATE_MANIFEST_URL"]

# 允许的扩展名总集
ALLOWED_EXTS = SLIP_EXTS | FACE_EXTS
# 日志缓存与锁（避免重复解析）
DATE_LOG_CACHE = {}
DATE_LOG_LOCK = threading.Lock()
# Worker 上报状态与锁（避免并发上报）
WORKER_REPORT_LOCK = threading.Lock()
WORKER_LAST_REPORTED_IP = ""
# 应用版本
APP_VERSION = "0.6.5"

# ======================
# Everything SDK 常量（来自 voidtools 文档/示例）
# ======================
EVERYTHING_REQUEST_FULL_PATH_AND_FILE_NAME = 0x00000004  # :contentReference[oaicite:6]{index=6}
EVERYTHING_SORT_DATE_MODIFIED_DESCENDING = 14            # :contentReference[oaicite:7]{index=7}

# Everything_Query 的常见错误码（用于提示）
ERROR_TEXT = {
    0: "OK",
    1: "EVERYTHING_ERROR_CREATETHREAD",
    2: "EVERYTHING_ERROR_REGISTERCLASSEX",
    3: "EVERYTHING_ERROR_CREATEWINDOW",
    4: "EVERYTHING_ERROR_IPC（IPC 不可用：请确认 Everything 正在后台运行）",
    5: "EVERYTHING_ERROR_MEMORY",
}

app = Flask(__name__)

EVERY_LOCK = threading.Lock()  # SDK 是全局状态，必须加锁避免并发互相覆盖


def _is_auth_ok(req) -> bool:
    """
    函数名：_is_auth_ok
    功能作用：校验请求是否通过 Basic Auth。
    参数意义：
      - req: Flask 的 request 对象。
    返回值：True 表示通过认证或未启用认证。
    """
    # 未配置用户名时视为不启用认证
    if not BASIC_AUTH_USER:
        return True
    # 从请求头中取出用户名/密码进行对比
    auth = req.authorization
    return bool(auth and auth.username == BASIC_AUTH_USER and auth.password == BASIC_AUTH_PASS)


@app.before_request
def require_basic_auth():
    """
    函数名：require_basic_auth
    功能作用：Flask 钩子，在请求到达前做统一鉴权。
    参数意义：无（通过 request 全局对象获取请求）。
    返回值：未通过时返回 401 响应，通过时返回 None。
    """
    # 未通过认证则返回 401，让浏览器弹出账号密码输入框
    if not _is_auth_ok(request):
        return Response("需要认证", 401, {"WWW-Authenticate": 'Basic realm="photo-lookup"'})


def _root_term() -> str:
    """
    函数名：_root_term
    功能作用：生成 Everything 查询语法中用于限制路径的片段。
    参数意义：无
    返回值：带引号的路径字符串（末尾带反斜杠）。
    """
    # Everything 搜索里包含路径可限制结果在该文件夹中；有空格时需要引号 :contentReference[oaicite:8]{index=8}
    # 统一转绝对路径，避免相对路径引发误匹配
    root = os.path.abspath(ROOT_DIR)
    # Everything 匹配文件夹时末尾需要反斜杠
    if not root.endswith("\\"):
        root += "\\"
    # 有空格时必须加引号
    return f'"{root}"'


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


# ====== Windows 托盘（最小化到托盘）======
TRAY_SUPPORTED = os.name == "nt"


def _build_lan_url() -> str:
    """
    函数名：_build_lan_url
    功能作用：根据当前网络环境构造局域网访问地址。
    参数意义：无
    返回值：可用于浏览器访问的 URL。
    """
    # 优先使用局域网 IP，获取失败则回退到本机回环
    ip = _get_lan_ip()
    if not ip:
        ip = "127.0.0.1"
    return f"http://{ip}:{PORT}/"


def _open_lan_url() -> None:
    """
    函数名：_open_lan_url
    功能作用：使用默认浏览器打开局域网访问地址。
    参数意义：无
    返回值：无
    """
    # 调用系统默认浏览器打开页面
    url = _build_lan_url()
    webbrowser.open(url, new=2)


if TRAY_SUPPORTED:
    # Win32 API 相关常量
    WM_USER = 0x0400
    WM_TRAYICON = WM_USER + 1
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_COMMAND = 0x0111
    WM_DESTROY = 0x0002
    WM_NULL = 0x0000

    SW_HIDE = 0
    SW_SHOW = 5
    SW_RESTORE = 9

    NIM_ADD = 0x00000000
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    MF_STRING = 0x0000
    TPM_LEFTALIGN = 0x0000
    TPM_BOTTOMALIGN = 0x0020
    TPM_RETURNCMD = 0x0100

    TRAY_MENU_OPEN = 1001
    TRAY_MENU_SHOW = 1002
    TRAY_MENU_REPORT = 1003
    TRAY_MENU_EXIT = 1004

    _TRAY_CLASS_NAME = "SearchPhotoTrayWindow"
    _TRAY_TOOLTIP = "SearchPhoto 服务运行中"
    _TRAY_ICON_ID = 1

    _TRAY_THREAD = None
    _TRAY_HWND = None
    _TRAY_MENU = None
    _TRAY_CONSOLE_HWND = None
    _TRAY_CONSOLE_HIDDEN = False
    _TRAY_WNDPROC = None

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    def _ensure_wintypes() -> None:
        """
        函数名：_ensure_wintypes
        功能作用：补齐 ctypes.wintypes 中缺失的类型定义，兼容打包环境。
        参数意义：无
        返回值：无
        """
        # 基础句柄类型
        if not hasattr(wintypes, "HANDLE"):
            wintypes.HANDLE = ctypes.c_void_p
        # 常用句柄别名
        if not hasattr(wintypes, "HINSTANCE"):
            wintypes.HINSTANCE = wintypes.HANDLE
        if not hasattr(wintypes, "HICON"):
            wintypes.HICON = wintypes.HANDLE
        if not hasattr(wintypes, "HCURSOR"):
            wintypes.HCURSOR = wintypes.HANDLE
        if not hasattr(wintypes, "HBRUSH"):
            wintypes.HBRUSH = wintypes.HANDLE
        if not hasattr(wintypes, "HWND"):
            wintypes.HWND = wintypes.HANDLE
        # 常用数值类型
        if not hasattr(wintypes, "UINT"):
            wintypes.UINT = ctypes.c_uint
        if not hasattr(wintypes, "DWORD"):
            wintypes.DWORD = ctypes.c_ulong
        if not hasattr(wintypes, "WCHAR"):
            wintypes.WCHAR = ctypes.c_wchar
        if not hasattr(wintypes, "LPCWSTR"):
            wintypes.LPCWSTR = ctypes.c_wchar_p
        # 指针宽度相关类型
        if not hasattr(wintypes, "LPARAM"):
            wintypes.LPARAM = ctypes.c_ssize_t
        if not hasattr(wintypes, "WPARAM"):
            wintypes.WPARAM = ctypes.c_size_t
        if not hasattr(wintypes, "LRESULT"):
            wintypes.LRESULT = ctypes.c_ssize_t

    _ensure_wintypes()
    # 使用指针宽度类型，避免 64 位参数溢出
    WPARAM_T = ctypes.c_size_t
    LPARAM_T = ctypes.c_ssize_t
    LRESULT_T = ctypes.c_ssize_t

    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT_T, wintypes.HWND, wintypes.UINT, WPARAM_T, LPARAM_T
    )

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM_T, LPARAM_T]
    user32.DefWindowProcW.restype = LRESULT_T


    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HCURSOR),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]


    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
        ]

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL


    def _get_console_hwnd() -> int:
        """
        函数名：_get_console_hwnd
        功能作用：获取当前控制台窗口句柄。
        参数意义：无
        返回值：窗口句柄（获取失败返回 0）。
        """
        # 控制台窗口可能不存在（如无控制台启动）
        return kernel32.GetConsoleWindow()


    def _get_app_icon_handle() -> int:
        """
        函数名：_get_app_icon_handle
        功能作用：获取程序图标句柄用于托盘显示。
        参数意义：无
        返回值：图标句柄（失败时返回默认应用图标）。
        """
        # 优先从可执行文件中提取图标
        hicon = shell32.ExtractIconW(None, sys.executable, 0)
        if hicon and int(hicon) > 1:
            return hicon
        # 提取失败时使用系统默认图标
        return user32.LoadIconW(None, 32512)


    def _add_tray_icon(hwnd: int) -> None:
        """
        函数名：_add_tray_icon
        功能作用：创建并显示托盘图标。
        参数意义：
          - hwnd: 隐藏窗口句柄（接收托盘消息）。
        返回值：无
        """
        # 组装托盘图标结构体
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = _TRAY_ICON_ID
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = _get_app_icon_handle()
        nid.szTip = _TRAY_TOOLTIP
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))


    def _remove_tray_icon(hwnd: int) -> None:
        """
        函数名：_remove_tray_icon
        功能作用：移除托盘图标，避免残留图标。
        参数意义：
          - hwnd: 隐藏窗口句柄（接收托盘消息）。
        返回值：无
        """
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = _TRAY_ICON_ID
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))


    def _create_tray_menu() -> int:
        """
        函数名：_create_tray_menu
        功能作用：创建托盘右键菜单。
        参数意义：无
        返回值：菜单句柄。
        """
        # 菜单包含“打开网页”“显示窗口”“重新上报”和“退出”
        hmenu = user32.CreatePopupMenu()
        user32.AppendMenuW(hmenu, MF_STRING, TRAY_MENU_OPEN, "打开网页")
        user32.AppendMenuW(hmenu, MF_STRING, TRAY_MENU_SHOW, "显示窗口")
        user32.AppendMenuW(hmenu, MF_STRING, TRAY_MENU_REPORT, "重新上报")
        user32.AppendMenuW(hmenu, MF_STRING, TRAY_MENU_EXIT, "退出")
        return hmenu


    def _handle_tray_command(command_id: int) -> None:
        """
        函数名：_handle_tray_command
        功能作用：处理托盘菜单的命令点击。
        参数意义：
          - command_id: 菜单项 ID。
        返回值：无
        """
        if command_id == TRAY_MENU_OPEN:
            _open_lan_url()
        elif command_id == TRAY_MENU_SHOW:
            _show_console_window()
        elif command_id == TRAY_MENU_REPORT:
            # 手动触发重新上报，避免阻塞托盘消息线程
            threading.Thread(target=_manual_report_worker_update, daemon=True).start()
        elif command_id == TRAY_MENU_EXIT:
            # 退出前清理托盘图标
            if _TRAY_HWND:
                _remove_tray_icon(_TRAY_HWND)
            os._exit(0)


    def _show_tray_menu(hwnd: int) -> None:
        """
        函数名：_show_tray_menu
        功能作用：在鼠标位置弹出托盘右键菜单。
        参数意义：
          - hwnd: 隐藏窗口句柄。
        返回值：无
        """
        # 获取鼠标位置并弹出菜单
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenu(
            _TRAY_MENU,
            TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RETURNCMD,
            point.x,
            point.y,
            0,
            hwnd,
            None,
        )
        if cmd:
            _handle_tray_command(cmd)
        # 解决菜单消失后焦点不回收的问题
        user32.PostMessageW(hwnd, WM_NULL, 0, 0)


    def _hide_console_window() -> None:
        """
        函数名：_hide_console_window
        功能作用：隐藏控制台窗口到托盘。
        参数意义：无
        返回值：无
        """
        global _TRAY_CONSOLE_HIDDEN
        if not _TRAY_CONSOLE_HWND:
            return
        user32.ShowWindow(_TRAY_CONSOLE_HWND, SW_HIDE)
        _TRAY_CONSOLE_HIDDEN = True


    def _show_console_window() -> None:
        """
        函数名：_show_console_window
        功能作用：从托盘恢复并显示控制台窗口。
        参数意义：无
        返回值：无
        """
        global _TRAY_CONSOLE_HIDDEN
        if not _TRAY_CONSOLE_HWND:
            return
        # 先显示再恢复，保证窗口回到前台
        user32.ShowWindow(_TRAY_CONSOLE_HWND, SW_SHOW)
        user32.ShowWindow(_TRAY_CONSOLE_HWND, SW_RESTORE)
        user32.SetForegroundWindow(_TRAY_CONSOLE_HWND)
        _TRAY_CONSOLE_HIDDEN = False


    def _tray_wnd_proc(hwnd, msg, wparam, lparam):
        """
        函数名：_tray_wnd_proc
        功能作用：托盘隐藏窗口的消息处理函数。
        参数意义：
          - hwnd: 窗口句柄。
          - msg: 消息类型。
          - wparam: 消息参数。
          - lparam: 消息参数。
        返回值：消息处理结果。
        """
        if msg == WM_TRAYICON:
            # 双击托盘图标恢复窗口
            if lparam == WM_LBUTTONDBLCLK:
                _show_console_window()
                return 0
            # 右键弹出菜单
            if lparam == WM_RBUTTONUP:
                _show_tray_menu(hwnd)
                return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


    def _tray_message_loop() -> None:
        """
        函数名：_tray_message_loop
        功能作用：创建隐藏窗口并运行托盘消息循环。
        参数意义：无
        返回值：无
        """
        global _TRAY_HWND, _TRAY_MENU, _TRAY_WNDPROC
        # 注册窗口类
        _TRAY_WNDPROC = WNDPROC(_tray_wnd_proc)
        hinstance = kernel32.GetModuleHandleW(None)
        wnd_class = WNDCLASSW()
        wnd_class.lpfnWndProc = _TRAY_WNDPROC
        wnd_class.hInstance = hinstance
        wnd_class.lpszClassName = _TRAY_CLASS_NAME
        user32.RegisterClassW(ctypes.byref(wnd_class))
        # 创建隐藏窗口，用于接收托盘消息
        hwnd = user32.CreateWindowExW(
            0,
            _TRAY_CLASS_NAME,
            _TRAY_CLASS_NAME,
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )
        if not hwnd:
            return
        _TRAY_HWND = hwnd
        _TRAY_MENU = _create_tray_menu()
        _add_tray_icon(hwnd)

        # 进入消息循环
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        # 消息循环结束时清理托盘图标
        _remove_tray_icon(hwnd)


    def _monitor_console_minimize() -> None:
        """
        函数名：_monitor_console_minimize
        功能作用：监控控制台窗口最小化并自动隐藏到托盘。
        参数意义：无
        返回值：无
        """
        if not _TRAY_CONSOLE_HWND:
            return
        # 循环检测最小化状态，避免阻塞主线程
        while True:
            if not user32.IsWindow(_TRAY_CONSOLE_HWND):
                return
            if user32.IsIconic(_TRAY_CONSOLE_HWND) and not _TRAY_CONSOLE_HIDDEN:
                _hide_console_window()
            time.sleep(0.2)


    def _start_tray_support() -> None:
        """
        函数名：_start_tray_support
        功能作用：启动托盘图标与最小化监控线程。
        参数意义：无
        返回值：无
        """
        global _TRAY_THREAD, _TRAY_CONSOLE_HWND
        if _TRAY_THREAD:
            return
        _TRAY_CONSOLE_HWND = _get_console_hwnd()
        # 启动托盘消息循环线程
        _TRAY_THREAD = threading.Thread(target=_tray_message_loop, daemon=True)
        _TRAY_THREAD.start()
        # 启动最小化监控线程
        threading.Thread(target=_monitor_console_minimize, daemon=True).start()

else:

    def _start_tray_support() -> None:
        """
        函数名：_start_tray_support
        功能作用：非 Windows 平台占位实现。
        参数意义：无
        返回值：无
        """
        return


AUTO_START_REG_NAME = "SearchPhoto"


def _get_autostart_command() -> str:
    """
    函数名：_get_autostart_command
    功能作用：生成写入注册表的开机自启动命令。
    参数意义：无
    返回值：用于注册表 Run 项的命令字符串。
    """
    # 打包后优先使用可执行文件路径
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    # 源码运行时使用 Python 解释器 + 脚本路径
    script_path = os.path.abspath(__file__)
    return f'"{sys.executable}" "{script_path}"'


def _apply_autostart_setting(enabled: bool) -> None:
    """
    函数名：_apply_autostart_setting
    功能作用：根据配置启用或关闭 Windows 开机自启动。
    参数意义：
      - enabled: 是否启用开机自启动。
    返回值：无
    """
    if os.name != "nt":
        return
    try:
        import winreg
    except Exception as exc:
        print(f"[警告] 开机自启动设置失败：无法加载注册表模块：{exc}")
        return

    run_key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key_path, 0, winreg.KEY_SET_VALUE)
    except Exception as exc:
        print(f"[警告] 开机自启动设置失败：无法打开注册表 Run 键：{exc}")
        return

    with key:
        if enabled:
            cmd = _get_autostart_command()
            try:
                winreg.SetValueEx(key, AUTO_START_REG_NAME, 0, winreg.REG_SZ, cmd)
                print(f"[信息] 已启用开机自启动：{cmd}")
            except Exception as exc:
                print(f"[警告] 开机自启动设置失败：{exc}")
        else:
            try:
                winreg.DeleteValue(key, AUTO_START_REG_NAME)
                print("[信息] 已关闭开机自启动。")
            except FileNotFoundError:
                # 未启用时无需处理
                pass
            except Exception as exc:
                print(f"[警告] 关闭开机自启动失败：{exc}")


def _post_worker_update(update_url: str, token: str, ip: str, port: int) -> None:
    """
    函数名：_post_worker_update
    功能作用：向 Cloudflare Worker 上报当前局域网地址。
    参数意义：
      - update_url: Worker /update 接口地址。
      - token: 鉴权令牌（可为空）。
      - ip: 当前局域网 IP。
      - port: 服务端口。
    返回值：无（失败会抛异常）。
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
        resp.read()


def _try_report_worker_update(ip: str, max_attempts: int, retry_interval_seconds: int, reason: str) -> bool:
    """
    函数名：_try_report_worker_update
    功能作用：按指定次数尝试上报 Worker，并输出对应的日志信息。
    参数意义：
      - ip: 当前局域网 IP。
      - max_attempts: 最大重试次数。
      - retry_interval_seconds: 每次失败后的等待秒数。
      - reason: 上报原因说明（用于日志提示）。
    返回值：True 表示上报成功，False 表示全部失败。
    """
    # 保障至少尝试 1 次
    if max_attempts <= 0:
        max_attempts = 1
    attempt = 1
    while attempt <= max_attempts:
        try:
            # 并发上报互斥，避免多个线程同时请求
            with WORKER_REPORT_LOCK:
                _post_worker_update(WORKER_UPDATE_URL, WORKER_TOKEN, ip, PORT)
            print(f"[信息] {reason}，已上报局域网地址到 Worker：{ip}:{PORT}")
            return True
        except urllib.error.HTTPError as exc:
            # Worker 返回 4xx/5xx
            body = exc.read().decode("utf-8", errors="replace")
            print(f"[警告] Worker 上报失败（第 {attempt}/{max_attempts} 次）：HTTP {exc.code} {body}")
        except http.client.RemoteDisconnected as exc:
            # 远端直接断开连接，未返回任何响应
            print(f"[警告] Worker 上报失败（第 {attempt}/{max_attempts} 次）：{exc}")
        except urllib.error.URLError as exc:
            # 网络连接失败等
            print(f"[警告] Worker 上报失败（第 {attempt}/{max_attempts} 次）：{exc}")
        # 失败后再决定是否等待并继续
        attempt += 1
        if attempt <= max_attempts:
            time.sleep(retry_interval_seconds)
    return False


def _manual_report_worker_update() -> None:
    """
    函数名：_manual_report_worker_update
    功能作用：手动触发 Worker 上报，用于托盘“重新上报”菜单。
    参数意义：无
    返回值：无
    """
    # 未配置更新地址时直接提示
    if not WORKER_UPDATE_URL:
        print("[警告] 未配置 Worker 上报地址，无法重新上报。")
        return
    # 获取当前局域网 IP
    ip = _get_lan_ip()
    if not ip:
        print("[警告] 未获取到局域网 IP，无法重新上报。")
        return
    # 执行一次上报（手动触发不使用重试配置）
    if _try_report_worker_update(ip, 1, 0, "手动触发重新上报"):
        global WORKER_LAST_REPORTED_IP
        WORKER_LAST_REPORTED_IP = ip


def _report_worker_update() -> None:
    """
    函数名：_report_worker_update
    功能作用：读取配置并尝试上报 Worker，失败时重试并提示用户选择。
    同时定时检测局域网 IP 变化，变化后自动重新上报。
    参数意义：无
    返回值：无
    """
    # 未配置更新地址时直接跳过
    if not WORKER_UPDATE_URL:
        return

    # 重试配置（来自 config.txt）
    max_attempts = WORKER_RETRY_TIMES
    retry_interval_seconds = WORKER_RETRY_INTERVAL_SECONDS
    # 局域网未就绪时的等待时间（秒）
    lan_wait_seconds = 5
    # 定时检测间隔（秒）
    check_interval_seconds = WORKER_IP_CHECK_INTERVAL_SECONDS

    # 尝试首次上报，失败则重试（获取 IP 不计入尝试次数）
    global WORKER_LAST_REPORTED_IP
    while True:
        # 获取当前局域网 IP
        ip = _get_lan_ip()
        if not ip:
            print(f"[警告] 未获取到局域网 IP（不计入上报次数），{lan_wait_seconds} 秒后重试。")
            time.sleep(lan_wait_seconds)
            continue

        # 使用统一的重试逻辑上报
        if _try_report_worker_update(ip, max_attempts, retry_interval_seconds, "启动上报"):
            WORKER_LAST_REPORTED_IP = ip
            break

        # 全部失败后提示用户选择
        action = _prompt_report_failure_action(timeout_seconds=WORKER_PROMPT_TIMEOUT_SECONDS)
        if action == "exit":
            # 用户选择退出，直接结束进程
            print("[信息] 已选择退出，请重新启动程序后再尝试上报。")
            os._exit(0)
        # 默认或选择继续时不影响主服务运行，进入定时检测
        print("[信息] 继续运行（上报失败）。")
        break

    # 定时检测局域网 IP 是否发生变化
    while True:
        time.sleep(check_interval_seconds)
        ip = _get_lan_ip()
        if not ip:
            print(f"[警告] 未获取到局域网 IP，{check_interval_seconds} 秒后重试。")
            continue
        # IP 未变化则跳过
        if ip == WORKER_LAST_REPORTED_IP:
            continue
        # IP 变化后尝试重新上报
        if _try_report_worker_update(ip, max_attempts, retry_interval_seconds, "检测到局域网 IP 变化"):
            WORKER_LAST_REPORTED_IP = ip


def _prompt_report_failure_action(timeout_seconds: int = 10) -> str:
    """
    函数名：_prompt_report_failure_action
    功能作用：上报失败后提示用户选择继续或退出，并在超时后默认继续。
    参数意义：
      - timeout_seconds: 等待输入的秒数，超时默认继续。
    返回值：
      - "continue" 或 "exit"。
    """
    # 构造提示语并读取用户选择
    prompt = "上报失败。输入 C 继续 / Q 退出，10 秒内无输入默认继续："
    choice = _read_choice_with_timeout(prompt, timeout_seconds)
    # 只识别首字符，其他输入按继续处理
    if choice in ("q", "Q", "2"):
        return "exit"
    # 默认行为：继续执行
    return "continue"


def _read_choice_with_timeout(prompt: str, timeout_seconds: int) -> str:
    """
    函数名：_read_choice_with_timeout
    功能作用：在限定时间内读取用户输入的首字符，超时返回空字符串。
    参数意义：
      - prompt: 提示文本。
      - timeout_seconds: 等待时间（秒）。
    返回值：用户输入的首字符（可能为空）。
    """
    # Windows 平台使用 msvcrt 非阻塞读取
    if os.name == "nt":
        import msvcrt

        # 打印提示语但不换行，便于输入体验
        print(prompt, end="", flush=True)
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            # 有按键输入就读取一个字符
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                # 回车不作为有效选择
                if ch in ("\r", "\n"):
                    return ""
                # 回显用户输入
                print(ch)
                return ch
            # 没有输入时短暂休眠，避免占用 CPU
            time.sleep(0.1)
        # 超时自动换行，保持输出整洁
        print()
        return ""

    # 其他平台使用阻塞 input + 线程超时
    return _timed_input(prompt, timeout_seconds) or ""


def _timed_input(prompt: str, timeout_seconds: int) -> str | None:
    """
    函数名：_timed_input
    功能作用：在后台线程中执行 input，并支持超时返回。
    参数意义：
      - prompt: 提示文本。
      - timeout_seconds: 等待时间（秒）。
    返回值：输入内容或 None（超时/异常）。
    """
    # 通过共享字典保存输入结果
    result = {"value": None}

    def _worker():
        try:
            # 在子线程中读取输入，避免主线程阻塞
            result["value"] = input(prompt)
        except Exception:
            # 任意异常视为无输入
            result["value"] = None

    # 启动子线程并等待指定时长
    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    thread.join(timeout_seconds)
    # 超时则返回 None
    return result["value"]


class EverythingSDK:
    """
    类名：EverythingSDK
    功能作用：封装 Everything SDK 的 DLL 调用，提供文件搜索能力。
    关键字段：
      - dll: 已加载的 Everything DLL 句柄。
      - _query: Query 函数指针（QueryW 优先）。
    """
    def __init__(self, dll_path: str):
        """
        函数名：__init__
        功能作用：加载 Everything DLL 并绑定所需函数签名。
        参数意义：
          - dll_path: Everything64.dll 的绝对路径。
        返回值：无
        """
        # 校验 DLL 文件是否存在
        if not os.path.isfile(dll_path):
            raise FileNotFoundError(f"找不到 DLL：{dll_path}")

        # 加载 DLL
        self.dll = ctypes.WinDLL(dll_path)

        # 绑定函数签名（确保 ctypes 调用参数正确）
        self.dll.Everything_Reset.argtypes = []
        self.dll.Everything_SetSearchW.argtypes = [wintypes.LPCWSTR]
        self.dll.Everything_SetRequestFlags.argtypes = [wintypes.DWORD]
        self.dll.Everything_SetSort.argtypes = [wintypes.DWORD]
        self.dll.Everything_SetMax.argtypes = [wintypes.DWORD]

        # QueryW：官方 Python 示例用的 Everything_QueryW(1) :contentReference[oaicite:9]{index=9}
        if hasattr(self.dll, "Everything_QueryW"):
            self._query = self.dll.Everything_QueryW
        else:
            # 兜底：部分环境可能只有 Everything_Query
            self._query = self.dll.Everything_Query
        self._query.argtypes = [wintypes.BOOL]
        self._query.restype = wintypes.BOOL  # 成功/失败 :contentReference[oaicite:10]{index=10}

        # 查询结果数量
        self.dll.Everything_GetNumResults.argtypes = []
        self.dll.Everything_GetNumResults.restype = wintypes.DWORD

        # 查询失败时读取错误码
        self.dll.Everything_GetLastError.argtypes = []
        self.dll.Everything_GetLastError.restype = wintypes.DWORD

        # 读取结果的完整路径（宽字符）
        self.dll.Everything_GetResultFullPathNameW.argtypes = [
            wintypes.DWORD,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        self.dll.Everything_GetResultFullPathNameW.restype = wintypes.DWORD

    def query_first_path(self, search: str) -> str | None:
        """
        函数名：query_first_path
        功能作用：执行 Everything 查询并返回第一条匹配的完整路径。
        参数意义：
          - search: Everything 搜索语法字符串。
        返回值：找到则返回路径，否则返回 None。
        """
        # SDK 内部是“全局搜索状态”，必须串行
        with EVERY_LOCK:
            # 初始化一次查询
            self.dll.Everything_Reset()  # 重置状态 :contentReference[oaicite:11]{index=11}
            self.dll.Everything_SetSearchW(search)
            self.dll.Everything_SetRequestFlags(EVERYTHING_REQUEST_FULL_PATH_AND_FILE_NAME)
            self.dll.Everything_SetSort(EVERYTHING_SORT_DATE_MODIFIED_DESCENDING)  # 最新修改的优先 :contentReference[oaicite:12]{index=12}
            self.dll.Everything_SetMax(1)

            # 执行查询并等待结果
            ok = self._query(True)  # 等待结果 :contentReference[oaicite:13]{index=13}
            if not ok:
                err = int(self.dll.Everything_GetLastError())
                msg = ERROR_TEXT.get(err, f"未知错误码：{err}")
                raise RuntimeError(f"Everything 查询失败：{msg}")

            # 结果数量为 0 时直接返回
            # 结果数量为 0 时直接返回空列表
            n = int(self.dll.Everything_GetNumResults())
            if n <= 0:
                return None

            # 读取第一条结果的完整路径
            # 遍历所有结果并筛选 ROOT_DIR 下的路径
            buf = ctypes.create_unicode_buffer(4096)
            self.dll.Everything_GetResultFullPathNameW(0, buf, 4096)
            path = buf.value

        # 额外安全校验：确保结果确实在 ROOT_DIR 下
        try:
            if os.path.commonpath([os.path.abspath(path), os.path.abspath(ROOT_DIR)]) != os.path.abspath(ROOT_DIR):
                return None
        except Exception:
            return None

        return path

    def query_paths(self, search: str, max_results: int | None = None) -> list[str]:
        """
        函数名：query_paths
        功能作用：执行 Everything 查询并返回多条匹配路径。
        参数意义：
          - search: Everything 搜索语法字符串。
          - max_results: 最大结果数；None 表示不限制。
        返回值：路径列表（可能为空）。
        """
        with EVERY_LOCK:
            # 初始化查询条件
            self.dll.Everything_Reset()
            self.dll.Everything_SetSearchW(search)
            self.dll.Everything_SetRequestFlags(EVERYTHING_REQUEST_FULL_PATH_AND_FILE_NAME)
            self.dll.Everything_SetSort(EVERYTHING_SORT_DATE_MODIFIED_DESCENDING)
            if max_results is not None:
                self.dll.Everything_SetMax(max_results)

            # 发起查询
            ok = self._query(True)
            if not ok:
                err = int(self.dll.Everything_GetLastError())
                msg = ERROR_TEXT.get(err, f"未知错误码：{err}")
                raise RuntimeError(f"Everything 查询失败：{msg}")

            n = int(self.dll.Everything_GetNumResults())
            if n <= 0:
                return []

            buf = ctypes.create_unicode_buffer(4096)
            paths = []
            root = os.path.abspath(ROOT_DIR)
            for i in range(n):
                self.dll.Everything_GetResultFullPathNameW(i, buf, 4096)
                path = buf.value
                try:
                    if os.path.commonpath([os.path.abspath(path), root]) != root:
                        continue
                except Exception:
                    continue
                paths.append(path)

        return paths


SDK = EverythingSDK(EVERYTHING_DLL)


def _build_query(no: str, ext: str) -> str:
    """
    函数名：_build_query
    功能作用：根据单号与扩展名拼接 Everything 精确查询语句。
    参数意义：
      - no: 单号字符串。
      - ext: 扩展名（不含点）。
    返回值：Everything 搜索语句。
    """
    # 搜索语法：
    # - path: 表示匹配完整路径+文件名（而不是仅文件名）:contentReference[oaicite:14]{index=14}
    # - file: 只匹配文件
    # - nocase: 忽略大小写（你的 SF/JT/YT 等前缀更稳）
    # - wfn: wholefilename 精确匹配整文件名 :contentReference[oaicite:15]{index=15}
    # 清洗输入，避免引号破坏语法
    safe_no = (no or "").strip().replace('"', "")
    return f'file: nocase: path: {_root_term()} wfn:{safe_no}.{ext}'


def _build_query_any(no: str) -> str:
    """
    函数名：_build_query_any
    功能作用：构造模糊匹配的 Everything 查询语句（用于候选列表）。
    参数意义：
      - no: 单号字符串。
    返回值：Everything 搜索语句。
    """
    # 清洗输入，避免引号破坏语法
    safe_no = (no or "").strip().replace('"', "")
    return f'file: nocase: path: {_root_term()} *{safe_no}.*'


def _parse_date_from_string(text: str) -> date | None:
    """
    函数名：_parse_date_from_string
    功能作用：从字符串中解析日期（支持带分隔符或紧凑格式）。
    参数意义：
      - text: 输入文本。
    返回值：成功则返回 date，否则返回 None。
    """
    if not text:
        return None
    # 先尝试带分隔符的日期格式
    match = DATE_RE_SEP.search(text)
    if not match:
        # 再尝试紧凑格式
        match = DATE_RE_COMPACT.search(text)
    if not match:
        return None
    try:
        # 构造日期对象
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _parse_datetime_from_line(line: str, date_hint: date | None) -> datetime | None:
    """
    函数名：_parse_datetime_from_line
    功能作用：从一行文本中解析日期时间，必要时用 date_hint 补全日期。
    参数意义：
      - line: 输入行文本。
      - date_hint: 备用日期（如来自文件夹名或日志文件名）。
    返回值：成功则返回 datetime，否则返回 None。
    """
    if not line:
        return None
    # 优先从文本解析日期，否则使用备用日期
    parsed_date = _parse_date_from_string(line) or date_hint
    if not parsed_date:
        return None
    # 解析时间部分
    match = TIME_RE.search(line)
    if match:
        try:
            hour = int(match.group(1))
            minute = int(match.group(2))
            second = int(match.group(3) or 0)
        except ValueError:
            return None
    else:
        # 未包含时间则默认 00:00:00
        hour = minute = second = 0
    try:
        # 组合得到完整 datetime
        return datetime(parsed_date.year, parsed_date.month, parsed_date.day, hour, minute, second)
    except ValueError:
        return None


def _read_text_lines(path: str) -> list[str]:
    """
    函数名：_read_text_lines
    功能作用：以多种编码读取文本文件并返回行列表。
    参数意义：
      - path: 文本文件路径。
    返回值：行列表；读取失败返回空列表。
    """
    # 依次尝试常见编码
    for enc in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "gbk", "gb2312"):
        try:
            with open(path, "r", encoding=enc) as handle:
                return handle.read().splitlines()
        except UnicodeDecodeError:
            # 编码不匹配时继续尝试
            continue
        except OSError:
            return []
    # 兜底：忽略错误读取
    try:
        with open(path, "r", errors="ignore") as handle:
            return handle.read().splitlines()
    except OSError:
        return []


def _find_log_file(dir_path: str) -> tuple[str | None, date | None]:
    """
    函数名：_find_log_file
    功能作用：在目录内寻找日志文本，并尽可能推断日期提示。
    参数意义：
      - dir_path: 目标文件夹路径。
    返回值：
      - (log_path, date_hint)：找不到时返回 (None, None)。
    """
    # 收集目录内的 .txt 文件
    try:
        names = [name for name in os.listdir(dir_path) if name.lower().endswith(".txt")]
    except OSError:
        return None, None
    if not names:
        return None, None

    # 优先使用与文件夹同名的日志文件
    folder_name = os.path.basename(dir_path)
    folder_date = _parse_date_from_string(folder_name)
    if folder_date:
        for name in names:
            if os.path.splitext(name)[0] == folder_name:
                return os.path.join(dir_path, name), folder_date

    # 再尝试从文件名中提取日期
    for name in names:
        name_date = _parse_date_from_string(name)
        if name_date:
            return os.path.join(dir_path, name), name_date

    # 最后兜底：返回第一个文本文件
    return os.path.join(dir_path, names[0]), folder_date


def _extract_tracking_from_line(line: str) -> str | None:
    """
    函数名：_extract_tracking_from_line
    功能作用：从一行文本中提取可能的单号（字母+数字或纯数字）。
    参数意义：
      - line: 输入行文本。
    返回值：提取到的单号字符串，未找到则返回 None。
    """
    if not line:
        return None
    # 优先匹配字母开头的单号（如 SF123456）
    match = re.search(r"[A-Za-z]{1,3}\d{6,}", line)
    if match:
        return match.group(0)
    # 否则尝试匹配纯数字单号
    numbers = re.findall(r"\d{6,}", line)
    if not numbers:
        return None
    return max(numbers, key=len)


def _candidate_tokens(name: str) -> set[str]:
    """
    函数名：_candidate_tokens
    功能作用：根据文件名构造可能的单号候选集合（用于日志匹配）。
    参数意义：
      - name: 文件名（不含扩展名）。
    返回值：候选单号集合（小写）。
    """
    tokens: set[str] = set()
    if not name:
        return tokens
    # 原始名称本身也作为候选
    base = name.strip()
    if base:
        tokens.add(base)
    # 去除前置索引后再加入候选
    stripped = LEADING_INDEX_RE.sub("", base).strip()
    if stripped:
        tokens.add(stripped)
    stripped = LEADING_INDEX_RE2.sub("", base).strip()
    if stripped:
        tokens.add(stripped)
    # 补充字母+数字与纯数字形式
    for token in re.findall(r"[A-Za-z]{1,3}\d{6,}", base):
        tokens.add(token)
    for token in re.findall(r"\d{6,}", base):
        tokens.add(token)
    return {token.lower() for token in tokens if token}


def _extract_token_and_index(name: str) -> tuple[str | None, int | None]:
    """
    函数名：_extract_token_and_index
    功能作用：从文件名中解析出单号与前置索引。
    参数意义：
      - name: 文件名（不含扩展名）。
    返回值：(单号, 索引)；单号/索引可能为 None。
    """
    if not name:
        return None, None
    base = name.strip()
    index = None
    # 解析形如 (1) 或 [1] 的前置索引
    match = LEADING_INDEX_RE.match(base) or LEADING_INDEX_RE2.match(base)
    if match:
        try:
            index = int(match.group(1))
        except ValueError:
            index = None
        # 去掉索引后再解析单号
        base = base[match.end():].strip()
    # 优先从去掉索引后的文本提取单号
    token = _extract_tracking_from_line(base)
    if token:
        return token.lower(), index
    # 兜底：从原始名称中提取单号
    token = _extract_tracking_from_line(name)
    if token:
        return token.lower(), index
    return None, index


def _parse_log_line(line: str, date_hint: date | None) -> tuple[str | None, datetime | None]:
    """
    函数名：_parse_log_line
    功能作用：解析一行日志，提取单号与时间。
    参数意义：
      - line: 日志行文本。
      - date_hint: 备用日期。
    返回值：(单号, 时间)；无法解析则返回 (None, None) 或 (单号, None)。
    """
    if not line:
        return None, None
    # 以逗号拆分，尝试识别“单号, 时间”格式
    parts = [part.strip() for part in re.split(r"[,，]", line) if part.strip()]
    if len(parts) >= 2:
        token = _extract_tracking_from_line(parts[0])
        dt = _parse_datetime_from_line(parts[1], date_hint)
        if not dt and len(parts) >= 3:
            dt = _parse_datetime_from_line(f"{parts[1]} {parts[2]}", date_hint)
        if dt:
            return token.lower() if token else None, dt
    # 兜底：整行解析时间和单号
    dt = _parse_datetime_from_line(line, date_hint)
    token = _extract_tracking_from_line(line)
    return (token.lower() if token else None, dt)


def _get_log_info(dir_path: str) -> dict:
    """
    函数名：_get_log_info
    功能作用：读取目录内日志并建立缓存索引，便于按单号查时间。
    参数意义：
      - dir_path: 目标文件夹路径。
    返回值：包含 entries 与 token_entries 的字典。
    """
    # 先查缓存，避免重复解析
    cached = DATE_LOG_CACHE.get(dir_path)
    if cached is not None:
        return cached
    with DATE_LOG_LOCK:
        # 加锁后再次检查缓存，避免并发重复计算
        cached = DATE_LOG_CACHE.get(dir_path)
        if cached is not None:
            return cached
        # 找到日志文件与日期提示
        log_path, date_hint = _find_log_file(dir_path)
        if not log_path:
            # 没有日志文件，返回空结构
            info = {"entries": [], "token_map": {}}
            DATE_LOG_CACHE[dir_path] = info
            return info
        # 读取日志内容
        lines = _read_text_lines(log_path)
        entries: list[tuple[str, float]] = []
        token_entries: dict[str, list[float]] = {}
        for line in lines:
            line = line.strip()
            if not line:
                continue
            # 解析单号与时间
            token, dt = _parse_log_line(line, date_hint)
            if not dt:
                continue
            ts = dt.timestamp()
            # 记录完整行（用于模糊匹配）
            entries.append((line.lower(), ts))
            if token:
                # 记录单号到时间列表的索引
                token_entries.setdefault(token, []).append(ts)
        info = {"entries": entries, "token_entries": token_entries}
        DATE_LOG_CACHE[dir_path] = info
        return info


def _lookup_log_time(
    log_info: dict,
    token: str | None,
    index: int | None,
    tokens: set[str],
) -> float | None:
    """
    函数名：_lookup_log_time
    功能作用：根据单号/索引/候选集合，在日志索引中寻找最合适的时间戳。
    参数意义：
      - log_info: _get_log_info 返回的索引数据。
      - token: 解析出的主单号（可为空）。
      - index: 文件名前置索引（可为空）。
      - tokens: 候选单号集合。
    返回值：时间戳（秒）或 None。
    """
    # 优先使用精确单号匹配
    token_entries = log_info.get("token_entries", {})
    if token:
        times = token_entries.get(token)
        if times:
            # 有索引时取对应位置，否则取第一条
            if index is None:
                return times[0]
            if 0 <= index < len(times):
                return times[index]
            return times[-1]

    # 次优：使用候选单号集合匹配取最新时间
    best = None
    if tokens:
        for token_key in tokens:
            times = token_entries.get(token_key)
            if times:
                ts = times[-1]
                if best is None or ts > best:
                    best = ts
        if best is not None:
            return best

    # 最后：对完整日志行做包含匹配
    entries = log_info.get("entries", [])
    for line, ts in entries:
        for token_key in tokens:
            if token_key in line:
                if best is None or ts > best:
                    best = ts
    return best


def find_slip_and_face(no: str) -> tuple[str | None, str | None]:
    """
    函数名：find_slip_and_face
    功能作用：根据单号查找底单与人脸图片的文件路径。
    参数意义：
      - no: 单号字符串。
    返回值：(底单路径, 人脸路径)；未找到则返回 None。
    """
    no = (no or "").strip()
    if not no or len(no) < MIN_NO_LEN:
        return None, None

    # 底单：你说是 jpeg，但保险起见同时兼容 jpg/jpe
    slip = None
    for ext in SLIP_EXTS:
        # 逐个扩展名尝试查询第一条匹配
        slip = SDK.query_first_path(_build_query(no, ext))
        if slip:
            break

    # 人脸：png
    face = None
    for ext in FACE_EXTS:
        # 逐个扩展名尝试查询第一条匹配
        face = SDK.query_first_path(_build_query(no, ext))
        if face:
            break

    return slip, face


def find_matches(no: str) -> list[dict]:
    """
    函数名：find_matches
    功能作用：查找单号对应的候选文件，并按时间排序。
    参数意义：
      - no: 单号字符串。
    返回值：候选列表，每个元素包含 name/dir/slip/face/mtime/slip_path/face_path。
    """
    no = (no or "").strip()
    if not no or len(no) < MIN_NO_LEN:
        return []

    # 获取所有可能匹配的路径
    paths = SDK.query_paths(_build_query_any(no))
    token = no.lower()
    items = {}
    ordered = []
    log_cache: dict[str, dict] = {}
    for path in paths:
        # 解析文件名与扩展名
        base = os.path.basename(path)
        name, ext = os.path.splitext(base)
        ext = ext.lower().lstrip(".")
        # 过滤不需要的扩展名
        if ext not in ALLOWED_EXTS:
            continue
        # 只保留以单号结尾的文件名
        if not name.lower().endswith(token):
            continue
        # 读取目录日志缓存（每个目录只解析一次）
        dir_path = os.path.dirname(path)
        log_info = log_cache.get(dir_path)
        if log_info is None:
            log_info = _get_log_info(dir_path)
            log_cache[dir_path] = log_info
        # 解析单号与索引，用于日志时间匹配
        name_token, name_index = _extract_token_and_index(name)
        log_ts = _lookup_log_time(log_info, name_token, name_index, _candidate_tokens(name))
        if log_ts is None:
            # 若日志找不到时间，则使用文件修改时间
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                mtime = None
        else:
            mtime = log_ts
        # 使用“路径+文件名（无扩展名）”作为唯一键，避免同名跨目录被合并
        path_key = os.path.normcase(os.path.abspath(os.path.join(dir_path, name)))
        item = items.get(path_key)
        if not item:
            # 同名文件合并为一个候选项
            try:
                rel_dir = os.path.relpath(dir_path, ROOT_DIR)
            except ValueError:
                rel_dir = dir_path
            if rel_dir in (".", ""):
                rel_dir = os.path.basename(dir_path) or dir_path
            item = {
                "name": name,
                "dir": rel_dir,
                "slip": False,
                "face": False,
                "mtime": mtime,
                "slip_path": "",
                "face_path": "",
            }
            items[path_key] = item
            ordered.append(item)
        # 更新更晚的时间戳
        if mtime is not None and (item.get("mtime") is None or mtime > item["mtime"]):
            item["mtime"] = mtime
        # 标记底单/人脸是否存在
        if ext in SLIP_EXTS:
            item["slip"] = True
            item["slip_path"] = path
        elif ext in FACE_EXTS:
            item["face"] = True
            item["face_path"] = path

    # 将无时间的放在最后，按时间倒序
    ordered.sort(key=lambda item: (item.get("mtime") is None, -(item.get("mtime") or 0)))
    return ordered


# ====== 内置前端页面（避免依赖单独的静态文件）======
HTML_PAGE = r"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>单号照片查询</title>
  <style>
    body{font-family:system-ui, -apple-system, Segoe UI, Roboto, Arial; margin:14px; }
    .row{display:flex; gap:10px; flex-wrap:wrap;}
    input{font-size:18px; padding:10px; width:min(520px, 100%);}
    button{font-size:16px; padding:10px 14px;}
    .card{border:1px solid #ddd; border-radius:10px; padding:10px; margin-top:12px;}
    img{max-width:100%; border-radius:10px; border:1px solid #eee;}
    .muted{color:#666; font-size:13px;}
    .ok{color:#0a7;}
    .bad{color:#c00;}
    video{width:min(520px, 100%); border-radius:10px; border:1px solid #ddd;}
    .list-item{display:flex; align-items:center; justify-content:space-between; gap:10px; padding:8px 10px; border:1px solid #eee; border-radius:8px; margin-top:8px; cursor:pointer;}
    .list-item:hover{background:#f7f7f7;}
    .item-name{font-size:14px; word-break:break-all;}
    .item-meta{display:flex; flex-direction:column; align-items:flex-end; gap:4px;}
    .item-time{font-size:12px; color:#666;}
    .badge{display:inline-block; font-size:12px; color:#555; border:1px solid #ddd; border-radius:999px; padding:2px 6px; margin-left:6px;}
    #listBody{max-height:55vh; overflow-y:auto; padding-right:4px;}
  </style>
</head>
<body>
  <h2>单号照片查询</h2>
  <div class="muted">输入单号回车即可。若浏览器支持，可用相机扫码。</div>

  <div class="row" style="margin-top:10px;">
    <input id="no" placeholder="输入/粘贴单号（如 SFxxxx / JTxxxx）" autocomplete="off"/>
    <button onclick="go()">查询</button>
    <button id="scanBtn" onclick="toggleScan()" style="display:none;">扫码</button>
  </div>

  <div id="status" class="muted" style="margin-top:8px;"></div>

  <div id="scanner" class="card" style="display:none;">
    <div class="muted">把条码/面单对准镜头，识别后会自动查询。</div>
    <video id="video" autoplay playsinline></video>
    <div class="row" style="margin-top:8px;">
      <button onclick="stopScan()">停止扫码</button>
    </div>
  </div>

  <div id="list" class="card" style="display:none;">
    <div class="muted">按时间排序，点击条目查看</div>
    <div id="listBody"></div>
  </div>

  <div id="result" class="card" style="display:none;">
    <div id="rtitle"></div>
    <div style="margin-top:10px;">
      <div class="muted">底单</div>
      <img id="slip" />
      <div class="muted" style="margin-top:10px;">人脸</div>
      <img id="face" />
    </div>
  </div>

<script>
const noEl = document.getElementById('no');
const statusEl = document.getElementById('status');
const resultEl = document.getElementById('result');
const rtitle = document.getElementById('rtitle');
const slipImg = document.getElementById('slip');
const faceImg = document.getElementById('face');
const listEl = document.getElementById('list');
const listBody = document.getElementById('listBody');

// 函数名：setStatus
// 功能作用：更新页面状态提示文案与样式。
// 参数意义：
//   - text: 要显示的提示文本。
//   - cls: 要应用的 CSS 类名（默认 muted）。
function setStatus(text, cls="muted"){
  statusEl.className = cls;
  statusEl.textContent = text;
}

// 函数名：renderList
// 功能作用：渲染候选列表，并绑定点击事件。
// 参数意义：
//   - items: 后端返回的候选数组。
function renderList(items){
  listBody.innerHTML = "";
  if(!items || !items.length){
    listEl.style.display="none";
    return;
  }
  listEl.style.display="block";
  items.forEach(item => {
    const row = document.createElement('div');
    row.className = "list-item";
    const badges = [];
    if(item.slip) badges.push('<span class="badge">底单</span>');
    if(item.face) badges.push('<span class="badge">人脸</span>');
    const timeText = item.mtime ? new Date(item.mtime * 1000).toLocaleString() : "";
    const dirText = item.dir ? `目录：${escapeHtml(item.dir)}` : "";
    row.innerHTML = `<div class="item-name"><div>${escapeHtml(item.name)}</div>${dirText ? `<div class="muted">${dirText}</div>` : ""}</div><div class="item-meta"><div class="item-time">${escapeHtml(timeText)}</div><div>${badges.join("")}</div></div>`;
    row.addEventListener('click', () => showItem(item));
    listBody.appendChild(row);
  });
}

// 函数名：showItem
// 功能作用：展示单个候选项对应的图片（底单/人脸）。
// 参数意义：
//   - item: 候选对象（含 name/dir/slip/face/mtime/slip_path/face_path）。
function showItem(item){
  resultEl.style.display="block";
  rtitle.innerHTML = `<b>单号：</b>${escapeHtml(item.name)}`;
  const slipPath = item.slip_path || "";
  const facePath = item.face_path || "";
  slipImg.src = (item.slip && slipPath)
    ? `/img/slip/${encodeURIComponent(item.name)}?path=${encodeURIComponent(slipPath)}&t=${Date.now()}`
    : "";
  faceImg.src = (item.face && facePath)
    ? `/img/face/${encodeURIComponent(item.name)}?path=${encodeURIComponent(facePath)}&t=${Date.now()}`
    : "";
  if(!item.slip) slipImg.alt = "未找到底单照片";
  else slipImg.alt = "";
  if(!item.face) faceImg.alt = "未找到人脸照片";
  else faceImg.alt = "";
}

// 函数名：go
// 功能作用：发起查询请求，并根据返回结果更新页面。
// 参数意义：无
function go(){
  const no = (noEl.value || "").trim();
  if(no && no.length < 4){ setStatus("单号至少输入4位", "bad"); return; }
  if(!no){ setStatus("请输入单号", "bad"); return; }
  listEl.style.display="none";
  resultEl.style.display="none";
  setStatus("查询中…");
  fetch(`/api/search?no=${encodeURIComponent(no)}`)
    .then(r => r.json())
    .then(data => {
      if(!data.ok){
        listEl.style.display="none";
        resultEl.style.display="none";
        setStatus(data.msg || "未找到", "bad");
        return;
      }
      const items = data.matches || [];
      renderList(items);
      if(items.length === 1){
        showItem(items[0]);
        setStatus("找到1个结果", "ok");
      }else{
        resultEl.style.display="none";
        setStatus(`找到${items.length}个结果，请选择`, "ok");
      }
    })
    .catch(e => setStatus("查询失败：" + e, "bad"));
}


// 监听回车键触发查询
noEl.addEventListener('keydown', (e)=>{ if(e.key==='Enter') go(); });

// 函数名：escapeHtml
// 功能作用：对用户输入/显示内容进行 HTML 转义，避免注入。
// 参数意义：
//   - s: 原始字符串。
function escapeHtml(s){
  return s.replace(/[&<>"']/g, m=>({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[m]));
}

// ====== 扫码（BarcodeDetector，Chrome/部分安卓支持）======
let stream = null;
let scanning = false;
let detector = null;
const scanBtn = document.getElementById('scanBtn');
const scannerBox = document.getElementById('scanner');
const video = document.getElementById('video');

// 函数名：supportScan
// 功能作用：判断浏览器是否支持 BarcodeDetector 与摄像头 API。
// 参数意义：无
// 返回值：true 表示可用。
function supportScan(){
  return ('BarcodeDetector' in window) && navigator.mediaDevices && navigator.mediaDevices.getUserMedia;
}
if(supportScan()){
  scanBtn.style.display = "inline-block";
  detector = new BarcodeDetector({formats: ['code_128','ean_13','ean_8','qr_code','itf','code_39','codabar','upc_a','upc_e']});
}

// 函数名：toggleScan
// 功能作用：切换扫码状态（开始/停止）。
// 参数意义：无
async function toggleScan(){
  if(scanning) stopScan();
  else startScan();
}
// 函数名：startScan
// 功能作用：打开摄像头并开始扫码循环。
// 参数意义：无
async function startScan(){
  try{
    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio:false });
    video.srcObject = stream;
    scannerBox.style.display = "block";
    scanning = true;
    setStatus("扫码中…对准条码/二维码", "muted");
    scanLoop();
  }catch(e){
    setStatus("无法打开相机：" + e, "bad");
  }
}
// 函数名：stopScan
// 功能作用：停止扫码并释放摄像头资源。
// 参数意义：无
function stopScan(){
  scanning = false;
  scannerBox.style.display = "none";
  if(stream){
    stream.getTracks().forEach(t=>t.stop());
    stream = null;
  }
  setStatus("已停止扫码", "muted");
}
// 函数名：scanLoop
// 功能作用：循环识别条码，成功后自动查询。
// 参数意义：无
async function scanLoop(){
  if(!scanning) return;
  try{
    const barcodes = await detector.detect(video);
    if(barcodes && barcodes.length){
      const raw = (barcodes[0].rawValue || "").trim();
      if(raw){
        noEl.value = raw;
        stopScan();
        go();
        return;
      }
    }
  }catch(e){}
  requestAnimationFrame(scanLoop);
}
</script>
</body>
</html>
"""


@app.route("/")
def home():
    """
    函数名：home
    功能作用：返回内置 HTML 页面。
    参数意义：无
    返回值：HTML 字符串响应。
    """
    return HTML_PAGE


@app.route("/api/search")
def api_search():
    """
    函数名：api_search
    功能作用：根据单号返回候选列表的 JSON 接口。
    参数意义：无（从 query string 读取 no）。
    返回值：JSON 字典。
    """
    # 获取并清洗单号参数
    no = (request.args.get("no") or "").strip()
    if no and len(no) < MIN_NO_LEN:
        return {"ok": False, "msg": "单号至少输入4位"}
    if not no:
        return {"ok": False, "msg": "缺少单号参数 no"}

    try:
        # 执行候选搜索
        matches = find_matches(no)
    except Exception as e:
        # Everything 查询异常时返回错误信息
        return {"ok": False, "msg": f"Everything 查询失败：{e}"}

    if not matches:
        # 未找到任何结果
        return {"ok": False, "msg": "未找到该单号对应的照片（请确认 Everything 能搜到该文件名）"}

    # 返回候选列表
    return {"ok": True, "matches": matches, "count": len(matches)}


@app.route("/img/<kind>/<no>")
def get_img(kind: str, no: str):
    """
    函数名：get_img
    功能作用：返回指定类型（底单/人脸）的图片文件。
    参数意义：
      - kind: "slip" 或 "face"。
      - no: 单号字符串。
    返回值：图片文件响应或错误状态码。
    """
    # 校验图片类型
    if kind not in ("slip", "face"):
        abort(404)
    # 清洗单号参数
    no = (no or "").strip()
    if len(no) < MIN_NO_LEN:
        abort(400)

    # 优先使用前端传入的具体路径（用于同名跨目录的场景）
    path_param = (request.args.get("path") or "").strip()
    if path_param:
        # 统一路径格式，避免大小写/相对路径导致校验失效
        root_abs = os.path.normcase(os.path.abspath(ROOT_DIR))
        path_abs = os.path.normcase(os.path.abspath(path_param))
        # 路径必须在 ROOT_DIR 下，防止越权访问其他文件
        if not (path_abs == root_abs or path_abs.startswith(root_abs + os.sep)):
            abort(403)
        # 按类型校验扩展名是否匹配
        ext = os.path.splitext(path_abs)[1].lower().lstrip(".")
        if kind == "slip" and ext not in SLIP_EXTS:
            abort(404)
        if kind == "face" and ext not in FACE_EXTS:
            abort(404)
        path = path_abs
    else:
        try:
            # 查询底单与人脸路径（兼容旧请求）
            slip, face = find_slip_and_face(no)
        except Exception:
            abort(500)
        # 按类型选择对应图片路径
        path = slip if kind == "slip" else face
    if not path or not os.path.isfile(path):
        abort(404)

    # 返回图片文件，支持条件缓存
    return send_file(path, conditional=True)


def main():
    """
    函数名：main
    功能作用：打印启动信息并启动 Flask 服务。
    参数意义：无
    返回值：无
    """
    # 更新模式：仅执行替换并退出
    if _run_update_mode():
        return
    # 输出启动信息，便于排查配置
    print(f"[信息] SearchPhoto 版本：{APP_VERSION}")
    # 根据配置同步开机自启动设置
    _apply_autostart_setting(AUTO_START)
    # 自动更新检查（如触发更新会直接退出）
    if _check_and_apply_update():
        return
    print("[信息] Everything DLL 路径：", EVERYTHING_DLL)
    print("[信息] 照片根目录：", ROOT_DIR)
    print(f"[信息] 服务启动于 0.0.0.0:{PORT}")
    # 启动托盘功能与最小化监控
    _start_tray_support()
    # 后台上报局域网地址，不阻塞主线程
    threading.Thread(target=_report_worker_update, daemon=True).start()
    # 启动 Web 服务
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
