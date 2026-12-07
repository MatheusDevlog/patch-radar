from datetime import UTC, datetime

import pytest

from patch_radar.domain.entities import (
    ChangelogAnswer,
    ChangelogChunk,
    ImpactLevel,
    ReleaseRaw,
    ReleaseSummary,
    RepoCategory,
    Repository,
)
from patch_radar.domain.exceptions import (
    ExternalServiceError,
    GitHubRateLimitError,
    LLMResponseError,
    RepositoryNotFoundError,
)
from patch_radar.use_cases.ask_changelog import NO_EVIDENCE_MESSAGE, AskChangelogUseCase
from patch_radar.use_cases.check_releases import CheckReleasesUseCase
from patch_radar.use_cases.manage_repos import ManageReposUseCase, parse_repo_slug


class _FakeReleaseRepository:
    def __init__(self) -> None:
        self._next_id = 1
        self._repos: dict[tuple[str, str], Repository] = {}
        self._releases: dict[tuple[int, str], ReleaseSummary] = {}

    def add_repository(self, repository: Repository) -> Repository:
        key = (repository.owner, repository.name)
        existing = self._repos.get(key)
        if existing is not None:
            return existing
        saved = repository.model_copy(
            update={
                "id": self._next_id,
                "created_at": repository.created_at or datetime.now(UTC),
            }
        )
        self._next_id += 1
        self._repos[key] = saved
        return saved

    def add_unpersisted_repository(self, repository: Repository) -> None:
        key = (repository.owner, repository.name)
        self._repos[key] = repository.model_copy(update={"id": None})

    def list_repositories(
        self, category: RepoCategory | None = None
    ) -> list[Repository]:
        items = list(self._repos.values())
        if category is not None:
            items = [item for item in items if item.category == category]
        return sorted(items, key=lambda item: (item.owner, item.name))

    def get_repository(self, owner: str, name: str) -> Repository | None:
        return self._repos.get((owner, name))

    def release_exists(self, repo_id: int, tag_name: str) -> bool:
        return (repo_id, tag_name) in self._releases

    def save_release(
        self, repo_id: int, release: ReleaseRaw, summary: ReleaseSummary
    ) -> None:
        if not any(repo.id == repo_id for repo in self._repos.values()):
            raise RepositoryNotFoundError(
                f"Repositório com id {repo_id} não encontrado."
            )
        key = (repo_id, release.tag_name)
        if key not in self._releases:
            self._releases[key] = summary

    def list_releases(
        self,
        repo_name: str | None = None,
        impact_level: ImpactLevel | None = None,
    ) -> list[ReleaseSummary]:
        results = list(self._releases.values())
        if repo_name is not None:
            results = [item for item in results if item.repo_name == repo_name]
        if impact_level is not None:
            results = [item for item in results if item.impact_level == impact_level]
        return results

    def get_stats(self) -> dict[str, int]:
        stats: dict[str, int] = {
            "total_repositories": len(self._repos),
            "total_releases": len(self._releases),
            "baixo": 0,
            "medio": 0,
            "alto": 0,
        }
        for summary in self._releases.values():
            stats[summary.impact_level] += 1
        return stats


class _FakeGitHubClient:
    def __init__(
        self,
        releases_by_repo: dict[str, list[ReleaseRaw]] | None = None,
        errors_by_repo: dict[str, Exception] | None = None,
    ) -> None:
        self._releases_by_repo = releases_by_repo or {}
        self._errors_by_repo = errors_by_repo or {}
        self.calls: list[tuple[str, str, int]] = []

    def fetch_releases(
        self, owner: str, name: str, limit: int = 10
    ) -> list[ReleaseRaw]:
        self.calls.append((owner, name, limit))
        repo_name = f"{owner}/{name}"
        if repo_name in self._errors_by_repo:
            raise self._errors_by_repo[repo_name]
        return list(self._releases_by_repo.get(repo_name, []))[:limit]


