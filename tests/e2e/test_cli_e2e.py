from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.genai import errors
from typer.testing import CliRunner

from patch_radar.adapters.github_client import GitHubClient
from patch_radar.adapters.sqlite_repository import SQLiteRepository
from patch_radar.domain.entities import (
    ChangelogAnswer,
    ImpactLevel,
    ReleaseSummary,
)
from patch_radar.interfaces.cli import main as cli_main
from patch_radar.use_cases.ask_changelog import NO_EVIDENCE_MESSAGE

runner = CliRunner()


class _FakeGenAIResponse:
    def __init__(self, parsed: Any) -> None:
        self.parsed = parsed
        self.text = None


class _FakeEmbeddingItem:
    def __init__(self, values: list[float]) -> None:
        self.values = values


class _FakeEmbedResponse:
    def __init__(self, embeddings: list[_FakeEmbeddingItem]) -> None:
        self.embeddings = embeddings


class _FakeGenAIModels:
    def __init__(
        self,
        *,
        summaries_by_tag: dict[str, ReleaseSummary] | None = None,
        generate_errors_by_tag: dict[str, Exception] | None = None,
        answer_factory: Callable[[str, str], ChangelogAnswer] | None = None,
        embed_error: Exception | None = None,
    ) -> None:
        self._summaries_by_tag = summaries_by_tag or {}
        self._generate_errors_by_tag = generate_errors_by_tag or {}
        self._answer_factory = answer_factory
        self._embed_error = embed_error
        self.summarize_prompts: list[str] = []
        self.answer_prompts: list[str] = []
        self.embed_calls: list[list[str]] = []

    def generate_content(self, **kwargs: Any) -> _FakeGenAIResponse:
        prompt = str(kwargs["contents"])
        schema = kwargs["config"].response_schema

        if schema is ReleaseSummary:
            self.summarize_prompts.append(prompt)
            repo_name = self._extract_field(prompt, "Repositório:")
            tag_name = self._extract_field(prompt, "Versão:")
            if tag_name in self._generate_errors_by_tag:
                raise self._generate_errors_by_tag[tag_name]
            summary = self._summaries_by_tag.get(
                tag_name,
                ReleaseSummary(
                    repo_name=repo_name,
                    version=tag_name,
                    impact_level="medio",
                    categories=["Geral"],
                    summary_pt=f"Resumo da versão {tag_name} de {repo_name}.",
                    highlights=[f"Atualização {tag_name}"],
                ),
            )
            return _FakeGenAIResponse(parsed=summary)

        if schema is ChangelogAnswer:
            self.answer_prompts.append(prompt)
            question = self._extract_field(prompt, "Pergunta:")
            if self._answer_factory is not None:
                return _FakeGenAIResponse(parsed=self._answer_factory(question, prompt))
            versions = self._extract_all_fields(prompt, "Versão:")
            sources = self._extract_all_fields(prompt, "Fonte:")
            return _FakeGenAIResponse(
                parsed=ChangelogAnswer(
                    question=question,
                    answer_pt=f"Mudança identificada na versão {versions[0]}.",
                    cited_versions=versions,
                    sources=sources,
                )
            )

        raise AssertionError(f"Schema inesperado: {schema!r}")

    def embed_content(self, **kwargs: Any) -> _FakeEmbedResponse:
        if self._embed_error is not None:
            raise self._embed_error

        texts = [
            "".join(part.text or "" for part in item.parts)
            for item in kwargs["contents"]
        ]
        self.embed_calls.append(texts)
        embeddings = [_FakeEmbeddingItem(self._vectorize(text)) for text in texts]
        return _FakeEmbedResponse(embeddings=embeddings)

    @staticmethod
    def _extract_field(prompt: str, prefix: str) -> str:
        for line in prompt.splitlines():
            if line.startswith(prefix):
                return line.removeprefix(prefix).strip()
        return ""

    @staticmethod
    def _extract_all_fields(prompt: str, prefix: str) -> list[str]:
        return [
            line.removeprefix(prefix).strip()
            for line in prompt.splitlines()
            if line.startswith(prefix)
        ]

    @staticmethod
    def _vectorize(text: str) -> list[float]:
        lowered = text.lower()
        return [
            1.0 if "vulkan" in lowered else 0.01,
            1.0 if "audio" in lowered or "áudio" in lowered else 0.01,
            1.0 if "wayland" in lowered else 0.01,
            1.0 if "controle" in lowered or "dualsense" in lowered else 0.01,
            1.0 if "online" in lowered else 0.01,
        ]


