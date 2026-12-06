from patch_radar.domain.entities import ChangelogChunk, ReleaseRaw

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
