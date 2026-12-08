import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, cast

import streamlit as st

from patch_radar.adapters.agent_graph import PatchRadarAgent
from patch_radar.adapters.gemini_client import GeminiClient
from patch_radar.adapters.github_client import GitHubClient
from patch_radar.adapters.sqlite_repository import SQLiteRepository
from patch_radar.adapters.vector_store import ChromaVectorStore
from patch_radar.domain.entities import (
    ChangelogAnswer,
    ImpactLevel,
    ReleaseSummary,
    RepoCategory,
)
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
ALL_OPTION = "Todos"

REPO_CATEGORIES: tuple[RepoCategory, ...] = (
    "emulador",
    "port",
    "linux",
    "windows",
    "mac",
    "driver",
    "ferramenta",
)
IMPACT_LEVELS: tuple[ImpactLevel, ...] = ("alto", "medio", "baixo")
IMPACT_LABELS: dict[ImpactLevel, str] = {
    "alto": "Alto",
    "medio": "Médio",
    "baixo": "Baixo",
}
IMPACT_BADGES: dict[ImpactLevel, str] = {
    "alto": ":red[ALTO]",
    "medio": ":orange[MÉDIO]",
    "baixo": ":green[BAIXO]",
}

ManageReposFactory = Callable[[], AbstractContextManager[ManageReposUseCase]]
AgentFactory = Callable[[], AbstractContextManager[PatchRadarAgent]]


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


def format_error_message(exc: Exception) -> str:
    if isinstance(exc, GitHubRateLimitError):
        return f"{exc} Configure GITHUB_TOKEN ou aguarde o reset do limite."
    if isinstance(
        exc,
        (
            RepositoryNotFoundError,
            LLMResponseError,
            ExternalServiceError,
            PatchRadarError,
            ValueError,
        ),
    ):
        return str(exc)
    if isinstance(exc, OSError):
        return f"Não foi possível acessar o armazenamento local: {exc}"
    return f"Ocorreu uma falha inesperada: {exc}"


def render_stats_section(stats: dict[str, int]) -> None:
    col_repos, col_releases, col_high, col_medium, col_low = st.columns(5)
    col_repos.metric("Repositórios monitorados", stats.get("total_repositories", 0))
    col_releases.metric("Releases processados", stats.get("total_releases", 0))
    col_high.metric("Impacto alto", stats.get("alto", 0))
    col_medium.metric("Impacto médio", stats.get("medio", 0))
    col_low.metric("Impacto baixo", stats.get("baixo", 0))


def render_release_card(summary: ReleaseSummary) -> None:
    badge = IMPACT_BADGES.get(summary.impact_level, summary.impact_level.upper())
    with st.container(border=True):
        st.markdown(f"### {summary.repo_name} — `{summary.version}`")
        st.markdown(f"**Impacto:** {badge}")
        if summary.categories:
            st.markdown(f"**Categorias:** {', '.join(summary.categories)}")
        st.markdown(summary.summary_pt)
        if summary.highlights:
            st.markdown("**Destaques:**")
            highlights_markdown = "\n".join(f"- {item}" for item in summary.highlights)
            st.markdown(highlights_markdown)


def render_check_result(result: CheckReleasesResult) -> None:
    if not result.checked_repositories:
        st.info("Nenhum repositório encontrado para verificação.")
        return

    col_checked, col_new, col_skipped = st.columns(3)
    col_checked.metric("Repositórios verificados", len(result.checked_repositories))
    col_new.metric("Novos releases", len(result.new_releases))
    col_skipped.metric("Ignorados (já processados)", result.skipped_count)

    if not result.new_releases:
        st.info("Nenhuma novidade encontrada.")
    else:
        for summary in result.new_releases:
            render_release_card(summary)

    if result.errors:
        errors_markdown = "\n".join(f"- {item}" for item in result.errors)
        st.warning(f"Avisos durante a verificação:\n{errors_markdown}")


def render_ask_answer(answer: ChangelogAnswer) -> None:
    st.markdown(answer.answer_pt)
    if answer.cited_versions:
        versions = ", ".join(f"`{version}`" for version in answer.cited_versions)
        st.markdown(f"**Versões citadas:** {versions}")
    if answer.sources:
        sources_markdown = "\n".join(
            f"- [{source}]({source})" for source in answer.sources
        )
        st.markdown(f"**Fontes:**\n{sources_markdown}")