class _FakeGenAIClient:
    def __init__(self, models: _FakeGenAIModels) -> None:
        self.models = models


def _release_payload(
    *,
    repo_name: str,
    tag_name: str,
    published_at: str = "2026-02-10T12:00:00Z",
    body: str | None = "Melhorias no renderizador Vulkan.",
    draft: bool = False,
) -> dict[str, Any]:
    return {
        "tag_name": tag_name,
        "published_at": published_at,
        "created_at": published_at,
        "body": body,
        "html_url": f"https://github.com/{repo_name}/releases/tag/{tag_name}",
        "draft": draft,
    }


def _summary(
    *,
    repo_name: str,
    version: str,
    impact_level: ImpactLevel,
    categories: list[str],
    summary_pt: str,
    highlights: list[str],
) -> ReleaseSummary:
    return ReleaseSummary(
        repo_name=repo_name,
        version=version,
        impact_level=impact_level,
        categories=categories,
        summary_pt=summary_pt,
        highlights=highlights,
    )


def _setup_e2e_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_handler: Callable[[httpx.Request], httpx.Response],
    models: _FakeGenAIModels,
) -> tuple[Path, Path]:
    db_path = tmp_path / "patch_radar.db"
    chroma_path = tmp_path / "chroma"
    monkeypatch.setenv("PATCH_RADAR_DB_PATH", str(db_path))
    monkeypatch.setenv("PATCH_RADAR_CHROMA_PATH", str(chroma_path))
    monkeypatch.setenv("GEMINI_API_KEY", "test-e2e-key")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(
        cli_main,
        "GitHubClient",
        lambda token=None: GitHubClient(
            token=token, transport=httpx.MockTransport(github_handler)
        ),
    )
    monkeypatch.setattr(
        "patch_radar.adapters.gemini_client.genai.Client",
        lambda api_key: _FakeGenAIClient(models),
    )
    return db_path, chroma_path


def _normalized(output: str) -> str:
    return " ".join(output.split())


