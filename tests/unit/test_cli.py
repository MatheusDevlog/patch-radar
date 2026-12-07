from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from patch_radar.adapters.agent_graph import AgentState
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
from patch_radar.interfaces.cli import main as cli_main
from patch_radar.use_cases.check_releases import CheckReleasesResult

runner = CliRunner()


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


def test_cli_help_lists_all_commands() -> None:
    result = runner.invoke(cli_main.app, ["--help"])

    assert result.exit_code == 0
    for command_name in ("add-repo", "list-repos", "check", "ask", "stats"):
        assert command_name in result.output


def test_cli_add_and_list_repos_with_category_filter_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "cli.db"
    monkeypatch.setenv("PATCH_RADAR_DB_PATH", str(db_path))

    empty_list = runner.invoke(cli_main.app, ["list-repos"])
    assert empty_list.exit_code == 0
    assert "Nenhum repositório cadastrado" in empty_list.output

    add_lichii = runner.invoke(
        cli_main.app,
        ["add-repo", "zortos293/Lichii", "--category", "port"],
    )
    assert add_lichii.exit_code == 0
    assert "zortos293/Lichii" in add_lichii.output
    assert "port" in add_lichii.output

    add_pcsx2 = runner.invoke(
        cli_main.app,
        ["add-repo", "PCSX2/pcsx2", "--category", "emulador"],
    )
    assert add_pcsx2.exit_code == 0

    all_repos = runner.invoke(cli_main.app, ["list-repos"])
    assert all_repos.exit_code == 0
    assert "zortos293/Lichii" in all_repos.output
    assert "PCSX2/pcsx2" in all_repos.output

    ports_only = runner.invoke(cli_main.app, ["list-repos", "--category", "port"])
    assert ports_only.exit_code == 0
    assert "zortos293/Lichii" in ports_only.output
    assert "PCSX2/pcsx2" not in ports_only.output

    invalid_slug = runner.invoke(cli_main.app, ["add-repo", "slug-invalido"])
    assert invalid_slug.exit_code == 1
    assert "owner/name" in invalid_slug.output
    assert "Traceback" not in invalid_slug.output


def test_cli_stats_displays_repository_and_release_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "stats.db"
    monkeypatch.setenv("PATCH_RADAR_DB_PATH", str(db_path))

    with SQLiteRepository(db_path) as repository:
        saved = repository.add_repository(
            Repository(owner="zortos293", name="Lichii", category="port")
        )
        assert saved.id is not None
        repository.save_release(
            saved.id,
            ReleaseRaw(
                repo_name="zortos293/Lichii",
                tag_name="build-457",
                published_at=datetime(2026, 2, 10, 12, 0, tzinfo=UTC),
                body="Otimização Vulkan.",
                url="https://github.com/zortos293/Lichii/releases/tag/build-457",
            ),
            ReleaseSummary(
                repo_name="zortos293/Lichii",
                version="build-457",
                impact_level="alto",
                categories=["Vulkan"],
                summary_pt="Melhoria no backend Vulkan.",
                highlights=["Menos stuttering"],
            ),
        )

    result = runner.invoke(cli_main.app, ["stats"])
    assert result.exit_code == 0
    assert "Repositórios monitorados" in result.output
    assert "Releases processados" in result.output
    assert "Impacto alto" in result.output
    assert "1" in result.output


