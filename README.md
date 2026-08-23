# Video Auto Annotation

基于 FastAPI、Vue 3 和 OpenAI 兼容视觉模型的视频自动标注系统。系统可以批量提取视频关键帧，生成结构化描述与标签，并通过 Web 界面完成任务管理、结果复核、知识检索和对话式操作。

## 核心能力

- 批量扫描或上传 MP4、MOV、AVI、MKV、FLV、WMV 视频。
- 提取关键帧并调用 MiMo-V2.5 等 OpenAI 兼容视觉模型。
- 生成视频级与分段级描述、标签、置信度和异常状态。
- 通过 WebSocket 实时展示任务进度，支持失败重试和结果下载。
- 使用 SQLite 保存任务、标注、Provider 设置和 Agent 状态。
- 为标注建立向量与全文索引，提供混合检索和素材匹配。
- 提供流式对话 Agent，可调用任务、设置、标签和知识库工具。
- 对 API Key、日志、文件路径、上传大小和浏览器来源实施本地安全边界。

## 技术栈

| 层级 | 技术 |
| --- | --- |
| 视频与模型 | OpenCV、OpenAI Python SDK、MiMo-V2.5 |
| 后端 | FastAPI、SQLAlchemy、SQLite、WebSocket |
| 知识库 | sentence-transformers、sqlite-vec、SQLite FTS5 |
| Agent | LangGraph、SQLite Checkpointer/Store |
| 前端 | Vue 3、TypeScript、Naive UI、Pinia、Vue Router、Vite |

## 项目结构

```text
Video-Auto-Annotation/
├── src/video_agent/          # 视频处理、Provider、模型、CLI 和公共工具
├── web/backend/              # FastAPI 路由、数据库及业务服务
├── web/frontend/             # Vue 3 前端源码和构建配置
├── tests/                    # Python 自动化测试
├── scripts/                  # 包安装冒烟与后端验证脚本
├── run_web.py                # Web 应用启动入口
├── pyproject.toml            # Python 包、依赖和工具配置
├── requirements.txt          # Web 完整环境的兼容安装入口
├── .env.example              # 环境变量示例
└── README.md
```

`data/`、`web/frontend/dist/`、依赖目录、缓存和本地开发文档不会提交到仓库，它们会在安装、构建或运行时生成。

## 环境要求

- Windows PowerShell
- Python 3.10–3.13
- Node.js 18+ 与 npm
- FFmpeg（建议安装，用于提升 OpenCV 对视频编码的兼容性）

先确认工具可以使用：

```powershell
Get-Command python.exe
Get-Command node.exe
Get-Command npm.cmd
Get-Command ffmpeg.exe
python.exe --version
node.exe --version
```

## 安装

在项目根目录创建虚拟环境并安装 Web 完整功能：

```powershell
python.exe -m venv .venv
& '.\.venv\Scripts\python.exe' -m pip install --upgrade pip
& '.\.venv\Scripts\python.exe' -m pip install -e '.[web]'
```

也可以使用兼容入口：

```powershell
& '.\.venv\Scripts\python.exe' -m pip install -r requirements.txt
```

可选安装组合：

| 组合 | 命令 | 用途 |
| --- | --- | --- |
| 核心 | `pip install -e .` | 视频处理和 CLI |
| 知识库 | `pip install -e '.[knowledge]'` | 本地嵌入与混合检索 |
| Agent | `pip install -e '.[agent]'` | 知识库与对话 Agent |
| Web | `pip install -e '.[web]'` | 完整 Web 应用 |
| 开发 | `pip install -e '.[web,dev]'` | 测试、覆盖率和静态检查 |

## 配置

复制配置示例：

```powershell
Copy-Item -LiteralPath '.env.example' -Destination '.env'
```

至少填写以下模型配置：

```dotenv
MIMO_API_KEY=your_api_key_here
MIMO_BASE_URL=https://api.xiaomimimo.com/v1
MIMO_MODEL=xiaomi/mimo-v2.5
```