def test_e2e_full_lifecycle_add_check_idempotency_ask_and_stats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payloads = {
        "/repos/zortos293/Lichii/releases": [
            _release_payload(
                repo_name="zortos293/Lichii",
                tag_name="build-457",
                published_at="2026-02-12T10:00:00Z",
                body="Corrigido stuttering severo no backend Vulkan no Linux.",
            ),
            _release_payload(
                repo_name="zortos293/Lichii",
                tag_name="build-458",
                published_at="2026-02-11T10:00:00Z",
                body="Estabilidade no modo online e ajuste de audio.",
            ),
            _release_payload(
                repo_name="zortos293/Lichii",
                tag_name="build-459-draft",
                published_at="2026-02-13T10:00:00Z",
                body="Rascunho que não deve ser ingerido.",
                draft=True,
            ),
        ],
        "/repos/PCSX2/pcsx2/releases": [
            _release_payload(
                repo_name="PCSX2/pcsx2",
                tag_name="v2.2.0",
                published_at="2026-02-09T10:00:00Z",
                body="Suporte a DualSense e correções no Wayland.",
            )
        ],
    }

    def github_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payloads.get(request.url.path, []))

    def answer_factory(question: str, prompt: str) -> ChangelogAnswer:
        versions = _FakeGenAIModels._extract_all_fields(prompt, "Versão:")
        sources = _FakeGenAIModels._extract_all_fields(prompt, "Fonte:")
        return ChangelogAnswer(
            question=question,
            answer_pt=f"Evidência confirmada na versão {versions[0]}.",
            cited_versions=["v999-inventada", versions[0], versions[0]],
            sources=["https://github.com/fake/inventado", sources[0], sources[0]],
        )

    models = _FakeGenAIModels(
        summaries_by_tag={
            "build-457": _summary(
                repo_name="zortos293/Lichii",
                version="build-457",
                impact_level="alto",
                categories=["Vulkan", "Linux"],
                summary_pt="Redução expressiva de travamentos no backend Vulkan.",
                highlights=["Menos stuttering de shaders"],
            ),
            "build-458": _summary(
                repo_name="zortos293/Lichii",
                version="build-458",
                impact_level="medio",
                categories=["Online", "Audio"],
                summary_pt="Melhorias de conectividade online e audio.",
                highlights=["Sessões online mais estáveis"],
            ),
            "v2.2.0": _summary(
                repo_name="PCSX2/pcsx2",
                version="v2.2.0",
                impact_level="alto",
                categories=["Controles", "Wayland"],
                summary_pt="Suporte nativo a DualSense e ajustes no Wayland.",
                highlights=["DualSense plug-and-play"],
            ),
        },
        answer_factory=answer_factory,
    )
    db_path, chroma_path = _setup_e2e_environment(
        tmp_path, monkeypatch, github_handler, models
    )

    add_lichii = runner.invoke(
        cli_main.app, ["add-repo", "zortos293/Lichii", "--category", "port"]
    )
    add_pcsx2 = runner.invoke(
        cli_main.app, ["add-repo", "PCSX2/pcsx2", "--category", "emulador"]
    )
    assert add_lichii.exit_code == 0
    assert add_pcsx2.exit_code == 0

    listed_all = runner.invoke(cli_main.app, ["list-repos"])
    assert listed_all.exit_code == 0
    assert "zortos293/Lichii" in listed_all.output
    assert "PCSX2/pcsx2" in listed_all.output

    listed_ports = runner.invoke(cli_main.app, ["list-repos", "--category", "port"])
    assert listed_ports.exit_code == 0
    assert "zortos293/Lichii" in listed_ports.output
    assert "PCSX2/pcsx2" not in listed_ports.output

    first_check = runner.invoke(cli_main.app, ["check"], env={"COLUMNS": "200"})
    assert first_check.exit_code == 0
    assert "Repositórios verificados: 2 | Novos releases: 3" in first_check.output
    assert "Ignorados (já processados): 0" in first_check.output
    assert "build-457" in first_check.output
    assert "build-458" in first_check.output
    assert "v2.2.0" in first_check.output
    assert "build-459-draft" not in first_check.output
    assert db_path.exists()
    assert chroma_path.exists()
    assert len(models.summarize_prompts) == 3
    assert len(models.embed_calls) == 3

    second_check = runner.invoke(cli_main.app, ["check"], env={"COLUMNS": "200"})
    assert second_check.exit_code == 0
    assert "Repositórios verificados: 2 | Novos releases: 0" in second_check.output
    assert "Ignorados (já processados): 3" in second_check.output
    assert "Nenhuma novidade encontrada." in second_check.output
    assert len(models.summarize_prompts) == 3
    assert len(models.embed_calls) == 3

    ask_lichii = runner.invoke(
        cli_main.app,
        [
            "ask",
            "O que mudou no Vulkan?",
            "--repo",
            "zortos293/Lichii",
            "--top-k",
            "1",
        ],
        env={"COLUMNS": "200"},
    )
    assert ask_lichii.exit_code == 0
    assert "build-457" in ask_lichii.output
    assert "https://github.com/zortos293/Lichii/releases/tag/build-457" in (
        ask_lichii.output
    )
    assert "v999-inventada" not in ask_lichii.output
    assert "fake/inventado" not in ask_lichii.output

    ask_pcsx2 = runner.invoke(
        cli_main.app,
        [
            "ask",
            "Tem novidades para controle DualSense no Wayland?",
            "--repo",
            "PCSX2/pcsx2",
            "--top-k",
            "1",
        ],
        env={"COLUMNS": "200"},
    )
    assert ask_pcsx2.exit_code == 0
    assert "v2.2.0" in ask_pcsx2.output
    assert "https://github.com/PCSX2/pcsx2/releases/tag/v2.2.0" in ask_pcsx2.output

    stats_res = runner.invoke(cli_main.app, ["stats"], env={"COLUMNS": "200"})
    assert stats_res.exit_code == 0
    assert "Repositórios monitorados" in stats_res.output
    assert "Releases processados" in stats_res.output
    with SQLiteRepository(db_path) as repo:
        assert repo.get_stats() == {
            "total_repositories": 2,
            "total_releases": 3,
            "baixo": 0,
            "medio": 1,
            "alto": 2,
        }