def render_repositories_tab(manage_repos_factory: ManageReposFactory) -> None:
    st.subheader("Métricas gerais")
    stats_container = st.container()

    st.subheader("Cadastrar repositório")
    add_feedback_container = st.container()
    with st.form("add_repo_form", clear_on_submit=True):
        repo_slug = st.text_input(
            "Repositório (owner/name)",
            placeholder="zortos293/Lichii",
            key="add_repo_slug",
        )
        category = st.selectbox(
            "Categoria",
            options=list(REPO_CATEGORIES),
            key="add_repo_category",
        )
        submitted = st.form_submit_button("Cadastrar repositório")

    if submitted:
        try:
            with manage_repos_factory() as use_case:
                saved = use_case.add_repository(
                    repo_slug,
                    cast(RepoCategory, category),
                )
        except Exception as exc:
            with add_feedback_container:
                st.error(format_error_message(exc))
        else:
            with add_feedback_container:
                st.success(
                    f"Repositório {saved.full_name} ({saved.category}) cadastrado."
                )

    st.subheader("Repositórios monitorados")
    selected_category_option = st.selectbox(
        "Filtrar por categoria",
        options=[ALL_OPTION, *REPO_CATEGORIES],
        key="repo_category_filter",
    )
    category_filter: RepoCategory | None = (
        None
        if selected_category_option == ALL_OPTION
        else cast(RepoCategory, selected_category_option)
    )

    try:
        with manage_repos_factory() as use_case:
            stats_data = use_case.get_stats()
            repositories = use_case.list_repositories(category=category_filter)
    except Exception as exc:
        st.error(format_error_message(exc))
        return

    with stats_container:
        render_stats_section(stats_data)

    if not repositories:
        st.info("Nenhum repositório cadastrado para o filtro selecionado.")
        return

    rows = [
        {
            "ID": repo.id if repo.id is not None else "-",
            "Repositório": repo.full_name,
            "Categoria": repo.category,
            "Cadastrado em": (
                repo.created_at.strftime("%Y-%m-%d %H:%M")
                if repo.created_at is not None
                else "-"
            ),
        }
        for repo in repositories
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)


def render_radar_tab(
    manage_repos_factory: ManageReposFactory,
    agent_factory: AgentFactory,
) -> None:
    try:
        with manage_repos_factory() as use_case:
            repositories = use_case.list_repositories()
    except Exception as exc:
        st.error(format_error_message(exc))
        return

    repo_options = [ALL_OPTION, *(repo.full_name for repo in repositories)]

    st.subheader("Verificar novidades")
    col_repo, col_category, col_limit = st.columns([3, 2, 1])
    check_repo_option = col_repo.selectbox(
        "Repositório",
        options=repo_options,
        key="check_repo_filter",
    )
    check_category_option = col_category.selectbox(
        "Categoria",
        options=[ALL_OPTION, *REPO_CATEGORIES],
        key="check_category_filter",
    )
    limit = int(
        col_limit.number_input(
            "Limite",
            min_value=1,
            max_value=50,
            value=10,
            step=1,
            key="check_limit",
        )
    )

    if st.button("Verificar novidades", key="run_check_button", type="primary"):
        selected_repo = None if check_repo_option == ALL_OPTION else check_repo_option
        selected_category: RepoCategory | None = (
            None
            if selected_repo is not None or check_category_option == ALL_OPTION
            else cast(RepoCategory, check_category_option)
        )
        try:
            with (
                st.spinner("Consultando GitHub e analisando releases..."),
                agent_factory() as agent,
            ):
                state = agent.run_check(
                    repo_slug=selected_repo,
                    category=selected_category,
                    limit=limit,
                )
        except Exception as exc:
            st.session_state["last_check_error"] = format_error_message(exc)
            st.session_state["last_check_result"] = None
        else:
            error = state.get("error")
            check_result = state.get("check_result")
            if error:
                st.session_state["last_check_error"] = error
                st.session_state["last_check_result"] = None
            elif check_result is None:
                st.session_state["last_check_error"] = (
                    "Nenhum resultado retornado pela verificação."
                )
                st.session_state["last_check_result"] = None
            else:
                st.session_state["last_check_error"] = None
                st.session_state["last_check_result"] = check_result

    last_check_error = st.session_state.get("last_check_error")
    last_check_result = st.session_state.get("last_check_result")
    if last_check_error:
        st.error(last_check_error)
    elif last_check_result is not None:
        render_check_result(last_check_result)

    st.divider()
    st.subheader("Histórico de releases")

    col_hist_repo, col_hist_impact = st.columns(2)
    history_repo_option = col_hist_repo.selectbox(
        "Filtrar histórico por repositório",
        options=repo_options,
        key="history_repo_filter",
    )
    history_impact_option = col_hist_impact.selectbox(
        "Filtrar por nível de impacto",
        options=[ALL_OPTION, *IMPACT_LEVELS],
        format_func=lambda opt: (
            ALL_OPTION if opt == ALL_OPTION else IMPACT_LABELS[cast(ImpactLevel, opt)]
        ),
        key="history_impact_filter",
    )

    history_repo = None if history_repo_option == ALL_OPTION else history_repo_option
    history_impact: ImpactLevel | None = (
        None
        if history_impact_option == ALL_OPTION
        else cast(ImpactLevel, history_impact_option)
    )

    try:
        with manage_repos_factory() as use_case:
            releases = use_case.list_releases(
                repo_name=history_repo,
                impact_level=history_impact,
            )
    except Exception as exc:
        st.error(format_error_message(exc))
        return

    if not releases:
        st.info("Nenhum release encontrado para os filtros selecionados.")
        return

    for summary in releases:
        render_release_card(summary)


