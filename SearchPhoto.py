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
import socket
import urllib.error
import urllib.request
import sys
from datetime import date, datetime, timezone
from ctypes import wintypes
from flask import Flask, request, Response, abort, send_file

DATE_RE_SEP = re.compile(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})")
DATE_RE_COMPACT = re.compile(r"(\d{4})(\d{2})(\d{2})")
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
LEADING_INDEX_RE = re.compile(r"^\((\d+)\)")
LEADING_INDEX_RE2 = re.compile(r"^\[(\d+)\]")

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


def _parse_exts(value: str) -> set[str]:
    parts = re.split(r"[,\s]+", value or "")
    return {part.strip().lower() for part in parts if part.strip()}


def _load_config(path: str) -> dict:
    parser = configparser.ConfigParser(interpolation=None)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"配置文件不存在：{path}")
    parser.read(path, encoding="utf-8")
    if "config" not in parser:
        raise ValueError("配置文件缺少 [config] 段")

    cfg = parser["config"]

    def required(key: str) -> str:
        value = _strip_quotes(cfg.get(key, "")).strip()
        if not value:
            raise ValueError(f"配置项 {key} 不能为空")
        return value

    root_dir = required("ROOT_DIR")
    everything_dll = required("EVERYTHING_DLL")
    port = cfg.getint("PORT", fallback=8080)
    min_no_len = cfg.getint("MIN_NO_LEN", fallback=4)
    slip_exts = _parse_exts(_strip_quotes(cfg.get("SLIP_EXTS", "jpeg,jpg,jpe")))
    face_exts = _parse_exts(_strip_quotes(cfg.get("FACE_EXTS", "png")))
    if not slip_exts:
        raise ValueError("配置项 SLIP_EXTS 不能为空")
    if not face_exts:
        raise ValueError("配置项 FACE_EXTS 不能为空")
    basic_auth_user = _strip_quotes(cfg.get("BASIC_AUTH_USER", ""))
    basic_auth_pass = _strip_quotes(cfg.get("BASIC_AUTH_PASS", ""))
    worker_update_url = _strip_quotes(cfg.get("WORKER_UPDATE_URL", "")).strip()
    worker_token = _strip_quotes(cfg.get("WORKER_TOKEN", "")).strip()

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
    }


_CONFIG = _load_config(CONFIG_PATH)
ROOT_DIR = _CONFIG["ROOT_DIR"]
EVERYTHING_DLL = _CONFIG["EVERYTHING_DLL"]
PORT = _CONFIG["PORT"]
MIN_NO_LEN = _CONFIG["MIN_NO_LEN"]
SLIP_EXTS = _CONFIG["SLIP_EXTS"]
FACE_EXTS = _CONFIG["FACE_EXTS"]
BASIC_AUTH_USER = _CONFIG["BASIC_AUTH_USER"]
BASIC_AUTH_PASS = _CONFIG["BASIC_AUTH_PASS"]
WORKER_UPDATE_URL = _CONFIG["WORKER_UPDATE_URL"]
WORKER_TOKEN = _CONFIG["WORKER_TOKEN"]

ALLOWED_EXTS = SLIP_EXTS | FACE_EXTS
DATE_LOG_CACHE = {}
DATE_LOG_LOCK = threading.Lock()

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
    if not BASIC_AUTH_USER:
        return True
    auth = req.authorization
    return bool(auth and auth.username == BASIC_AUTH_USER and auth.password == BASIC_AUTH_PASS)


@app.before_request
def require_basic_auth():
    if not _is_auth_ok(request):
        return Response("Auth required", 401, {"WWW-Authenticate": 'Basic realm="photo-lookup"'})


def _root_term() -> str:
    # Everything 搜索里包含路径可限制结果在该文件夹中；有空格时需要引号 :contentReference[oaicite:8]{index=8}
    root = os.path.abspath(ROOT_DIR)
    if not root.endswith("\\"):
        root += "\\"
    return f'"{root}"'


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


def _post_worker_update(update_url: str, token: str, ip: str, port: int) -> None:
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
        resp.read()