def test_e2e_empty_changelog_and_repo_without_releases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payloads = {
        "/repos/zortos293/Lichii/releases": [
            _release_payload(
                repo_name="zortos293/Lichii",
                tag_name="build-500",
                body=None,
            )
        ],
        "/repos/empty/project/releases": [],
    }

    def github_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payloads.get(request.url.path, []))

    models = _FakeGenAIModels(
        summaries_by_tag={
            "build-500": _summary(
                repo_name="zortos293/Lichii",
                version="build-500",
                impact_level="baixo",
                categories=["Manutenção"],
                summary_pt="Release publicado sem notas detalhadas.",
                highlights=[],
            )
        }
    )
    db_path, _ = _setup_e2e_environment(tmp_path, monkeypatch, github_handler, models)

    assert (
        runner.invoke(
            cli_main.app, ["add-repo", "zortos293/Lichii", "--category", "port"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli_main.app, ["add-repo", "empty/project", "--category", "ferramenta"]
        ).exit_code
        == 0
    )

    check_res = runner.invoke(cli_main.app, ["check"], env={"COLUMNS": "200"})
    assert check_res.exit_code == 0
    assert "Repositórios verificados: 2 | Novos releases: 1" in check_res.output
    assert "Avisos durante a verificação" not in check_res.output
    assert len(models.summarize_prompts) == 1
    assert "Sem notas de release informadas." in models.summarize_prompts[0]
    assert models.embed_calls == []

    ask_res = runner.invoke(
        cli_main.app, ["ask", "O que mudou no áudio?"], env={"COLUMNS": "200"}
    )
    assert ask_res.exit_code == 0
    assert NO_EVIDENCE_MESSAGE in _normalized(ask_res.output)
    assert models.answer_prompts == []

    with SQLiteRepository(db_path) as repo:
        assert repo.get_stats() == {
            "total_repositories": 2,
            "total_releases": 1,
            "baixo": 1,
            "medio": 0,
            "alto": 0,
        }


def test_e2e_duplicate_tags_in_github_payload_are_processed_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duplicate_item = _release_payload(
        repo_name="zortos293/Lichii",
        tag_name="build-457",
        body="Melhoria no backend Vulkan.",
    )

    def github_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[duplicate_item, duplicate_item])

    models = _FakeGenAIModels()
    db_path, _ = _setup_e2e_environment(tmp_path, monkeypatch, github_handler, models)

    assert (
        runner.invoke(
            cli_main.app, ["add-repo", "zortos293/Lichii", "--category", "port"]
        ).exit_code
        == 0
    )

    check_res = runner.invoke(cli_main.app, ["check"], env={"COLUMNS": "200"})
    assert check_res.exit_code == 0
    assert "Repositórios verificados: 1 | Novos releases: 1" in check_res.output
    assert "Ignorados (já processados): 1" in check_res.output
    assert len(models.summarize_prompts) == 1
    assert len(models.embed_calls) == 1

    with SQLiteRepository(db_path) as repo:
        releases = repo.list_releases()
        assert len(releases) == 1
        assert releases[0].version == "build-457"


