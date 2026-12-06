from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest

from patch_radar.adapters.agent_graph import PatchRadarAgent, build_agent_graph
from patch_radar.adapters.sqlite_repository import SQLiteRepository
from patch_radar.adapters.vector_store import ChromaVectorStore
from patch_radar.domain.entities import (
    ChangelogAnswer,
    ChangelogChunk,
    ReleaseRaw,
    ReleaseSummary,
    Repository,
)
from patch_radar.domain.exceptions import ExternalServiceError, LLMResponseError
from patch_radar.use_cases.ask_changelog import NO_EVIDENCE_MESSAGE, AskChangelogUseCase
from patch_radar.use_cases.check_releases import CheckReleasesUseCase


class _FakeGitHubClient:
    def __init__(
        self, releases_by_repo: dict[str, list[ReleaseRaw]] | None = None
    ) -> None:
        self._releases_by_repo = releases_by_repo or {}
        self.calls: list[tuple[str, str, int]] = []

    def fetch_releases(
        self, owner: str, name: str, limit: int = 10
    ) -> list[ReleaseRaw]:
        self.calls.append((owner, name, limit))
        return list(self._releases_by_repo.get(f"{owner}/{name}", []))[:limit]


class _FakeEmbeddingClient:
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            lowered = text.lower()
            vectors.append(
                [
                    1.0 if "vulkan" in lowered else 0.01,
                    1.0 if "audio" in lowered else 0.01,
                    1.0 if "linux" in lowered else 0.01,
                ]
            )
        return vectors


class _FakeLLMClient:
    def __init__(self, answer_error: Exception | None = None) -> None:
        self._answer_error = answer_error
        self.summarize_calls = 0
        self.answer_calls = 0

    def summarize_release(self, release: ReleaseRaw) -> ReleaseSummary:
        self.summarize_calls += 1
        return ReleaseSummary(
            repo_name=release.repo_name,
            version=release.tag_name,
            impact_level="alto",
            categories=["Vulkan", "Linux"],
            summary_pt=f"Resumo estruturado da versão {release.tag_name}.",
            highlights=["Melhoria no renderizador Vulkan"],
        )

    def answer_from_context(
        self, question: str, chunks: list[ChangelogChunk]
    ) -> ChangelogAnswer:
        self.answer_calls += 1
        if self._answer_error is not None:
            raise self._answer_error
        return ChangelogAnswer(
            question=question,
            answer_pt=f"Mudanças encontradas na versão {chunks[0].tag_name}.",
            cited_versions=[chunk.tag_name for chunk in chunks],
            sources=[chunk.url for chunk in chunks],
        )


def _make_release(
    *,
    repo_name: str = "zortos293/Lichii",
    tag_name: str = "build-457",
    body: str = "Melhorias no backend Vulkan e otimizações no Linux.",
) -> ReleaseRaw:
    return ReleaseRaw(
        repo_name=repo_name,
        tag_name=tag_name,
        published_at=datetime(2026, 2, 10, 12, 0, tzinfo=UTC),
        body=body,
        url=f"https://github.com/{repo_name}/releases/tag/{tag_name}",
    )


@pytest.fixture
def sqlite_repo() -> Iterator[SQLiteRepository]:
    with SQLiteRepository(":memory:") as repository:
        yield repository


def _make_vector_store() -> ChromaVectorStore:
    return ChromaVectorStore(
        embedding_client=_FakeEmbeddingClient(),
        collection_name=f"test_graph_{uuid4().hex}",
    )


def test_agent_graph_check_persists_and_is_idempotent(
    sqlite_repo: SQLiteRepository,
) -> None:
    sqlite_repo.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    release = _make_release()
    github = _FakeGitHubClient(releases_by_repo={"zortos293/Lichii": [release]})
    llm = _FakeLLMClient()
    vector_store = _make_vector_store()

    agent = PatchRadarAgent(
        check_releases=CheckReleasesUseCase(
            github_client=github,
            repository=sqlite_repo,
            llm_client=llm,
            vector_store=vector_store,
        ),
        ask_changelog=AskChangelogUseCase(
            vector_store=vector_store,
            llm_client=llm,
        ),
    )

    first_state = agent.run_check()
    assert first_state.get("error") is None
    assert first_state.get("iteration") == 1
    first_result = first_state.get("check_result")
    assert first_result is not None
    assert first_result.checked_repositories == ["zortos293/Lichii"]
    assert len(first_result.new_releases) == 1
    assert first_result.new_releases[0].version == "build-457"
    assert first_result.skipped_count == 0
    assert len(sqlite_repo.list_releases()) == 1
    assert vector_store.search("vulkan", top_k=1)[0].tag_name == "build-457"

    second_state = agent.run_check()
    assert second_state.get("error") is None
    assert second_state.get("iteration") == 1
    second_result = second_state.get("check_result")
    assert second_result is not None
    assert second_result.new_releases == []
    assert second_result.skipped_count == 1
    assert llm.summarize_calls == 1


