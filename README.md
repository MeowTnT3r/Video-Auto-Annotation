# 视频数据自动化标注 Agent

一个健壮的、生产级的自动化视频标注系统，可以处理视频文件、提取关键帧，并使用 AI 视觉模型（MiMo-V2.5）生成简洁的描述并将视频分类到预定义的类别中。

提供 **Web 界面** 和 **命令行** 两种使用方式。

## 功能特性

### 核心功能
- **自动化视频处理**：递归处理任意目录中的视频文件
- **并发执行**：多线程处理以高效处理大批量视频
- **AI 驱动分析**：使用 MiMo-V2.5 视觉模型进行智能视频理解
- **健壮的错误处理**：优雅地处理损坏、过短或有问题的视频
- **结构化输出**：结果以良好定义的 JSON 格式保存

### Web 界面功能
- **文件输入**：支持上传视频文件或输入本地路径两种方式
- **实时进度**：WebSocket 推送进度条 + 当前处理文件名
- **状态标注**：待处理 / 处理中 / 已完成 / 失败 状态标签
- **标注记录复核**：按任务查看描述、标签、时长、Provider、处理与入库状态，并通过稳定路由深链到单条记录
- **关键帧详情**：展示后端持久化关键帧缩略图、秒级时间戳、分段与兼容记录的整段描述
- **安全删除与下载**：删除前明确确认记录及关联内容，任务级 JSON 下载提供进行中和失败反馈
- **标签管理器**：展示现有标签、支持增删自定义标签、启用/停用
- **设置页面**：API Key 配置、Base URL 和模型名称调整、并发数调整
- **失败重试**：处理失败的视频统一提示，支持一键重试
- **历史记录**：保留历史处理记录（SQLite 持久化）

## 项目结构

```
Video-Auto-Annotation/
├── run_web.py                     # Web 应用一键启动脚本
├── src/
│   └── video_agent/
│       ├── __init__.py
│       ├── main.py                 # 命令行主入口
│       ├── core/
│       │   ├── config.py           # 配置管理
│       │   ├── video_processor.py  # 视频处理和关键帧提取
│       │   └── ai_analyzer.py      # AI 分析 (MiMo-V2.5)
│       ├── models/
│       │   └── schemas.py          # Pydantic 数据模型
│       └── utils/
│           ├── ai_client.py        # AI 客户端封装 (OpenAI 兼容 API)
│           └── security_utils.py   # 安全工具函数
├── web/
│   ├── backend/                    # FastAPI 后端
│   │   ├── app.py                  # 应用入口 + WebSocket + 静态文件
│   │   ├── database.py             # SQLite 数据库配置
│   │   ├── models.py               # SQLAlchemy ORM 模型
│   │   ├── schemas.py              # Pydantic 请求/响应模型
│   │   ├── routes/                 # API 路由
│   │   │   ├── tasks.py            # 任务管理
│   │   │   ├── annotations.py      # 标注预览与下载
│   │   │   ├── tags.py             # 标签管理
│   │   │   └── settings.py         # 设置管理
│   │   └── services/               # 业务逻辑
│   │       ├── task_manager.py     # 任务处理引擎
│   │       ├── tag_manager.py      # 标签管理服务
│   │       └── ws_manager.py       # WebSocket 连接管理
│   └── frontend/                   # Vue3 + Naive UI 前端
│       ├── src/
│       │   ├── views/              # 页面组件
│       │   ├── stores/             # Pinia 状态管理
│       │   ├── api/                # API 客户端
│       │   ├── composables/        # 组合式函数
│       │   ├── router/             # 路由配置
│       │   └── types/              # TypeScript 类型
│       └── dist/                   # 构建产物（后端自动 serve）
├── data/
│   ├── input/                      # 在这里放置您的视频
│   └── output/                     # 命令行模式的结果输出
├── tests/                          # 单元测试
├── docs/                           # 文档
├── requirements.txt                # Python 依赖
├── .env.example                    # 环境变量示例
└── README.md                       # 本文件
```

## 安装

### 前置要求

- Python 3.10–3.13。
- FFmpeg（OpenCV 读取部分视频编码时需要）。安装后先在 PowerShell 验证：

```powershell
Get-Command python.exe
Get-Command ffmpeg.exe
python.exe --version
ffmpeg.exe -version
```

- Node.js 18+ 和 npm 仅在从源码构建 Web 前端时需要。使用前先验证：

```powershell
Get-Command node.exe
Get-Command npm.cmd
node.exe --version
npm.cmd --version
```

