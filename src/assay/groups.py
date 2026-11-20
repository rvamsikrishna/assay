"""Change sets (linked PRs) and the service map, and what chat may read because of them."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from assay.analysis.related import LinkSuggestion, PrFacts, suggest_links
from assay.chat.tools import RepoTarget, Resolver
from assay.db.models import PrGroup, PrGroupMember, PrSnapshot, PullRequest, Repo, ServiceLink
from assay.git.diff_parse import DiffFile
from assay.github.reader import GitHubReader
from assay.github.urls import PrUrlError, parse_pr_ref
from assay.pipeline.common import load_snapshot_view, local_mirror, review_snapshot
from assay.services import Services

_NAME_SEPARATOR = "/"


class GroupError(Exception):
    pass


def facts(pr: PullRequest) -> PrFacts:
    return PrFacts(
        id=pr.id,
        repo=pr.repo.full_name.lower(),
        number=pr.number,
        title=pr.title,
        body=pr.body,
        head_ref=pr.head_ref,
        base_ref=pr.base_ref,
        url=pr.url,
    )


def group_of(session: Session, pr_id: int) -> PrGroup | None:
    member = session.scalar(select(PrGroupMember).where(PrGroupMember.pr_id == pr_id))
    return session.get(PrGroup, member.group_id) if member else None


def group_members(session: Session, pr_id: int) -> list[PullRequest]:
    """The other PRs in this PR's group."""
    group = group_of(session, pr_id)
    if group is None:
        return []
    others = [session.get(PullRequest, m.pr_id) for m in group.members if m.pr_id != pr_id]
    return [pr for pr in others if pr is not None]


def analysed_members(session: Session, pr_id: int) -> list[tuple[PullRequest, PrSnapshot]]:
    """The other PRs in this PR's group that have a snapshot to compare with."""
    out: list[tuple[PullRequest, PrSnapshot]] = []
    for other in group_members(session, pr_id):
        snapshot = review_snapshot(session, other.id)
        if snapshot is not None:
            out.append((other, snapshot))
    return out


def suggestions(session: Session, pr: PullRequest) -> list[LinkSuggestion]:
    grouped = {m.id for m in group_members(session, pr.id)}
    candidates = [
        facts(other)
        for other in session.scalars(select(PullRequest).where(PullRequest.state == "open"))
        if other.id != pr.id and other.id not in grouped
    ]
    return suggest_links(facts(pr), candidates)


def link(session: Session, pr_ids: list[int], *, relation: str, formed_by: str) -> PrGroup:
    """Put the PRs in one group. Groups they already belong to are merged into one."""
    unique = list(dict.fromkeys(pr_ids))
    if len(unique) < 2:
        raise GroupError("a group needs at least two pull requests")
    for pr_id in unique:
        if session.get(PullRequest, pr_id) is None:
            raise GroupError(f"pull request {pr_id} not found")
    existing = [g for g in (group_of(session, pr_id) for pr_id in unique) if g is not None]
    group = existing[0] if existing else PrGroup(relation=relation, formed_by=formed_by)
    if not existing:
        session.add(group)
        session.flush()
    for other in existing[1:]:
        if other.id != group.id:
            # Move the members in SQL. Through the ORM, deleting the emptied group would cascade
            # to the member rows it still holds in memory.
            session.execute(
                update(PrGroupMember)
                .where(PrGroupMember.group_id == other.id)
                .values(group_id=group.id)
            )
            session.expire(other)
            session.delete(other)
    present = {
        m.pr_id
        for m in session.scalars(select(PrGroupMember).where(PrGroupMember.group_id == group.id))
    }
    for pr_id in unique:
        if pr_id not in present:
            session.add(PrGroupMember(group_id=group.id, pr_id=pr_id))
    session.flush()
    session.expire(group)
    return group


def unlink(session: Session, pr_id: int) -> None:
    """Take a PR out of its group; a group left with one PR is dissolved."""
    group = group_of(session, pr_id)
    if group is None:
        raise GroupError("this pull request is not in a group")
    remaining = [m for m in group.members if m.pr_id != pr_id]
    if len(remaining) < 2:
        session.delete(group)
    else:
        group.members = remaining
    session.flush()