class _FakeLLMClient:
    def __init__(
        self,
        summaries_by_tag: dict[str, ReleaseSummary] | None = None,
        summarize_errors_by_tag: dict[str, Exception] | None = None,
        answer_override: ChangelogAnswer | None = None,
    ) -> None:
        self._summaries_by_tag = summaries_by_tag or {}
        self._summarize_errors_by_tag = summarize_errors_by_tag or {}
        self._answer_override = answer_override
        self.summarize_calls = 0
        self.answer_calls = 0
        self.last_answer_input: tuple[str, list[ChangelogChunk]] | None = None

    def summarize_release(self, release: ReleaseRaw) -> ReleaseSummary:
        self.summarize_calls += 1
        if release.tag_name in self._summarize_errors_by_tag:
            raise self._summarize_errors_by_tag[release.tag_name]
        if release.tag_name in self._summaries_by_tag:
            return self._summaries_by_tag[release.tag_name]
        return ReleaseSummary(
            repo_name=release.repo_name,
            version=release.tag_name,
            impact_level="medio",
            categories=["Performance"],
            summary_pt=f"Resumo de {release.tag_name}",
            highlights=["Melhoria geral"],
        )

    def answer_from_context(
        self, question: str, chunks: list[ChangelogChunk]
    ) -> ChangelogAnswer:
        self.answer_calls += 1
        self.last_answer_input = (question, chunks)
        if self._answer_override is not None:
            return self._answer_override
        return ChangelogAnswer(
            question=question,
            answer_pt="Correções aplicadas conforme os changelogs recuperados.",
            cited_versions=[chunk.tag_name for chunk in chunks],
            sources=[chunk.url for chunk in chunks],
        )


class _FakeVectorStore:
    def __init__(self, index_error: Exception | None = None) -> None:
        self._index_error = index_error
        self.chunks_by_id: dict[str, ChangelogChunk] = {}
        self.index_calls = 0
        self.search_calls = 0
        self.last_search_args: tuple[str, int, str | None] | None = None

    def index_chunks(self, chunks: list[ChangelogChunk]) -> None:
        self.index_calls += 1
        if self._index_error is not None:
            raise self._index_error
        for chunk in chunks:
            self.chunks_by_id[chunk.chunk_id] = chunk

    def search(
        self, query: str, top_k: int = 5, repo_name: str | None = None
    ) -> list[ChangelogChunk]:
        self.search_calls += 1
        self.last_search_args = (query, top_k, repo_name)
        items = list(self.chunks_by_id.values())
        if repo_name is not None:
            items = [item for item in items if item.repo_name == repo_name]
        lowered = query.lower()
        matching = [item for item in items if lowered in item.content.lower()]
        selected = matching if matching else items
        return selected[:top_k]


def _make_release(
    *,
    repo_name: str = "zortos293/Lichii",
    tag_name: str = "build-457",
    body: str = "Melhorias no backend Vulkan e correções de áudio.",
) -> ReleaseRaw:
    return ReleaseRaw(
        repo_name=repo_name,
        tag_name=tag_name,
        published_at=datetime(2026, 2, 10, 12, 0, tzinfo=UTC),
        body=body,
        url=f"https://github.com/{repo_name}/releases/tag/{tag_name}",
    )


@pytest.mark.parametrize(
    ("raw_slug", "expected"),
    [
        ("zortos293/Lichii", ("zortos293", "Lichii")),
        ("  zortos293 / Lichii  ", ("zortos293", "Lichii")),
        ("PCSX2/pcsx2", ("PCSX2", "pcsx2")),
    ],
)
def test_parse_repo_slug_accepts_valid_formats(
    raw_slug: str, expected: tuple[str, str]
) -> None:
    assert parse_repo_slug(raw_slug) == expected


