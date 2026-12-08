from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from patch_radar.adapters.agent_graph import AgentState, PatchRadarAgent
from patch_radar.adapters.sqlite_repository import SQLiteRepository
from patch_radar.domain.entities import (
    ChangelogAnswer,
    ReleaseRaw,
    ReleaseSummary,
    RepoCategory,
    Repository,
)
from patch_radar.domain.exceptions import (
    ExternalServiceError,
    GitHubRateLimitError,
    LLMResponseError,
    PatchRadarError,
    RepositoryNotFoundError,
)
from patch_radar.interfaces.ui import app as ui_app
from patch_radar.use_cases.check_releases import CheckReleasesResult
from patch_radar.use_cases.manage_repos import ManageReposUseCase


class _FakeAgent:
    def __init__(
        self,
        *,
        check_state: AgentState | None = None,
        ask_state: AgentState | None = None,
        check_error: Exception | None = None,
        ask_error: Exception | None = None,
    ) -> None:
        self._check_state = check_state or {}
        self._ask_state = ask_state or {}
        self._check_error = check_error
        self._ask_error = ask_error
        self.check_calls: list[tuple[str | None, RepoCategory | None, int]] = []
        self.ask_calls: list[tuple[str, int, str | None]] = []

    def run_check(
        self,
        repo_slug: str | None = None,
        category: RepoCategory | None = None,
        limit: int = 10,
    ) -> AgentState:
        self.check_calls.append((repo_slug, category, limit))
        if self._check_error is not None:
            raise self._check_error
        return self._check_state

    def run_ask(
        self,
        question: str,
        top_k: int = 5,
        repo_slug: str | None = None,
    ) -> AgentState:
        self.ask_calls.append((question, top_k, repo_slug))
        if self._ask_error is not None:
            raise self._ask_error
        return self._ask_state


def _run_ui_app() -> None:
    from patch_radar.interfaces.ui import app as ui_module

    ui_module.render_app()


def _seed_sample_releases(db_path: Path) -> None:
    with SQLiteRepository(db_path) as repository:
        lichii = repository.add_repository(
            Repository(owner="zortos293", name="Lichii", category="port")
        )
        pcsx2 = repository.add_repository(
            Repository(owner="PCSX2", name="pcsx2", category="emulador")
        )
        assert lichii.id is not None
        assert pcsx2.id is not None

        repository.save_release(
            lichii.id,
            ReleaseRaw(
                repo_name="zortos293/Lichii",
                tag_name="build-457",
                published_at=datetime(2026, 2, 10, 12, 0, tzinfo=UTC),
                body="Correções críticas no Vulkan.",
                url="https://github.com/zortos293/Lichii/releases/tag/build-457",
            ),
            ReleaseSummary(
                repo_name="zortos293/Lichii",
                version="build-457",
                impact_level="alto",
                categories=["Vulkan", "Linux"],
                summary_pt="Correções críticas no renderizador Vulkan.",
                highlights=["Menos travamentos ao compilar shaders"],
            ),
        )
        repository.save_release(
            lichii.id,
            ReleaseRaw(
                repo_name="zortos293/Lichii",
                tag_name="build-456",
                published_at=datetime(2026, 2, 1, 12, 0, tzinfo=UTC),
                body="Ajustes menores de interface.",
                url="https://github.com/zortos293/Lichii/releases/tag/build-456",
            ),
            ReleaseSummary(
                repo_name="zortos293/Lichii",
                version="build-456",
                impact_level="baixo",
                categories=["UI"],
                summary_pt="Ajustes visuais no menu inicial.",
                highlights=["Ícones atualizados"],
            ),
        )
        repository.save_release(
            pcsx2.id,
            ReleaseRaw(
                repo_name="PCSX2/pcsx2",
                tag_name="v2.2.0",
                published_at=datetime(2026, 2, 5, 12, 0, tzinfo=UTC),
                body="Melhorias de compatibilidade.",
                url="https://github.com/PCSX2/pcsx2/releases/tag/v2.2.0",
            ),
            ReleaseSummary(
                repo_name="PCSX2/pcsx2",
                version="v2.2.0",
                impact_level="medio",
                categories=["Emulação"],
                summary_pt="Melhoria na compatibilidade com controles.",
                highlights=["Novo mapeamento automático"],
            ),
        )