def test_cli_check_renders_new_releases_and_partial_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agent = _FakeAgent(
        check_state={
            "intent": "check",
            "check_result": CheckReleasesResult(
                checked_repositories=["zortos293/Lichii", "PCSX2/pcsx2"],
                new_releases=[
                    ReleaseSummary(
                        repo_name="zortos293/Lichii",
                        version="build-457",
                        impact_level="alto",
                        categories=["Vulkan", "Linux"],
                        summary_pt="Correções críticas no renderizador Vulkan.",
                        highlights=["Menos travamentos ao compilar shaders"],
                    )
                ],
                skipped_count=2,
                errors=["PCSX2/pcsx2: Limite de requisições atingido."],
            ),
            "error": None,
        }
    )

    @contextmanager
    def _fake_open_agent() -> Iterator[_FakeAgent]:
        yield fake_agent

    monkeypatch.setattr(cli_main, "open_agent", _fake_open_agent)

    result = runner.invoke(
        cli_main.app,
        ["check", "--repo", "zortos293/Lichii", "--limit", "5"],
    )
    assert result.exit_code == 0
    assert fake_agent.check_calls == [("zortos293/Lichii", None, 5)]
    assert "build-457" in result.output
    assert "alto" in result.output
    assert "Correções críticas no renderizador Vulkan." in result.output
    assert "Menos travamentos ao compilar shaders" in result.output
    assert "Avisos durante a verificação" in result.output
    assert "PCSX2/pcsx2" in result.output


def test_cli_check_handles_empty_repositories_and_agent_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_agent = _FakeAgent(
        check_state={
            "intent": "check",
            "check_result": CheckReleasesResult(),
            "error": None,
        }
    )

    @contextmanager
    def _empty_open_agent() -> Iterator[_FakeAgent]:
        yield empty_agent

    monkeypatch.setattr(cli_main, "open_agent", _empty_open_agent)
    empty_res = runner.invoke(cli_main.app, ["check"])
    assert empty_res.exit_code == 0
    assert "Nenhum repositório encontrado para verificação" in empty_res.output

    error_agent = _FakeAgent(
        check_state={
            "intent": "check",
            "check_result": None,
            "error": "Repositório não cadastrado: nao/existe.",
        }
    )

    @contextmanager
    def _error_open_agent() -> Iterator[_FakeAgent]:
        yield error_agent

    monkeypatch.setattr(cli_main, "open_agent", _error_open_agent)
    err_res = runner.invoke(cli_main.app, ["check", "--repo", "nao/existe"])
    assert err_res.exit_code == 1
    assert "Repositório não cadastrado: nao/existe." in err_res.output
    assert "Traceback" not in err_res.output


def test_cli_ask_renders_answer_citations_and_handles_agent_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ok_agent = _FakeAgent(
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

    @contextmanager
    def _ok_open_agent() -> Iterator[_FakeAgent]:
        yield ok_agent

    monkeypatch.setattr(cli_main, "open_agent", _ok_open_agent)
    ok_res = runner.invoke(
        cli_main.app,
        ["ask", "O que mudou no Vulkan?", "--repo", "zortos293/Lichii", "--top-k", "3"],
    )
    assert ok_res.exit_code == 0
    assert ok_agent.ask_calls == [("O que mudou no Vulkan?", 3, "zortos293/Lichii")]
    assert "build-457" in ok_res.output
    assert "https://github.com/zortos293/Lichii/releases/tag/build-457" in ok_res.output

    fail_agent = _FakeAgent(
        ask_state={
            "intent": "ask",
            "ask_result": None,
            "error": "A pergunta não pode ser vazia.",
        }
    )

    @contextmanager
    def _fail_open_agent() -> Iterator[_FakeAgent]:
        yield fail_agent

    monkeypatch.setattr(cli_main, "open_agent", _fail_open_agent)
    fail_res = runner.invoke(cli_main.app, ["ask", "   "])
    assert fail_res.exit_code == 1
    assert "A pergunta não pode ser vazia." in fail_res.output
    assert "Traceback" not in fail_res.output


@pytest.mark.parametrize("command_args", [["check"], ["ask", "O que mudou?"]])
def test_cli_shows_friendly_error_when_gemini_api_key_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command_args: list[str],
) -> None:
    monkeypatch.setenv("PATCH_RADAR_DB_PATH", str(tmp_path / "cli.db"))
    monkeypatch.setenv("PATCH_RADAR_CHROMA_PATH", str(tmp_path / "chroma"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    result = runner.invoke(cli_main.app, command_args)
    assert result.exit_code == 1
    assert "GEMINI_API_KEY" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    ("raised_error", "expected_snippet"),
    [
        (GitHubRateLimitError("Limite excedido."), "GITHUB_TOKEN"),
        (ExternalServiceError("Falha de rede."), "Falha de rede."),
    ],
)
def test_cli_handles_external_service_exceptions_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    raised_error: Exception,
    expected_snippet: str,
) -> None:
    failing_agent = _FakeAgent(check_error=raised_error)

    @contextmanager
    def _failing_open_agent() -> Iterator[_FakeAgent]:
        yield failing_agent

    monkeypatch.setattr(cli_main, "open_agent", _failing_open_agent)

    result = runner.invoke(cli_main.app, ["check"])
    assert result.exit_code == 1
    assert expected_snippet in result.output
    assert "Traceback" not in result.output


