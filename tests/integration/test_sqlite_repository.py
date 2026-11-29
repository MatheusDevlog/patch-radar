from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from patch_radar.adapters.sqlite_repository import SQLiteRepository
from patch_radar.domain.entities import (
    ImpactLevel,
    ReleaseRaw,
    ReleaseSummary,
    Repository,
)
from patch_radar.domain.exceptions import RepositoryNotFoundError


def _make_release(
    *,
    repo_name: str = "PCSX2/pcsx2",
    tag_name: str = "v2.2.0",
    published_at: datetime | None = None,
    body: str = "Melhorias no renderizador Vulkan.",
    url: str | None = None,
) -> ReleaseRaw:
    return ReleaseRaw(
        repo_name=repo_name,
        tag_name=tag_name,
        published_at=published_at or datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
        body=body,
        url=url or f"https://github.com/{repo_name}/releases/tag/{tag_name}",
    )


def _make_summary(
    *,
    repo_name: str = "PCSX2/pcsx2",
    version: str = "v2.2.0",
    impact_level: ImpactLevel = "alto",
    categories: list[str] | None = None,
    summary_pt: str = "Melhorias importantes de desempenho em Vulkan.",
    highlights: list[str] | None = None,
) -> ReleaseSummary:
    return ReleaseSummary(
        repo_name=repo_name,
        version=version,
        impact_level=impact_level,
        categories=categories if categories is not None else ["Linux", "Performance"],
        summary_pt=summary_pt,
        highlights=(
            highlights if highlights is not None else ["Novo backend Vulkan 1.4"]
        ),
    )


@pytest.fixture
def repo() -> Iterator[SQLiteRepository]:
    with SQLiteRepository(":memory:") as repository:
        yield repository


def test_add_and_get_repository_is_idempotent(repo: SQLiteRepository) -> None:
    created = repo.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )

    assert created.id is not None
    assert created.created_at is not None
    assert created.full_name == "PCSX2/pcsx2"

    duplicate = repo.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    assert duplicate.id == created.id

    found = repo.get_repository("PCSX2", "pcsx2")
    assert found is not None
    assert found.id == created.id
    assert repo.get_repository("desconhecido", "inexistente") is None


def test_list_repositories_orders_and_filters_by_category(
    repo: SQLiteRepository,
) -> None:
    repo.add_repository(Repository(owner="PCSX2", name="pcsx2", category="emulador"))
    repo.add_repository(
        Repository(owner="dolphin-emu", name="dolphin", category="emulador")
    )
    repo.add_repository(
        Repository(owner="ValveSoftware", name="Proton", category="linux")
    )

    all_repos = repo.list_repositories()
    assert [item.full_name for item in all_repos] == [
        "PCSX2/pcsx2",
        "ValveSoftware/Proton",
        "dolphin-emu/dolphin",
    ]

    emulators = repo.list_repositories(category="emulador")
    assert [item.full_name for item in emulators] == [
        "PCSX2/pcsx2",
        "dolphin-emu/dolphin",
    ]