def test_agent_graph_ask_after_check_retrieves_evidence_and_cites_version(
    sqlite_repo: SQLiteRepository,
) -> None:
    sqlite_repo.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    release = _make_release(
        tag_name="build-457",
        body="Corrigido stuttering no renderizador Vulkan.",
    )
    github = _FakeGitHubClient(releases_by_repo={"zortos293/Lichii": [release]})
    llm = _FakeLLMClient()
    vector_store = _make_vector_store()

    agent = PatchRadarAgent(
        check_releases=CheckReleasesUseCase(
            github_client=github,
            repository=sqlite_repo,
            llm_client=llm,
            vector_store=vector_store,
        ),
        ask_changelog=AskChangelogUseCase(
            vector_store=vector_store,
            llm_client=llm,
        ),
    )

    check_state = agent.run_check()
    assert check_state.get("error") is None

    ask_state = agent.run_ask(
        question="O que mudou no Vulkan?",
        top_k=2,
        repo_slug="zortos293/Lichii",
    )
    assert ask_state.get("error") is None
    assert ask_state.get("iteration") == 1
    answer = ask_state.get("ask_result")
    assert answer is not None
    assert answer.cited_versions == ["build-457"]
    assert answer.sources == [
        "https://github.com/zortos293/Lichii/releases/tag/build-457"
    ]
    assert llm.answer_calls == 1


def test_agent_graph_ask_without_evidence_skips_llm(
    sqlite_repo: SQLiteRepository,
) -> None:
    llm = _FakeLLMClient()
    vector_store = _make_vector_store()
    agent = PatchRadarAgent(
        check_releases=CheckReleasesUseCase(
            github_client=_FakeGitHubClient(),
            repository=sqlite_repo,
            llm_client=llm,
            vector_store=vector_store,
        ),
        ask_changelog=AskChangelogUseCase(
            vector_store=vector_store,
            llm_client=llm,
        ),
    )

    state = agent.run_ask(question="Há suporte a Wayland?")
    assert state.get("error") is None
    assert state.get("iteration") == 1
    answer = state.get("ask_result")
    assert answer is not None
    assert answer.answer_pt == NO_EVIDENCE_MESSAGE
    assert answer.cited_versions == []
    assert answer.sources == []
    assert llm.answer_calls == 0


def test_agent_graph_forwards_optional_filters(
    sqlite_repo: SQLiteRepository,
) -> None:
    sqlite_repo.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    sqlite_repo.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    github = _FakeGitHubClient(
        releases_by_repo={
            "zortos293/Lichii": [
                _make_release(repo_name="zortos293/Lichii", tag_name="build-457"),
                _make_release(repo_name="zortos293/Lichii", tag_name="build-458"),
            ],
            "PCSX2/pcsx2": [
                _make_release(repo_name="PCSX2/pcsx2", tag_name="v2.2.0"),
            ],
        }
    )
    llm = _FakeLLMClient()
    vector_store = _make_vector_store()

    agent = PatchRadarAgent(
        check_releases=CheckReleasesUseCase(
            github_client=github,
            repository=sqlite_repo,
            llm_client=llm,
            vector_store=vector_store,
        ),
        ask_changelog=AskChangelogUseCase(
            vector_store=vector_store,
            llm_client=llm,
        ),
    )

    state_by_category = agent.run_check(category="port", limit=1)
    assert state_by_category.get("error") is None
    result = state_by_category.get("check_result")
    assert result is not None
    assert result.checked_repositories == ["zortos293/Lichii"]
    assert [item.version for item in result.new_releases] == ["build-457"]
    assert github.calls == [("zortos293", "Lichii", 1)]

    state_by_slug = agent.run_check(repo_slug="PCSX2/pcsx2", limit=3)
    assert state_by_slug.get("error") is None
    slug_result = state_by_slug.get("check_result")
    assert slug_result is not None
    assert slug_result.checked_repositories == ["PCSX2/pcsx2"]
    assert [item.version for item in slug_result.new_releases] == ["v2.2.0"]
    assert github.calls[-1] == ("PCSX2", "pcsx2", 3)