def render_chat_tab(
    manage_repos_factory: ManageReposFactory,
    agent_factory: AgentFactory,
) -> None:
    try:
        with manage_repos_factory() as use_case:
            repositories = use_case.list_repositories()
    except Exception as exc:
        st.error(format_error_message(exc))
        return

    repo_options = [ALL_OPTION, *(repo.full_name for repo in repositories)]

    st.subheader("Consulta semântica de changelogs (RAG)")
    col_repo, col_top_k, col_clear = st.columns([3, 2, 1])
    ask_repo_option = col_repo.selectbox(
        "Filtrar busca por repositório",
        options=repo_options,
        key="ask_repo_filter",
    )
    top_k = col_top_k.slider(
        "Trechos recuperados (top_k)",
        min_value=1,
        max_value=10,
        value=5,
        key="ask_top_k",
    )
    if col_clear.button("Limpar chat", key="clear_chat_button"):
        st.session_state["chat_history"] = []

    if "chat_history" not in st.session_state:
        st.session_state["chat_history"] = []

    with st.form("ask_chat_form", clear_on_submit=True):
        question = st.text_input(
            "Pergunta sobre os changelogs",
            placeholder="Ex.: O que mudou no renderizador Vulkan?",
            key="ask_question_input",
        )
        asked = st.form_submit_button("Perguntar")

    if asked:
        selected_repo = None if ask_repo_option == ALL_OPTION else ask_repo_option
        answer: ChangelogAnswer | None = None
        error_message: str | None = None
        try:
            with (
                st.spinner("Buscando evidências nos changelogs..."),
                agent_factory() as agent,
            ):
                state = agent.run_ask(
                    question=question,
                    top_k=top_k,
                    repo_slug=selected_repo,
                )
        except Exception as exc:
            error_message = format_error_message(exc)
        else:
            error = state.get("error")
            ask_result = state.get("ask_result")
            if error:
                error_message = error
            elif ask_result is None:
                error_message = "Nenhuma resposta retornada pelo agente."
            else:
                answer = ask_result

        chat_history = cast(list[dict[str, Any]], st.session_state["chat_history"])
        chat_history.append(
            {
                "question": question.strip() or "(pergunta vazia)",
                "answer": answer,
                "error": error_message,
            }
        )

    history = cast(list[dict[str, Any]], st.session_state["chat_history"])
    if not history:
        st.info("Faça uma pergunta para consultar os changelogs indexados.")
        return

    for entry in history:
        with st.chat_message("user"):
            st.markdown(entry["question"])
        with st.chat_message("assistant"):
            if entry["error"]:
                st.error(entry["error"])
            elif entry["answer"] is not None:
                render_ask_answer(entry["answer"])


def render_app(
    manage_repos_factory: ManageReposFactory | None = None,
    agent_factory: AgentFactory | None = None,
) -> None:
    resolved_manage_repos = manage_repos_factory or open_manage_repos
    resolved_agent = agent_factory or open_agent

    st.set_page_config(page_title="Patch Radar", page_icon="📡", layout="wide")
    st.title("Patch Radar")
    st.caption(
        "Monitoramento automatizado de releases no GitHub e "
        "consulta semântica de changelogs via RAG."
    )

    tab_repos, tab_radar, tab_chat = st.tabs(
        ["Repositórios e Métricas", "Radar e Histórico", "Chat RAG"]
    )
    with tab_repos:
        render_repositories_tab(resolved_manage_repos)
    with tab_radar:
        render_radar_tab(resolved_manage_repos, resolved_agent)
    with tab_chat:
        render_chat_tab(resolved_manage_repos, resolved_agent)


if __name__ == "__main__":
    render_app()
