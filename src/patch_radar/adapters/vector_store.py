from pathlib import Path
from typing import Any

import chromadb

from patch_radar.domain.chunking import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    chunk_release,
)
from patch_radar.domain.entities import ChangelogChunk
from patch_radar.domain.ports import EmbeddingClientPort

DEFAULT_COLLECTION_NAME = "patch_radar_changelogs"

__all__ = [
    "ChromaVectorStore",
    "DEFAULT_CHUNK_OVERLAP",
    "DEFAULT_CHUNK_SIZE",
    "DEFAULT_COLLECTION_NAME",
    "chunk_release",
]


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

        unique_chunks = list({chunk.chunk_id: chunk for chunk in chunks}.values())
        documents = [chunk.content for chunk in unique_chunks]
        embeddings = self._embedding_client.embed_texts(documents)
        ids = [chunk.chunk_id for chunk in unique_chunks]
        metadatas = [
            {
                "repo_name": chunk.repo_name,
                "tag_name": chunk.tag_name,
                "url": chunk.url,
            }
            for chunk in unique_chunks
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