def test_e2e_partial_api_failures_and_recovery_on_next_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github_recover = False

    def github_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/PCSX2/pcsx2/releases":
            if not github_recover:
                return httpx.Response(429)
            return httpx.Response(
                200,
                json=[
                    _release_payload(
                        repo_name="PCSX2/pcsx2",
                        tag_name="v2.2.0",
                        body="Suporte aprimorado no Wayland.",
                    )
                ],
            )
        return httpx.Response(
            200,
            json=[
                _release_payload(
                    repo_name="zortos293/Lichii",
                    tag_name="build-460",
                    body="Correções de latência de audio no Linux.",
                ),
                _release_payload(
                    repo_name="zortos293/Lichii",
                    tag_name="build-461",
                    body="Otimizações de pipeline Vulkan.",
                ),
            ],
        )

    models = _FakeGenAIModels(
        generate_errors_by_tag={
            "build-460": errors.APIError(
                503, {"error": {"message": "service unavailable"}}
            )
        }
    )
    db_path, _ = _setup_e2e_environment(tmp_path, monkeypatch, github_handler, models)

    assert (
        runner.invoke(
            cli_main.app, ["add-repo", "PCSX2/pcsx2", "--category", "emulador"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli_main.app, ["add-repo", "zortos293/Lichii", "--category", "port"]
        ).exit_code
        == 0
    )

    first_check = runner.invoke(cli_main.app, ["check"], env={"COLUMNS": "200"})
    assert first_check.exit_code == 0
    assert "Repositórios verificados: 2 | Novos releases: 1" in first_check.output
    assert "build-461" in first_check.output
    assert "Avisos durante a verificação" in first_check.output
    assert "PCSX2/pcsx2" in first_check.output
    assert "zortos293/Lichii@build-460" in first_check.output

    with SQLiteRepository(db_path) as repo:
        assert repo.get_stats()["total_releases"] == 1
        assert repo.release_exists(2, "build-461") is True
        assert repo.release_exists(2, "build-460") is False

    github_recover = True
    models._generate_errors_by_tag.clear()

    second_check = runner.invoke(cli_main.app, ["check"], env={"COLUMNS": "200"})
    assert second_check.exit_code == 0
    assert "Repositórios verificados: 2 | Novos releases: 2" in second_check.output
    assert "Ignorados (já processados): 1" in second_check.output
    assert "Avisos durante a verificação" not in second_check.output
    assert "build-460" in second_check.output
    assert "v2.2.0" in second_check.output

    with SQLiteRepository(db_path) as repo:
        assert repo.get_stats()["total_releases"] == 3

    ask_res = runner.invoke(
        cli_main.app,
        [
            "ask",
            "O que foi corrigido no audio?",
            "--repo",
            "zortos293/Lichii",
            "--top-k",
            "1",
        ],
        env={"COLUMNS": "200"},
    )
    assert ask_res.exit_code == 0
    assert "build-460" in ask_res.output


def test_e2e_embedding_timeout_prevents_partial_sqlite_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def github_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                _release_payload(
                    repo_name="zortos293/Lichii",
                    tag_name="build-470",
                    body="Melhorias no renderizador Vulkan.",
                )
            ],
        )

    models = _FakeGenAIModels(embed_error=httpx.ReadTimeout("timeout"))
    db_path, _ = _setup_e2e_environment(tmp_path, monkeypatch, github_handler, models)

    assert (
        runner.invoke(
            cli_main.app, ["add-repo", "zortos293/Lichii", "--category", "port"]
        ).exit_code
        == 0
    )

    check_res = runner.invoke(cli_main.app, ["check"], env={"COLUMNS": "200"})
    assert check_res.exit_code == 0
    assert "Novos releases: 0" in check_res.output
    assert "Avisos durante a verificação" in check_res.output
    assert "zortos293/Lichii@build-470" in check_res.output

    with SQLiteRepository(db_path) as repo:
        assert repo.get_stats()["total_releases"] == 0


def test_e2e_invalid_inputs_and_unregistered_repo_return_friendly_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def github_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    _setup_e2e_environment(tmp_path, monkeypatch, github_handler, _FakeGenAIModels())

    unregistered = runner.invoke(
        cli_main.app, ["check", "--repo", "nao/cadastrado"], env={"COLUMNS": "200"}
    )
    assert unregistered.exit_code == 1
    assert "nao/cadastrado" in unregistered.output
    assert "Traceback" not in unregistered.output

    blank_question = runner.invoke(cli_main.app, ["ask", "   "], env={"COLUMNS": "200"})
    assert blank_question.exit_code == 1
    assert "pergunta" in blank_question.output.lower()
    assert "Traceback" not in blank_question.output

    invalid_slug = runner.invoke(
        cli_main.app,
        ["ask", "O que mudou?", "--repo", "slug-invalido"],
        env={"COLUMNS": "200"},
    )
    assert invalid_slug.exit_code == 1
    assert "owner/name" in invalid_slug.output
    assert "Traceback" not in invalid_slug.output
