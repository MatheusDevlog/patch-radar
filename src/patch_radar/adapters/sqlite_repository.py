import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

from patch_radar.domain.entities import (
    ImpactLevel,
    ReleaseRaw,
    ReleaseSummary,
    RepoCategory,
    Repository,
)
from patch_radar.domain.exceptions import RepositoryNotFoundError

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS repositories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(owner, name)
);

CREATE TABLE IF NOT EXISTS releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id INTEGER NOT NULL,
    tag_name TEXT NOT NULL,
    published_at TEXT NOT NULL,
    raw_body TEXT NOT NULL,
    impact_level TEXT NOT NULL,
    summary_pt TEXT NOT NULL,
    categories_json TEXT NOT NULL DEFAULT '[]',
    highlights_json TEXT NOT NULL DEFAULT '[]',
    url TEXT NOT NULL,
    read_at TEXT NOT NULL,
    FOREIGN KEY (repo_id) REFERENCES repositories(id) ON DELETE CASCADE,
    UNIQUE(repo_id, tag_name)
);
"""


class SQLiteRepository:
    def __init__(self, db_path: str | Path = ":memory:") -> None:
        db_target = str(db_path)
        if db_target != ":memory:":
            Path(db_target).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(db_target)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._initialize_schema()

    def _initialize_schema(self) -> None:
        self._connection.executescript(SCHEMA_SQL)

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def add_repository(self, repository: Repository) -> Repository:
        created_at = (repository.created_at or datetime.now(UTC)).isoformat()
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO repositories (owner, name, category, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(owner, name) DO NOTHING
                """,
                (repository.owner, repository.name, repository.category, created_at),
            )
        saved = self.get_repository(repository.owner, repository.name)
        if saved is None:
            raise RuntimeError(
                f"Falha ao recuperar repositório salvo: {repository.full_name}."
            )
        return saved

    def get_repository(self, owner: str, name: str) -> Repository | None:
        cursor = self._connection.execute(
            """
            SELECT id, owner, name, category, created_at
            FROM repositories
            WHERE owner = ? AND name = ?
            """,
            (owner, name),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return self._row_to_repository(row)

    def list_repositories(
        self, category: RepoCategory | None = None
    ) -> list[Repository]:
        if category is None:
            cursor = self._connection.execute(
                """
                SELECT id, owner, name, category, created_at
                FROM repositories
                ORDER BY owner, name
                """
            )
        else:
            cursor = self._connection.execute(
                """
                SELECT id, owner, name, category, created_at
                FROM repositories
                WHERE category = ?
                ORDER BY owner, name
                """,
                (category,),
            )
        return [self._row_to_repository(row) for row in cursor.fetchall()]

    def _row_to_repository(self, row: sqlite3.Row) -> Repository:
        return Repository(
            id=row["id"],
            owner=row["owner"],
            name=row["name"],
            category=row["category"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def release_exists(self, repo_id: int, tag_name: str) -> bool:
        cursor = self._connection.execute(
            """
            SELECT 1
            FROM releases
            WHERE repo_id = ? AND tag_name = ?
            LIMIT 1
            """,
            (repo_id, tag_name),
        )
        return cursor.fetchone() is not None

    def save_release(
        self, repo_id: int, release: ReleaseRaw, summary: ReleaseSummary
    ) -> None:
        read_at = datetime.now(UTC).isoformat()
        categories_json = json.dumps(summary.categories, ensure_ascii=False)
        highlights_json = json.dumps(summary.highlights, ensure_ascii=False)
        try:
            with self._connection:
                self._connection.execute(
                    """
                    INSERT INTO releases (
                        repo_id,
                        tag_name,
                        published_at,
                        raw_body,
                        impact_level,
                        summary_pt,
                        categories_json,
                        highlights_json,
                        url,
                        read_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(repo_id, tag_name) DO NOTHING
                    """,
                    (
                        repo_id,
                        release.tag_name,
                        release.published_at.isoformat(),
                        release.body,
                        summary.impact_level,
                        summary.summary_pt,
                        categories_json,
                        highlights_json,
                        release.url,
                        read_at,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise RepositoryNotFoundError(
                f"Repositório com id {repo_id} não encontrado no banco local."
            ) from exc

    def list_releases(
        self,
        repo_name: str | None = None,
        impact_level: ImpactLevel | None = None,
    ) -> list[ReleaseSummary]:
        query = """
                SELECT
                    rep.owner || '/' || rep.name AS repo_name,
                    rel.tag_name,
                    rel.impact_level,
                    rel.summary_pt,
                    rel.categories_json,
                    rel.highlights_json
                FROM releases AS rel
                JOIN repositories AS rep ON rel.repo_id = rep.id
            """
        conditions: list[str] = []
        params: list[str] = []

        if repo_name is not None:
            conditions.append("rep.owner || '/' || rep.name = ?")
            params.append(repo_name)

        if impact_level is not None:
            conditions.append("rel.impact_level = ?")
            params.append(impact_level)

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " ORDER BY rel.published_at DESC, rel.id DESC"
        cursor = self._connection.execute(query, params)
        return [self._row_to_release_summary(row) for row in cursor.fetchall()]

    def _row_to_release_summary(self, row: sqlite3.Row) -> ReleaseSummary:
        return ReleaseSummary(
            repo_name=row["repo_name"],
            version=row["tag_name"],
            impact_level=row["impact_level"],
            categories=json.loads(row["categories_json"]),
            summary_pt=row["summary_pt"],
            highlights=json.loads(row["highlights_json"]),
        )

    def get_stats(self) -> dict[str, int]:
        repo_row = self._connection.execute(
            "SELECT COUNT(*) AS total FROM repositories"
        ).fetchone()
        total_repositories = int(repo_row["total"]) if repo_row is not None else 0

        stats: dict[str, int] = {
            "total_repositories": total_repositories,
            "total_releases": 0,
            "baixo": 0,
            "medio": 0,
            "alto": 0,
        }
        cursor = self._connection.execute(
            """
            SELECT impact_level, COUNT(*) AS total
            FROM releases
            GROUP BY impact_level
            """
        )
        for row in cursor.fetchall():
            level = str(row["impact_level"])
            count = int(row["total"])
            stats[level] = count
            stats["total_releases"] += count
        return stats