def test_agent_graph_rejects_invalid_intent_without_calling_use_cases(
    sqlite_repo: SQLiteRepository,
) -> None:
    github = _FakeGitHubClient()
    llm = _FakeLLMClient()
    vector_store = _make_vector_store()
    agent = PatchRadarAgent(
        check_releases=CheckReleasesUseCase(
            github_client=github,
            repository=sqlite_repo,
            llm_client=llm,
            vector_store=vector_store,
        ),
        ask_changelog=AskChangelogUseCase(
            vector_store=vector_store,
            llm_client=llm,
        ),
    )

    result = agent.invoke(cast(Any, {"intent": "invalido"}))
    assert result.get("iteration") == 0
    assert result.get("error") is not None
    assert "Intenção inválida" in result["error"]
    assert result.get("check_result") is None
    assert result.get("ask_result") is None
    assert github.calls == []
    assert llm.summarize_calls == 0
    assert llm.answer_calls == 0


def test_agent_graph_validates_and_enforces_iteration_limit(
    sqlite_repo: SQLiteRepository,
) -> None:
    github = _FakeGitHubClient()
    llm = _FakeLLMClient()
    vector_store = _make_vector_store()
    check_uc = CheckReleasesUseCase(
        github_client=github,
        repository=sqlite_repo,
        llm_client=llm,
        vector_store=vector_store,
    )
    ask_uc = AskChangelogUseCase(vector_store=vector_store, llm_client=llm)

    with pytest.raises(ValueError, match="default_max_iterations"):
        build_agent_graph(check_uc, ask_uc, default_max_iterations=0)

    with pytest.raises(ValueError, match="max_iterations"):
        PatchRadarAgent(check_uc, ask_uc, max_iterations=0)

    agent = PatchRadarAgent(check_uc, ask_uc, max_iterations=3)

    exhausted = agent.invoke({"intent": "check", "iteration": 3, "max_iterations": 3})
    assert exhausted.get("error") is not None
    assert "Limite máximo de iterações" in exhausted["error"]
    assert exhausted.get("iteration") == 3
    assert github.calls == []

    zero_max = agent.invoke({"intent": "ask", "question": "Teste", "max_iterations": 0})
    assert zero_max.get("error") is not None
    assert "Limite máximo de iterações" in zero_max["error"]
    assert llm.answer_calls == 0


@pytest.mark.parametrize(
    ("llm_error", "expected_message"),
    [
        (ExternalServiceError("Timeout no Gemini."), "Timeout no Gemini."),
        (LLMResponseError("JSON inválido do Gemini."), "JSON inválido do Gemini."),
    ],
)
def test_agent_graph_captures_domain_and_validation_errors(
    sqlite_repo: SQLiteRepository,
    llm_error: Exception,
    expected_message: str,
) -> None:
    sqlite_repo.add_repository(
        Repository(owner="zortos293", name="Lichii", category="port")
    )
    release = _make_release()
    vector_store = _make_vector_store()
    setup_llm = _FakeLLMClient()
    check_uc = CheckReleasesUseCase(
        github_client=_FakeGitHubClient(
            releases_by_repo={"zortos293/Lichii": [release]}
        ),
        repository=sqlite_repo,
        llm_client=setup_llm,
        vector_store=vector_store,
    )
    failing_llm = _FakeLLMClient(answer_error=llm_error)
    ask_uc = AskChangelogUseCase(vector_store=vector_store, llm_client=failing_llm)
    agent = PatchRadarAgent(check_releases=check_uc, ask_changelog=ask_uc)

    missing_repo_state = agent.run_check(repo_slug="nao/cadastrado")
    assert missing_repo_state.get("check_result") is None
    assert missing_repo_state.get("iteration") == 1
    assert missing_repo_state.get("error") is not None
    assert "nao/cadastrado" in missing_repo_state["error"]

    empty_question_state = agent.run_ask(question="   ")
    assert empty_question_state.get("ask_result") is None
    assert empty_question_state.get("iteration") == 1
    assert empty_question_state.get("error") is not None
    assert "pergunta" in empty_question_state["error"].lower()

    assert agent.run_check().get("error") is None
    failing_ask_state = agent.run_ask(question="O que mudou no Vulkan?")
    assert failing_ask_state.get("ask_result") is None
    assert failing_ask_state.get("iteration") == 1
    assert failing_ask_state.get("error") == expected_message


def test_agent_graph_stops_immediately_when_initial_state_has_error(
    sqlite_repo: SQLiteRepository,
) -> None:
    github = _FakeGitHubClient()
    llm = _FakeLLMClient()
    vector_store = _make_vector_store()
    agent = PatchRadarAgent(
        check_releases=CheckReleasesUseCase(
            github_client=github,
            repository=sqlite_repo,
            llm_client=llm,
            vector_store=vector_store,
        ),
        ask_changelog=AskChangelogUseCase(
            vector_store=vector_store,
            llm_client=llm,
        ),
    )

    state = agent.invoke({"intent": "check", "error": "Erro prévio"})
    assert state.get("error") == "Erro prévio"
    assert state.get("iteration") == 0
    assert github.calls == []
    assert llm.summarize_calls == 0
    assert llm.answer_calls == 0