`.env` 包含凭据并已被 Git 忽略，不要提交真实 API Key。首次初始化后，Web 设置页面和业务数据库中的 Provider 配置是运行时权威来源，环境变量仅作为初始种子。

## 启动 Web 应用

```powershell
& '.\.venv\Scripts\python.exe' run_web.py
```

打开：

- Web 界面：<http://127.0.0.1:8000/>
- API 文档：<http://127.0.0.1:8000/docs>

如果 `web/frontend/dist/` 不存在，启动脚本会自动执行 `npm install` 和 `npm run build`。也可以手动构建：

```powershell
Set-Location -LiteralPath 'web\frontend'
npm.cmd install
npm.cmd run build
Set-Location -LiteralPath '..\..'
```

常用启动配置：

```powershell
$env:VA_PORT='9000'
$env:VA_RELOAD='1'
& '.\.venv\Scripts\python.exe' run_web.py
```

服务默认只监听 `127.0.0.1`。如需在受信局域网访问，必须显式确认无应用账号认证的风险，并设置来源白名单：

```powershell
$env:VA_ALLOW_INSECURE_LAN='1'
$env:VA_HOST='0.0.0.0'
$env:VA_CORS_ORIGINS='http://192.168.1.50:8000'
& '.\.venv\Scripts\python.exe' run_web.py
```

不要将该服务直接暴露到公网。

## 使用 CLI

安装后处理一个视频目录：

```powershell
& '.\.venv\Scripts\video-annotate.exe' 'D:\Videos'
```

指定输出文件和并发数：

```powershell
& '.\.venv\Scripts\video-annotate.exe' 'D:\Videos' --output 'D:\Results\annotations.json' --workers 10
```

仅验证当前 Provider 配置：

```powershell
& '.\.venv\Scripts\video-annotate.exe' --validate-config
```

## Web 使用流程

1. 在“设置”页面配置视觉、对话与嵌入模型。
2. 在“任务管理”页面上传视频，或提交允许目录内的本地路径。
3. 启动任务并通过 WebSocket 查看实时进度。
4. 在“标注记录”中复核描述、标签、关键帧和视频分段。
5. 按需编辑标注、重新入库、下载 JSON 或进入知识搜索。
6. 在“对话”页面通过 Agent 检索素材并操作任务与设置。

本地路径默认必须位于 `data/input`。如需开放其他目录：

```powershell
$env:ALLOWED_VIDEO_INPUT_ROOTS='D:\Videos,E:\CameraArchive'
& '.\.venv\Scripts\python.exe' run_web.py
```

## 运行时数据

以下内容仅保存在本地，不进入 Git：

- `data/input/`：默认本地视频输入目录。
- `data/output/`：CLI 标注结果。
- `data/temp_keyframes/`：临时关键帧。
- `data/keyframe_thumbnails/`：持久关键帧缩略图。
- `web/data/`：SQLite 数据库、上传文件和 Agent 状态。
- `web/frontend/dist/`：前端构建结果。

请根据需要备份 SQLite 数据库和标注结果。

## 开发与验证

安装开发依赖：

```powershell
& '.\.venv\Scripts\python.exe' -m pip install -e '.[web,dev]'
```

运行 Python 测试：

```powershell
& '.\.venv\Scripts\python.exe' -m pytest
```

运行前端检查：

```powershell
Set-Location -LiteralPath 'web\frontend'
npm.cmd run typecheck
npm.cmd run test
npm.cmd run build
Set-Location -LiteralPath '..\..'
```

仓库还保留两个维护脚本：

- `scripts/smoke_package.ps1`：在隔离环境中验证各安装组合和 CLI 入口。
- `scripts/verify_backend.ps1`：运行后端静态检查和测试验证。

## 许可证

本项目使用 [MIT License](LICENSE)。