### 安装组合

先在项目根目录创建隔离环境。下面的命令不依赖激活脚本：

```powershell
python.exe -m venv .venv
& '.\.venv\Scripts\python.exe' -m pip install --upgrade pip
```

`pyproject.toml` 是唯一的 Python 依赖清单。按实际需要选择安装组合：

| 能力 | 安装命令 | 说明 |
|---|---|---|
| 核心 CLI | `& '.\.venv\Scripts\python.exe' -m pip install .` | 视频处理、Provider 降级链、`video-annotate` |
| 知识库 | `& '.\.venv\Scripts\python.exe' -m pip install '.[knowledge]'` | 在核心上增加本地嵌入与 sqlite-vec |
| Agent | `& '.\.venv\Scripts\python.exe' -m pip install '.[agent]'` | 自动包含知识库依赖 |
| Web | `& '.\.venv\Scripts\python.exe' -m pip install '.[web]'` | 当前完整 Web 应用，自动包含 Agent 与知识库依赖 |
| 完整开发环境 | `& '.\.venv\Scripts\python.exe' -m pip install '.[web,dev]'` | 增加构建、测试、覆盖率和静态检查工具 |

`requirements.txt` 只保留为历史兼容入口，等价于可编辑安装完整开发环境；具体包及版本范围只在 `pyproject.toml` 维护。

从源码构建 Web 前端：

```powershell
Set-Location -LiteralPath 'web\frontend'
npm.cmd install
npm.cmd run build
Set-Location -LiteralPath '..\..'
```

配置环境变量：

在项目根目录创建 `.env` 文件：

```text
# AI Model Configuration (MiMo-V2.5)
MIMO_API_KEY=your_mimo_api_key_here
MIMO_BASE_URL=https://api.xiaomimimo.com/v1
MIMO_MODEL=xiaomi/mimo-v2.5
```

安装后可在不调用外部模型服务的情况下验证 CLI：

```powershell
Get-Command video-annotate.exe
video-annotate.exe --help
video-annotate.exe --version
video-annotate.exe --validate-config
```

若当前 PowerShell 会话尚未包含 `.venv\Scripts`，可直接运行 `& '.\.venv\Scripts\video-annotate.exe'`。

## 使用方法

### 方式一：Web 界面（推荐）

一键启动 Web 应用：

```powershell
Get-Command python.exe
python.exe run_web.py
```

启动后访问：
- **Web 界面**：http://localhost:8000/
- **API 文档**：http://localhost:8000/docs

环境变量配置：
```powershell
# 自定义端口
$env:VA_PORT='9000'
python.exe run_web.py

# 开发模式（自动重载）
$env:VA_RELOAD='1'
python.exe run_web.py

# 自定义主机
$env:VA_HOST='127.0.0.1'
python.exe run_web.py
```

默认仅监听 `127.0.0.1`，只有本机可以连接。若确实需要从局域网访问，需同时
显式接受无应用认证的风险、设置监听地址和前端来源白名单，例如（把示例 IP
换成运行服务的机器地址）：

```powershell
$env:VA_ALLOW_INSECURE_LAN='1'
$env:VA_HOST='0.0.0.0'
$env:VA_CORS_ORIGINS='http://192.168.1.50:8000'
python.exe run_web.py
```

开发服务器也必须逐项列入白名单，多个来源用英文逗号分隔，例如
`VA_CORS_ORIGINS=http://192.168.1.50:8000,http://192.168.1.50:3000`。
浏览器发出的状态变更请求必须来自白名单，且 Origin 主机必须与实际访问的
Host 一致（端口可以不同）；因此应使用同一个主机名或 IP 访问前端和后端。
无 Origin 的脚本调用仅允许通过本机回环地址。HTTP 状态变更请求和 WebSocket
进度握手复用同一套 Origin/Host 信任策略。CORS 只负责浏览器响应读取策略，
Origin 校验也只约束浏览器；两者都不是原生网络客户端的身份认证。

LAN 监听会让同一网络中的其他设备接触服务；本项目仍是本地单用户系统，
不提供账号认证。请勿绑定公网地址、做公网端口映射，或在不受信网络中启用。

Web 界面使用流程：
1. 在 **设置** 页面配置 API Key
2. 在 **任务管理** 页面创建新任务（上传文件或输入路径）
3. 点击 **开始** 启动处理，实时查看进度
4. 处理完成后在 **标注记录** 页面选择任务并检查结果质量与入库状态
5. 打开单条标注记录查看持久关键帧、秒级时间戳和分段；需要时下载任务标注数据
6. 在 **标签管理** 页面管理标签分类

