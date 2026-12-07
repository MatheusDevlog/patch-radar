from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from patch_radar.adapters.vector_store import ChromaVectorStore, chunk_release
from patch_radar.domain.entities import ReleaseRaw


class _FakeEmbeddingClient:
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            lowered = text.lower()
            vectors.append(
                [
                    1.0 if "vulkan" in lowered else 0.01,
                    1.0 if "audio" in lowered else 0.01,
                    1.0 if "online" in lowered else 0.01,
                    1.0 if "control" in lowered else 0.01,
                ]
            )
        return vectors


@pytest.fixture
def store() -> ChromaVectorStore:
    return ChromaVectorStore(
        embedding_client=_FakeEmbeddingClient(),
        collection_name=f"test_{uuid4().hex}",
    )


def test_index_and_search_returns_most_relevant_chunk_and_is_idempotent(
    store: ChromaVectorStore,
) -> None:
    vulkan_release = ReleaseRaw(
        repo_name="zortos293/Lichii",
        tag_name="build-457",
        published_at=datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
        body="Melhorias de desempenho no backend Vulkan.",
        url="https://github.com/zortos293/Lichii/releases/tag/build-457",
    )
    audio_release = ReleaseRaw(
        repo_name="zortos293/Lichii",
        tag_name="build-458",
        published_at=datetime(2026, 1, 16, 12, 0, tzinfo=UTC),
        body="Correções no sistema de audio e resampling.",
        url="https://github.com/zortos293/Lichii/releases/tag/build-458",
    )

    chunks = chunk_release(vulkan_release) + chunk_release(audio_release)
    store.index_chunks(chunks)
    store.index_chunks(chunks)

    results = store.search("problema no vulkan", top_k=1)

    assert store._collection.count() == 2
    assert len(results) == 1
    assert results[0].tag_name == "build-457"
    assert results[0].chunk_id == "zortos293/Lichii:build-457:0"


def _make_release(
    *,
    repo_name: str = "zortos293/Lichii",
    tag_name: str = "build-457",
    body: str = "Melhorias de desempenho no backend Vulkan.",
) -> ReleaseRaw:
    return ReleaseRaw(
        repo_name=repo_name,
        tag_name=tag_name,
        published_at=datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
        body=body,
        url=f"https://github.com/{repo_name}/releases/tag/{tag_name}",
    )


def test_chunk_release_splits_deterministically_with_overlap_and_header() -> None:
    body = (
        "Corrigido travamento no backend Vulkan ao carregar shaders pesados. "
        "Adicionado suporte a partidas online via Nextendo para novos jogos. "
        "Melhorias de audio e resampling no Linux com menor latencia."
    )
    release = _make_release(body=body)

    first_run = chunk_release(release, chunk_size=80, chunk_overlap=20)
    second_run = chunk_release(release, chunk_size=80, chunk_overlap=20)

    assert len(first_run) >= 3
    assert first_run == second_run
    assert [chunk.chunk_id for chunk in first_run] == [
        f"zortos293/Lichii:build-457:{idx}" for idx in range(len(first_run))
    ]
    for chunk in first_run:
        assert chunk.content.startswith("zortos293/Lichii (build-457)\n")

    first_body = first_run[0].content.split("\n", 1)[1]
    second_body = first_run[1].content.split("\n", 1)[1]
    assert first_body[-12:] in second_body


def test_chunk_release_handles_empty_body_and_invalid_parameters() -> None:
    empty_release = _make_release(body="   \n\t  ")
    assert chunk_release(empty_release) == []

    valid_release = _make_release()
    with pytest.raises(ValueError, match="chunk_size"):
        chunk_release(valid_release, chunk_size=0, chunk_overlap=0)
    with pytest.raises(ValueError, match="chunk_overlap"):
        chunk_release(valid_release, chunk_size=50, chunk_overlap=-1)
    with pytest.raises(ValueError, match="chunk_overlap"):
        chunk_release(valid_release, chunk_size=50, chunk_overlap=50)


def test_chunk_release_handles_long_token_without_spaces() -> None:
    release = _make_release(body="a" * 120)

    chunks = chunk_release(release, chunk_size=50, chunk_overlap=10)

    assert len(chunks) == 3
    assert chunks[0].chunk_id == "zortos293/Lichii:build-457:0"
    assert chunks[2].chunk_id == "zortos293/Lichii:build-457:2"


def test_search_filters_by_repo_name(store: ChromaVectorStore) -> None:
    lichii = _make_release(
        repo_name="zortos293/Lichii",
        tag_name="build-457",
        body="Otimizacao no renderizador Vulkan para Switch 2.",
    )
    pcsx2 = _make_release(
        repo_name="PCSX2/pcsx2",
        tag_name="v2.9.0",
        body="Correcao de crash no backend Vulkan no Linux.",
    )

    store.index_chunks(chunk_release(lichii) + chunk_release(pcsx2))

    pcsx2_only = store.search("vulkan", top_k=5, repo_name="PCSX2/pcsx2")
    assert len(pcsx2_only) == 1
    assert pcsx2_only[0].repo_name == "PCSX2/pcsx2"
    assert pcsx2_only[0].tag_name == "v2.9.0"

    unknown_only = store.search("vulkan", top_k=5, repo_name="desconhecido/inexistente")
    assert unknown_only == []


def test_search_returns_empty_on_empty_store_blank_query_or_invalid_top_k(
    store: ChromaVectorStore,
) -> None:
    assert store.search("vulkan") == []

    store.index_chunks([])
    assert store._collection.count() == 0

    store.index_chunks(chunk_release(_make_release()))
    assert store.search("   ") == []
    assert store.search("vulkan", top_k=0) == []
    assert store.search("vulkan", top_k=-2) == []


def test_search_caps_top_k_to_available_documents(store: ChromaVectorStore) -> None:
    store.index_chunks(chunk_release(_make_release()))

    results = store.search("vulkan", top_k=10)

    assert len(results) == 1
    assert results[0].tag_name == "build-457"


def test_persists_chunks_to_disk_and_reloads_collection(tmp_path: Path) -> None:
    chroma_dir = tmp_path / "nested" / "chroma"
    collection_name = f"persist_{uuid4().hex}"
    release = _make_release(
        tag_name="build-460",
        body="Suporte a modo online via Nextendo estabilizado.",
    )

    first_store = ChromaVectorStore(
        embedding_client=_FakeEmbeddingClient(),
        persist_directory=chroma_dir,
        collection_name=collection_name,
    )
    first_store.index_chunks(chunk_release(release))
    assert chroma_dir.exists()

    reloaded_store = ChromaVectorStore(
        embedding_client=_FakeEmbeddingClient(),
        persist_directory=chroma_dir,
        collection_name=collection_name,
    )
    results = reloaded_store.search("online", top_k=1)

    assert len(results) == 1
    assert results[0].tag_name == "build-460"
    assert (
        results[0].url == "https://github.com/zortos293/Lichii/releases/tag/build-460"
    )


def test_index_chunks_deduplicates_duplicate_ids_within_same_batch(
    store: ChromaVectorStore,
) -> None:
    chunks = chunk_release(_make_release(tag_name="build-461"))
    assert len(chunks) == 1

    store.index_chunks([chunks[0], chunks[0]])

    assert store._collection.count() == 1
    results = store.search("vulkan", top_k=5)
    assert len(results) == 1
    assert results[0].tag_name == "build-461"
