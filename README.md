# Chrome Series Downloader / 本地动漫库

一个由真实 Google Chrome 驱动的视频系列下载工具，同时提供本地动漫浏览、搜索、播放、收藏、用户权限、下载管理和移动硬盘迁移能力。

适合需要将有权访问的系列视频保存到本地、并通过浏览器统一浏览和播放的用户。

> 仅用于下载你拥有权利或已获得站点授权的非 DRM 视频。本项目不绕过登录、付费墙、DRM、验证码或访问控制。

## 核心功能

- 使用真实 Google Chrome 打开页面并捕获视频源，支持登录态和 CDP 会话复用。
- 从系列第一集读取完整播放清单，按固定顺序逐集下载。
- 基于站点策略注册机制支持 `hanime1.me` 和 `dm84.tv`，并按站点处理清单顺序和下载请求头差异。
- 支持 MP4 直接下载、HLS/DASH 交给 `yt-dlp`、HTTP Range 断点续传、失败重试和下载进度日志。
- 支持单页视频下载、文本 URL 批量下载和分类标签同步。
- 提供本地媒体库网站，支持首页、搜索、分页、分类、收藏、详情和连续播放。
- 视频播放支持 HTTP Range，可快进、快退和拖动进度条。
- 支持自动缩略图、自定义封面和旧格式视频转码。
- 提供游客、普通用户和管理员三种身份。
- 系列支持访问级别 `0/1/2`，分别对应所有人、登录用户和管理员。
- 管理员后台支持动漫、剧集、下载任务、用户和数据迁移管理。
- 支持将本地系列迁移到移动硬盘，校验成功后更新媒体路径并清理本地视频。

## 技术栈

- Python 3.9+
- Playwright + Google Chrome
- yt-dlp、requests、PySocks
- FastAPI、Uvicorn、Jinja2
- SQLite
- FFmpeg / FFprobe
- HTML、CSS、JavaScript

## 项目结构

```text
.
├── app/                    # FastAPI 应用、路由、仓储、服务和前端资源
│   ├── routers/
│   ├── repositories/
│   ├── services/
│   ├── media/
│   └── web/
├── downloader/             # Chrome 页面分析、清单抓取和视频下载
│   ├── catalog/            # SQLite 清单仓储、迁移和完整性检查
│   ├── sites/              # 站点策略
│   └── services/
├── shared/                 # 项目根目录与公共路径
├── scripts/                # start_site.sh / stop_site.sh
├── tests/                  # unit / integration / e2e
├── data/                   # SQLite、日志、缓存、运行状态（不提交）
└── download/               # 视频媒体目录（不提交）
```

## 环境要求

- Python 3.9 或更高版本
- Google Chrome
- FFmpeg / FFprobe

macOS 可通过 Homebrew 安装 FFmpeg：

```bash
brew install ffmpeg
```

请确保 Google Chrome 可正常启动。下载器会优先查找系统已安装的 Chrome，不依赖 Playwright 内置 Chromium。

## 安装

```bash
git clone [待补充：GitHub 仓库地址]
cd [待补充：项目目录]

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

Windows PowerShell 激活虚拟环境：

```powershell
.\.venv\Scripts\Activate.ps1
```

安装后可查看命令行参数：

```bash
chrome-series-downloader --help
chrome-series-batch-downloader --help
chrome-series-tag-sync --help
local-anime-library --help
```

## 快速开始

### 1. 启动用于下载的 Chrome

如果站点可以使用独立 Chrome 正常登录和播放：

```bash
chrome-series-downloader "https://example.com/watch?v=100"
```

如需复用已经通过正常访问验证的 Chrome 会话，可先启动调试 Chrome：

```bash
open -na "Google Chrome" --args \
  --remote-debugging-port=9222 \
  --user-data-dir="/path/to/project/.chrome-cdp-profile"
```

然后连接该会话：

```bash
chrome-series-downloader "https://example.com/watch?v=100" \
  --cdp-url "http://127.0.0.1:9222"
```

输入 URL 必须是播放清单第一集。脚本会读取完整清单，将系列和集数写入 SQLite，再按清单顺序下载。

### 2. 只下载当前页面

```bash
chrome-series-downloader "视频页面URL" \
  --single-page \
  --cdp-url "http://127.0.0.1:9222"
```

单页视频使用独立的 `download_mode=single` 标识，并保存到 `download/单页视频/`。

### 3. 批量下载

创建 `data/input/urls.txt`，每行一个系列第一集 URL：

```text
https://example.com/watch?v=100
https://example.com/watch?v=200
```

执行：

```bash
chrome-series-batch-downloader "data/input/urls.txt" \
  --cdp-url "http://127.0.0.1:9222"
```

批量日志默认写入 `data/logs/`，包含每条 URL 的成功、失败、耗时和汇总结果。

### 4. 启动本地动漫库

```bash
cp .env.example .env
./start_site.sh
```

默认访问地址：

```text
http://127.0.0.1:8765
```

关闭服务：

```bash
./stop_site.sh
```

也可以直接运行：

```bash
local-anime-library \
  --root "./download" \
  --data-dir "./data/site" \
  --host 127.0.0.1 \
  --port 8765
```

关闭：

```bash
local-anime-library stop \
  --root "./download" \
  --data-dir "./data/site"
```

### 5. 登录

首次初始化会创建一个管理员账号：

```text
用户名：admin
密码：123456
```

建议首次登录后立即修改密码。

### 6. 同步分类标签

```bash
chrome-series-tag-sync \
  --cdp-url "http://127.0.0.1:9222"
