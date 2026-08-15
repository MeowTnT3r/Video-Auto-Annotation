"""
P1 工单 04 演示脚本：混合检索（三路召回 + RRF 融合 + 元数据过滤）。

端到端凭证：对库中已入库（indexed=true）的素材，用语义查询与精确
关键词查询各命中一次（每条结果标明命中的召回路 sources），并验证
标签/时长过滤参数生效、分段级命中携带起止秒数与描述。

前置：
- 后端服务已启动（默认 http://127.0.0.1:8000，python run_web.py）
- 库中已有入库素材；没有时先跑 scripts/demo_auto_ingest.py 产出一条

用法：
    python scripts/demo_hybrid_search.py [--base-url URL]
                                         [--semantic-query 语义查询文本]
                                         [--keyword-query 精确关键词]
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
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"[FAIL] {method} {path} -> HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"[FAIL] 无法连接 {url}: {e.reason}\n请先启动后端：python run_web.py")
        sys.exit(1)


def _search(base_url: str, query: str, **params) -> dict:
    query_params = {"q": query}
    query_params.update(params)
    encoded = urllib.parse.urlencode(query_params, doseq=True)
    return cast(JsonObject, _request(base_url, "GET", f"/api/search?{encoded}"))


def _find_indexed_record(base_url: str) -> Optional[dict]:
    """遍历任务找一条已入库（indexed=true）的标注记录。"""
    tasks = _request(base_url, "GET", "/api/tasks")["tasks"]
    for task in tasks:
        for annotation in _request(base_url, "GET", f"/api/annotations/task/{task['id']}"):
            if annotation["indexed"]:
                return cast(JsonObject, annotation)
    return None


def _print_hits(hits: list) -> None:
    for item in hits:
        suffix = (
            f"，分段 #{item['segment_index']}"
            f"（{item['start_seconds']:.1f}s ~ {item['end_seconds']:.1f}s："
            f"{item['segment_description']}）"
            if item["granularity"] == "segment" and item["start_seconds"] is not None
            else ""
        )
        print(f"     - #{item['annotation_id']} {item['file_name']} "
              f"{item['granularity']} 级{suffix} "
              f"融合分 {item['relevance']:.4f} 召回路 {'+'.join(item['sources'])}")


def main() -> None:
    parser = argparse.ArgumentParser(description="混合检索演示（双路召回 + RRF + 过滤）")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--semantic-query", default=None,
                        help="语义查询文本（缺省用目标记录自己的描述）")
    parser.add_argument("--keyword-query", default=None,
                        help="精确关键词（缺省取目标记录描述的前 4 个字符）")
    args = parser.parse_args()

    _request(args.base_url, "GET", "/api/health")
    print(f"[OK] 后端服务可达：{args.base_url}")

    record = _find_indexed_record(args.base_url)
    if record is None:
        print("[FAIL] 库中无已入库素材；请先运行 scripts/demo_auto_ingest.py 产出一条")
        sys.exit(1)
    record_id = record["id"]
    description = (record.get("description") or "").strip()
    print(f"[OK] 选定已入库记录 #{record_id}（{record['file_name']}）：{description}")

    # 1. 语义查询命中一次（自然语言，向量路为主）
    semantic_query = args.semantic_query or description
    semantic = _search(args.base_url, semantic_query, limit=20)
    semantic_hits = [i for i in semantic["results"] if i["annotation_id"] == record_id]
    if not semantic_hits:
        print(f"[FAIL] 语义查询「{semantic_query}」未命中记录 #{record_id}")
        sys.exit(1)
    print(f"[OK] 语义查询「{semantic_query}」命中记录 #{record_id} 共 {len(semantic_hits)} 条：")
    _print_hits(semantic_hits)

    # 2. 精确关键词查询命中一次（关键词路为主，需 ≥3 字符）
    keyword_query = args.keyword_query or description[:4]
    if len(keyword_query) < 3:
        print(f"[FAIL] 关键词「{keyword_query}」不足 3 字符，trigram 无法召回；"
              "请用 --keyword-query 指定")
        sys.exit(1)
    keyword = _search(args.base_url, keyword_query, limit=20)
    keyword_hits = [i for i in keyword["results"] if i["annotation_id"] == record_id]
    if not keyword_hits:
        print(f"[FAIL] 关键词查询「{keyword_query}」未命中记录 #{record_id}")
        sys.exit(1)
    if not any("fts" in i["sources"] for i in keyword_hits):
        print(f"[FAIL] 关键词查询「{keyword_query}」的命中未经过关键词召回路（sources 缺 fts）")
        sys.exit(1)
    print(f"[OK] 关键词查询「{keyword_query}」命中记录 #{record_id} 共 {len(keyword_hits)} 条：")
    _print_hits(keyword_hits)

    # 3. 过滤参数生效：标签与时长区间收敛结果
    filter_params = {}
    if record.get("tags"):
        filter_params["tags"] = [record["tags"][0]]
        filtered = _search(args.base_url, semantic_query, limit=20, **filter_params)
        if not any(i["annotation_id"] == record_id for i in filtered["results"]):
            print(f"[FAIL] 标签过滤 tags={filter_params['tags']} 后记录 #{record_id} 丢失")
            sys.exit(1)
        print(f"[OK] 标签过滤 tags={filter_params['tags']}：记录 #{record_id} 仍在结果中")
    else:
        print("[WARN] 记录无标签，标签过滤未验证；建议换用带标签的素材重跑")
    duration = record.get("duration_seconds")
    if duration:
        in_range = _search(
            args.base_url, semantic_query, limit=20,
            min_duration=max(duration - 1.0, 0.0), max_duration=duration + 1.0,
        )
        if not any(i["annotation_id"] == record_id for i in in_range["results"]):
            print(f"[FAIL] 时长区间 [{duration - 1.0}, {duration + 1.0}] 内记录 #{record_id} 丢失")
            sys.exit(1)
        out_range = _search(
            args.base_url, semantic_query, limit=20, min_duration=duration + 3600.0,
        )
        if any(i["annotation_id"] == record_id for i in out_range["results"]):
            print(f"[FAIL] 时长下限 {duration + 3600.0}s 未能排除记录 #{record_id}")
            sys.exit(1)
        print(f"[OK] 时长过滤生效：区间内保留、区间外（min_duration={duration + 3600.0}）排除")
    else:
        print("[WARN] 记录无时长，时长过滤未验证；建议换用带时长的素材重跑")

    print("[OK] 演示路径闭环：语义与关键词双路各命中一次，过滤参数生效，"
          "每条结果标明命中召回路")


if __name__ == "__main__":
    main()