def test_cli_check_renders_no_updates_message_when_all_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    idle_agent = _FakeAgent(
        check_state={
            "intent": "check",
            "check_result": CheckReleasesResult(
                checked_repositories=["zortos293/Lichii"],
                new_releases=[],
                skipped_count=2,
                errors=[],
            ),
            "error": None,
        }
    )

    @contextmanager
    def _idle_open_agent() -> Iterator[_FakeAgent]:
        yield idle_agent

    monkeypatch.setattr(cli_main, "open_agent", _idle_open_agent)

    result = runner.invoke(cli_main.app, ["check"])
    assert result.exit_code == 0
    assert "Ignorados (já processados): 2" in result.output
    assert "Nenhuma novidade encontrada." in result.output


def test_cli_handles_missing_agent_results_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_state_agent = _FakeAgent(check_state={}, ask_state={})

    @contextmanager
    def _open_empty_state_agent() -> Iterator[_FakeAgent]:
        yield empty_state_agent

    monkeypatch.setattr(cli_main, "open_agent", _open_empty_state_agent)

    check_res = runner.invoke(cli_main.app, ["check"])
    assert check_res.exit_code == 1
    assert "Nenhum resultado retornado pela verificação." in check_res.output
    assert "Traceback" not in check_res.output

    ask_res = runner.invoke(cli_main.app, ["ask", "O que mudou?"])
    assert ask_res.exit_code == 1
    assert "Nenhuma resposta retornada pelo agente." in ask_res.output
    assert "Traceback" not in ask_res.output


@pytest.mark.parametrize(
    ("raised_error", "expected_snippet"),
    [
        (RepositoryNotFoundError("Repositório ausente."), "Repositório ausente."),
        (LLMResponseError("JSON inválido."), "JSON inválido."),
        (PatchRadarError("Erro genérico de domínio."), "Erro genérico de domínio."),
        (OSError("Permissão negada"), "armazenamento local"),
        (RuntimeError("Falha imprevista"), "falha inesperada"),
    ],
)
def test_cli_handles_remaining_command_errors_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    raised_error: Exception,
    expected_snippet: str,
) -> None:
    failing_agent = _FakeAgent(check_error=raised_error, ask_error=raised_error)

    @contextmanager
    def _failing_open_agent() -> Iterator[_FakeAgent]:
        yield failing_agent

    monkeypatch.setattr(cli_main, "open_agent", _failing_open_agent)

    check_res = runner.invoke(cli_main.app, ["check"])
    assert check_res.exit_code == 1
    assert expected_snippet in check_res.output
    assert "Traceback" not in check_res.output

    ask_res = runner.invoke(cli_main.app, ["ask", "Teste"])
    assert ask_res.exit_code == 1
    assert expected_snippet in ask_res.output
    assert "Traceback" not in ask_res.output


@pytest.mark.parametrize("command_args", [["list-repos"], ["stats"]])
def test_cli_handles_local_storage_error_on_repository_commands(
    monkeypatch: pytest.MonkeyPatch,
    command_args: list[str],
) -> None:
    @contextmanager
    def _failing_open_manage_repos() -> Iterator[object]:
        raise OSError("Disco somente leitura")
        yield

    monkeypatch.setattr(cli_main, "open_manage_repos", _failing_open_manage_repos)

    result = runner.invoke(cli_main.app, command_args)
    assert result.exit_code == 1
    assert "armazenamento local" in result.output
    assert "Traceback" not in result.output