@pytest.mark.parametrize(
    "invalid_slug",
    ["Lichii", "/Lichii", "zortos293/", "a/b/c", "", "   ", "zortos293/   "],
)
def test_parse_repo_slug_rejects_invalid_formats(invalid_slug: str) -> None:
    with pytest.raises(ValueError, match="owner/name"):
        parse_repo_slug(invalid_slug)


def test_manage_repos_adds_lists_gets_and_is_idempotent() -> None:
    repo_port = _FakeReleaseRepository()
    use_case = ManageReposUseCase(repository=repo_port)

    created = use_case.add_repository("  zortos293 / Lichii ", "port")
    duplicate = use_case.add_repository("zortos293/Lichii", "port")
    use_case.add_repository("PCSX2/pcsx2", "emulador")

    assert created.id == 1
    assert created.full_name == "zortos293/Lichii"
    assert duplicate.id == created.id
    assert [r.full_name for r in use_case.list_repositories()] == [
        "PCSX2/pcsx2",
        "zortos293/Lichii",
    ]
    assert [r.full_name for r in use_case.list_repositories(category="port")] == [
        "zortos293/Lichii"
    ]

    found = use_case.get_repository("zortos293/Lichii")
    assert found.id == created.id

    with pytest.raises(RepositoryNotFoundError, match="desconhecido/repo"):
        use_case.get_repository("desconhecido/repo")


def test_manage_repos_lists_releases_with_normalized_filters_and_stats() -> None:
    repo_port = _FakeReleaseRepository()
    use_case = ManageReposUseCase(repository=repo_port)
    lichii = use_case.add_repository("zortos293/Lichii", "port")
    pcsx2 = use_case.add_repository("PCSX2/pcsx2", "emulador")
    assert lichii.id is not None
    assert pcsx2.id is not None

    rel_lichii = _make_release(repo_name="zortos293/Lichii", tag_name="build-457")
    sum_lichii = ReleaseSummary(
        repo_name="zortos293/Lichii",
        version="build-457",
        impact_level="alto",
        summary_pt="Melhorias Vulkan",
    )
    rel_pcsx2 = _make_release(repo_name="PCSX2/pcsx2", tag_name="v2.2.0")
    sum_pcsx2 = ReleaseSummary(
        repo_name="PCSX2/pcsx2",
        version="v2.2.0",
        impact_level="baixo",
        summary_pt="Ajustes de UI",
    )
    repo_port.save_release(lichii.id, rel_lichii, sum_lichii)
    repo_port.save_release(pcsx2.id, rel_pcsx2, sum_pcsx2)

    filtered = use_case.list_releases(
        repo_name="  zortos293 / Lichii  ",
        impact_level="alto",
    )
    assert len(filtered) == 1
    assert filtered[0].version == "build-457"
    assert use_case.get_stats() == {
        "total_repositories": 2,
        "total_releases": 2,
        "baixo": 1,
        "medio": 0,
        "alto": 1,
    }


def test_check_releases_processes_new_release_and_is_idempotent() -> None:
    repo_port = _FakeReleaseRepository()
    lichii = repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    assert lichii.id is not None

    release = _make_release(repo_name="zortos293/Lichii", tag_name="build-457")
    github = _FakeGitHubClient(releases_by_repo={"zortos293/Lichii": [release]})
    llm = _FakeLLMClient(
        summaries_by_tag={
            "build-457": ReleaseSummary(
                repo_name="nome-errado",
                version="versao-errada",
                impact_level="alto",
                categories=["Vulkan"],
                summary_pt="Otimizações no backend gráfico.",
                highlights=["Redução de stutter"],
            )
        }
    )
    vector_store = _FakeVectorStore()
    use_case = CheckReleasesUseCase(
        github_client=github,
        repository=repo_port,
        llm_client=llm,
        vector_store=vector_store,
    )

    first_result = use_case.execute(limit=5)
    assert first_result.checked_repositories == ["zortos293/Lichii"]
    assert first_result.skipped_count == 0
    assert first_result.errors == []
    assert len(first_result.new_releases) == 1
    assert first_result.new_releases[0].repo_name == "zortos293/Lichii"
    assert first_result.new_releases[0].version == "build-457"
    assert github.calls == [("zortos293", "Lichii", 5)]
    assert llm.summarize_calls == 1
    assert vector_store.index_calls == 1
    assert "zortos293/Lichii:build-457:0" in vector_store.chunks_by_id
    assert repo_port.release_exists(lichii.id, "build-457") is True

    second_result = use_case.execute(limit=5)
    assert second_result.checked_repositories == ["zortos293/Lichii"]
    assert second_result.new_releases == []
    assert second_result.skipped_count == 1
    assert second_result.errors == []
    assert llm.summarize_calls == 1
    assert vector_store.index_calls == 1


