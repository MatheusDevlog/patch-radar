from pathlib import Path
from typing import Any

import chromadb

from patch_radar.domain.entities import ChangelogChunk, ReleaseRaw
from patch_radar.domain.ports import EmbeddingClientPort

DEFAULT_COLLECTION_NAME = "patch_radar_changelogs"
DEFAULT_CHUNK_SIZE = 800
DEFAULT_CHUNK_OVERLAP = 150


def chunk_release(
    release: ReleaseRaw,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[ChangelogChunk]:
    if chunk_size <= 0:
        raise ValueError("chunk_size deve ser maior que zero.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap deve estar entre 0 e chunk_size - 1.")

    body = release.body.strip()
    if not body:
        return []

    header = f"{release.repo_name} ({release.tag_name})\n"
    chunks: list[ChangelogChunk] = []
    start = 0
    index = 0
    text_length = len(body)

    while start < text_length:
        end = min(start + chunk_size, text_length)
        if end < text_length:
            split_at = max(body.rfind("\n", start, end), body.rfind(" ", start, end))
            if split_at > start:
                end = split_at

        piece = body[start:end].strip()
        if piece:
            chunks.append(
                ChangelogChunk(
                    chunk_id=f"{release.repo_name}:{release.tag_name}:{index}",
                    repo_name=release.repo_name,
                    tag_name=release.tag_name,
                    content=f"{header}{piece}",
                    url=release.url,
                )
            )
            index += 1

        if end >= text_length:
            break
        next_start = end - chunk_overlap
        start = end if next_start <= start else next_start

    return chunks


class ChromaVectorStore:
    def __init__(
        self,
        embedding_client: EmbeddingClientPort,
        persist_directory: str | Path | None = None,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        client: Any | None = None,
    ) -> None:
        self._embedding_client = embedding_client
        if client is not None:
            self._client = client
        elif persist_directory is not None:
            path = Path(persist_directory)
            path.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(path=str(path))
        else:
            self._client = chromadb.EphemeralClient()

        self._collection = self._client.get_or_create_collection(
            name=collection_name, metadata={"hnsw:space": "cosine"}
        )

    def index_chunks(self, chunks: list[ChangelogChunk]) -> None:
        if not chunks:
            return

        documents = [chunk.content for chunk in chunks]
        embeddings = self._embedding_client.embed_texts(documents)
        ids = [chunk.chunk_id for chunk in chunks]
        metadatas = [
            {
                "repo_name": chunk.repo_name,
                "tag_name": chunk.tag_name,
                "url": chunk.url,
            }
            for chunk in chunks
        ]
        self._collection.upsert(
            ids=ids,
            documents=documents,
            embeddings=embeddings,
            metadatas=metadatas,
        )

    def search(
        self,
        query: str,
        top_k: int = 5,
        repo_name: str | None = None,
    ) -> list[ChangelogChunk]:
        cleaned_query = query.strip()
        if not cleaned_query or top_k <= 0:
            return []

        total_documents = self._collection.count()
        if total_documents == 0:
            return []

        query_embeddings = self._embedding_client.embed_texts([cleaned_query])
        if not query_embeddings:
            return []

        n_results = min(top_k, total_documents)
        where = {"repo_name": repo_name} if repo_name is not None else None
        results = self._collection.query(
            query_embeddings=query_embeddings,
            n_results=n_results,
            where=where,
            include=["documents", "metadatas"],
        )

        ids_batch = results.get("ids") or []
        docs_batch = results.get("documents") or []
        metas_batch = results.get("metadatas") or []
        if not ids_batch or not docs_batch or not metas_batch:
            return []

        chunks: list[ChangelogChunk] = []
        for chunk_id, content, metadata in zip(
            ids_batch[0], docs_batch[0], metas_batch[0], strict=True
        ):
            if not content or not metadata:
                continue
            chunks.append(
                ChangelogChunk(
                    chunk_id=str(chunk_id),
                    repo_name=str(metadata["repo_name"]),
                    tag_name=str(metadata["tag_name"]),
                    content=str(content),
                    url=str(metadata["url"]),
                )
            )
        return chunks
