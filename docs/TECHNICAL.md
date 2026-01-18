# 技术文档

## 1. 总体架构
本项目由三部分组成：
- 后端服务：`SearchPhoto.py`（Flask + Everything SDK）
- 前端页面：内置在 `SearchPhoto.py` 的 `HTML_PAGE` 中（HTML/JS/CSS）
- Worker 可选集成：`cloudflare_worker.js`（KV 存储 + 跳转页面）

整体流程：  
用户在手机浏览器输入单号 → 访问 `/api/search` → 后端通过 Everything 查询文件 → 返回候选列表 → 前端渲染并显示图片。  
（可选）服务启动后自动把局域网地址上报到 Worker → 手机访问 Worker 页面自动跳转。

## 2. 启动流程（SearchPhoto.py）
1) `_resolve_config_path()`：确定 `config.txt` 路径  
2) `_load_config()`：读取配置并生成 `_CONFIG`  
3) `EverythingSDK` 初始化：加载 DLL 并绑定函数  
4) `main()`：
   - 打印配置信息  
   - 后台线程调用 `_report_worker_update()`  
   - 启动 Flask 服务

## 3. 请求处理流程
### 3.1 主页
- 路由：`/`  
- 函数：`home()` → 返回 `HTML_PAGE`

### 3.2 单号搜索接口
- 路由：`/api/search`  
1) `api_search()` 校验参数  
2) 调用 `find_matches(no)`  
3) 返回候选列表 JSON

### 3.3 图片获取接口
- 路由：`/img/<kind>/<no>`  
1) `get_img()` 校验参数  
2) 调用 `find_slip_and_face(no)`  
3) 读取文件并 `send_file`

## 4. Worker 上报流程
1) `main()` 启动时调用 `_report_worker_update()`  
2) `_get_lan_ip()` 获取局域网 IP  
3) `_post_worker_update()` 向 Worker `/update` 发送 JSON  
4) Worker 保存至 KV，并在 `/` 渲染跳转页面

补充说明：  
上报失败会按配置执行重试与交互提示，相关配置项为 `WORKER_RETRY_TIMES`、`WORKER_RETRY_INTERVAL_SECONDS`、`WORKER_PROMPT_TIMEOUT_SECONDS`。

## 5. 日志时间解析流程
用于为候选文件生成更精确的时间排序。
1) `_find_log_file(dir)`：寻找日志文本及日期提示  
2) `_read_text_lines(path)`：多编码读取日志  
3) `_parse_log_line(line, date_hint)`：解析单号与时间  
4) `_get_log_info(dir)`：构建缓存索引（token_entries / entries）  
5) `_lookup_log_time(...)`：选择最合适的时间戳

## 6. 前端页面交互流程
1) `go()`：读取输入 → 请求 `/api/search`  
2) `renderList(items)`：渲染候选列表  
3) `showItem(item)`：显示底单/人脸图片  
4) `supportScan()` + `startScan()`：扫码识别并自动查询  

## 7. 函数清单与作用说明
### 7.1 配置与工具函数（SearchPhoto.py）
- `_resolve_config_path()`：定位配置文件路径  
- `_strip_quotes()`：去除配置值引号  
- `_parse_exts()`：解析扩展名集合  
- `_load_config()`：读取并校验配置  
- `_root_term()`：生成 Everything 的路径语法片段  

### 7.2 Worker 上报函数（SearchPhoto.py）
- `_get_lan_ip()`：获取局域网 IP  
- `_post_worker_update()`：发起上报请求  
- `_report_worker_update()`：封装上报流程（容错）

### 7.3 Everything SDK 封装（SearchPhoto.py）
类：`EverythingSDK`
- `__init__()`：加载 DLL 并绑定函数  
- `query_first_path()`：查询第一条匹配路径  
- `query_paths()`：查询全部匹配路径  

### 7.4 日志/解析函数（SearchPhoto.py）
- `_build_query()`：构建精确查询语句  
- `_build_query_any()`：构建模糊查询语句  
- `_parse_date_from_string()`：解析日期  
- `_parse_datetime_from_line()`：解析日期时间  
- `_read_text_lines()`：读取文本行  
- `_find_log_file()`：定位日志文件  
- `_extract_tracking_from_line()`：提取单号  
- `_candidate_tokens()`：构造候选单号集合  
- `_extract_token_and_index()`：解析单号与索引  
- `_parse_log_line()`：解析日志行  
- `_get_log_info()`：构建日志索引缓存  
- `_lookup_log_time()`：从日志索引取时间  

### 7.5 业务函数（SearchPhoto.py）
- `find_slip_and_face()`：查询底单/人脸路径  
- `find_matches()`：生成候选列表并排序  

### 7.6 路由函数（SearchPhoto.py）
- `home()`：返回 HTML 页面  
- `api_search()`：搜索接口  
- `get_img()`：图片接口  
- `main()`：启动入口  

### 7.7 Worker 脚本（cloudflare_worker.js）
- `escapeHtml()`：HTML 转义  
- `renderPage()`：渲染 HTML  
- `jsonResponse()`：封装 JSON 响应  
- `isPrivateUrl()`：校验局域网地址  
- `fetch()`：路由入口（/update 与 /）

### 7.8 独立上报脚本（report_worker_ip.py）
- `_resolve_config_path()`：定位配置  
- `_strip_quotes()`：去引号  
- `_load_config()`：读取上报配置  
- `_get_lan_ip()`：获取局域网 IP  
- `_post_update()`：发送上报请求  
- `_run_once()`：执行一次上报  
- `main()`：解析命令行并运行  

## 8. 函数间关系与调用链示意
- `/api/search` → `api_search()` → `find_matches()`  
  → `_build_query_any()` → `EverythingSDK.query_paths()`  
  → `_get_log_info()` → `_find_log_file()` / `_read_text_lines()` / `_parse_log_line()`  
  → `_lookup_log_time()` → 候选排序  

- `/img/<kind>/<no>` → `get_img()` → `find_slip_and_face()`  
  → `_build_query()` → `EverythingSDK.query_first_path()`  

- 启动 → `main()` → `_report_worker_update()`  
  → `_get_lan_ip()` → `_post_worker_update()`  

## 9. 数据结构与缓存
- `DATE_LOG_CACHE`：以目录为 key 的日志缓存  
  - `entries`：[(line_lower, timestamp)]  
  - `token_entries`：{token: [timestamp, ...]}  

## 10. 并发与线程
- Everything SDK 为全局状态，使用 `EVERY_LOCK` 串行访问  
- 日志缓存使用 `DATE_LOG_LOCK` 防止并发重复解析  
- Worker 上报在后台线程中执行，避免阻塞服务启动