def _patch_ui_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    db_path: Path,
    fake_agent: _FakeAgent | None = None,
) -> None:
    @contextmanager
    def _open_test_repos() -> Iterator[ManageReposUseCase]:
        with SQLiteRepository(db_path) as repository:
            yield ManageReposUseCase(repository=repository)

    monkeypatch.setattr(ui_app, "open_manage_repos", _open_test_repos)

    if fake_agent is not None:

        @contextmanager
        def _open_test_agent() -> Iterator[_FakeAgent]:
            yield fake_agent

        monkeypatch.setattr(ui_app, "open_agent", _open_test_agent)


def test_ui_from_file_smoke_renders_and_manages_repositories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "ui_smoke.db"
    monkeypatch.setenv("PATCH_RADAR_DB_PATH", str(db_path))

    app_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "patch_radar"
        / "interfaces"
        / "ui"
        / "app.py"
    )
    at = AppTest.from_file(app_path)
    at.run()

    assert not at.exception
    assert at.title[0].value == "Patch Radar"
    assert [tab.label for tab in at.tabs] == [
        "Repositórios e Métricas",
        "Radar e Histórico",
        "Chat RAG",
    ]
    assert at.metric[0].value == "0"
    assert at.metric[1].value == "0"

    at.text_input(key="add_repo_slug").input("zortos293/Lichii")
    at.selectbox(key="add_repo_category").select("port")
    next(btn for btn in at.button if btn.label == "Cadastrar repositório").click()
    at.run()

    assert not at.exception
    assert any("zortos293/Lichii" in msg.value for msg in at.success)
    assert at.metric[0].value == "1"
    assert len(at.dataframe) == 1
    assert list(at.dataframe[0].value["Repositório"]) == ["zortos293/Lichii"]

    at.text_input(key="add_repo_slug").input("PCSX2/pcsx2")
    at.selectbox(key="add_repo_category").select("emulador")
    next(btn for btn in at.button if btn.label == "Cadastrar repositório").click()
    at.run()

    assert not at.exception
    assert at.metric[0].value == "2"
    assert len(at.dataframe[0].value) == 2

    at.selectbox(key="repo_category_filter").select("port").run()
    assert not at.exception
    assert list(at.dataframe[0].value["Repositório"]) == ["zortos293/Lichii"]


def test_ui_repositories_tab_handles_invalid_slug_and_storage_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "ui_errors.db"
    _patch_ui_dependencies(monkeypatch, db_path)

    at = AppTest.from_function(_run_ui_app)
    at.run()
    at.text_input(key="add_repo_slug").input("slug-invalido")
    next(btn for btn in at.button if btn.label == "Cadastrar repositório").click()
    at.run()

    assert not at.exception
    assert any("owner/name" in err.value for err in at.error)

    @contextmanager
    def _failing_open_manage_repos() -> Iterator[ManageReposUseCase]:
        raise OSError("Disco somente leitura")
        yield

    monkeypatch.setattr(ui_app, "open_manage_repos", _failing_open_manage_repos)
    at_storage_err = AppTest.from_function(_run_ui_app)
    at_storage_err.run()

    assert not at_storage_err.exception
    assert any("armazenamento local" in err.value for err in at_storage_err.error)


def test_ui_radar_tab_runs_check_renders_cards_and_filters_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "ui_radar.db"
    _seed_sample_releases(db_path)

    fake_agent = _FakeAgent(
        check_state={
            "intent": "check",
            "check_result": CheckReleasesResult(
                checked_repositories=["zortos293/Lichii"],
                new_releases=[
                    ReleaseSummary(
                        repo_name="zortos293/Lichii",
                        version="build-458",
                        impact_level="alto",
                        categories=["Wayland", "Audio"],
                        summary_pt="Suporte aprimorado ao Wayland.",
                        highlights=["Latência de áudio reduzida"],
                    )
                ],
                skipped_count=1,
                errors=["PCSX2/pcsx2: Limite de requisições atingido."],
            ),
            "error": None,
        }
    )
    _patch_ui_dependencies(monkeypatch, db_path, fake_agent=fake_agent)

    at = AppTest.from_function(_run_ui_app)
    at.run()

    at.selectbox(key="check_repo_filter").select("zortos293/Lichii")
    at.number_input(key="check_limit").set_value(5)
    at.button(key="run_check_button").click()
    at.run()

    assert not at.exception
    assert fake_agent.check_calls == [("zortos293/Lichii", None, 5)]
    markdown_text = "\n".join(item.value for item in at.markdown)
    assert "build-458" in markdown_text
    assert "Suporte aprimorado ao Wayland." in markdown_text
    assert "Latência de áudio reduzida" in markdown_text
    assert any("PCSX2/pcsx2" in item.value for item in at.warning)

    at.selectbox(key="history_repo_filter").select("zortos293/Lichii")
    at.selectbox(key="history_impact_filter").select("alto")
    at.run()

    filtered_text = "\n".join(item.value for item in at.markdown)
    assert "build-457" in filtered_text
    assert "build-456" not in filtered_text
    assert "v2.2.0" not in filtered_text

    at.selectbox(key="history_repo_filter").select("PCSX2/pcsx2")
    at.selectbox(key="history_impact_filter").select("alto")
    at.run()

    assert any(
        "Nenhum release encontrado para os filtros selecionados." in info.value
        for info in at.info
    )