def test_check_releases_targets_single_repo_or_category_and_validates_inputs() -> None:
    repo_port = _FakeReleaseRepository()
    repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    repo_port.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    github = _FakeGitHubClient(
        releases_by_repo={
            "zortos293/Lichii": [_make_release(tag_name="build-457")],
            "PCSX2/pcsx2": [_make_release(repo_name="PCSX2/pcsx2", tag_name="v2.2.0")],
        }
    )
    use_case = CheckReleasesUseCase(
        github_client=github,
        repository=repo_port,
        llm_client=_FakeLLMClient(),
        vector_store=_FakeVectorStore(),
    )

    by_category = use_case.execute(category="port")
    assert by_category.checked_repositories == ["zortos293/Lichii"]
    assert [item.version for item in by_category.new_releases] == ["build-457"]

    by_slug = use_case.execute(repo_slug="  PCSX2 / pcsx2 ")
    assert by_slug.checked_repositories == ["PCSX2/pcsx2"]
    assert [item.version for item in by_slug.new_releases] == ["v2.2.0"]

    with pytest.raises(RepositoryNotFoundError):
        use_case.execute(repo_slug="nao/existe")

    with pytest.raises(ValueError, match="limit"):
        use_case.execute(limit=0)


def test_check_releases_skips_vector_index_when_release_body_is_empty() -> None:
    repo_port = _FakeReleaseRepository()
    lichii = repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    assert lichii.id is not None

    empty_release = _make_release(tag_name="build-459", body="   ")
    vector_store = _FakeVectorStore()
    use_case = CheckReleasesUseCase(
        github_client=_FakeGitHubClient(
            releases_by_repo={"zortos293/Lichii": [empty_release]}
        ),
        repository=repo_port,
        llm_client=_FakeLLMClient(),
        vector_store=vector_store,
    )

    result = use_case.execute()
    assert len(result.new_releases) == 1
    assert result.errors == []
    assert vector_store.index_calls == 0
    assert repo_port.release_exists(lichii.id, "build-459") is True


def test_check_releases_does_not_save_release_when_vector_indexing_fails() -> None:
    repo_port = _FakeReleaseRepository()
    lichii = repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    assert lichii.id is not None

    release = _make_release(tag_name="build-460")
    use_case = CheckReleasesUseCase(
        github_client=_FakeGitHubClient(
            releases_by_repo={"zortos293/Lichii": [release]}
        ),
        repository=repo_port,
        llm_client=_FakeLLMClient(),
        vector_store=_FakeVectorStore(
            index_error=ExternalServiceError("Falha ao gerar embeddings.")
        ),
    )

    result = use_case.execute()
    assert result.new_releases == []
    assert len(result.errors) == 1
    assert "zortos293/Lichii@build-460" in result.errors[0]
    assert repo_port.release_exists(lichii.id, "build-460") is False


