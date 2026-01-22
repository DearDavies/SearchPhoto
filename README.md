# SearchPhoto

## 项目简介

本项目提供一个局域网可访问的照片查询服务：输入单号即可查看底单与人脸照片。后端基于 Everything SDK 做文件检索，前端为内置 HTML 页面。可选集成 Cloudflare Worker，用于在手机端快速跳转到当前局域网地址。

## 主要功能

- 单号精确查询：底单（jpeg/jpg/jpe）+ 人脸（png/bmp）
- 候选列表按时间排序，点击查看图片
- 浏览器扫码识别（支持 BarcodeDetector 的浏览器）
- 自动上报局域网地址到 Worker（可选）

## 目录结构

- `SearchPhoto.py`：主服务脚本（Flask + Everything SDK）
- `config.txt`：配置文件
- `report_worker_ip.py`：独立上报脚本（可选）
- `cloudflare_worker.js`：Worker 代码示例

## 依赖与环境

- Windows
- Everything 已安装并运行（提供 `Everything64.dll`）
- Python 3.10+（开发/源码运行）
- 依赖库：`flask`

## 快速开始

1. 修改 `config.txt` 中的路径与端口
2. 启动服务：

```powershell
python SearchPhoto.py
```

3. 手机与电脑在同一局域网，浏览器访问终端输出的地址

## 配置说明（config.txt）

- `ROOT_DIR`：照片根目录
- `EVERYTHING_DLL`：Everything64.dll 路径
- `PORT`：服务端口
- `MIN_NO_LEN`：单号最小长度
- `SLIP_EXTS`：底单扩展名列表
- `FACE_EXTS`：人脸扩展名列表
- `BASIC_AUTH_USER` / `BASIC_AUTH_PASS`：Basic Auth 账号密码  
- `WORKER_UPDATE_URL` / `WORKER_TOKEN`：Worker 上报地址与令牌（可选）
- `WORKER_RETRY_TIMES`：上报失败重试次数 
- `WORKER_RETRY_INTERVAL_SECONDS`：每次重试间隔秒数 
- `WORKER_PROMPT_TIMEOUT_SECONDS`：等待用户选择的秒数（超时默认继续）
- `AUTO_START`：开机自启动（Windows 可用）
- `AUTO_UPDATE`：自动更新开关（Windows 可用）
- `UPDATE_MANIFEST_URL`：更新清单地址（manifest.json）

## Cloudflare Worker（可选）

1. 在 Cloudflare 创建 Worker，并绑定 KV 命名空间 `LAN_KV`
2. 设置环境变量 `UPDATE_TOKEN`
3. 将 `cloudflare_worker.js` 部署到 Worker
4. 在 `config.txt` 中填写：

```
WORKER_UPDATE_URL = https://<你的worker域名>/update
WORKER_TOKEN = <与你的 UPDATE_TOKEN 相同的值>
```

5. 启动 `SearchPhoto.py` 后会自动上报局域网地址

## 打包为 EXE（可选）

```powershell
pip install pyinstaller
pyinstaller --onefile --name SearchPhoto SearchPhoto.py
```

将 `dist\SearchPhoto.exe` 与 `config.txt` 放在同一目录即可运行。