def _report_worker_update() -> None:
    if not WORKER_UPDATE_URL:
        return
    ip = _get_lan_ip()
    if not ip:
        print("[警告] 未获取到局域网 IP，跳过上报。")
        return
    try:
        _post_worker_update(WORKER_UPDATE_URL, WORKER_TOKEN, ip, PORT)
        print(f"[信息] 已上报局域网地址到 Worker：{ip}:{PORT}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"[警告] Worker 上报失败：HTTP {exc.code} {body}")
    except urllib.error.URLError as exc:
        print(f"[警告] Worker 上报失败：{exc}")


class EverythingSDK:
    def __init__(self, dll_path: str):
        if not os.path.isfile(dll_path):
            raise FileNotFoundError(f"找不到 DLL：{dll_path}")

        self.dll = ctypes.WinDLL(dll_path)

        # 绑定函数签名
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

        self.dll.Everything_GetNumResults.argtypes = []
        self.dll.Everything_GetNumResults.restype = wintypes.DWORD

        self.dll.Everything_GetLastError.argtypes = []
        self.dll.Everything_GetLastError.restype = wintypes.DWORD

        self.dll.Everything_GetResultFullPathNameW.argtypes = [
            wintypes.DWORD,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        self.dll.Everything_GetResultFullPathNameW.restype = wintypes.DWORD

    def query_first_path(self, search: str) -> str | None:
        # SDK 内部是“全局搜索状态”，必须串行
        with EVERY_LOCK:
            self.dll.Everything_Reset()  # 重置状态 :contentReference[oaicite:11]{index=11}
            self.dll.Everything_SetSearchW(search)
            self.dll.Everything_SetRequestFlags(EVERYTHING_REQUEST_FULL_PATH_AND_FILE_NAME)
            self.dll.Everything_SetSort(EVERYTHING_SORT_DATE_MODIFIED_DESCENDING)  # 最新修改的优先 :contentReference[oaicite:12]{index=12}
            self.dll.Everything_SetMax(1)

            ok = self._query(True)  # 等待结果 :contentReference[oaicite:13]{index=13}
            if not ok:
                err = int(self.dll.Everything_GetLastError())
                msg = ERROR_TEXT.get(err, f"未知错误码：{err}")
                raise RuntimeError(f"Everything 查询失败：{msg}")

            n = int(self.dll.Everything_GetNumResults())
            if n <= 0:
                return None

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
        with EVERY_LOCK:
            self.dll.Everything_Reset()
            self.dll.Everything_SetSearchW(search)
            self.dll.Everything_SetRequestFlags(EVERYTHING_REQUEST_FULL_PATH_AND_FILE_NAME)
            self.dll.Everything_SetSort(EVERYTHING_SORT_DATE_MODIFIED_DESCENDING)
            if max_results is not None:
                self.dll.Everything_SetMax(max_results)

            ok = self._query(True)
            if not ok:
                err = int(self.dll.Everything_GetLastError())
                msg = ERROR_TEXT.get(err, f"æœªçŸ¥é”™è¯¯ç ï¼š{err}")
                raise RuntimeError(f"Everything æŸ¥è¯¢å¤±è´¥ï¼š{msg}")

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
    # 搜索语法：
    # - path: 表示匹配完整路径+文件名（而不是仅文件名）:contentReference[oaicite:14]{index=14}
    # - file: 只匹配文件
    # - nocase: 忽略大小写（你的 SF/JT/YT 等前缀更稳）
    # - wfn: wholefilename 精确匹配整文件名 :contentReference[oaicite:15]{index=15}
    safe_no = (no or "").strip().replace('"', "")
    return f'file: nocase: path: {_root_term()} wfn:{safe_no}.{ext}'


def _build_query_any(no: str) -> str:
    safe_no = (no or "").strip().replace('"', "")
    return f'file: nocase: path: {_root_term()} *{safe_no}.*'


def _parse_date_from_string(text: str) -> date | None:
    if not text:
        return None
    match = DATE_RE_SEP.search(text)
    if not match:
        match = DATE_RE_COMPACT.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _parse_datetime_from_line(line: str, date_hint: date | None) -> datetime | None:
    if not line:
        return None
    parsed_date = _parse_date_from_string(line) or date_hint
    if not parsed_date:
        return None
    match = TIME_RE.search(line)
    if match:
        try:
            hour = int(match.group(1))
            minute = int(match.group(2))
            second = int(match.group(3) or 0)
        except ValueError:
            return None
    else:
        hour = minute = second = 0
    try:
        return datetime(parsed_date.year, parsed_date.month, parsed_date.day, hour, minute, second)
    except ValueError:
        return None


def _read_text_lines(path: str) -> list[str]:
    for enc in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "gbk", "gb2312"):
        try:
            with open(path, "r", encoding=enc) as handle:
                return handle.read().splitlines()
        except UnicodeDecodeError:
            continue
        except OSError:
            return []
    try:
        with open(path, "r", errors="ignore") as handle:
            return handle.read().splitlines()
    except OSError:
        return []


def _find_log_file(dir_path: str) -> tuple[str | None, date | None]:
    try:
        names = [name for name in os.listdir(dir_path) if name.lower().endswith(".txt")]
    except OSError:
        return None, None
    if not names:
        return None, None

    folder_name = os.path.basename(dir_path)
    folder_date = _parse_date_from_string(folder_name)
    if folder_date:
        for name in names:
            if os.path.splitext(name)[0] == folder_name:
                return os.path.join(dir_path, name), folder_date

    for name in names:
        name_date = _parse_date_from_string(name)
        if name_date:
            return os.path.join(dir_path, name), name_date

    return os.path.join(dir_path, names[0]), folder_date


def _extract_tracking_from_line(line: str) -> str | None:
    if not line:
        return None
    match = re.search(r"[A-Za-z]{1,3}\d{6,}", line)
    if match:
        return match.group(0)
    numbers = re.findall(r"\d{6,}", line)
    if not numbers:
        return None
    return max(numbers, key=len)


def _candidate_tokens(name: str) -> set[str]:
    tokens: set[str] = set()
    if not name:
        return tokens
    base = name.strip()
    if base:
        tokens.add(base)
    stripped = LEADING_INDEX_RE.sub("", base).strip()
    if stripped:
        tokens.add(stripped)
    stripped = LEADING_INDEX_RE2.sub("", base).strip()
    if stripped:
        tokens.add(stripped)
    for token in re.findall(r"[A-Za-z]{1,3}\d{6,}", base):
        tokens.add(token)
    for token in re.findall(r"\d{6,}", base):
        tokens.add(token)
    return {token.lower() for token in tokens if token}


def _extract_token_and_index(name: str) -> tuple[str | None, int | None]:
    if not name:
        return None, None
    base = name.strip()
    index = None
    match = LEADING_INDEX_RE.match(base) or LEADING_INDEX_RE2.match(base)
    if match:
        try:
            index = int(match.group(1))
        except ValueError:
            index = None
        base = base[match.end():].strip()
    token = _extract_tracking_from_line(base)
    if token:
        return token.lower(), index
    token = _extract_tracking_from_line(name)
    if token:
        return token.lower(), index
    return None, index


def _parse_log_line(line: str, date_hint: date | None) -> tuple[str | None, datetime | None]:
    if not line:
        return None, None
    parts = [part.strip() for part in re.split(r"[,，]", line) if part.strip()]
    if len(parts) >= 2:
        token = _extract_tracking_from_line(parts[0])
        dt = _parse_datetime_from_line(parts[1], date_hint)
        if not dt and len(parts) >= 3:
            dt = _parse_datetime_from_line(f"{parts[1]} {parts[2]}", date_hint)
        if dt:
            return token.lower() if token else None, dt
    dt = _parse_datetime_from_line(line, date_hint)
    token = _extract_tracking_from_line(line)
    return (token.lower() if token else None, dt)


def _get_log_info(dir_path: str) -> dict:
    cached = DATE_LOG_CACHE.get(dir_path)
    if cached is not None:
        return cached
    with DATE_LOG_LOCK:
        cached = DATE_LOG_CACHE.get(dir_path)
        if cached is not None:
            return cached
        log_path, date_hint = _find_log_file(dir_path)
        if not log_path:
            info = {"entries": [], "token_map": {}}
            DATE_LOG_CACHE[dir_path] = info
            return info
        lines = _read_text_lines(log_path)
        entries: list[tuple[str, float]] = []
        token_entries: dict[str, list[float]] = {}
        for line in lines:
            line = line.strip()
            if not line:
                continue
            token, dt = _parse_log_line(line, date_hint)
            if not dt:
                continue
            ts = dt.timestamp()
            entries.append((line.lower(), ts))
            if token:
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
    token_entries = log_info.get("token_entries", {})
    if token:
        times = token_entries.get(token)
        if times:
            if index is None:
                return times[0]
            if 0 <= index < len(times):
                return times[index]
            return times[-1]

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

    entries = log_info.get("entries", [])
    for line, ts in entries:
        for token_key in tokens:
            if token_key in line:
                if best is None or ts > best:
                    best = ts
    return best


def find_slip_and_face(no: str) -> tuple[str | None, str | None]:
    no = (no or "").strip()
    if not no or len(no) < MIN_NO_LEN:
        return None, None

    # 底单：你说是 jpeg，但保险起见同时兼容 jpg/jpe
    slip = None
    for ext in SLIP_EXTS:
        slip = SDK.query_first_path(_build_query(no, ext))
        if slip:
            break

    # 人脸：png
    face = None
    for ext in FACE_EXTS:
        face = SDK.query_first_path(_build_query(no, ext))
        if face:
            break

    return slip, face


def find_matches(no: str) -> list[dict]:
    no = (no or "").strip()
    if not no or len(no) < MIN_NO_LEN:
        return []

    paths = SDK.query_paths(_build_query_any(no))
    token = no.lower()
    items = {}
    ordered = []
    log_cache: dict[str, dict] = {}
    for path in paths:
        base = os.path.basename(path)
        name, ext = os.path.splitext(base)
        ext = ext.lower().lstrip(".")
        if ext not in ALLOWED_EXTS:
            continue
        if not name.lower().endswith(token):
            continue
        dir_path = os.path.dirname(path)
        log_info = log_cache.get(dir_path)
        if log_info is None:
            log_info = _get_log_info(dir_path)
            log_cache[dir_path] = log_info
        name_token, name_index = _extract_token_and_index(name)
        log_ts = _lookup_log_time(log_info, name_token, name_index, _candidate_tokens(name))
        if log_ts is None:
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                mtime = None
        else:
            mtime = log_ts
        item = items.get(name)
        if not item:
            item = {"name": name, "slip": False, "face": False, "mtime": mtime}
            items[name] = item
            ordered.append(item)
        if mtime is not None and (item.get("mtime") is None or mtime > item["mtime"]):
            item["mtime"] = mtime
        if ext in SLIP_EXTS:
            item["slip"] = True
        elif ext in FACE_EXTS:
            item["face"] = True

    ordered.sort(key=lambda item: (item.get("mtime") is None, -(item.get("mtime") or 0)))
    return ordered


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

function setStatus(text, cls="muted"){
  statusEl.className = cls;
  statusEl.textContent = text;
}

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
    row.innerHTML = `<div class="item-name">${escapeHtml(item.name)}</div><div class="item-meta"><div class="item-time">${escapeHtml(timeText)}</div><div>${badges.join("")}</div></div>`;
    row.addEventListener('click', () => showItem(item));
    listBody.appendChild(row);
  });
}

