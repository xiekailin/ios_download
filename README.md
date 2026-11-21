# X Downloader

一个用于本地下载公开视频的双端项目：

- `client/`：Swift 客户端，支持 iOS / macOS
- `server/`：Python FastAPI 服务端，负责解析、下载、存储和任务状态管理

## 工作方式

客户端默认连接本机服务端：`http://127.0.0.1:8000`。

典型流程：

1. 客户端提交分享链接到服务端
2. 服务端解析媒体信息
3. 服务端执行下载并保存到本地目录
4. 客户端轮询任务状态并展示结果

## 仓库结构

```text
client/   Swift 客户端
server/   FastAPI 服务端
```

## 运行前置条件

### 服务端

- Python 3.12+
- `yt-dlp`
- `ffmpeg`
- Playwright Chromium（央视/共产党员网高清捕获使用）

建议先确认以下命令可用：

```bash
python3 --version
yt-dlp --version
ffmpeg -version
python3 -m playwright install chromium
```

### 客户端

- Xcode 15+
- iOS 17+ / macOS 14+
- macOS 的 EPUB 转 PDF 功能需要 [Calibre](https://calibre-ebook.com/download_osx)（应用会自动检测官方 `ebook-convert` 引擎）

## 服务端启动

进入 `server/` 目录后安装依赖并启动 FastAPI：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
python -m playwright install chromium
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

如果需要让局域网内其他设备访问，把 `--host` 改为 `0.0.0.0`，并把客户端中的服务端地址改成你的局域网 IP。

## 客户端启动

可以用 Xcode 打开 `client/XDownloader.xcodeproj` 运行，也可以在 `client/` 下使用 SwiftPM / XCTest 做开发。

客户端默认 API 地址定义在：

- `client/Sources/AppCore/Models.swift:193`

默认值为：

```text
http://127.0.0.1:8000
```

## 默认数据目录

服务端默认会把文件写到以下位置：

- 下载产物：`~/Downloads/XDownloader`
- 数据库：`server/data/app.db`

EPUB 转 PDF 不会上传文件。macOS 客户端支持批量选择 EPUB，默认输出到原书所在目录的“转换后的PDF”子目录，同名文件会自动编号而不会覆盖。默认生成 A4 PDF，保留封面、图片、内嵌字体、链接和 PDF 书签目录，并可选附加可打印目录。转换时显示百分比、当前阶段和已用时间，可随时取消。大书（几千页）可选“按卷拆分”或“按章节数”拆成多个 PDF，放在以书名命名的子文件夹中并同时转换多册（章节文件较多时默认按卷拆分），速度远快于整本一次转换；右侧预览只渲染前 30 个章节文件。受 DRM 保护的 EPUB 不支持转换。

这些默认值可通过环境变量覆盖。

## 环境变量

服务端支持以下环境变量：

- `XDL_APP_NAME`
- `XDL_ENV`
- `XDL_BOOTSTRAP_CODE`
- `XDL_DATA_DIR`
- `XDL_DATABASE_PATH`
- `XDL_ARTIFACTS_DIR`
- `XDL_YT_DLP_BINARY`
- `XDL_FFMPEG_BINARY`
- `XDL_YOUTUBE_COOKIES_FROM_BROWSER`
- `XDL_YOUTUBE_JS_RUNTIME`
- `XDL_YOUTUBE_REMOTE_COMPONENTS`
- `XDL_WECHAT_CHANNELS_COOKIES_FILE`
- `XDL_WECHAT_CHANNELS_COOKIES_MAX_BYTES`
- `XDL_WECHAT_ARTICLES_SESSION_FILE`
- `XDL_WECHAT_ARTICLES_PAGE_INTERVAL_SECONDS`
- `XDL_PROVIDER_TIMEOUT`
- `XDL_DOWNLOAD_MAX_BYTES`
- `XDL_WORKER_ENABLED`
- `XDL_WORKER_MAX_JOBS`
- `XDL_REGISTER_RATE_LIMIT`
- `XDL_REGISTER_WINDOW_SECONDS`

以下示例假设当前在 `server/` 目录内：

```bash
export XDL_DATABASE_PATH="$PWD/data/app.db"
export XDL_ARTIFACTS_DIR="$HOME/Downloads/XDownloader"
export XDL_BOOTSTRAP_CODE="change-me"
```

`XDL_BOOTSTRAP_CODE` 用于设备注册引导校验；如果你启用了这类校验，就需要设置它。本地开发若未启用对应限制，可以留空。

## 开源前说明

本仓库已忽略以下本地文件：

- `.env`、`.env.*`
- `.venv/`
- `server/data/*.db*`
- `server/data/artifacts/`
- `client/.build/`
- `client/.deriveddata/`
- `client/.swiftpm/`
- `*.xcuserdata/`
- `*.xcuserstate`
- `cookies*.txt`
- `.claude/`

如果你在本地运行过项目，请在提交前再次确认没有把运行时数据和个人文件加入版本控制。

## License

本项目使用 MIT License，详见 `LICENSE`。

## 注意事项

- 项目依赖 `yt-dlp` 和 `ffmpeg`，缺失时下载流程无法正常工作。
- 微信公众号、求是页面使用专用高清直链解析；央视和共产党员网页面使用官方播放器数据捕获，需要 Playwright Chromium。
- 微信视频号支持 `https://weixin.qq.com/sph/...` 公开分享链接。首次使用时，macOS 客户端会打开独立的 Chromium 窗口登录腾讯元宝；登录完成后回到客户端保存，会话只以权限 `0600` 的 Netscape Cookie 文件存放在后端数据目录。
- 视频号分享链接方案不安装根证书、不修改系统代理；但依赖腾讯的非公开网页接口，接口更新或会话过期时需重新登录或更新解析适配。
- macOS 版提供“公众号文章归档”：用公众号运营者微信扫码登录后台后，可搜索公众号；历史列表按页读取，每完成一页就立即展示并保存标题，正文只在导出时按需下载。支持导出 HTML、Markdown、Word、PDF、CSV、JSON 压缩包。登录会话和文章库仅保存在本机，不安装证书、不修改系统代理；后台接口触发风控或调整时，会保留当前页进度并提示稍后继续。
- 默认配置面向本地开发；如果客户端与服务端不在同一台机器，需要显式改服务端监听地址和客户端 API 地址。
- 不建议把真实数据库、下载文件、cookies 或本地会话目录提交到 GitHub。
