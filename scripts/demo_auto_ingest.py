"""
P1 工单 03 演示脚本：真实任务跑完 → 自动批量入库 → 检索命中（含分段级）。

端到端凭证：经 REST 创建并启动一个真实视频分析任务（真实抽帧 + 真实
AI 分析），任务状态落定后自动批量入库自动发生——不经任何手工入库操作，
该任务的标注记录即可被工单 02 的检索接口（GET /api/search）命中，且
结果包含分段级命中。

前置：
- 后端服务已启动（默认 http://127.0.0.1:8000，python run_web.py）
- Provider 已配置（Setting 表 api_key/ai_base_url/ai_model）
- 默认使用库内自带冒烟视频 web/data/uploads/1/smoke_video.mp4，
  可用 --video-path 指定其他本地视频

首次自动入库会触发嵌入模型下载与加载（bge-small-zh-v1.5），耗时属预期；
真实 AI 分析耗时取决于 Provider。演示任务与记录留在库中供人工抽检。

用法：
    python scripts/demo_auto_ingest.py [--base-url URL] [--video-path PATH]
                                       [--query 查询文本]
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

#: 库内自带的冒烟视频（相对仓库根），无指定 --video-path 时的默认素材
_DEFAULT_VIDEO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "web", "data", "uploads", "1", "smoke_video.mp4",
)


def _request(base_url: str, method: str, path: str, body: Optional[dict] = None):
    url = f"{base_url}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=1800) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"[FAIL] {method} {path} -> HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"[FAIL] 无法连接 {url}: {e.reason}\n请先启动后端：python run_web.py")
        sys.exit(1)


def _poll(predicate, timeout: float, interval: float = 2.0):
    """轮询谓词直到为真或超时；超时返回 False。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


_TERMINAL_STATUSES = {"completed", "partial", "failed", "cancelled"}


def main() -> None:
    parser = argparse.ArgumentParser(description="真实任务完成自动入库 → 检索演示")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--video-path", default=_DEFAULT_VIDEO)
    parser.add_argument("--query", default="监控画面中出现的动态目标")
    args = parser.parse_args()

    _request(args.base_url, "GET", "/api/health")
    print(f"[OK] 后端服务可达：{args.base_url}")

    if not os.path.isfile(args.video_path):
        print(f"[FAIL] 视频文件不存在：{args.video_path}")
        sys.exit(1)

    # 1. 创建并启动真实任务（真实抽帧 + 真实 AI 分析）
    created = _request(args.base_url, "POST", "/api/tasks", body={
        "name": "auto-ingest-demo",
        "video_paths": [args.video_path],
        "max_workers": 1,
    })
    task_id = created["id"]
    print(f"[OK] 创建任务 #{task_id}（素材：{os.path.basename(args.video_path)}）")
    _request(args.base_url, "POST", f"/api/tasks/{task_id}/start")
    print("[..] 任务已启动，等待真实分析完成（Provider 耗时属预期）...")

    task_status = {"status": "pending"}

    def task_settled() -> bool:
        task_status["status"] = _request(args.base_url, "GET", f"/api/tasks/{task_id}")["status"]
        return task_status["status"] in _TERMINAL_STATUSES

    if not _poll(task_settled, timeout=1800):
        print("[FAIL] 任务未在超时内落定")
        sys.exit(1)
    if task_status["status"] != "completed":
        print(f"[FAIL] 任务落定状态为 {task_status['status']}，无已完成记录可供入库；"
              "请检查 Provider 配置与素材")
        sys.exit(1)
    print("[OK] 任务状态落定：completed（自动入库已在状态落定后执行）")

    # 2. 不经任何手工操作：等待记录自动入库（首次含嵌入模型加载耗时）
    annotations: list = []

    def any_indexed() -> bool:
        annotations.clear()
        annotations.extend(_request(args.base_url, "GET", f"/api/annotations/task/{task_id}"))
        return any(a["indexed"] for a in annotations)

    if not _poll(any_indexed, timeout=600):
        detail = "; ".join(
            f"#{a['id']} status={a['status']} abnormal={a['is_abnormal']}"
            for a in annotations
        )
        print(f"[FAIL] 任务落定后无记录被自动入库（{detail}）；"
              "异常/无描述记录会被跳过，其余请查后端日志")
        sys.exit(1)
    indexed_records = [a for a in annotations if a["indexed"]]
    record = indexed_records[0]
    print(f"[OK] 记录 #{record['id']} 已自动入库（indexed=true），无任何手工操作")

    # 3. 工单 02 的检索接口直接命中（含分段级命中）
    query = urllib.parse.quote(args.query)
    search = _request(args.base_url, "GET", f"/api/search?q={query}&limit=20")
    hits = [item for item in search["results"] if item["annotation_id"] == record["id"]]
    print(f"[OK] 查询「{args.query}」命中记录 #{record['id']} 共 {len(hits)} 条：")
    for item in hits:
        suffix = (
            f"，分段 #{item['segment_index']}" if item.get("segment_index") is not None else ""
        )
        print(f"     - {item['granularity']} 级{suffix} 相关度 {item['relevance']:.3f}")

    if not hits:
        print(f"[FAIL] 记录 #{record['id']} 未出现在检索结果中")
        sys.exit(1)
    if record.get("segments") and not any(item["granularity"] == "segment" for item in hits):
        print("[FAIL] 记录含分段但检索结果缺少分段级命中")
        sys.exit(1)
    if not record.get("segments"):
        print("[WARN] 本次 AI 产出未含分段，分段级命中无从验证；"
              "可换用产出分段的素材重跑")
    print("[OK] 演示路径闭环：真实任务完成后自动入库，无需手工操作即可被检索命中")


if __name__ == "__main__":
    main()
