"""
P1 工单 06 基准脚本：万级规模合成数据集的批量入库吞吐基准。

口径（落档于 .scratch/p1-knowledge-base/benchmark-baseline.md）：
- 确定性假嵌入器（哈希派生向量，不下载模型、不触网），隔离嵌入耗时，
  只测"嵌入结果 → 双粒度向量 + FTS5 落盘 → indexed 置位"的管线吞吐下限；
- 合成数据集固定种子生成（万级标注记录、每记录 5~9 个分段，向量总量
  落在设计规模 5~15 万区间），同一种子重复运行数据集完全一致，结果可比；
- 入库走生产路径 KnowledgeService.ingest_task（任务完成后的自动入库入口），
  真实 sqlite-vec + FTS5 旁路索引，库文件建在专用 bench 目录（默认
  .scratch/p1-knowledge-base/bench/），每次运行先清空重建，不触碰真实业务库；
- 入库完成后校验向量/FTS 行数与 indexed 置位计数，并做小规模检索延迟探针。

真实嵌入模型的端到端耗时不在此脚本内：见 scripts/smoke_real_ingest_timing.py
（手工冒烟，不进入自动化测试）。

用法：
    py -3.13 scripts/bench_ingest_scale.py                # 万级全量基准
    py -3.13 scripts/bench_ingest_scale.py --quick        # 500 条快速自检
    py -3.13 scripts/bench_ingest_scale.py --records 20000 --seed 20260811
"""
import argparse
import hashlib
import json
import random
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

# 允许 `python scripts/bench_ingest_scale.py` 直接运行（仓库根入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, func, insert, select
from sqlalchemy.orm import Session, sessionmaker

from web.backend.database import DB_PATH
from web.backend.models import Base, Task, VideoAnnotationRecord
from web.backend.services.knowledge.embedder import BaseEmbedder
from web.backend.services.knowledge.fts_store import FTS_TABLE, SqliteFTSStore
from web.backend.services.knowledge.query import KnowledgeQuery
from web.backend.services.knowledge.service import (
    INGEST_FAILED,
    INGEST_INDEXED,
    INGEST_SKIPPED,
    KnowledgeService,
)
from web.backend.services.knowledge.vector_store import (
    SqliteVecVectorStore,
    VECTOR_TABLE,
)

#: 默认基准库位置（工作区 scratch 目录，*.db 已被 .gitignore 忽略）
DEFAULT_BENCH_DB = (
    Path(__file__).resolve().parent.parent
    / ".scratch" / "p1-knowledge-base" / "bench" / "bench.db"
)

#: 合成数据集词汇池（固定内容 + 固定种子 = 可重复数据集）
_SCENES = ["夜间监控画面", "日间街景", "园区出入口", "路口监控", "地下车库"]
_SUBJECTS = ["车辆", "行人", "电动车", "货车", "自行车"]
_ACTIONS = ["经过大门", "驶入停车场", "横穿马路", "减速让行", "快速通过"]
_EXTRAS = ["光线昏暗", "车流稀疏", "画面清晰", "有短暂停留", "随后画面恢复静止"]
_TAG_POOL = ["vehicle_movement", "night", "gate", "pedestrian", "surveillance"]

#: 每条记录的分段数区间（均值约 7：万级记录 → 约 8 万向量，覆盖设计规模）
MIN_SEGMENTS = 5
MAX_SEGMENTS = 9


class HashFakeEmbedder(BaseEmbedder):
    """确定性假嵌入器：向量由文本 SHA-256 哈希派生。

    同一文本在任何平台、任何次运行都得到同一向量（可重复基准的前提）；
    计算开销远小于真实推理，基准测的是管线与存储吞吐而非嵌入耗时。
    """

    def __init__(self, dimension: int = 512):
        if dimension <= 0:
            raise ValueError(f"向量维度必须为正整数: {dimension}")
        self._dimension = dimension

    @property
    def model_name(self) -> str:
        return f"hash-fake-{self._dimension}d"

    def embed(self, texts: List[str]) -> List[List[float]]:
        return [self._embed_one(text) for text in texts]

    def dimension(self) -> int:
        return self._dimension

    def _embed_one(self, text: str) -> List[float]:
        seed = int.from_bytes(
            hashlib.sha256(text.encode("utf-8")).digest()[:8], "big"
        )
        rng = random.Random(seed)
        vector = [rng.uniform(-1.0, 1.0) for _ in range(self._dimension)]
        norm = sum(x * x for x in vector) ** 0.5 or 1.0
        return [x / norm for x in vector]