function showItem(item){
  resultEl.style.display="block";
  rtitle.innerHTML = `<b>单号：</b>${escapeHtml(item.name)}`;
  slipImg.src = item.slip ? `/img/slip/${encodeURIComponent(item.name)}?t=${Date.now()}` : "";
  faceImg.src = item.face ? `/img/face/${encodeURIComponent(item.name)}?t=${Date.now()}` : "";
  if(!item.slip) slipImg.alt = "未找到底单照片";
  else slipImg.alt = "";
  if(!item.face) faceImg.alt = "未找到人脸照片";
  else faceImg.alt = "";
}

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


noEl.addEventListener('keydown', (e)=>{ if(e.key==='Enter') go(); });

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

function supportScan(){
  return ('BarcodeDetector' in window) && navigator.mediaDevices && navigator.mediaDevices.getUserMedia;
}
if(supportScan()){
  scanBtn.style.display = "inline-block";
  detector = new BarcodeDetector({formats: ['code_128','ean_13','ean_8','qr_code','itf','code_39','codabar','upc_a','upc_e']});
}

async function toggleScan(){
  if(scanning) stopScan();
  else startScan();
}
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
function stopScan(){
  scanning = false;
  scannerBox.style.display = "none";
  if(stream){
    stream.getTracks().forEach(t=>t.stop());
    stream = null;
  }
  setStatus("已停止扫码", "muted");
}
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
    return HTML_PAGE


