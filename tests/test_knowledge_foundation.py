"""
P1 工单 01 — 嵌入与向量存储地基测试。

- 接缝 1：嵌入器抽象由确定性假模型驱动——不下载真实模型、不触网
  （monkeypatch sentence_transformers.SentenceTransformer）；模型名取自
  Setting 表 embedding_model 键，缺省 BAAI/bge-small-zh-v1.5；首次使用才加载、
  进程内按模型名单例复用。
- 接缝 2：真实 sqlite-vec 扩展最小往返集成——用确定性假向量验证双粒度
  （视频级/分段级）写入/top-k 查询/删除往返，向量记录携带标注记录标识、
  粒度与分段序号。
"""
import os
import sys
import warnings

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from web.backend.models import Setting
from web.backend.services.knowledge.embedder import (
    DEFAULT_EMBEDDING_MODEL,
    SETTING_KEY_EMBEDDING_MODEL,
    EmbedderError,
    SentenceTransformerEmbedder,
    get_embedder,
    get_embedder_by_name,
    get_embedding_model_name,
    reset_embedder_cache,
)
from web.backend.services.knowledge.vector_store import (
    GRANULARITY_SEGMENT,
    GRANULARITY_VIDEO,
    SqliteVecVectorStore,
    VectorRecord,
    VectorStoreError,
)