def test_check_releases_isolates_repo_and_release_failures() -> None:
    repo_port = _FakeReleaseRepository()
    repo_port.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    github = _FakeGitHubClient(
        releases_by_repo={
            "zortos293/Lichii": [
                _make_release(tag_name="build-461"),
                _make_release(tag_name="build-462"),
            ]
        },
        errors_by_repo={
            "PCSX2/pcsx2": GitHubRateLimitError("Limite de requisições atingido.")
        },
    )
    llm = _FakeLLMClient(
        summarize_errors_by_tag={"build-461": LLMResponseError("JSON inválido do LLM.")}
    )
    vector_store = _FakeVectorStore()
    use_case = CheckReleasesUseCase(
        github_client=github,
        repository=repo_port,
        llm_client=llm,
        vector_store=vector_store,
    )

    result = use_case.execute()
    assert result.checked_repositories == ["PCSX2/pcsx2", "zortos293/Lichii"]
    assert [item.version for item in result.new_releases] == ["build-462"]
    assert len(result.errors) == 2
    assert "PCSX2/pcsx2:" in result.errors[0]
    assert "zortos293/Lichii@build-461:" in result.errors[1]
    assert "zortos293/Lichii:build-462:0" in vector_store.chunks_by_id


def test_check_releases_rejects_repository_without_persisted_id() -> None:
    repo_port = _FakeReleaseRepository()
    repo_port.add_unpersisted_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    use_case = CheckReleasesUseCase(
        github_client=_FakeGitHubClient(),
        repository=repo_port,
        llm_client=_FakeLLMClient(),
        vector_store=_FakeVectorStore(),
    )

    with pytest.raises(ValueError, match="ID persistido"):
        use_case.execute()


def test_ask_changelog_searches_vector_store_and_passes_normalized_repo_filter() -> (
    None
):
    vector_store = _FakeVectorStore()
    vector_store.index_chunks(
        [
            ChangelogChunk(
                chunk_id="zortos293/Lichii:build-457:0",
                repo_name="zortos293/Lichii",
                tag_name="build-457",
                content="zortos293/Lichii (build-457)\nCorreção no Vulkan.",
                url="https://github.com/zortos293/Lichii/releases/tag/build-457",
            ),
            ChangelogChunk(
                chunk_id="PCSX2/pcsx2:v2.2.0:0",
                repo_name="PCSX2/pcsx2",
                tag_name="v2.2.0",
                content="PCSX2/pcsx2 (v2.2.0)\nAjuste de áudio.",
                url="https://github.com/PCSX2/pcsx2/releases/tag/v2.2.0",
            ),
        ]
    )
    llm = _FakeLLMClient()
    use_case = AskChangelogUseCase(vector_store=vector_store, llm_client=llm)

    answer = use_case.execute(
        "  O que mudou no Vulkan?  ",
        top_k=3,
        repo_slug="  zortos293 / Lichii  ",
    )

    assert vector_store.last_search_args == (
        "O que mudou no Vulkan?",
        3,
        "zortos293/Lichii",
    )
    assert llm.answer_calls == 1
    assert answer.question == "O que mudou no Vulkan?"
    assert answer.cited_versions == ["build-457"]
    assert answer.sources == [
        "https://github.com/zortos293/Lichii/releases/tag/build-457"
    ]


def test_ask_changelog_returns_no_evidence_without_calling_llm() -> None:
    vector_store = _FakeVectorStore()
    llm = _FakeLLMClient()
    use_case = AskChangelogUseCase(vector_store=vector_store, llm_client=llm)

    answer = use_case.execute("  Existe suporte a Wayland? ")

    assert answer.question == "Existe suporte a Wayland?"
    assert answer.answer_pt == NO_EVIDENCE_MESSAGE
    assert answer.cited_versions == []
    assert answer.sources == []
    assert vector_store.search_calls == 1
    assert llm.answer_calls == 0