```

## 常用命令

### 系列下载

```bash
chrome-series-downloader "第一集页面URL" \
  --cdp-url "http://127.0.0.1:9222" \
  --retries 3 \
  --retry-delay 3 \
  --wait-media 15
```

常用参数：

| 参数 | 说明 |
|---|---|
| `--output-dir` | 视频下载根目录 |
| `--catalog-file` | SQLite 下载清单路径 |
| `--log-file` | 本次运行详细日志路径 |
| `--profile-dir` | Chrome 专用登录态目录 |
| `--cdp-url` | 连接已启动 Chrome 的 CDP 地址 |
| `--series-name` | 自定义系列目录名称 |
| `--single-page` | 只下载当前页面 |
| `--play-selector` | 播放器按钮选择器 |
| `--retries` | 页面和媒体下载重试次数 |
| `--retry-delay` | 重试间隔秒数 |
| `--force` | 忽略已完成状态重新下载 |
| `--proxy` | Chrome 和下载器共用代理 |
| `--download-engine auto\|direct\|yt-dlp` | 下载引擎 |

### 本地动漫库

```bash
local-anime-library serve
local-anime-library stop
local-anime-library close
local-anime-library prepare
local-anime-library --scan-only
```

`prepare` 会扫描媒体库并处理浏览器兼容视频，`--scan-only` 只扫描后退出。

## 环境变量

`scripts/start_site.sh` 会自动读取项目根目录的 `.env`。

| 变量 | 说明 |
|---|---|
| `HOST` | 网站监听地址，默认 `127.0.0.1` |
| `PORT` | 网站监听端口，默认 `8765` |
| `CHROME_CDP_URL` | 管理员下载任务复用的 Chrome CDP 地址 |
| `CHROME_PROFILE_DIR` | Chrome 专用用户目录 |
| `CHROME_PATH` | 可选的 Google Chrome 可执行文件路径 |
| `DOWNLOAD_ALLOWED_HOSTS` | 允许分析的站点，使用逗号分隔 |
| `MIGRATION_ALLOWED_ROOTS` | 允许迁移到的磁盘根目录，使用 `:` 分隔多个路径 |

示例：

```dotenv
HOST=127.0.0.1
PORT=8765
CHROME_CDP_URL=http://127.0.0.1:9222
CHROME_PROFILE_DIR=/path/to/project/.chrome-profile
DOWNLOAD_ALLOWED_HOSTS=example.com
MIGRATION_ALLOWED_ROOTS=/Volumes
```

`.env`、数据库、日志、缓存、Chrome 配置和视频文件均不应提交到 Git。

## 网站功能

| 页面 | 路径 | 权限 |
|---|---|---|
| 首页 | `/` | 游客可访问 |
| 登录 | `/login` | 公开 |
| 分类 | `/categories` | 普通用户、管理员 |
| 收藏 | `/favorites` | 普通用户、管理员 |
| 管理员专属内容 | `/admin-exclusive` | 管理员 |
| 动漫管理 | `/admin/series` | 管理员 |
| 动漫下载 | `/admin/downloads` | 管理员 |
| 数据迁移 | `/admin/migrations` | 管理员 |
| 用户管理 | `/admin/users` | 管理员 |

访问级别：

```text
0：所有人可见
1：登录用户可见
2：管理员可见
```

游客只能浏览级别 `0` 的动漫；普通用户可见 `0/1`；管理员可访问级别 `2`。

## API 示例

获取公开动漫分页数据：

```bash
curl "http://127.0.0.1:8765/api/library/page?page=1&per_page=48"
```

登录并保存 Cookie：

```bash
curl -c cookies.txt \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"当前密码","next":"/"}' \
  "http://127.0.0.1:8765/api/auth/login"
```

获取当前用户：

```bash
curl -b cookies.txt "http://127.0.0.1:8765/api/auth/me"
```

调用管理员接口时需携带登录 Cookie。所有管理接口都要求管理员角色。

## 数据目录

```text
data/
├── catalog/downloads.sqlite3   # 系列、集数、标签、下载和迁移任务
├── site/library.db             # 用户、会话、收藏和站点元数据
├── logs/                       # 下载、同步和任务日志
├── cache/                      # 缩略图、封面和转码缓存
├── runtime/library.pid         # 网站进程状态
└── legacy/                     # 旧版状态兼容文件
```

实际视频保存在 `download/`。SQLite 数据库使用应用层完整性检查，不依赖数据库外键。

## 开发与测试

```bash
source .venv/bin/activate
python -m unittest discover -s tests -t . -p "test_*.py"
```

启用真实 Chrome E2E 测试：

```bash
RUN_CHROME_E2E=1 python -m unittest discover -s tests -t . -p "test_*.py"
```

语法与导入检查：

```bash
python -m compileall -q app downloader shared tests
```

## 安全说明

- 默认仅监听 `127.0.0.1`，不要在未配置访问控制时暴露到公网。
- 不要公开 Chrome 调试端口、Cookie、`.env` 或用户数据库。
- 下载任务会复用 Chrome 登录态，请只在可信环境中运行。
- 数据迁移会删除电脑本地视频文件；执行前请确认目标磁盘和备份。
- 请遵守目标站点服务条款、版权要求及当地法律。

## 贡献指南

1. Fork 仓库并创建功能分支。
2. 保持改动聚焦，新增站点优先实现 `SiteStrategy`。
3. 为行为变化补充或更新测试。
4. 提交前运行完整测试和语法检查。
5. 在 Pull Request 中说明变更目的、验证方式和潜在兼容性影响。

提交问题或 Pull Request：

```text
[待补充：GitHub Issues / Pull Request 地址]
```

## 开源协议

本项目使用 MIT 协议。

```text
[待补充：版权所有者姓名]
```