@pytest.mark.parametrize(
    ("check_state", "check_error", "expected_widget", "expected_snippet"),
    [
        (
            {
                "intent": "check",
                "check_result": CheckReleasesResult(),
                "error": None,
            },
            None,
            "info",
            "Nenhum repositório encontrado para verificação.",
        ),
        (
            {
                "intent": "check",
                "check_result": CheckReleasesResult(
                    checked_repositories=["zortos293/Lichii"],
                    new_releases=[],
                    skipped_count=2,
                    errors=[],
                ),
                "error": None,
            },
            None,
            "info",
            "Nenhuma novidade encontrada.",
        ),
        (
            {
                "intent": "check",
                "check_result": None,
                "error": "Repositório não cadastrado: nao/existe.",
            },
            None,
            "error",
            "Repositório não cadastrado: nao/existe.",
        ),
        (
            {},
            None,
            "error",
            "Nenhum resultado retornado pela verificação.",
        ),
        (
            None,
            GitHubRateLimitError("Limite excedido."),
            "error",
            "GITHUB_TOKEN",
        ),
        (
            None,
            ExternalServiceError("Falha de rede."),
            "error",
            "Falha de rede.",
        ),
    ],
)
def test_ui_radar_tab_handles_empty_skipped_and_error_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    check_state: AgentState | None,
    check_error: Exception | None,
    expected_widget: str,
    expected_snippet: str,
) -> None:
    db_path = tmp_path / "ui_radar_states.db"
    fake_agent = _FakeAgent(check_state=check_state, check_error=check_error)
    _patch_ui_dependencies(monkeypatch, db_path, fake_agent=fake_agent)

    at = AppTest.from_function(_run_ui_app)
    at.run()
    at.button(key="run_check_button").click()
    at.run()

    assert not at.exception
    widgets = getattr(at, expected_widget)
    assert any(expected_snippet in item.value for item in widgets)


def test_ui_chat_tab_asks_question_displays_citations_and_clears_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "ui_chat.db"
    _seed_sample_releases(db_path)

    fake_agent = _FakeAgent(
        ask_state={
            "intent": "ask",
            "ask_result": ChangelogAnswer(
                question="O que mudou no Vulkan?",
                answer_pt="O pipeline Vulkan reduziu travamentos na build-457.",
                cited_versions=["build-457"],
                sources=["https://github.com/zortos293/Lichii/releases/tag/build-457"],
            ),
            "error": None,
        }
    )
    _patch_ui_dependencies(monkeypatch, db_path, fake_agent=fake_agent)

    at = AppTest.from_function(_run_ui_app)
    at.run()

    at.selectbox(key="ask_repo_filter").select("zortos293/Lichii")
    at.slider(key="ask_top_k").set_value(3)
    at.text_input(key="ask_question_input").input("O que mudou no Vulkan?")
    next(btn for btn in at.button if btn.label == "Perguntar").click()
    at.run()

    assert not at.exception
    assert fake_agent.ask_calls == [("O que mudou no Vulkan?", 3, "zortos293/Lichii")]
    assert len(at.chat_message) == 2
    markdown_text = "\n".join(item.value for item in at.markdown)
    assert "O pipeline Vulkan reduziu travamentos na build-457." in markdown_text
    assert "`build-457`" in markdown_text
    assert "https://github.com/zortos293/Lichii/releases/tag/build-457" in markdown_text

    at.button(key="clear_chat_button").click()
    at.run()

    assert not at.exception
    assert len(at.chat_message) == 0
    assert any(
        "Faça uma pergunta para consultar os changelogs indexados." in info.value
        for info in at.info
    )


