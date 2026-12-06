import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from patch_radar.adapters.agent_graph import PatchRadarAgent
from patch_radar.adapters.gemini_client import GeminiClient
from patch_radar.adapters.github_client import GitHubClient
from patch_radar.adapters.sqlite_repository import SQLiteRepository
from patch_radar.adapters.vector_store import ChromaVectorStore
from patch_radar.domain.entities import ChangelogAnswer, ReleaseSummary, RepoCategory
from patch_radar.domain.exceptions import (
    ExternalServiceError,
    GitHubRateLimitError,
    LLMResponseError,
    PatchRadarError,
    RepositoryNotFoundError,
)
from patch_radar.use_cases.ask_changelog import AskChangelogUseCase
from patch_radar.use_cases.check_releases import (
    CheckReleasesResult,
    CheckReleasesUseCase,
)
from patch_radar.use_cases.manage_repos import ManageReposUseCase

DEFAULT_DB_PATH = "data/patch_radar.db"
DEFAULT_CHROMA_PATH = "data/chroma"

IMPACT_STYLES: dict[str, str] = {
    "alto": "bold red",
    "medio": "bold yellow",
    "baixo": "bold green",
}

IMPACT_BORDER_STYLES: dict[str, str] = {
    "alto": "red",
    "medio": "yellow",
    "baixo": "green",
}

app = typer.Typer(
    name="patch-radar",
    help=(
        "Monitoramento automatizado de releases no GitHub e "
        "consulta semântica de changelogs via RAG."
    ),
    no_args_is_help=True,
    rich_markup_mode="rich",
)

console = Console()
error_console = Console(stderr=True)


@app.callback()
def cli_root() -> None:
    return None


@contextmanager
def open_manage_repos(db_path: str | None = None) -> Iterator[ManageReposUseCase]:
    resolved_db_path = db_path or os.getenv("PATCH_RADAR_DB_PATH") or DEFAULT_DB_PATH
    with SQLiteRepository(resolved_db_path) as repository:
        yield ManageReposUseCase(repository=repository)


@contextmanager
def open_agent(
    db_path: str | None = None,
    chroma_path: str | None = None,
) -> Iterator[PatchRadarAgent]:
    resolved_db_path = db_path or os.getenv("PATCH_RADAR_DB_PATH") or DEFAULT_DB_PATH
    resolved_chroma_path = (
        chroma_path or os.getenv("PATCH_RADAR_CHROMA_PATH") or DEFAULT_CHROMA_PATH
    )
    github_token = os.getenv("GITHUB_TOKEN") or None
    gemini_api_key = os.getenv("GEMINI_API_KEY") or None

    gemini_client = GeminiClient(api_key=gemini_api_key)
    github_client = GitHubClient(token=github_token)
    vector_store = ChromaVectorStore(
        embedding_client=gemini_client,
        persist_directory=resolved_chroma_path,
    )

    with SQLiteRepository(resolved_db_path) as repository:
        check_releases = CheckReleasesUseCase(
            github_client=github_client,
            repository=repository,
            llm_client=gemini_client,
            vector_store=vector_store,
        )
        ask_changelog = AskChangelogUseCase(
            vector_store=vector_store,
            llm_client=gemini_client,
        )
        yield PatchRadarAgent(
            check_releases=check_releases,
            ask_changelog=ask_changelog,
        )


def _exit_with_error(message: str, title: str = "Erro") -> NoReturn:
    error_console.print(
        Panel(
            message,
            title=title,
            border_style="red",
            expand=False,
        )
    )
    raise typer.Exit(code=1)


def _handle_command_error(exc: Exception) -> NoReturn:
    if isinstance(exc, GitHubRateLimitError):
        _exit_with_error(
            f"{exc} Configure GITHUB_TOKEN ou aguarde o reset do limite.",
            title="Limite de API do GitHub",
        )
    if isinstance(exc, RepositoryNotFoundError):
        _exit_with_error(str(exc), title="Repositório não encontrado")
    if isinstance(exc, LLMResponseError):
        _exit_with_error(str(exc), title="Resposta inválida do LLM")
    if isinstance(exc, ExternalServiceError):
        _exit_with_error(str(exc), title="Erro de serviço externo")
    if isinstance(exc, PatchRadarError):
        _exit_with_error(str(exc), title="Erro de domínio")
    if isinstance(exc, ValueError):
        _exit_with_error(str(exc), title="Entrada ou configuração inválida")
    if isinstance(exc, OSError):
        _exit_with_error(
            f"Não foi possível acessar o armazenamento local: {exc}",
            title="Erro de acesso local",
        )
    _exit_with_error(
        f"Ocorreu uma falha inesperada: {exc}",
        title="Erro inesperado",
    )


def _render_release_card(summary: ReleaseSummary) -> None:
    impact_style = IMPACT_STYLES.get(summary.impact_level, "bold white")
    border_style = IMPACT_BORDER_STYLES.get(summary.impact_level, "blue")
    lines = [
        f"[bold]Impacto:[/bold] [{impact_style}]{summary.impact_level}[/{impact_style}]"
    ]
    if summary.categories:
        lines.append(f"[bold]Categorias:[/bold] {', '.join(summary.categories)}")
    lines.append(f"\n{summary.summary_pt}")
    if summary.highlights:
        lines.append("\n[bold]Destaques:[/bold]")
        lines.extend(f"- {item}" for item in summary.highlights)

    console.print(
        Panel(
            "\n".join(lines),
            title=f"{summary.repo_name} — {summary.version}",
            border_style=border_style,
            expand=False,
        )
    )