def test_persists_data_in_file_and_creates_parent_directory(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "patch_radar.db"

    with SQLiteRepository(db_file) as first_session:
        first_session.add_repository(
            Repository(owner="PCSX2", name="pcsx2", category="emulador")
        )

    assert db_file.exists()

    with SQLiteRepository(db_file) as second_session:
        found = second_session.get_repository("PCSX2", "pcsx2")
        assert found is not None
        assert found.category == "emulador"


def test_delete_repository_cascades_releases(repo: SQLiteRepository) -> None:
    saved_repo = repo.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    assert saved_repo.id is not None

    repo.save_release(saved_repo.id, _make_release(), _make_summary())
    assert repo.release_exists(saved_repo.id, "v2.2.0") is True

    with repo._connection:
        repo._connection.execute(
            "DELETE FROM repositories WHERE id = ?",
            (saved_repo.id,),
        )

    assert repo.release_exists(saved_repo.id, "v2.2.0") is False
    assert repo.list_releases() == []


def test_get_stats_on_empty_database(repo: SQLiteRepository) -> None:
    assert repo.get_stats() == {
        "total_repositories": 0,
        "total_releases": 0,
        "baixo": 0,
        "medio": 0,
        "alto": 0,
    }


def test_save_release_is_idempotent_and_checks_existence(
    repo: SQLiteRepository,
) -> None:
    saved_repo = repo.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    assert saved_repo.id is not None

    release = _make_release()
    summary = _make_summary(
        categories=["Linux", "Vulkan"],
        highlights=["Redução de stuttering", "Novo backend Vulkan 1.4"],
    )

    assert repo.release_exists(saved_repo.id, "v2.2.0") is False

    repo.save_release(saved_repo.id, release, summary)
    repo.save_release(saved_repo.id, release, summary)

    assert repo.release_exists(saved_repo.id, "v2.2.0") is True

    releases = repo.list_releases()
    assert len(releases) == 1
    assert releases[0].repo_name == "PCSX2/pcsx2"
    assert releases[0].version == "v2.2.0"
    assert releases[0].impact_level == "alto"
    assert releases[0].categories == ["Linux", "Vulkan"]
    assert releases[0].highlights == [
        "Redução de stuttering",
        "Novo backend Vulkan 1.4",
    ]


def test_save_release_raises_repository_not_found_for_invalid_repo_id(
    repo: SQLiteRepository,
) -> None:
    with pytest.raises(RepositoryNotFoundError):
        repo.save_release(999, _make_release(), _make_summary())


def test_list_releases_filters_by_repo_and_impact_level(
    repo: SQLiteRepository,
) -> None:
    pcsx2 = repo.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    dolphin = repo.add_repository(
        Repository(owner="dolphin-emu", name="dolphin", category="emulador")
    )
    assert pcsx2.id is not None
    assert dolphin.id is not None

    repo.save_release(
        pcsx2.id,
        _make_release(
            repo_name="PCSX2/pcsx2",
            tag_name="v2.1.0",
            published_at=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
        ),
        _make_summary(
            repo_name="PCSX2/pcsx2",
            version="v2.1.0",
            impact_level="baixo",
        ),
    )
    repo.save_release(
        pcsx2.id,
        _make_release(
            repo_name="PCSX2/pcsx2",
            tag_name="v2.2.0",
            published_at=datetime(2026, 1, 20, 12, 0, tzinfo=UTC),
        ),
        _make_summary(
            repo_name="PCSX2/pcsx2",
            version="v2.2.0",
            impact_level="alto",
        ),
    )
    repo.save_release(
        dolphin.id,
        _make_release(
            repo_name="dolphin-emu/dolphin",
            tag_name="2409",
            published_at=datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
        ),
        _make_summary(
            repo_name="dolphin-emu/dolphin",
            version="2409",
            impact_level="alto",
        ),
    )

    all_releases = repo.list_releases()
    assert [(item.repo_name, item.version) for item in all_releases] == [
        ("PCSX2/pcsx2", "v2.2.0"),
        ("dolphin-emu/dolphin", "2409"),
        ("PCSX2/pcsx2", "v2.1.0"),
    ]

    pcsx2_only = repo.list_releases(repo_name="PCSX2/pcsx2")
    assert [item.version for item in pcsx2_only] == ["v2.2.0", "v2.1.0"]

    high_only = repo.list_releases(impact_level="alto")
    assert [(item.repo_name, item.version) for item in high_only] == [
        ("PCSX2/pcsx2", "v2.2.0"),
        ("dolphin-emu/dolphin", "2409"),
    ]

    pcsx2_high = repo.list_releases(repo_name="PCSX2/pcsx2", impact_level="alto")
    assert [item.version for item in pcsx2_high] == ["v2.2.0"]


def test_get_stats_groups_releases_by_impact_level(repo: SQLiteRepository) -> None:
    pcsx2 = repo.add_repository(
        Repository(owner="PCSX2", name="pcsx2", category="emulador")
    )
    dolphin = repo.add_repository(
        Repository(owner="dolphin-emu", name="dolphin", category="emulador")
    )
    assert pcsx2.id is not None
    assert dolphin.id is not None

    repo.save_release(
        pcsx2.id,
        _make_release(tag_name="v2.1.0"),
        _make_summary(version="v2.1.0", impact_level="baixo"),
    )
    repo.save_release(
        pcsx2.id,
        _make_release(tag_name="v2.2.0"),
        _make_summary(version="v2.2.0", impact_level="alto"),
    )
    repo.save_release(
        dolphin.id,
        _make_release(repo_name="dolphin-emu/dolphin", tag_name="2409"),
        _make_summary(
            repo_name="dolphin-emu/dolphin",
            version="2409",
            impact_level="alto",
        ),
    )

    assert repo.get_stats() == {
        "total_repositories": 2,
        "total_releases": 3,
        "baixo": 1,
        "medio": 0,
        "alto": 2,
    }
