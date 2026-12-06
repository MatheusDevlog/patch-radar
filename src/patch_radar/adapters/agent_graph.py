from typing import Any, Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from patch_radar.domain.entities import ChangelogAnswer, RepoCategory
from patch_radar.domain.exceptions import PatchRadarError
from patch_radar.use_cases.ask_changelog import AskChangelogUseCase
from patch_radar.use_cases.check_releases import (
    CheckReleasesResult,
    CheckReleasesUseCase,
)

AgentIntent = Literal["check", "ask"]
DEFAULT_MAX_ITERATIONS = 3


class AgentState(TypedDict, total=False):
    intent: AgentIntent
    repo_slug: str | None
    category: RepoCategory | None
    limit: int
    question: str | None
    top_k: int
    iteration: int
    max_iterations: int
    check_result: CheckReleasesResult | None
    ask_result: ChangelogAnswer | None
    error: str | None


def build_agent_graph(
    check_releases: CheckReleasesUseCase,
    ask_changelog: AskChangelogUseCase,
    default_max_iterations: int = DEFAULT_MAX_ITERATIONS,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    if default_max_iterations <= 0:
        raise ValueError("default_max_iterations deve ser maior que zero.")

    def route_request(state: AgentState) -> AgentState:
        if state.get("error"):
            return {}

        iteration = state.get("iteration", 0)
        max_iterations = state.get("max_iterations", default_max_iterations)
        if max_iterations <= 0 or iteration >= max_iterations:
            return {
                "iteration": iteration,
                "max_iterations": max_iterations,
                "error": "Limite máximo de iterações atingido na execução do agente.",
            }

        intent = state.get("intent")
        if intent not in ("check", "ask"):
            return {
                "iteration": iteration,
                "max_iterations": max_iterations,
                "error": (
                    f"Intenção inválida para o agente: {intent!r}. "
                    "Use 'check' ou 'ask'."
                ),
            }

        return {
            "iteration": iteration,
            "max_iterations": max_iterations,
            "error": None,
        }

    def select_route(state: AgentState) -> Literal["check", "ask", "finish"]:
        if state.get("error"):
            return "finish"
        intent = state.get("intent")
        if intent == "check":
            return "check"
        if intent == "ask":
            return "ask"
        return "finish"

    def run_check(state: AgentState) -> AgentState:
        next_iteration = state.get("iteration", 0) + 1
        try:
            result = check_releases.execute(
                repo_slug=state.get("repo_slug"),
                category=state.get("category"),
                limit=state.get("limit", 10),
            )
        except (PatchRadarError, ValueError) as exc:
            return {
                "iteration": next_iteration,
                "check_result": None,
                "error": str(exc),
            }

        return {
            "iteration": next_iteration,
            "check_result": result,
            "error": None,
        }

    def run_ask(state: AgentState) -> AgentState:
        next_iteration = state.get("iteration", 0) + 1
        try:
            answer = ask_changelog.execute(
                question=state.get("question") or "",
                top_k=state.get("top_k", 5),
                repo_slug=state.get("repo_slug"),
            )
        except (PatchRadarError, ValueError) as exc:
            return {
                "iteration": next_iteration,
                "ask_result": None,
                "error": str(exc),
            }

        return {
            "iteration": next_iteration,
            "ask_result": answer,
            "error": None,
        }

    builder = StateGraph(AgentState)
    builder.add_node("route_request", route_request)
    builder.add_node("run_check", run_check)
    builder.add_node("run_ask", run_ask)
    builder.add_edge(START, "route_request")
    builder.add_conditional_edges(
        "route_request",
        select_route,
        {
            "check": "run_check",
            "ask": "run_ask",
            "finish": END,
        },
    )
    builder.add_edge("run_check", END)
    builder.add_edge("run_ask", END)
    return builder.compile()


class PatchRadarAgent:
    def __init__(
        self,
        check_releases: CheckReleasesUseCase,
        ask_changelog: AskChangelogUseCase,
        max_iterations: int = DEFAULT_MAX_ITERATIONS,
    ) -> None:
        if max_iterations <= 0:
            raise ValueError("max_iterations deve ser maior que zero.")
        self._max_iterations = max_iterations
        self._graph = build_agent_graph(
            check_releases=check_releases,
            ask_changelog=ask_changelog,
            default_max_iterations=max_iterations,
        )

    @property
    def graph(self) -> CompiledStateGraph[Any, Any, Any, Any]:
        return self._graph

    def invoke(self, state: AgentState) -> AgentState:
        iteration = state.get("iteration", 0)
        max_iterations = state.get("max_iterations", self._max_iterations)
        initial_state: AgentState = {
            **state,
            "iteration": iteration,
            "max_iterations": max_iterations,
        }
        recursion_limit = max(max_iterations * 2 + 2, 5)
        result = self._graph.invoke(
            initial_state,
            config={"recursion_limit": recursion_limit},
        )
        return cast(AgentState, result)

    def run_check(
        self,
        repo_slug: str | None = None,
        category: RepoCategory | None = None,
        limit: int = 10,
    ) -> AgentState:
        return self.invoke(
            {
                "intent": "check",
                "repo_slug": repo_slug,
                "category": category,
                "limit": limit,
            }
        )

    def run_ask(
        self,
        question: str,
        top_k: int = 5,
        repo_slug: str | None = None,
    ) -> AgentState:
        return self.invoke(
            {
                "intent": "ask",
                "question": question,
                "top_k": top_k,
                "repo_slug": repo_slug,
            }
        )