@pytest.mark.parametrize(
    ("ask_state", "ask_error", "expected_snippet"),
    [
        (
            {
                "intent": "ask",
                "ask_result": None,
                "error": "A pergunta não pode ser vazia.",
            },
            None,
            "A pergunta não pode ser vazia.",
        ),
        (
            {},
            None,
            "Nenhuma resposta retornada pelo agente.",
        ),
        (
            None,
            LLMResponseError("JSON inválido."),
            "JSON inválido.",
        ),
        (
            None,
            ValueError("GEMINI_API_KEY não configurada."),
            "GEMINI_API_KEY",
        ),
    ],
)
def test_ui_chat_tab_handles_agent_errors_and_missing_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ask_state: AgentState | None,
    ask_error: Exception | None,
    expected_snippet: str,
) -> None:
    db_path = tmp_path / "ui_chat_errors.db"
    fake_agent = _FakeAgent(ask_state=ask_state, ask_error=ask_error)
    _patch_ui_dependencies(monkeypatch, db_path, fake_agent=fake_agent)

    at = AppTest.from_function(_run_ui_app)
    at.run()

    at.text_input(key="ask_question_input").input("Teste")
    next(btn for btn in at.button if btn.label == "Perguntar").click()
    at.run()

    assert not at.exception
    assert any(expected_snippet in err.value for err in at.error)


def test_ui_composition_roots_wire_dependencies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "wiring.db"
    chroma_path = tmp_path / "chroma"

    with ui_app.open_manage_repos(str(db_path)) as manage_repos:
        saved = manage_repos.add_repository("zortos293/Lichii", "port")
        assert saved.full_name == "zortos293/Lichii"

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with (
        pytest.raises(ValueError, match="GEMINI_API_KEY"),
        ui_app.open_agent(db_path=str(db_path), chroma_path=str(chroma_path)),
    ):
        pass

    class _DummyGemini:
        def __init__(self, api_key: str | None = None) -> None:
            self.api_key = api_key

        def summarize_release(self, release: ReleaseRaw) -> ReleaseSummary:
            return ReleaseSummary(
                repo_name=release.repo_name,
                version=release.tag_name,
                impact_level="baixo",
                summary_pt="Resumo",
            )

        def answer_from_context(
            self, question: str, chunks: list[Any]
        ) -> ChangelogAnswer:
            return ChangelogAnswer(question=question, answer_pt="Resposta")

        def embed_texts(self, texts: list[str]) -> list[list[float]]:
            return [[0.1] for _ in texts]

    class _DummyVectorStore:
        def __init__(self, embedding_client: Any, persist_directory: str = "") -> None:
            self.embedding_client = embedding_client
            self.persist_directory = persist_directory

        def index_chunks(self, chunks: list[Any]) -> None:
            return None

        def search(
            self, query: str, top_k: int = 5, repo_name: str | None = None
        ) -> list[Any]:
            return []

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(ui_app, "GeminiClient", _DummyGemini)
    monkeypatch.setattr(ui_app, "ChromaVectorStore", _DummyVectorStore)

    with ui_app.open_agent(db_path=str(db_path), chroma_path=str(chroma_path)) as agent:
        assert isinstance(agent, PatchRadarAgent)


@pytest.mark.parametrize(
    ("exc", "expected_snippet"),
    [
        (GitHubRateLimitError("Limite atingido."), "GITHUB_TOKEN"),
        (RepositoryNotFoundError("Ausente."), "Ausente."),
        (LLMResponseError("Schema inválido."), "Schema inválido."),
        (ExternalServiceError("Timeout."), "Timeout."),
        (PatchRadarError("Erro de domínio."), "Erro de domínio."),
        (ValueError("Entrada inválida."), "Entrada inválida."),
        (OSError("Permissão negada"), "armazenamento local"),
        (RuntimeError("Falha imprevista"), "falha inesperada"),
    ],
)
def test_ui_format_error_message_maps_exceptions_cleanly(
    exc: Exception,
    expected_snippet: str,
) -> None:
    message = ui_app.format_error_message(exc)
    assert expected_snippet in message
