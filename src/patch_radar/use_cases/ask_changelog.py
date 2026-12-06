from patch_radar.domain.entities import ChangelogAnswer
from patch_radar.domain.ports import LLMClientPort, VectorStorePort
from patch_radar.use_cases.manage_repos import parse_repo_slug

NO_EVIDENCE_MESSAGE = (
    "Não há evidências indexadas no histórico de changelogs "
    "para responder a esta pergunta."
)


class AskChangelogUseCase:
    def __init__(
        self,
        vector_store: VectorStorePort,
        llm_client: LLMClientPort,
    ) -> None:
        self._vector_store = vector_store
        self._llm_client = llm_client

    def execute(
        self,
        question: str,
        top_k: int = 5,
        repo_slug: str | None = None,
    ) -> ChangelogAnswer:
        cleaned_question = question.strip()
        if not cleaned_question:
            raise ValueError("A pergunta não pode ser vazia.")
        if top_k <= 0:
            raise ValueError("top_k deve ser maior que zero.")

        repo_name: str | None = None
        if repo_slug is not None:
            owner, name = parse_repo_slug(repo_slug)
            repo_name = f"{owner}/{name}"

        chunks = self._vector_store.search(
            cleaned_question,
            top_k=top_k,
            repo_name=repo_name,
        )
        if not chunks:
            return ChangelogAnswer(
                question=cleaned_question,
                answer_pt=NO_EVIDENCE_MESSAGE,
                cited_versions=[],
                sources=[],
            )

        answer = self._llm_client.answer_from_context(cleaned_question, chunks)
        allowed_versions = {chunk.tag_name for chunk in chunks}
        allowed_sources = {chunk.url for chunk in chunks}
        valid_versions = list(
            dict.fromkeys(v for v in answer.cited_versions if v in allowed_versions)
        )
        valid_sources = list(
            dict.fromkeys(s for s in answer.sources if s in allowed_sources)
        )

        return answer.model_copy(
            update={
                "question": cleaned_question,
                "cited_versions": valid_versions,
                "sources": valid_sources,
            }
        )
