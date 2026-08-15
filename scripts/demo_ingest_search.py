"""
P1 工单 02 演示脚本：入库 → 检索主链路的可复现凭证。

对现有库中一条已完成、非异常、有描述且未入库的标注记录调用手工入库
入口（REST），再用一句自然语言查询命中它。

前置：后端服务已启动（默认 http://127.0.0.1:8000，python run_web.py）。
首次入库会触发嵌入模型下载与加载（bge-small-zh-v1.5），耗时属预期。

用法：
    python scripts/demo_ingest_search.py [--base-url URL] [--annotation-id ID]
                                         [--query 查询文本] [--limit N]
"""
import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, cast

JsonObject = dict[str, Any]


def _request(base_url: str, method: str, path: str):
    url = f"{base_url}{path}"
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"[FAIL] {method} {path} -> HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"[FAIL] 无法连接 {url}: {e.reason}\n请先启动后端：python run_web.py")
        sys.exit(1)


def _pick_candidate(base_url: str) -> dict:
    """从现有库挑一条可入库记录：已完成、非异常、有描述、未入库。"""
    tasks = _request(base_url, "GET", "/api/tasks?limit=100")["tasks"]
    for task in tasks:
        annotations = _request(base_url, "GET", f"/api/annotations/task/{task['id']}")
        for annotation in annotations:
            if (
                annotation["status"] == "completed"
                and not annotation["is_abnormal"]
                and (annotation.get("description") or "").strip()
                and not annotation.get("indexed", False)
            ):
                return cast(JsonObject, annotation)
    print("[FAIL] 现有库中没有可入库的标注记录（需已完成、非异常、有描述、未入库）")
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="知识库入库 → 检索演示")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--annotation-id", type=int, default=None)
    parser.add_argument("--query", default="夜间有车辆经过")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()

    _request(args.base_url, "GET", "/api/health")
    print(f"[OK] 后端服务可达：{args.base_url}")

    if args.annotation_id is not None:
        annotation_id = args.annotation_id
        print(f"[..] 使用指定标注记录 #{annotation_id}")
    else:
        candidate = _pick_candidate(args.base_url)
        annotation_id = candidate["id"]
        print(f"[OK] 选中候选记录 #{annotation_id}（{candidate['file_name']}）："
              f"{(candidate['description'] or '')[:60]}")

    outcome = _request(args.base_url, "POST", f"/api/knowledge/ingest/{annotation_id}")
    print(f"[{'OK' if outcome['status'] == 'indexed' else 'FAIL'}] 入库结果："
          f"{outcome['status']}" + (f"（{outcome['reason']}）" if outcome.get("reason") else ""))
    if outcome["status"] != "indexed":
        sys.exit(1)

    query = urllib.parse.quote(args.query)
    search = _request(args.base_url, "GET", f"/api/search?q={query}&limit={args.limit}")
    print(f"[OK] 查询「{args.query}」命中 {search['total']} 条：")
    for item in search["results"]:
        print(f"     - 标注记录 #{item['annotation_id']} {item['file_name']} "
              f"相关度 {item['relevance']:.3f}（{item['granularity']} 级）")

    if any(item["annotation_id"] == annotation_id for item in search["results"]):
        print(f"[OK] 演示路径闭环：记录 #{annotation_id} 入库后被自然语言查询命中")
    else:
        print(f"[FAIL] 记录 #{annotation_id} 未出现在检索结果中")
        sys.exit(1)


if __name__ == "__main__":
    main()
