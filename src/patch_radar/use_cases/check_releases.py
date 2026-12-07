from dataclasses import dataclass, field

from patch_radar.domain.chunking import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    chunk_release,
)
from patch_radar.domain.entities import (
    ReleaseRaw,
    ReleaseSummary,
    RepoCategory,
    Repository,
)
from patch_radar.domain.exceptions import PatchRadarError, RepositoryNotFoundError
from patch_radar.domain.ports import (
    GitHubClientPort,
    LLMClientPort,
    ReleaseRepositoryPort,
    VectorStorePort,
)
from patch_radar.use_cases.manage_repos import parse_repo_slug


@dataclass(frozen=True)
class CheckReleasesResult:
    checked_repositories: list[str] = field(default_factory=list)
    new_releases: list[ReleaseSummary] = field(default_factory=list)
    skipped_count: int = 0
    errors: list[str] = field(default_factory=list)


class CheckReleasesUseCase:
    def __init__(
        self,
        github_client: GitHubClientPort,
        repository: ReleaseRepositoryPort,
        llm_client: LLMClientPort,
        vector_store: VectorStorePort,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
    ) -> None:
        self._github_client = github_client
        self._repository = repository
        self._llm_client = llm_client
        self._vector_store = vector_store
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

    def execute(
        self,
        repo_slug: str | None = None,
        category: RepoCategory | None = None,
        limit: int = 10,
    ) -> CheckReleasesResult:
        if limit <= 0:
            raise ValueError("limit deve ser maior que zero.")

        repositories = self._resolve_repositories(repo_slug, category)
        checked_repositories: list[str] = []
        new_releases: list[ReleaseSummary] = []
        skipped_count = 0
        errors: list[str] = []

        for repo in repositories:
            if repo.id is None:
                raise ValueError(f"Repositório sem ID persistido: {repo.full_name}.")

            checked_repositories.append(repo.full_name)
            try:
                releases = self._github_client.fetch_releases(
                    repo.owner, repo.name, limit=limit
                )
            except PatchRadarError as exc:
                errors.append(f"{repo.full_name}: {exc}")
                continue

            seen_tags: set[str] = set()
            for release in releases:
                if release.tag_name in seen_tags or self._repository.release_exists(
                    repo.id, release.tag_name
                ):
                    skipped_count += 1
                    continue
                seen_tags.add(release.tag_name)

                try:
                    summary = self._process_new_release(repo, release)
                except PatchRadarError as exc:
                    errors.append(f"{repo.full_name}@{release.tag_name}: {exc}")
                    continue

                new_releases.append(summary)

        return CheckReleasesResult(
            checked_repositories=checked_repositories,
            new_releases=new_releases,
            skipped_count=skipped_count,
            errors=errors,
        )

    def _resolve_repositories(
        self, repo_slug: str | None, category: RepoCategory | None
    ) -> list[Repository]:
        if repo_slug is None:
            return self._repository.list_repositories(category=category)

        owner, name = parse_repo_slug(repo_slug)
        repository = self._repository.get_repository(owner, name)
        if repository is None:
            raise RepositoryNotFoundError(
                f"Repositório não cadastrado: {owner}/{name}."
            )
        return [repository]

    def _process_new_release(
        self, repo: Repository, release: ReleaseRaw
    ) -> ReleaseSummary:
        if repo.id is None:
            raise ValueError(f"Repositório sem ID persistido: {repo.full_name}.")

        summary = self._llm_client.summarize_release(release)
        normalized_summary = summary.model_copy(
            update={"repo_name": repo.full_name, "version": release.tag_name}
        )
        chunks = chunk_release(
            release,
            chunk_size=self._chunk_size,
            chunk_overlap=self._chunk_overlap,
        )
        if chunks:
            self._vector_store.index_chunks(chunks)
        self._repository.save_release(repo.id, release, normalized_summary)
        return normalized_summary