@app.route("/api/search")
def api_search():
    no = (request.args.get("no") or "").strip()
    if no and len(no) < MIN_NO_LEN:
        return {"ok": False, "msg": "单号至少输入4位"}
    if not no:
        return {"ok": False, "msg": "缺少单号参数 no"}

    try:
        matches = find_matches(no)
    except Exception as e:
        return {"ok": False, "msg": f"Everything 查询失败：{e}"}

    if not matches:
        return {"ok": False, "msg": "未找到该单号对应的照片（请确认 Everything 能搜到该文件名）"}

    return {"ok": True, "matches": matches, "count": len(matches)}


@app.route("/img/<kind>/<no>")
def get_img(kind: str, no: str):
    if kind not in ("slip", "face"):
        abort(404)
    no = (no or "").strip()
    if len(no) < MIN_NO_LEN:
        abort(400)

    try:
        slip, face = find_slip_and_face(no)
    except Exception:
        abort(500)

    path = slip if kind == "slip" else face
    if not path or not os.path.isfile(path):
        abort(404)

    return send_file(path, conditional=True)


def main():
    print("[信息] Everything DLL 路径：", EVERYTHING_DLL)
    print("[信息] 照片根目录：", ROOT_DIR)
    print(f"[信息] 服务启动于 0.0.0.0:{PORT}")
    threading.Thread(target=_report_worker_update, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
