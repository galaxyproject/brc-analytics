from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AssistantTurnLog,
    Favorite,
    GalaxyJob,
    KmindexHeldSearch,
    KmindexNotification,
    KmindexSubmission,
    SavedAnalysis,
    User,
    WorkflowRun,
)


async def get_user_by_keycloak_sub(
    session: AsyncSession, keycloak_sub: str
) -> User | None:
    result = await session.execute(
        select(User).where(User.keycloak_sub == keycloak_sub)
    )
    return result.scalar_one_or_none()


async def get_user_id_by_keycloak_sub(
    session: AsyncSession, keycloak_sub: str
) -> uuid.UUID | None:
    """Just the id -- avoids materializing a whole User for a foreign key."""
    result = await session.execute(
        select(User.id).where(User.keycloak_sub == keycloak_sub)
    )
    return result.scalar_one_or_none()


async def upsert_user_from_claims(
    session: AsyncSession, claims: dict[str, Any]
) -> User:
    keycloak_sub = claims.get("sub")
    if not keycloak_sub:
        raise ValueError("OIDC claims are missing sub")

    user = await get_user_by_keycloak_sub(session, keycloak_sub)
    if user is None:
        user = User(
            keycloak_sub=keycloak_sub,
            email=claims.get("email"),
            name=claims.get("name"),
        )
        session.add(user)
        try:
            await session.commit()
        except IntegrityError:
            # Concurrent first-login for the same sub: the other callback
            # won the INSERT. Recover by loading its row and applying our
            # claim values, mirroring upsert_favorite's race handling.
            await session.rollback()
            user = await get_user_by_keycloak_sub(session, keycloak_sub)
            if user is None:
                raise
            user.email = claims.get("email")
            user.name = claims.get("name")
            await session.commit()
    else:
        user.email = claims.get("email")
        user.name = claims.get("name")
        await session.commit()

    await session.refresh(user)
    return user


async def list_favorites_for_user(
    session: AsyncSession,
    user: User,
    entity_type: str | None = None,
) -> list[Favorite]:
    stmt = select(Favorite).where(Favorite.user_id == user.id)
    if entity_type is not None:
        stmt = stmt.where(Favorite.entity_type == entity_type)
    stmt = stmt.order_by(Favorite.created_at.desc())
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_favorite(
    session: AsyncSession, user: User, entity_type: str, entity_id: str
) -> Favorite | None:
    result = await session.execute(
        select(Favorite).where(
            Favorite.user_id == user.id,
            Favorite.entity_type == entity_type,
            Favorite.entity_id == entity_id,
        )
    )
    return result.scalar_one_or_none()