def _render_check_result(result: CheckReleasesResult) -> None:
    if not result.checked_repositories:
        console.print(
            "[yellow]Nenhum repositório encontrado para verificação.[/yellow]"
        )
        return

    console.print(
        f"[bold]Repositórios verificados:[/bold] {len(result.checked_repositories)} | "
        f"[bold]Novos releases:[/bold] {len(result.new_releases)} | "
        f"[bold]Ignorados (já processados):[/bold] {result.skipped_count}"
    )

    if not result.new_releases:
        console.print("[dim]Nenhuma novidade encontrada.[/dim]")
    else:
        for summary in result.new_releases:
            _render_release_card(summary)

    if result.errors:
        console.print(
            Panel(
                "\n".join(f"- {item}" for item in result.errors),
                title="Avisos durante a verificação",
                border_style="yellow",
                expand=False,
            )
        )


def _render_ask_result(answer: ChangelogAnswer) -> None:
    lines = [answer.answer_pt]
    if answer.cited_versions:
        versions = ", ".join(answer.cited_versions)
        lines.append(f"\n[bold]Versões citadas:[/bold] {versions}")
    if answer.sources:
        lines.append("\n[bold]Fontes:[/bold]")
        lines.extend(f"- {source}" for source in answer.sources)

    console.print(
        Panel(
            "\n".join(lines),
            title="Resposta do Patch Radar",
            border_style="cyan",
            expand=False,
        )
    )


@app.command("add-repo")
def add_repo(
    repo: Annotated[str, typer.Argument(help="Repositório no formato owner/name.")],
    category: Annotated[
        RepoCategory,
        typer.Option("--category", "-c", help="Categoria do repositório."),
    ] = "ferramenta",
) -> None:
    try:
        with open_manage_repos() as use_case:
            saved = use_case.add_repository(repo, category)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_command_error(exc)

    console.print(
        Panel(
            (
                f"Repositório: [bold]{saved.full_name}[/bold]\n"
                f"Categoria: {saved.category}\n"
                f"ID local: {saved.id}"
            ),
            title="Repositório cadastrado",
            border_style="green",
            expand=False,
        )
    )


@app.command("list-repos")
def list_repos(
    category: Annotated[
        RepoCategory | None,
        typer.Option("--category", "-c", help="Filtrar por categoria."),
    ] = None,
) -> None:
    try:
        with open_manage_repos() as use_case:
            repositories = use_case.list_repositories(category=category)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_command_error(exc)

    if not repositories:
        console.print("[yellow]Nenhum repositório cadastrado.[/yellow]")
        return

    table = Table(title="Repositórios Monitorados")
    table.add_column("ID", justify="right", style="cyan")
    table.add_column("Repositório", style="bold")
    table.add_column("Categoria", style="magenta")
    table.add_column("Cadastrado em", style="dim")

    for item in repositories:
        created_text = (
            item.created_at.strftime("%Y-%m-%d %H:%M")
            if item.created_at is not None
            else "-"
        )
        table.add_row(
            str(item.id) if item.id is not None else "-",
            item.full_name,
            item.category,
            created_text,
        )

    console.print(table)


@app.command("check")
def check(
    repo: Annotated[
        str | None,
        typer.Option("--repo", "-r", help="Repositório específico (owner/name)."),
    ] = None,
    category: Annotated[
        RepoCategory | None,
        typer.Option("--category", "-c", help="Filtrar por categoria."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option(
            "--limit",
            "-l",
            min=1,
            help="Limite de releases por repositório.",
        ),
    ] = 10,
) -> None:
    try:
        with open_agent() as agent:
            state = agent.run_check(repo_slug=repo, category=category, limit=limit)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_command_error(exc)

    error = state.get("error")
    if error:
        _exit_with_error(error, title="Falha ao verificar releases")

    result = state.get("check_result")
    if result is None:
        _exit_with_error(
            "Nenhum resultado retornado pela verificação.",
            title="Falha ao verificar releases",
        )

    _render_check_result(result)


@app.command("ask")
def ask(
    question: Annotated[
        str,
        typer.Argument(help="Pergunta sobre os changelogs indexados."),
    ],
    repo: Annotated[
        str | None,
        typer.Option(
            "--repo",
            "-r",
            help="Filtrar busca semântica por repositório (owner/name).",
        ),
    ] = None,
    top_k: Annotated[
        int,
        typer.Option(
            "--top-k",
            "-k",
            min=1,
            help="Quantidade máxima de trechos recuperados.",
        ),
    ] = 5,
) -> None:
    try:
        with open_agent() as agent:
            state = agent.run_ask(question=question, top_k=top_k, repo_slug=repo)
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_command_error(exc)

    error = state.get("error")
    if error:
        _exit_with_error(error, title="Falha na consulta RAG")

    answer = state.get("ask_result")
    if answer is None:
        _exit_with_error(
            "Nenhuma resposta retornada pelo agente.",
            title="Falha na consulta RAG",
        )

    _render_ask_result(answer)


@app.command("stats")
def stats() -> None:
    try:
        with open_manage_repos() as use_case:
            stats_data = use_case.get_stats()
    except typer.Exit:
        raise
    except Exception as exc:
        _handle_command_error(exc)

    table = Table(title="Estatísticas do Patch Radar")
    table.add_column("Métrica", style="bold")
    table.add_column("Valor", justify="right", style="cyan")

    table.add_row(
        "Repositórios monitorados", str(stats_data.get("total_repositories", 0))
    )
    table.add_row("Releases processados", str(stats_data.get("total_releases", 0)))
    table.add_row("Impacto alto", str(stats_data.get("alto", 0)))
    table.add_row("Impacto médio", str(stats_data.get("medio", 0)))
    table.add_row("Impacto baixo", str(stats_data.get("baixo", 0)))

    console.print(table)


if __name__ == "__main__":
    app()