sqlite_vec = pytest.importorskip("sqlite_vec")


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库（Setting 表读写用），返回 session 工厂。"""
    db_path = tmp_path / "test_knowledge.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    db_module.init_db()
    yield factory
    engine.dispose()


def _put_setting(factory, key, value):
    db = factory()
    try:
        db.add(Setting(key=key, value=value))
        db.commit()
    finally:
        db.close()


class _FakeSentenceTransformer:
    """确定性假模型：按文本首字符索引生成独热向量，记录加载次数。"""

    init_calls = []

    def __init__(self, model_name, **kwargs):
        _FakeSentenceTransformer.init_calls.append(model_name)
        self.model_name = model_name

    def encode(self, texts, **kwargs):
        return [[float(text[0] == c) for c in "abc"] for text in texts]

    def get_sentence_embedding_dimension(self):
        warnings.warn(
            "get_sentence_embedding_dimension is deprecated",
            FutureWarning,
            stacklevel=2,
        )
        return 3

    def get_embedding_dimension(self):
        return 3


@pytest.fixture
def fake_st(monkeypatch):
    _FakeSentenceTransformer.init_calls = []
    import sentence_transformers

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", _FakeSentenceTransformer)
    return _FakeSentenceTransformer


@pytest.fixture(autouse=True)
def _clean_embedder_registry():
    reset_embedder_cache()
    yield
    reset_embedder_cache()


class TestEmbeddingModelSetting:
    """模型名只经 Setting 表配置；缺失或非法配置必须明确失败。"""

    def test_missing_setting_raises_explicit_error(self, file_db):
        db = file_db()
        try:
            with pytest.raises(EmbedderError, match="embedding_model.*缺失"):
                get_embedding_model_name(db)
        finally:
            db.close()

    def test_model_name_from_setting_table(self, file_db):
        _put_setting(file_db, SETTING_KEY_EMBEDDING_MODEL, "bge-m3")
        db = file_db()
        try:
            assert get_embedding_model_name(db) == "bge-m3"
        finally:
            db.close()

    def test_blank_setting_value_raises_explicit_error(self, file_db):
        _put_setting(file_db, SETTING_KEY_EMBEDDING_MODEL, "  ")
        db = file_db()
        try:
            with pytest.raises(EmbedderError, match="embedding_model.*非法"):
                get_embedding_model_name(db)
        finally:
            db.close()

    def test_get_embedder_uses_configured_model_name(self, file_db, fake_st):
        _put_setting(file_db, SETTING_KEY_EMBEDDING_MODEL, "bge-m3")
        db = file_db()
        try:
            embedder = get_embedder(db)
            assert embedder.model_name == "bge-m3"
            # 工厂只分配实例，加载推迟到首次使用
            assert fake_st.init_calls == []
        finally:
            db.close()


class TestEmbedderLazyLoading:
    """首次使用才加载模型；加载失败给出明确错误。"""

    def test_construction_does_not_load_model(self, fake_st):
        SentenceTransformerEmbedder("bge-small-zh-v1.5")
        assert fake_st.init_calls == []

    def test_first_embed_loads_model_and_returns_vectors(self, fake_st):
        embedder = SentenceTransformerEmbedder("bge-small-zh-v1.5")
        vectors = embedder.embed(["abc", "bbb"])
        assert fake_st.init_calls == ["bge-small-zh-v1.5"]
        assert vectors == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]

    def test_model_reused_on_subsequent_embeds(self, fake_st):
        embedder = SentenceTransformerEmbedder("bge-small-zh-v1.5")
        embedder.embed(["abc"])
        embedder.embed(["bbb"])
        assert fake_st.init_calls == ["bge-small-zh-v1.5"]

    def test_embed_empty_list_returns_empty_without_loading(self, fake_st):
        embedder = SentenceTransformerEmbedder("bge-small-zh-v1.5")
        assert embedder.embed([]) == []
        assert fake_st.init_calls == []

    def test_dimension_triggers_load_and_reports_model_dimension(self, fake_st):
        embedder = SentenceTransformerEmbedder("bge-small-zh-v1.5")
        with warnings.catch_warnings():
            warnings.simplefilter("error", FutureWarning)
            assert embedder.dimension() == 3
        assert fake_st.init_calls == ["bge-small-zh-v1.5"]

    def test_dimension_supports_legacy_sentence_transformer_api(self):
        class LegacyDimensionModel:
            def get_sentence_embedding_dimension(self):
                return 3

        embedder = SentenceTransformerEmbedder("legacy-model")
        embedder._model = LegacyDimensionModel()

        assert embedder.dimension() == 3

    def test_load_failure_raises_embedder_error_and_can_retry(self, monkeypatch, fake_st):
        import sentence_transformers

        def _broken(*args, **kwargs):
            raise OSError("model download failed")

        monkeypatch.setattr(sentence_transformers, "SentenceTransformer", _broken)
        embedder = SentenceTransformerEmbedder("bge-small-zh-v1.5")
        with pytest.raises(EmbedderError):
            embedder.embed(["abc"])
        # 加载失败不缓存半成品：问题修复后再次调用可重试加载
        monkeypatch.setattr(sentence_transformers, "SentenceTransformer", _FakeSentenceTransformer)
        assert embedder.embed(["abc"]) == [[1.0, 0.0, 0.0]]


class TestEmbedderSingleton:
    """进程内按模型名复用实例；不同模型名互不串用。"""

    def test_same_model_name_returns_same_instance(self, file_db):
        _put_setting(file_db, SETTING_KEY_EMBEDDING_MODEL, DEFAULT_EMBEDDING_MODEL)
        db = file_db()
        try:
            assert get_embedder(db) is get_embedder(db)
        finally:
            db.close()

    def test_different_model_names_get_distinct_instances(self):
        a = get_embedder_by_name("bge-small-zh-v1.5")
        b = get_embedder_by_name("bge-m3")
        assert a is not b
        assert a is get_embedder_by_name("bge-small-zh-v1.5")


def _dual_granularity_records():
    """确定性假向量：annotation 1 双粒度 + annotation 2 分段级。"""
    return [
        VectorRecord(
            annotation_id=1,
            granularity=GRANULARITY_VIDEO,
            segment_index=None,
            vector=[1.0, 0.0, 0.0, 0.0],
        ),
        VectorRecord(
            annotation_id=1,
            granularity=GRANULARITY_SEGMENT,
            segment_index=0,
            vector=[0.9, 0.1, 0.0, 0.0],
        ),
        VectorRecord(
            annotation_id=1,
            granularity=GRANULARITY_SEGMENT,
            segment_index=1,
            vector=[0.0, 1.0, 0.0, 0.0],
        ),
        VectorRecord(
            annotation_id=2,
            granularity=GRANULARITY_SEGMENT,
            segment_index=0,
            vector=[0.0, 0.0, 1.0, 0.0],
        ),
    ]


class TestSqliteVecRoundTrip:
    """接缝 2：真实 sqlite-vec 扩展上的双粒度写入/查询/删除往返。"""

    def _make_store(self, tmp_path, dimension=4):
        return SqliteVecVectorStore(tmp_path / "vec.db", dimension=dimension)

    def test_dual_granularity_write_and_top_k_query(self, tmp_path):
        store = self._make_store(tmp_path)
        store.add(_dual_granularity_records())

        hits = store.query([1.0, 0.0, 0.0, 0.0], k=2)
        assert len(hits) == 2
        # 按距离升序：视频级向量完全重合，分段级向量次近
        assert hits[0].annotation_id == 1
        assert hits[0].granularity == GRANULARITY_VIDEO
        assert hits[0].segment_index is None
        assert hits[0].distance == pytest.approx(0.0)
        assert hits[1].annotation_id == 1
        assert hits[1].granularity == GRANULARITY_SEGMENT
        assert hits[1].segment_index == 0
        assert hits[0].distance <= hits[1].distance

    def test_query_hits_carry_annotation_identity(self, tmp_path):
        store = self._make_store(tmp_path)
        store.add(_dual_granularity_records())

        hits = store.query([0.0, 0.0, 1.0, 0.0], k=1)
        assert len(hits) == 1
        assert hits[0].annotation_id == 2
        assert hits[0].granularity == GRANULARITY_SEGMENT
        assert hits[0].segment_index == 0

    def test_query_empty_store_returns_empty(self, tmp_path):
        store = self._make_store(tmp_path)
        assert store.query([1.0, 0.0, 0.0, 0.0], k=5) == []

    def test_delete_annotation_removes_both_granularities(self, tmp_path):
        store = self._make_store(tmp_path)
        store.add(_dual_granularity_records())

        removed = store.delete_annotation(1)
        assert removed == 3  # 1 视频级 + 2 分段级

        hits = store.query([1.0, 0.0, 0.0, 0.0], k=10)
        assert all(hit.annotation_id == 2 for hit in hits)
        assert len(hits) == 1

    def test_delete_unknown_annotation_is_noop(self, tmp_path):
        store = self._make_store(tmp_path)
        store.add(_dual_granularity_records())
        assert store.delete_annotation(999) == 0

    def test_clear_empties_store(self, tmp_path):
        store = self._make_store(tmp_path)
        store.add(_dual_granularity_records())
        store.clear()
        assert store.query([1.0, 0.0, 0.0, 0.0], k=5) == []
        # 清空后可继续写入（全量重建路径的地基）
        store.add(_dual_granularity_records())
        assert len(store.query([1.0, 0.0, 0.0, 0.0], k=5)) == 4

    def test_wrong_dimension_vector_rejected(self, tmp_path):
        store = self._make_store(tmp_path)
        with pytest.raises(VectorStoreError):
            store.add(
                [VectorRecord(1, GRANULARITY_VIDEO, None, [1.0, 0.0])]
            )
        with pytest.raises(VectorStoreError):
            store.query([1.0, 0.0], k=1)

    def test_existing_table_dimension_mismatch_raises(self, tmp_path):
        db_path = tmp_path / "vec.db"
        SqliteVecVectorStore(db_path, dimension=4)
        with pytest.raises(VectorStoreError, match="重建"):
            SqliteVecVectorStore(db_path, dimension=8)

    def test_store_reopens_existing_table(self, tmp_path):
        db_path = tmp_path / "vec.db"
        store = SqliteVecVectorStore(db_path, dimension=4)
        store.add(_dual_granularity_records())

        reopened = SqliteVecVectorStore(db_path, dimension=4)
        hits = reopened.query([1.0, 0.0, 0.0, 0.0], k=1)
        assert hits[0].annotation_id == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