def ensure_repo(session: Session, services: Services, full_name: str) -> Repo:
    """A repository row for owner/name, created if the app has not seen it yet."""
    try:
        ref = parse_pr_ref(f"{full_name.strip()}#1")
    except PrUrlError as exc:
        raise GroupError(f"not a repository name: {full_name!r}") from exc
    owner, name = ref.owner.lower(), ref.repo.lower()
    repo = session.scalar(select(Repo).where(Repo.owner == owner, Repo.name == name))
    if repo is None:
        repo = Repo(
            owner=owner,
            name=name,
            remote_url=services.remote_url(owner, name),
            mirror_path=str(services.mirror_path(owner, name)),
        )
        session.add(repo)
        session.flush()
    return repo


def links_for(session: Session, repo_id: int) -> list[ServiceLink]:
    return list(
        session.scalars(
            select(ServiceLink)
            .where(or_(ServiceLink.from_repo_id == repo_id, ServiceLink.to_repo_id == repo_id))
            .order_by(ServiceLink.id)
        )
    )


@dataclass(frozen=True)
class ChatScope:
    """What a chat may read beyond its own PR, and the text that tells the model about it."""

    others: dict[str, Resolver]
    text: str


def _default_branch_resolver(services: Services, repo_id: int) -> Resolver:
    def resolve() -> RepoTarget:
        with services.sessions() as session:
            repo = session.get(Repo, repo_id)
            if repo is None:  # pragma: no cover - deleted while chatting
                raise ValueError("repository not found")
            owner, name, remote, branch = (
                repo.owner,
                repo.name,
                repo.remote_url,
                repo.default_branch,
            )
        if branch is None:
            with services.github(owner) as rest:
                branch = GitHubReader(rest).default_branch(owner, name)
            with services.sessions() as session:
                stored = session.get(Repo, repo_id)
                if stored is not None:
                    stored.default_branch = branch
                    session.commit()
        mirror = services.mirror(owner, name, remote, network=True)
        mirror.ensure()
        return RepoTarget(mirror, mirror.fetch_branch(branch), None)

    return resolve


def _snapshot_resolver(services: Services, snapshot_id: int) -> Resolver:
    def resolve() -> RepoTarget:
        with services.sessions() as session:
            view = load_snapshot_view(session, snapshot_id)
        return RepoTarget(local_mirror(services, view), view.head_sha, view.merge_base_sha)

    return resolve


def _file_list(files: list[DiffFile], limit: int = 15) -> str:
    paths = [f.path for f in files]
    more = f" and {len(paths) - limit} more" if len(paths) > limit else ""
    return ", ".join(paths[:limit]) + more


def chat_scope(session: Session, services: Services, pr_id: int) -> ChatScope:
    pr = session.get(PullRequest, pr_id)
    if pr is None:
        return ChatScope({}, "")
    own = pr.repo.full_name.lower()
    others: dict[str, Resolver] = {}
    lines: list[str] = []

    related: list[str] = []
    group = group_of(session, pr_id)
    for other in group_members(session, pr_id):
        name = other.repo.full_name.lower()
        snapshot = review_snapshot(session, other.id)
        files = (
            _file_list([DiffFile.from_json(f) for f in snapshot.files])
            if snapshot
            else "not analysed yet"
        )
        related.append(
            f'- {name}#{other.number} "{other.title}" ({other.head_ref} -> {other.base_ref}); '
            f"changed files: {files}"
        )
        if snapshot is not None and name != own:
            others[name] = _snapshot_resolver(services, snapshot.id)
    if related and group is not None:
        lines += [
            "<related_changes>",
            f"This PR is part of a {group.relation} change set with:",
            *related,
            "</related_changes>",
        ]

    mapped: list[str] = []
    for service_link in links_for(session, pr.repo_id):
        source = session.get(Repo, service_link.from_repo_id)
        target = session.get(Repo, service_link.to_repo_id)
        if source is None or target is None:  # pragma: no cover - foreign keys
            continue
        via = f" via {service_link.kind} {service_link.hint!r}" if service_link.hint else ""
        mapped.append(f"- {source.full_name} reaches {target.full_name}{via}")
        for repo in (source, target):
            name = repo.full_name.lower()
            if name != own and name not in others:
                others[name] = _default_branch_resolver(services, repo.id)
    if mapped:
        lines += ["<service_map>", *mapped, "</service_map>"]

    if others:
        lines.append(
            "Readable repositories besides this one (pass `repo` to the tools): "
            + ", ".join(sorted(others))
            + ". A repository with a PR in the change set is read at that PR's head; any other "
            "at its default branch."
        )
    return ChatScope(others, "\n".join(lines))
