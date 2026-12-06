from patch_radar.domain.entities import (
    ImpactLevel,
    ReleaseSummary,
    RepoCategory,
    Repository,
)
from patch_radar.domain.exceptions import RepositoryNotFoundError
from patch_radar.domain.ports import ReleaseRepositoryPort


def parse_repo_slug(repo_slug: str) -> tuple[str, str]:
    parts = [part.strip() for part in repo_slug.strip().split("/")]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(
            f"Formato de repositório inválido: '{repo_slug}'. Use 'owner/name'."
        )
    return parts[0], parts[1]


class ManageReposUseCase:
    def __init__(self, repository: ReleaseRepositoryPort) -> None:
        self._repository = repository

    def add_repository(self, repo_slug: str, category: RepoCategory) -> Repository:
        owner, name = parse_repo_slug(repo_slug)
        repository = Repository(owner=owner, name=name, category=category)
        return self._repository.add_repository(repository)

    def list_repositories(
        self, category: RepoCategory | None = None
    ) -> list[Repository]:
        return self._repository.list_repositories(category=category)

    def get_repository(self, repo_slug: str) -> Repository:
        owner, name = parse_repo_slug(repo_slug)
        repository = self._repository.get_repository(owner, name)
        if repository is None:
            raise RepositoryNotFoundError(
                f"Repositório não cadastrado: {owner}/{name}."
            )
        return repository

    def list_releases(
        self,
        repo_name: str | None = None,
        impact_level: ImpactLevel | None = None,
    ) -> list[ReleaseSummary]:
        normalized_name: str | None = None
        if repo_name is not None:
            owner, name = parse_repo_slug(repo_name)
            normalized_name = f"{owner}/{name}"
        return self._repository.list_releases(
            repo_name=normalized_name,
            impact_level=impact_level,
        )

    def get_stats(self) -> dict[str, int]:
        return self._repository.get_stats()