async def upsert_favorite(
    session: AsyncSession, user: User, entity_type: str, entity_id: str
) -> Favorite:
    existing = await get_favorite(session, user, entity_type, entity_id)
    if existing is not None:
        return existing

    # Race window: two concurrent POSTs both pass the SELECT, both INSERT,
    # one trips the PK. Catching IntegrityError + re-fetching keeps the
    # endpoint clean (and portable across postgres + sqlite-in-tests).
    favorite = Favorite(
        user_id=user.id,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    session.add(favorite)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await get_favorite(session, user, entity_type, entity_id)
        if existing is not None:
            return existing
        raise
    await session.refresh(favorite)
    return favorite


async def delete_favorite(
    session: AsyncSession, user: User, entity_type: str, entity_id: str
) -> bool:
    favorite = await get_favorite(session, user, entity_type, entity_id)
    if favorite is None:
        return False

    await session.delete(favorite)
    await session.commit()
    return True


async def list_saved_analyses_for_user(
    session: AsyncSession, user: User
) -> list[SavedAnalysis]:
    result = await session.execute(
        select(SavedAnalysis)
        .where(SavedAnalysis.user_id == user.id)
        .order_by(SavedAnalysis.updated_at.desc())
    )
    return list(result.scalars().all())


async def get_saved_analysis(
    session: AsyncSession, user: User, saved_analysis_id: str
) -> SavedAnalysis | None:
    """One analysis of the user's, by id. Takes the User the routes already
    hold; the id-taking form below is the same query."""
    return await _get_saved_analysis_by_id(session, user.id, saved_analysis_id)


async def _get_saved_analysis_by_session(
    session: AsyncSession, user_id: uuid.UUID, source_session: str
) -> SavedAnalysis | None:
    """Takes an id, not a User: the retry path runs after a rollback, which
    expires the ORM object and would turn `user.id` into a lazy load."""
    return await session.scalar(
        select(SavedAnalysis).where(
            SavedAnalysis.user_id == user_id,
            SavedAnalysis.source_session == source_session,
        )
    )


async def _get_saved_analysis_by_id(
    session: AsyncSession, user_id: uuid.UUID, saved_analysis_id: str
) -> SavedAnalysis | None:
    """Same user-id-not-User contract as the by-session lookup above, and the
    single implementation behind get_saved_analysis."""
    try:
        saved_analysis_uuid = uuid.UUID(saved_analysis_id)
    except ValueError:
        return None

    return await session.scalar(
        select(SavedAnalysis).where(
            SavedAnalysis.user_id == user_id,
            SavedAnalysis.id == saved_analysis_uuid,
        )
    )


async def upsert_saved_analysis(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    agent_message_history: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    saved_analysis_id: str | None = None,
    schema: dict[str, Any],
    session_metadata: dict[str, Any],
    source_session: str,
    title: str,
) -> SavedAnalysis:
    """Write this conversation's current state, creating the row once.

    `saved_analysis_id` is the durable identity and wins when the session
    knows it. `source_session` is only a pointer to the currently-live Redis
    session, and reopening an analysis moves it -- so a session that resumed
    an analysis must not fall back to the pointer, or opening the same
    analysis on a second device would make each device insert its own row.

    The title is only set on insert -- a user who renames an analysis must
    not have it overwritten by the next turn.
    """
    if not source_session:
        # NULLs compare distinct, so a missing key would match nothing on the
        # SELECT and slip past the unique index -- a fresh row every turn
        # rather than the loud failure you'd want.
        raise ValueError("upsert_saved_analysis requires a source_session")

    by_session = await _get_saved_analysis_by_session(session, user_id, source_session)
    by_id = (
        await _get_saved_analysis_by_id(session, user_id, saved_analysis_id)
        if saved_analysis_id
        else None
    )
    existing = by_id or by_session
    if existing is None:
        created = SavedAnalysis(
            agent_message_history=agent_message_history,
            messages=messages,
            schema=schema,
            session_metadata=session_metadata,
            source_session=source_session,
            title=title,
            user_id=user_id,
        )
        session.add(created)
        try:
            await session.commit()
        except IntegrityError:
            # Race window: two turns of the same conversation land together,
            # both SELECT nothing, and the unique index rejects the second.
            # The caller is fail-open, so raising here would silently drop an
            # auto-save. Recover onto the winner's row instead.
            await session.rollback()
            by_session = await _get_saved_analysis_by_session(
                session, user_id, source_session
            )
            existing = by_session
            if existing is None:
                raise
        else:
            # No refresh: the factory sets expire_on_commit=False and every
            # value here is Python-side (uuid4, utcnow), so a re-SELECT of
            # three JSON columns on every turn buys nothing.
            return created

    existing.agent_message_history = agent_message_history
    existing.messages = messages
    existing.schema = schema
    existing.session_metadata = session_metadata
    if existing.source_session != source_session and by_session in (None, existing):
        # This session resumed the analysis, so point the row back at it. Only
        # safe while no *other* row holds this session id -- the partial unique
        # index on (user_id, source_session) would reject that, and a losing
        # write here costs the user the turn's auto-save.
        existing.source_session = source_session
    await session.commit()
    return existing


async def repoint_saved_analysis_session(
    session: AsyncSession,
    user: User,
    saved_analysis_id: str,
    source_session: str | None,
) -> SavedAnalysis | None:
    """Point an analysis at a freshly rehydrated Redis session."""
    analysis = await get_saved_analysis(session, user, saved_analysis_id)
    if analysis is None:
        return None
    analysis.source_session = source_session
    await session.commit()
    # No refresh, for the same reason as the upsert above: expire_on_commit is
    # off and the one caller ignores the return entirely.
    return analysis


async def delete_saved_analysis(
    session: AsyncSession, user: User, saved_analysis_id: str
) -> bool:
    saved_analysis = await get_saved_analysis(session, user, saved_analysis_id)
    if saved_analysis is None:
        return False

    await session.delete(saved_analysis)
    await session.commit()
    return True


async def create_workflow_run(
    session: AsyncSession,
    user: User | None,
    *,
    workflow_trs_id: str,
    workflow_id: str | None,
    galaxy_instance_url: str | None,
    handoff_url: str,
    assembly_accession: str | None,
    launch_source: str,
    assistant_session_id: str | None,
    parameters: dict[str, Any],
    status: str = "handoff_created",
) -> WorkflowRun:
    workflow_run = WorkflowRun(
        user_id=user.id if user is not None else None,
        workflow_trs_id=workflow_trs_id,
        workflow_id=workflow_id,
        galaxy_instance_url=galaxy_instance_url,
        handoff_url=handoff_url,
        assembly_accession=assembly_accession,
        launch_source=launch_source,
        assistant_session_id=assistant_session_id,
        parameters=parameters,
        status=status,
    )
    session.add(workflow_run)
    await session.commit()
    await session.refresh(workflow_run)
    return workflow_run


async def list_workflow_runs_for_user(
    session: AsyncSession, user: User
) -> list[WorkflowRun]:
    result = await session.execute(
        select(WorkflowRun)
        .where(WorkflowRun.user_id == user.id)
        .order_by(WorkflowRun.created_at.desc())
    )
    return list(result.scalars().all())


async def create_assistant_turn_log(
    session: AsyncSession, **fields: Any
) -> AssistantTurnLog:
    """Insert one turn-log row. Fields mirror AssistantTurnLog's columns.

    Kept generic rather than spelling out ~19 keyword params, which were a
    transcription of the column list and had to be edited in lockstep with it.
    """
    turn_log = AssistantTurnLog(**fields)
    session.add(turn_log)
    await session.commit()
    # No refresh: unlike the user-facing writes above, nothing reads this row
    # back and the factory sets expire_on_commit=False, so a re-SELECT on every
    # turn buys nothing.
    return turn_log


async def create_galaxy_job(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    galaxy_job_id: str,
    galaxy_instance_url: str,
    tool: str,
    params: dict | None = None,
) -> GalaxyJob:
    """Record ownership of a Galaxy job. Caller commits."""
    job = GalaxyJob(
        galaxy_instance_url=galaxy_instance_url,
        galaxy_job_id=galaxy_job_id,
        params=params or {},
        tool=tool,
        user_id=user_id,
    )
    session.add(job)
    await session.flush()
    return job


async def create_kmindex_submission(
    session: AsyncSession,
    *,
    galaxy_job_id: str,
    source: str,
    identity: str,
    indexes: list[str],
    query_bases: int,
    threshold: float,
    zvalue: int,
    partner_id: str | None = None,
    user_id: uuid.UUID | None = None,
) -> KmindexSubmission:
    """Record one kmindex search for analytics. Caller commits."""
    row = KmindexSubmission(
        galaxy_job_id=galaxy_job_id,
        identity=identity,
        indexes=indexes,
        partner_id=partner_id,
        query_bases=query_bases,
        source=source,
        threshold=threshold,
        user_id=user_id,
        zvalue=zvalue,
    )
    session.add(row)
    await session.flush()
    return row


async def get_kmindex_query_bases(
    session: AsyncSession, galaxy_job_ids: list[str]
) -> dict[str, int]:
    """Each listed job's recorded query size, for the jobs that have a row."""
    result = await session.execute(
        select(KmindexSubmission.galaxy_job_id, KmindexSubmission.query_bases).where(
            KmindexSubmission.galaxy_job_id.in_(galaxy_job_ids)
        )
    )
    return {job_id: bases for job_id, bases in result.all()}


async def list_kmindex_submissions_for_user(
    session: AsyncSession, user_id: uuid.UUID, *, limit: int, offset: int
) -> tuple[list[KmindexSubmission], int]:
    """One page of a user's kmindex searches, newest first, plus their total."""
    total = await session.scalar(
        select(func.count())
        .select_from(KmindexSubmission)
        .where(KmindexSubmission.user_id == user_id)
    )
    result = await session.execute(
        select(KmindexSubmission)
        .where(KmindexSubmission.user_id == user_id)
        # id breaks ties so a page boundary can't split two rows written in
        # the same instant differently on successive requests.
        .order_by(KmindexSubmission.created_at.desc(), KmindexSubmission.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all()), int(total or 0)


async def purge_assistant_turn_logs_before(
    session: AsyncSession, cutoff: datetime
) -> int:
    """Delete turn logs older than `cutoff`. Returns the number of rows removed."""
    result = await session.execute(
        delete(AssistantTurnLog).where(AssistantTurnLog.created_at < cutoff)
    )
    await session.commit()
    return result.rowcount or 0


async def create_notification(
    session: AsyncSession,
    *,
    email: str,
    result_url: str,
    galaxy_job_id: str | None = None,
    tool_request_id: str | None = None,
    hold_id: uuid.UUID | None = None,
) -> KmindexNotification | None:
    """Ask for an email when a search finishes. Caller commits.

    A search can be asked about first as a held tool request and again, once
    Galaxy has made its job, by its job id -- sending it again while it waits
    does exactly that. A pending row for the same address that shares either
    id is the same ask: it learns the job id if it didn't know it, and no
    second row (and no second email) is made.

    @returns: the new row, or None when an existing pending row covers it.
    """
    if galaxy_job_id is None and tool_request_id is None and hold_id is None:
        raise ValueError("A notification needs a job, a tool request or a hold")
    same_search = []
    if hold_id is not None:
        same_search.append(KmindexNotification.hold_id == hold_id)
    if galaxy_job_id is not None:
        same_search.append(KmindexNotification.galaxy_job_id == galaxy_job_id)
    if tool_request_id is not None:
        same_search.append(KmindexNotification.tool_request_id == tool_request_id)
    existing = (
        (
            await session.execute(
                select(KmindexNotification).where(
                    or_(*same_search),
                    KmindexNotification.email == email,
                    KmindexNotification.status == "pending",
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        if galaxy_job_id is not None and existing.galaxy_job_id is None:
            existing.galaxy_job_id = galaxy_job_id
        if tool_request_id is not None and existing.tool_request_id is None:
            existing.tool_request_id = tool_request_id
        return None
    row = KmindexNotification(
        email=email,
        galaxy_job_id=galaxy_job_id,
        hold_id=hold_id,
        result_url=result_url,
        status="pending",
        tool_request_id=tool_request_id,
    )
    session.add(row)
    await session.flush()
    return row


async def pending_notifications(
    session: AsyncSession, limit: int
) -> list[KmindexNotification]:
    """The pending notifications that have waited longest for a look."""
    result = await session.execute(
        select(KmindexNotification)
        .where(KmindexNotification.status == "pending")
        # Least recently looked at first, so rows stuck behind a long queue
        # take turns with newer ones instead of filling every batch.
        .order_by(
            KmindexNotification.last_checked_at.asc().nulls_first(),
            KmindexNotification.created_at,
            KmindexNotification.id,
        )
        .limit(limit)
    )
    return list(result.scalars().all())


async def _notification(
    session: AsyncSession, notification_id: uuid.UUID
) -> KmindexNotification | None:
    return await session.get(KmindexNotification, notification_id)


async def set_notification_job(
    session: AsyncSession, notification_id: uuid.UUID, galaxy_job_id: str
) -> None:
    """Record the job a held tool request turned into. Caller commits."""
    row = await _notification(session, notification_id)
    if row is not None:
        row.galaxy_job_id = galaxy_job_id


async def set_notification_target(
    session: AsyncSession,
    notification_id: uuid.UUID,
    tool_request_id: str | None,
    galaxy_job_id: str | None,
) -> None:
    """Point a row that waited on a hold at what the hold became. Caller
    commits."""
    row = await _notification(session, notification_id)
    if row is not None:
        row.tool_request_id = tool_request_id
        row.galaxy_job_id = galaxy_job_id


async def touch_notification(session: AsyncSession, notification_id: uuid.UUID) -> None:
    """Note that the watcher looked and the search isn't done. Caller commits."""
    row = await _notification(session, notification_id)
    if row is not None:
        row.last_checked_at = datetime.now(timezone.utc)


async def finish_notification(
    session: AsyncSession, notification_id: uuid.UUID, status: str
) -> None:
    """Close a notification and forget its address. Caller commits."""
    row = await _notification(session, notification_id)
    if row is not None:
        row.status = status
        row.email = None
        row.sent_at = datetime.now(timezone.utc)


async def expire_stale_notifications(
    session: AsyncSession, older_than: datetime
) -> int:
    """Close pending notifications created before older_than and drop their
    addresses, whatever became of the email. Caller commits.

    The backstop for a row the mailer keeps deferring, or one left behind while
    sending was switched off: an address is never kept past this.
    """
    result = await session.execute(
        update(KmindexNotification)
        .where(
            KmindexNotification.status == "pending",
            KmindexNotification.created_at < older_than,
        )
        .values(email=None, status="expired")
    )
    return result.rowcount or 0


async def purge_finished_notifications(
    session: AsyncSession, older_than: datetime
) -> int:
    """Delete closed notifications created before older_than. Caller commits.

    Pending rows are left for the watcher, which closes them itself once they
    pass the watch limit.
    """
    result = await session.execute(
        delete(KmindexNotification).where(
            KmindexNotification.status != "pending",
            KmindexNotification.created_at < older_than,
        )
    )
    return result.rowcount or 0


async def waiting_hold(
    session: AsyncSession, search_key: str
) -> KmindexHeldSearch | None:
    """The same search, still waiting to be sent, if there is one."""
    result = await session.execute(
        select(KmindexHeldSearch).where(
            KmindexHeldSearch.search_key == search_key,
            KmindexHeldSearch.status == "waiting",
        )
    )
    return result.scalars().first()


async def hold_search(
    session: AsyncSession,
    *,
    search_key: str,
    submission: str,
    maybe_sent: bool = False,
) -> KmindexHeldSearch:
    """Keep a search Galaxy wasn't there to take. Caller commits.

    The same search sent again while it waits is the same hold. With
    maybe_sent, the send that failed may have reached Galaxy, so it counts as
    the first of the hold's unconfirmed sends.
    """
    existing = await waiting_hold(session, search_key)
    if existing is not None:
        return existing
    row = KmindexHeldSearch(
        search_key=search_key,
        status="waiting",
        submission=submission,
        attempts=1 if maybe_sent else 0,
        last_attempt_at=datetime.now(timezone.utc) if maybe_sent else None,
    )
    session.add(row)
    await session.flush()
    return row


async def get_hold(
    session: AsyncSession, hold_id: uuid.UUID
) -> KmindexHeldSearch | None:
    return await session.get(KmindexHeldSearch, hold_id)


async def waiting_holds(
    session: AsyncSession, limit: int, *, resend_before: datetime | None = None
) -> list[KmindexHeldSearch]:
    """The held searches still to send, oldest first. With resend_before, one
    Galaxy may already have is left out until its last send is older than it."""
    query = select(KmindexHeldSearch).where(KmindexHeldSearch.status == "waiting")
    if resend_before is not None:
        query = query.where(
            or_(
                KmindexHeldSearch.attempts == 0,
                KmindexHeldSearch.last_attempt_at < resend_before,
            )
        )
    result = await session.execute(
        query.order_by(KmindexHeldSearch.created_at, KmindexHeldSearch.id).limit(limit)
    )
    return list(result.scalars().all())


async def mark_hold_sent(
    session: AsyncSession,
    hold_id: uuid.UUID,
    *,
    tool_request_id: str | None,
    galaxy_job_id: str | None,
) -> None:
    """Record that Galaxy has the search, drop the search itself, and hand its
    ids to every email waiting on it. Caller commits."""
    row = await session.get_one(KmindexHeldSearch, hold_id)
    row.status = "sent"
    row.submission = None
    row.search_key = None
    row.tool_request_id = tool_request_id
    row.galaxy_job_id = galaxy_job_id
    row.sent_at = datetime.now(timezone.utc)
    await session.execute(
        update(KmindexNotification)
        .where(KmindexNotification.hold_id == hold_id)
        .values(galaxy_job_id=galaxy_job_id, tool_request_id=tool_request_id)
    )


async def mark_hold_failed(session: AsyncSession, hold_id: uuid.UUID) -> None:
    """Galaxy refused the search: drop it. Caller commits."""
    row = await session.get_one(KmindexHeldSearch, hold_id)
    row.status = "failed"
    row.submission = None
    row.search_key = None


async def touch_hold(session: AsyncSession, hold_id: uuid.UUID) -> None:
    """Count one more send that didn't go through: one Galaxy may have
    received without answering, or one a proxy turned away. Caller commits."""
    row = await session.get_one(KmindexHeldSearch, hold_id)
    row.attempts += 1
    row.last_attempt_at = datetime.now(timezone.utc)


async def expire_stale_holds(session: AsyncSession, older_than: datetime) -> int:
    """Give up on searches still waiting from before older_than, and drop
    them. Caller commits."""
    result = await session.execute(
        update(KmindexHeldSearch)
        .where(
            KmindexHeldSearch.status == "waiting",
            KmindexHeldSearch.created_at < older_than,
        )
        .values(status="expired", submission=None, search_key=None)
    )
    return result.rowcount or 0


async def purge_finished_holds(session: AsyncSession, older_than: datetime) -> int:
    """Delete holds that are done with and created before older_than. Caller
    commits."""
    result = await session.execute(
        delete(KmindexHeldSearch).where(
            KmindexHeldSearch.status != "waiting",
            KmindexHeldSearch.created_at < older_than,
        )
    )
    return result.rowcount or 0