通过 Web 或对话 Agent 填写“本地路径”时，文件必须真实存在于允许的视频输入
根目录中。默认根目录是项目内的 `data/input`；先把视频放入该目录，再提交
路径即可。需要使用其他磁盘目录时，在启动前显式配置一个或多个根目录：

```powershell
# Windows PowerShell；多个目录用英文逗号分隔
$env:ALLOWED_VIDEO_INPUT_ROOTS='D:\Videos,E:\CameraArchive'
python.exe run_web.py
```

系统会解析真实绝对路径后再比较，拒绝目录穿越、链接逃逸、非普通文件、重复
路径和不支持的扩展名。上传文件使用独立的临时文件边界，不需要把临时目录
加入允许根目录。单文件和单任务总大小也可通过下表中的字节数配置收紧。

### 方式二：命令行

要处理目录中的所有视频：

```powershell
video-annotate "D:\path\to\your\videos"
```

指定自定义输出路径和工作线程数：

```powershell
video-annotate "D:\path\to\your\videos" --output "D:\custom\output\results.json" --workers 10
```

### 命令行参数

- `input_directory`（必需）：包含视频文件的目录路径
- `--output`（可选）：输出 JSON 文件的自定义路径。默认：`data/output/annotation_results_TIMESTAMP.json`
- `--workers`（可选）：并发工作线程数，范围 1–20。默认：5
- `--validate-config`（可选）：只在本地验证数据库中的 Provider 与降级链配置，不调用外部服务。

CLI 与 Web、Agent 使用同一业务数据库中的 Provider 设置和降级链。环境变量只在全新数据库首次初始化时作为种子；CLI 不会用环境变量覆盖设置页保存的配置。

退出码：`0` 表示处理成功或本地验证通过，`2` 表示命令参数/输入目录无效，`3` 表示 Provider 配置缺失或非法，`4` 表示视频处理、全部 Provider 调用或结果写入失败。降级和错误摘要会脱敏输出，不包含凭据原文。

## 输出格式

应用程序生成具有以下结构的 JSON 文件：

```json
{
  "total_videos_processed": 100,
  "successful_annotations": 95,
  "failed_annotations": 5,
  "annotations": [
    {
      "file_path": "/path/to/video1.mp4",
      "description": "A person walking through a park with trees.",
      "tags": ["daily_activity"],
      "duration_seconds": 30.5,
      "is_abnormal": false,
      "abnormality_reason": null,
      "processing_timestamp": "2026-03-27T10:30:00.123456",
      "confidence_scores": {
        "daily_activity": 0.95
      }
    }
  ],
  "processing_start_time": "2026-03-27T10:00:00.123456",
  "processing_end_time": "2026-03-27T10:10:23.123456"
}
```

## 配置选项

### 环境变量

| 设置 | 默认值 | 描述 |
|---------|--------|-------------|
| `MIMO_API_KEY` | 必需 | MiMo API 密钥 |
| `MIMO_BASE_URL` | `https://api.xiaomimimo.com/v1` | API 基础 URL |
| `MIMO_MODEL` | `xiaomi/mimo-v2.5` | 模型名称 |
| `MIN_VIDEO_DURATION_SECONDS` | `3.0` | 最小视频时长（秒） |
| `KEYFRAME_EXTRACT_COUNT` | `10` | 每个视频提取的关键帧数 |
| `ALLOWED_VIDEO_INPUT_ROOTS` | `data/input` | Web/Agent 可读取的本地视频根目录，多个值用英文逗号分隔 |
| `MAX_VIDEO_FILE_SIZE_BYTES` | `4294967296` | 单个视频文件大小上限（字节，默认 4 GiB） |
| `MAX_TASK_VIDEO_SIZE_BYTES` | `17179869184` | 单个任务全部视频的总大小上限（字节，默认 16 GiB） |
| `LOG_LEVEL` | `INFO` | 日志详细程度 |

### Web 应用环境变量

