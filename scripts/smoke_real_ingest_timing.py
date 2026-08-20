"""
P1 工单 06 手工冒烟脚本：真实嵌入模型端到端入库耗时留档。

与基准脚本（scripts/bench_ingest_scale.py）的分工：基准用确定性假嵌入器
测管线吞吐下限并可反复回归；本脚本用真实 sentence-transformers 模型
（默认 BAAI/bge-small-zh-v1.5）端到端入库一小批合成记录，把"模型加载 +
真实嵌入 + 双路落盘"的完整耗时记录留档。手工冒烟用途，不进入自动化测试。

冒烟同样建在专用 bench 库（默认 .scratch/p1-knowledge-base/bench/real-smoke.db，
每次运行清空重建），不触碰真实业务库；入库后做一次检索往返验证。

环境提示（沙箱/首次下载场景）：
- 模型名必须用完整仓库标识（短名首次下载会 401，见 P1 工单 04 留档）；
- HF 缓存不可写或需复用工作区缓存时先设 HF_HOME，例如 PowerShell：
      $env:HF_HOME = ".scratch\\hf-cache"

用法：
    py -3.13 scripts/smoke_real_ingest_timing.py
    py -3.13 scripts/smoke_real_ingest_timing.py --records 20 --model BAAI/bge-m3
"""
import argparse
import sys
import time
from pathlib import Path

# 允许 `python scripts/smoke_real_ingest_timing.py` 直接运行
_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy.orm import sessionmaker

from bench_ingest_scale import (
    DEFAULT_BENCH_DB,
    make_bench_engine,
    seed_synthetic_dataset,
    summarize_outcomes,
    verify_index_counts,
)
from web.backend.services.knowledge.embedder import (
    DEFAULT_EMBEDDING_MODEL,
    SentenceTransformerEmbedder,
)
from web.backend.services.knowledge.fts_store import SqliteFTSStore
from web.backend.services.knowledge.query import KnowledgeQuery
from web.backend.services.knowledge.service import KnowledgeService
from web.backend.services.knowledge.vector_store import SqliteVecVectorStore

#: 真实冒烟专用库（与假嵌入器基准库分开）
DEFAULT_REAL_SMOKE_DB = DEFAULT_BENCH_DB.parent / "real-smoke.db"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="真实嵌入模型端到端入库耗时冒烟（手工留档，不入自动化测试）"
    )
    parser.add_argument("--records", type=int, default=10,
                        help="冒烟记录数（默认 10，小规模留档即可）")
    parser.add_argument("--model", default=DEFAULT_EMBEDDING_MODEL,
                        help="嵌入模型完整仓库标识（默认 BAAI/bge-small-zh-v1.5）")
    parser.add_argument("--seed", type=int, default=20260811,
                        help="合成数据集种子（与基准脚本默认一致）")
    parser.add_argument("--db", default=str(DEFAULT_REAL_SMOKE_DB),
                        help="专用冒烟库路径（每次运行清空重建）")
    args = parser.parse_args()

    db_path = Path(args.db)
    print(f"[..] 冒烟库（每次运行清空重建，不触碰真实业务库）：{db_path}")
    engine = make_bench_engine(db_path)
    db = sessionmaker(autocommit=False, autoflush=False, bind=engine)()

    t0 = time.perf_counter()
    task_ids, stats = seed_synthetic_dataset(db, args.records, args.records, args.seed)
    gen_seconds = time.perf_counter() - t0
    print(
        f"[OK] 合成数据集就绪：{stats.records} 条记录 / {stats.segments} 个分段"
        f"（预期向量 {stats.expected_vectors} 条），耗时 {gen_seconds:.2f}s"
    )

    embedder = SentenceTransformerEmbedder(args.model)
    t0 = time.perf_counter()
    dimension = embedder.dimension()  # 首次真实接触模型：触发下载/加载
    load_seconds = time.perf_counter() - t0
    print(
        f"[OK] 模型 '{args.model}' 加载完成，向量维度 {dimension}，"
        f"加载耗时 {load_seconds:.1f}s（首次下载会显著更长）"
    )

    service = KnowledgeService(
        embedder=embedder,
        vector_store=SqliteVecVectorStore(db_path, dimension=dimension),
        fts_store=SqliteFTSStore(db_path),
    )

    load_done = time.perf_counter()
    outcomes = []
    for task_id in task_ids:
        outcomes.extend(service.ingest_task(db, task_id))
    ingest_seconds = time.perf_counter() - load_done

    outcome_summary = summarize_outcomes(outcomes)
    counts = verify_index_counts(db_path, db)

    # 检索往返验证：语义查询应能命中合成记录
    probe = "夜间监控画面有车辆经过"
    t0 = time.perf_counter()
    results = service.search(db, KnowledgeQuery.create(query=probe, limit=5))
    probe_ms = (time.perf_counter() - t0) * 1000.0

    print("\n========== 真实模型冒烟结果 ==========")
    print(f"model: {args.model}")
    print(f"model_load_seconds: {load_seconds:.2f}")
    print(f"records: {stats.records} / expected_vectors: {stats.expected_vectors}")
    print(f"ingest_seconds: {ingest_seconds:.2f}（不含模型加载）")
    print(f"records_per_second: {stats.records / ingest_seconds:.2f}")
    print(
        f"indexed: {outcome_summary['indexed']} / skipped: {outcome_summary['skipped']}"
        f" / failed: {outcome_summary['failed']}"
    )
    print(f"vector_rows: {counts['vector_rows']} / fts_rows: {counts['fts_rows']}")
    print(f"search_probe_ms: {probe_ms:.1f}（查询「{probe}」命中 {len(results)} 条）")
    db.close()
    engine.dispose()

    consistent = (
        outcome_summary["indexed"] == stats.records
        and outcome_summary["failed"] == 0
        and counts["vector_rows"] == stats.expected_vectors
        and counts["fts_rows"] == stats.expected_vectors
    )
    if not consistent:
        print("[FAIL] 真实模型冒烟入库计数不一致")
        sys.exit(1)
    if not results:
        print("[FAIL] 检索往返验证无命中")
        sys.exit(1)
    print("[OK] 真实嵌入模型端到端入库冒烟通过")


if __name__ == "__main__":
    main()
