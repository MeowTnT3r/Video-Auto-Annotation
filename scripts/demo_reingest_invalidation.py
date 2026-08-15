"""
P1 工单 05 演示脚本：重新入库与失效（编辑失效、单条重入库、全量重建）。

端到端凭证：
1. 编辑失效——对一条已入库素材调用最小标注编辑端点改描述，其 indexed
   自动失效、旧索引内容被清除，旧描述查询不再命中；
2. 单条重新入库——经工单 02 的入库入口（POST /api/knowledge/ingest/{id}）
   对失效记录重新入库并置回 indexed，新描述可被检索命中；
3. 批量重新入库——POST /api/knowledge/reingest 全量重建，响应给出
   参与重建/入库/跳过/失败条数（重建过程与结果可观察）。

嵌入模型维度变化的操作路径（本脚本不实际切换模型，避免下载大模型）：
    PUT /api/settings/embedding_model  {"value": "BAAI/bge-m3"}
    POST /api/knowledge/reingest
改配置后旧向量表维度与新模型不一致，批量重新入库入口会清空旧向量表
并按新维度逐条重建，不出现新旧向量混存；未完成重建前检索/入库接口
返回 503 并提示走全量重建路径。

前置：
- 后端服务已启动（默认 http://127.0.0.1:8000，python run_web.py）
- 库中已有入库素材；没有时先跑 scripts/demo_auto_ingest.py 产出一条

用法：
    python scripts/demo_reingest_invalidation.py [--base-url URL]
"""
import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional, cast

JsonObject = dict[str, Any]


def _request(base_url: str, method: str, path: str, body: Optional[dict] = None):
    url = f"{base_url}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"[FAIL] {method} {path} -> HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"[FAIL] 无法连接 {url}: {e.reason}\n请先启动后端：python run_web.py")
        sys.exit(1)


def _search(base_url: str, query: str, limit: int = 20) -> dict:
    encoded = urllib.parse.urlencode({"q": query, "limit": limit})
    return cast(JsonObject, _request(base_url, "GET", f"/api/search?{encoded}"))


def _hits_record(search_result: dict, record_id: int) -> bool:
    return any(i["annotation_id"] == record_id for i in search_result["results"])


def _find_indexed_record(base_url: str) -> Optional[dict]:
    """遍历任务找一条已入库（indexed=true）且有描述的标注记录。"""
    tasks = _request(base_url, "GET", "/api/tasks")["tasks"]
    for task in tasks:
        for annotation in _request(base_url, "GET", f"/api/annotations/task/{task['id']}"):
            if annotation["indexed"] and (annotation.get("description") or "").strip():
                return cast(JsonObject, annotation)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="重新入库与失效演示（编辑失效 + 全量重建）")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    _request(args.base_url, "GET", "/api/health")
    print(f"[OK] 后端服务可达：{args.base_url}")

    record = _find_indexed_record(args.base_url)
    if record is None:
        print("[FAIL] 库中无已入库素材；请先运行 scripts/demo_auto_ingest.py 产出一条")
        sys.exit(1)
    record_id = record["id"]
    old_description = (record["description"] or "").strip()
    print(f"[OK] 选定已入库记录 #{record_id}（{record['file_name']}）：{old_description}")

    # 0. 基线：旧描述可检索命中
    if not _hits_record(_search(args.base_url, old_description), record_id):
        print(f"[FAIL] 基线查询「{old_description}」未命中记录 #{record_id}")
        sys.exit(1)
    print(f"[OK] 基线：查询「{old_description}」命中记录 #{record_id}")

    # 1. 编辑失效：改描述后 indexed 失效，旧内容不再可检索
    new_description = f"{old_description}（人工修订）"
    edited = _request(
        args.base_url, "PATCH", f"/api/annotations/video/{record_id}",
        body={"description": new_description},
    )
    if edited["indexed"] is not False or edited["description"] != new_description:
        print(f"[FAIL] 编辑后 indexed 未失效或描述未更新：{edited}")
        sys.exit(1)
    if _hits_record(_search(args.base_url, old_description), record_id):
        print(f"[FAIL] 编辑失效后旧描述「{old_description}」仍可检索到记录 #{record_id}")
        sys.exit(1)
    print(f"[OK] 编辑失效：描述更新为「{new_description}」，indexed=false，"
          "旧索引内容已清除（旧描述查询不再命中）")

    # 2. 单条重新入库：同一入库入口重新入库并置回 indexed
    outcome = _request(args.base_url, "POST", f"/api/knowledge/ingest/{record_id}")
    if outcome["status"] != "indexed" or outcome["indexed"] is not True:
        print(f"[FAIL] 单条重新入库未成功：{outcome}")
        sys.exit(1)
    if not _hits_record(_search(args.base_url, new_description), record_id):
        print(f"[FAIL] 重新入库后新描述「{new_description}」未命中记录 #{record_id}")
        sys.exit(1)
    print(f"[OK] 单条重新入库：记录 #{record_id} 置回 indexed，新描述可检索命中")

    # 3. 批量重新入库：全量重建，重建结果可观察
    summary = _request(args.base_url, "POST", "/api/knowledge/reingest")
    print(f"[OK] 批量重新入库完成：参与重建 {summary['total']} 条，"
          f"入库 {summary['indexed']} 条，跳过 {summary['skipped']} 条，"
          f"失败 {summary['failed']} 条")
    if summary["failed"] > 0:
        print("[WARN] 存在重新入库失败记录，可修复后再次调用本入口续建")
    if not _hits_record(_search(args.base_url, new_description), record_id):
        print(f"[FAIL] 全量重建后记录 #{record_id} 不可检索")
        sys.exit(1)

    print("[OK] 演示路径闭环：编辑失效 → 单条重新入库 → 批量重新入库")
    print("提示：嵌入模型维度变化（如升级 bge-m3）的操作路径为")
    print("      PUT /api/settings/embedding_model 改为新模型完整仓库标识，")
    print("      再 POST /api/knowledge/reingest 全量重建（自动清空旧维度向量）。")


if __name__ == "__main__":
    main()