| 设置 | 默认值 | 描述 |
|---------|--------|-------------|
| `VA_HOST` | `127.0.0.1` | 服务器监听地址；设置为 `0.0.0.0` 会暴露到局域网 |
| `VA_ALLOW_INSECURE_LAN` | 未设置 | 仅值为 `1` 时允许非 loopback 监听；表示已接受服务没有应用认证的风险 |
| `VA_PORT` | `8000` | 服务器端口 |
| `VA_RELOAD` | `0` | 是否启用自动重载（开发模式） |
| `VA_CORS_ORIGINS` | 本机 8000、3000 来源 | 允许的前端 Origin，多个值用英文逗号分隔 |
| `VA_WS_MAX_CONNECTIONS` | `32` | WebSocket 全局连接上限，必须为正整数 |
| `VA_WS_MAX_CONNECTIONS_PER_TASK` | `4` | 单个任务的 WebSocket 连接上限，必须为正整数 |
| `VA_KEYFRAME_THUMBNAIL_DIR` | `data/keyframe_thumbnails` | 标注记录持久关键帧缩略图目录；必须与临时提取目录分离 |

## AI 提供商

本项目使用 MiMo-V2.5 进行视频分析：
- 使用小米 MiMo-V2.5 视觉模型
- 通过 OpenAI 兼容的 API 进行通信
- 需要有效的 MiMo API 密钥
- 支持本地图片 base64 编码和 URL 图片

### 获取 API Key
1. 访问 [MiMo Orbit 控制台](https://mimo.xiaomi.com)
2. 创建 API Key（注意保存，只显示一次）
3. 将 API Key 配置到 `.env` 文件中

## 支持的视频格式

MP4、MOV、AVI、MKV、FLV、WMV

## 标签类别

系统内置以下标签分类：

| 标签 | 标识 | 描述 |
|------|------|------|
| 日常活动 | `daily_activity` | 常规的日常活动 |
| 非法入侵 | `illegal_intrusion` | 未经授权的进入或可疑行为 |
| 财产损坏 | `property_damage` | 财产损失或破坏公物 |
| 社交聚会 | `social_gathering` | 人群聚集 |
| 车辆移动 | `vehicle_movement` | 汽车或其他车辆 |
| 动物活动 | `animal_activity` | 视频中的动物 |
| 紧急情况 | `emergency_situation` | 火灾、医疗紧急情况、事故 |
| 正常操作 | `normal_operation` | 标准业务或运营活动 |
| 异常视频 | `abnormal_video` | 损坏、过短或无法处理的视频 |

可在 Web 界面的 **标签管理** 页面添加自定义标签。

## 技术栈

### 后端
- **FastAPI** - 高性能异步 Web 框架
- **SQLAlchemy** - ORM 数据库操作
- **SQLite** - 轻量级持久化存储
- **Pydantic** - 数据验证
- **WebSocket** - 实时进度推送
- **Uvicorn** - ASGI 服务器

### 前端
- **Vue 3** - 渐进式前端框架
- **Naive UI** - Vue3 组件库
- **Pinia** - 状态管理
- **Vue Router** - 前端路由
- **Axios** - HTTP 客户端
- **TypeScript** - 类型安全
- **Vite** - 构建工具

## 故障排查

### 问题："OpenCV Error: Failed to read frame"
**解决方案**：确保 FFmpeg 已正确安装并在系统 PATH 中可访问

### 问题："AI API Error"
**解决方案**：验证您的 MiMo API 密钥正确且您有足够的配额。检查 Base URL 是否正确。

### 问题："No video files found"
**解决方案**：检查输入目录路径是否正确且包含支持的视频文件

### 问题：前端页面无法访问
**解决方案**：确认已执行 `npm run build`，`web/frontend/dist/` 目录存在

### 问题：WebSocket 连接失败
**解决方案**：检查后端是否正常运行，确认没有代理或防火墙阻止 WebSocket 连接

## 开发

### 运行测试

```powershell
Get-Command python.exe
python.exe -m pytest tests
```

### 前端开发

```powershell
Get-Command npm.cmd
Set-Location -LiteralPath 'web\frontend'
npm.cmd run dev    # 启动开发服务器 (http://localhost:3000)
npm.cmd run build  # 构建生产版本
Set-Location -LiteralPath '..\..'
```

开发时前端会自动代理 API 请求到 `http://localhost:8000`。

### 代码风格

项目使用 Black、Flake8、Mypy 进行代码质量检查：

```powershell
Get-Command python.exe
python.exe -m black src\video_agent
python.exe -m flake8 src\video_agent
python.exe -m mypy src\video_agent
```

## 贡献

欢迎贡献！请确保：
1. 代码遵循现有风格
2. 所有测试通过
3. 新功能包含适当的测试
4. 文档已更新

## 许可证

[在此指定您的许可证]