def test_ask_changelog_filters_hallucinated_and_duplicate_citations() -> None:
    real_url = "https://github.com/zortos293/Lichii/releases/tag/build-457"
    vector_store = _FakeVectorStore()
    vector_store.index_chunks(
        [
            ChangelogChunk(
                chunk_id="zortos293/Lichii:build-457:0",
                repo_name="zortos293/Lichii",
                tag_name="build-457",
                content="zortos293/Lichii (build-457)\nCorreção de áudio.",
                url=real_url,
            )
        ]
    )
    llm = _FakeLLMClient(
        answer_override=ChangelogAnswer(
            question="ignorado",
            answer_pt="Áudio corrigido na build-457.",
            cited_versions=["v999-inventada", "build-457", "build-457"],
            sources=[
                "https://github.com/fake/inventado",
                real_url,
                real_url,
            ],
        )
    )
    use_case = AskChangelogUseCase(vector_store=vector_store, llm_client=llm)

    answer = use_case.execute("O que mudou no áudio?")

    assert answer.question == "O que mudou no áudio?"
    assert answer.cited_versions == ["build-457"]
    assert answer.sources == [real_url]


@pytest.mark.parametrize(
    ("question", "top_k", "repo_slug"),
    [
        ("", 5, None),
        ("   ", 5, None),
        ("O que mudou?", 0, None),
        ("O que mudou?", -1, None),
        ("O que mudou?", 5, "slug-invalido"),
    ],
)
def test_ask_changelog_validates_inputs(
    question: str, top_k: int, repo_slug: str | None
) -> None:
    use_case = AskChangelogUseCase(
        vector_store=_FakeVectorStore(),
        llm_client=_FakeLLMClient(),
    )

    with pytest.raises(ValueError):
        use_case.execute(question, top_k=top_k, repo_slug=repo_slug)


def test_check_releases_handles_repository_without_releases() -> None:
    repo_port = _FakeReleaseRepository()
    repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    llm = _FakeLLMClient()
    vector_store = _FakeVectorStore()
    use_case = CheckReleasesUseCase(
        github_client=_FakeGitHubClient(releases_by_repo={"zortos293/Lichii": []}),
        repository=repo_port,
        llm_client=llm,
        vector_store=vector_store,
    )

    result = use_case.execute()

    assert result.checked_repositories == ["zortos293/Lichii"]
    assert result.new_releases == []
    assert result.skipped_count == 0
    assert result.errors == []
    assert llm.summarize_calls == 0
    assert vector_store.index_calls == 0


def test_check_releases_skips_duplicate_tags_within_same_payload() -> None:
    repo_port = _FakeReleaseRepository()
    repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    duplicate_release = _make_release(tag_name="build-463")
    llm = _FakeLLMClient()
    vector_store = _FakeVectorStore()
    use_case = CheckReleasesUseCase(
        github_client=_FakeGitHubClient(
            releases_by_repo={
                "zortos293/Lichii": [duplicate_release, duplicate_release]
            }
        ),
        repository=repo_port,
        llm_client=llm,
        vector_store=vector_store,
    )

    result = use_case.execute()

    assert [item.version for item in result.new_releases] == ["build-463"]
    assert result.skipped_count == 1
    assert result.errors == []
    assert llm.summarize_calls == 1
    assert vector_store.index_calls == 1


def test_check_releases_skips_duplicate_tag_even_after_first_attempt_fails() -> None:
    repo_port = _FakeReleaseRepository()
    repo_port.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    duplicate_release = _make_release(tag_name="build-464")
    llm = _FakeLLMClient(
        summarize_errors_by_tag={"build-464": LLMResponseError("JSON inválido.")}
    )
    use_case = CheckReleasesUseCase(
        github_client=_FakeGitHubClient(
            releases_by_repo={
                "zortos293/Lichii": [duplicate_release, duplicate_release]
            }
        ),
        repository=repo_port,
        llm_client=llm,
        vector_store=_FakeVectorStore(),
    )

    result = use_case.execute()

    assert result.new_releases == []
    assert result.skipped_count == 1
    assert len(result.errors) == 1
    assert "zortos293/Lichii@build-464" in result.errors[0]
    assert llm.summarize_calls == 1