@dataclass(frozen=True)
class DatasetStats:
    """合成数据集规模（基准报告的一部分）。"""

    records: int
    tasks: int
    segments: int

    @property
    def expected_vectors(self) -> int:
        # 双粒度：每记录 1 条视频级向量 + 每分段 1 条分段级向量
        return self.records + self.segments


def make_bench_engine(db_path: Path):
    """为专用基准库建引擎与表（全新文件，不触碰真实业务库）。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    return engine


def seed_synthetic_dataset(
    db: Session, records: int, records_per_task: int, seed: int
) -> Tuple[List[int], DatasetStats]:
    """按固定种子生成合成任务与标注记录（Core 批量插入），返回任务 ID 列表。"""
    rng = random.Random(seed)
    total_segments = 0
    task_ids: List[int] = []
    task_count = (records + records_per_task - 1) // records_per_task
    for task_index in range(task_count):
        db.execute(
            insert(Task).values(
                name=f"bench-task-{task_index:04d}",
                status="completed",
                total_videos=min(records_per_task, records - task_index * records_per_task),
                processed_videos=min(records_per_task, records - task_index * records_per_task),
                successful_videos=min(records_per_task, records - task_index * records_per_task),
            )
        )
        db.commit()
        task_ids.append(db.execute(select(func.max(Task.id))).scalar_one())

    batch: List[Dict] = []
    for i in range(records):
        task_id = task_ids[i // records_per_task]
        duration = round(rng.uniform(10.0, 120.0), 1)
        scene, subject, action, extra = (
            rng.choice(_SCENES), rng.choice(_SUBJECTS),
            rng.choice(_ACTIONS), rng.choice(_EXTRAS),
        )
        tags = rng.sample(_TAG_POOL, k=rng.randint(1, 3))
        segment_count = rng.randint(MIN_SEGMENTS, MAX_SEGMENTS)
        total_segments += segment_count
        boundaries = sorted(
            round(rng.uniform(0.0, duration), 1) for _ in range(segment_count - 1)
        )
        edges = [0.0] + boundaries + [duration]
        segments = []
        for j in range(segment_count):
            seg_subject, seg_action = rng.choice(_SUBJECTS), rng.choice(_ACTIONS)
            segments.append({
                "start_seconds": edges[j],
                "end_seconds": edges[j + 1],
                "description": (
                    f"{seg_subject}{seg_action}（素材编号 {i:05d} 第 {j} 段）"
                ),
            })
        batch.append({
            "task_id": task_id,
            "file_path": f"bench/input/bench_video_{i:05d}.mp4",
            "file_name": f"bench_video_{i:05d}.mp4",
            "status": "completed",
            "description": (
                f"{scene}，{subject}{action}，{extra}（素材编号 {i:05d}）。"
            ),
            "tags": tags,
            "duration_seconds": duration,
            "segments": segments,
            "indexed": False,
        })
        if len(batch) >= 1000:
            db.execute(insert(VideoAnnotationRecord), batch)
            db.commit()
            batch = []
    if batch:
        db.execute(insert(VideoAnnotationRecord), batch)
        db.commit()
    return task_ids, DatasetStats(records, task_count, total_segments)


def build_bench_service(db_path: Path, dimension: int) -> KnowledgeService:
    """组装基准用知识库服务：假嵌入器 + 真实 sqlite-vec / FTS5 存储。"""
    return KnowledgeService(
        embedder=HashFakeEmbedder(dimension),
        vector_store=SqliteVecVectorStore(db_path, dimension=dimension),
        fts_store=SqliteFTSStore(db_path),
    )


def summarize_outcomes(outcomes) -> Dict[str, int]:
    """入库结果按状态常量统计三类计数（基准与真实模型冒烟共用）。"""
    return {
        "indexed": sum(1 for o in outcomes if o.status == INGEST_INDEXED),
        "skipped": sum(1 for o in outcomes if o.status == INGEST_SKIPPED),
        "failed": sum(1 for o in outcomes if o.status == INGEST_FAILED),
    }


def snapshot_business_db() -> Tuple[bool, int, int]:
    """真实业务库快照（存在性、字节数、修改时间）：验证基准不污染业务库。"""
    if not DB_PATH.exists():
        return False, 0, 0
    stat = DB_PATH.stat()
    return True, stat.st_size, stat.st_mtime_ns


def verify_index_counts(db_path: Path, db: Session) -> Dict[str, int]:
    """入库后校验：向量行数、FTS 行数与 indexed 置位计数。"""
    import sqlite_vec

    with sqlite3.connect(str(db_path)) as conn:
        # vec0 虚拟表需加载 sqlite-vec 扩展才能查询
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        vector_rows = conn.execute(f"SELECT COUNT(*) FROM {VECTOR_TABLE}").fetchone()[0]
        fts_rows = conn.execute(f"SELECT COUNT(*) FROM {FTS_TABLE}").fetchone()[0]
    indexed_count = db.execute(
        select(func.count(VideoAnnotationRecord.id)).where(
            VideoAnnotationRecord.indexed == True  # noqa: E712
        )
    ).scalar_one()
    return {"vector_rows": vector_rows, "fts_rows": fts_rows, "indexed": indexed_count}


def search_latency_probe(service: KnowledgeService, db: Session) -> float:
    """小规模检索延迟探针：固定查询集在满载索引上的平均耗时（毫秒）。"""
    probes = ["夜间有车辆经过", "素材编号 00042", "行人横穿马路"]
    start = time.perf_counter()
    for query in probes:
        service.search(db, KnowledgeQuery.create(query=query, limit=10))
    return (time.perf_counter() - start) * 1000.0 / len(probes)


def run_benchmark(args: argparse.Namespace) -> Dict:
    db_path = Path(args.db)
    print(f"[..] 基准库（每次运行清空重建，不触碰真实业务库）：{db_path}")
    business_before = snapshot_business_db()
    engine = make_bench_engine(db_path)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = session_factory()

    t0 = time.perf_counter()
    task_ids, stats = seed_synthetic_dataset(
        db, args.records, args.records_per_task, args.seed
    )
    gen_seconds = time.perf_counter() - t0
    print(
        f"[OK] 合成数据集就绪：{stats.records} 条标注记录 / {stats.tasks} 个任务 / "
        f"{stats.segments} 个分段（预期向量 {stats.expected_vectors} 条，"
        f"种子 {args.seed}），耗时 {gen_seconds:.1f}s"
    )

    service = build_bench_service(db_path, args.dimension)
    outcomes = []
    t0 = time.perf_counter()
    for done, task_id in enumerate(task_ids, start=1):
        outcomes.extend(service.ingest_task(db, task_id))
        if done % 10 == 0 or done == len(task_ids):
            elapsed = time.perf_counter() - t0
            processed = done * args.records_per_task
            rate = (done * args.records_per_task) / elapsed if elapsed > 0 else 0.0
            print(
                f"[..] 进度 {done}/{len(task_ids)} 个任务（约 {min(processed, args.records)}"
                f"/{args.records} 条）：{elapsed:.1f}s，{rate:.1f} 条/秒"
            )
    ingest_seconds = time.perf_counter() - t0

    outcome_summary = summarize_outcomes(outcomes)
    counts = verify_index_counts(db_path, db)
    probe_ms = (
        search_latency_probe(service, db) if not args.skip_search_probe else float("nan")
    )
    db.close()
    engine.dispose()
    business_unchanged = snapshot_business_db() == business_before

    report = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "records": stats.records,
        "tasks": stats.tasks,
        "segments": stats.segments,
        "expected_vectors": stats.expected_vectors,
        "dimension": args.dimension,
        "seed": args.seed,
        "embedder": f"hash-fake-{args.dimension}d",
        "gen_seconds": round(gen_seconds, 2),
        "ingest_seconds": round(ingest_seconds, 2),
        "records_per_second": round(stats.records / ingest_seconds, 1),
        "vectors_per_second": round(stats.expected_vectors / ingest_seconds, 1),
        "indexed": outcome_summary["indexed"],
        "skipped": outcome_summary["skipped"],
        "failed": outcome_summary["failed"],
        "vector_rows": counts["vector_rows"],
        "fts_rows": counts["fts_rows"],
        "db_size_mb": round(db_path.stat().st_size / (1024 * 1024), 1),
        "search_probe_avg_ms": round(probe_ms, 1),
        "business_db_unchanged": business_unchanged,
        "budget_seconds": args.budget_seconds,
    }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="知识库万级规模入库吞吐基准")
    parser.add_argument("--records", type=int, default=10000,
                        help="合成标注记录数（默认 10000，万级口径）")
    parser.add_argument("--records-per-task", type=int, default=200,
                        help="每个合成任务的记录数（默认 200）")
    parser.add_argument("--seed", type=int, default=20260811,
                        help="数据集随机种子（固定则数据集可复现）")
    parser.add_argument("--dimension", type=int, default=512,
                        help="假嵌入器维度（默认 512，同 bge-small-zh-v1.5）")
    parser.add_argument("--db", default=str(DEFAULT_BENCH_DB),
                        help="专用基准库路径（默认 .scratch/p1-knowledge-base/bench/bench.db）")
    parser.add_argument("--budget-seconds", type=float, default=1800.0,
                        help="万级入库耗时预算，超出即判不达标（默认 1800：空闲机器实测"
                             "约 13~22 分钟，机器状态差异可达 ±50%%，预算按后台一次性"
                             "管线口径放宽）")
    parser.add_argument("--probe-budget-ms", type=float, default=300.0,
                        help="满载索引检索探针平均延迟预算（毫秒，默认 300）")
    parser.add_argument("--quick", action="store_true",
                        help="快速自检：500 条记录")
    parser.add_argument("--skip-search-probe", action="store_true",
                        help="跳过检索延迟探针")
    parser.add_argument("--report", default=None,
                        help="可选：把结果 JSON 写入指定路径")
    args = parser.parse_args()
    if args.quick:
        args.records = 500
        args.records_per_task = 100

    report = run_benchmark(args)

    consistent = (
        report["indexed"] == report["records"]
        and report["failed"] == 0
        and report["vector_rows"] == report["expected_vectors"]
        and report["fts_rows"] == report["expected_vectors"]
    )
    # 耗时预算按记录数线性折算：只作 quick 模式的 sanity 上限，吞吐随规模
    # 二次衰减（见 benchmark-baseline.md），quick 不构成吞吐口径
    scaled_budget = args.budget_seconds * report["records"] / 10000.0
    within_budget = report["ingest_seconds"] <= scaled_budget
    probe_ok = (
        args.skip_search_probe
        or report["search_probe_avg_ms"] <= args.probe_budget_ms
    )

    print("\n========== 基准结果 ==========")
    for key, value in report.items():
        print(f"{key}: {value}")
    print(f"counts_consistent: {consistent}")
    print(
        f"within_budget({scaled_budget:.0f}s): {within_budget}"
    )
    if not args.skip_search_probe:
        print(f"probe_within_budget({args.probe_budget_ms:.0f}ms): {probe_ok}")
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"report_written: {args.report}")

    if not report["business_db_unchanged"]:
        print("[FAIL] 真实业务库在基准运行期间发生变化（隔离被破坏）")
        sys.exit(1)
    if not consistent:
        print("[FAIL] 入库计数不一致（indexed/向量行/FTS 行与预期不符）")
        sys.exit(1)
    if not within_budget:
        print("[FAIL] 入库耗时超出预算口径")
        sys.exit(1)
    if not probe_ok:
        print("[FAIL] 检索探针平均延迟超出预算口径")
        sys.exit(1)
    print("[OK] 万级规模入库吞吐达标，计数一致，业务库未被污染")


if __name__ == "__main__":
    main()
