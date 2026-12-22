import json
import logging
from datetime import datetime, timedelta

from app.db.session import SessionLocal
from app.services.email_service import email_service
from app.services.notification_catalog import LABOR_AI_IN_APP_ONLY_EVENTS
from app.services.notification_service import NotificationService

logger = logging.getLogger(__name__)


async def send_email_task(
    to: str,
    subject: str,
    body: str = None,
    template: str = None,
    context: dict = None,
    notification_log_id: int = None,
    company_id: int = None,
    user_id: int = None,
    job_try: int = 1,
    max_attempts: int = 3,
):
    """Settle one queued notification log; never automatically repeat an uncertain send."""
    import uuid

    from arq import Retry

    from app.models.notification import NotificationLog
    from app.models.user import User
    from app.services.background_email_status import notify_background_email_failure
    from app.services.email_service import EmailBeforeSubmissionFailure, EmailRejected, EmailSubmissionUnknown
    from app.services.notification_email_recipients import email_recipient_allowed, email_recipient_overrides
    from app.services.user_identity import is_synthetic_email

    # Preserve already queued pre-upgrade jobs. New dispatcher jobs always carry
    # all three identity fields and receive durable status/replay protection below.
    if notification_log_id is None and company_id is None and user_id is None:
        result = await email_service.send_email(
            to=to, subject=subject, body=body, template=template, context=context or {}
        )
        return {'sent': result, 'to': to}
    if notification_log_id is None or company_id is None or user_id is None:
        return {'sent': False, 'reason': 'incomplete_delivery_identity'}
    db = SessionLocal()
    try:

        def lookup():
            return (
                db.query(NotificationLog)
                .filter(
                    NotificationLog.id == notification_log_id,
                    NotificationLog.company_id == company_id,
                    NotificationLog.user_id == user_id,
                    NotificationLog.channel == 'email',
                )
                .with_for_update()
                .populate_existing()
                .first()
            )

        log = lookup()
        if log is None:
            # A fast worker may beat the dispatch transaction's commit. It must
            # not send without the durable row, or adopt another tenant's log.
            db.rollback()
            if job_try < 3:
                raise Retry(defer=5)
            return {'sent': False, 'reason': 'delivery_log_unavailable'}
        if log.provider_status not in {'queued', 'retrying'}:
            return {'sent': bool(log.sent), 'status': log.provider_status, 'replayed': True}
        user = db.query(User).filter(User.id == user_id, User.company_id == company_id, User.is_active == True).first()
        if user is None or not user.email or is_synthetic_email(user.email):
            log.sent = False
            log.provider_status = 'failed'
            log.error = 'Recipient is inactive or has no deliverable email address.'
            notify_background_email_failure(db, log)
            db.commit()
            return {'sent': False, 'status': 'failed'}
        # Recheck the current audience immediately before claiming the delivery:
        # edits apply to jobs already queued and to automatic retries as well.
        allowed = email_recipient_allowed(db, company_id, log.event_type, user_id)
        if log.event_type in LABOR_AI_IN_APP_ONLY_EVENTS:
            allowed = False
        if log.event_type == "email.daily_digest":
            context = dict(context or {})
            overrides = email_recipient_overrides(db, company_id)

            def _digest_key_allowed(key) -> bool:
                return key not in LABOR_AI_IN_APP_ONLY_EVENTS and (key not in overrides or user_id in overrides[key])

            context["events"] = {
                key: items for key, items in context.get("events", {}).items() if _digest_key_allowed(key)
            }
            # daily_digest.html renders ``sections``, not ``events``. Filter both so a
            # mixed digest cannot mail Labor AI (or a now-restricted) section.
            if "sections" in context:
                context["sections"] = [
                    section
                    for section in (context.get("sections") or [])
                    if isinstance(section, dict) and _digest_key_allowed(section.get("event_key"))
                ]
                allowed = bool(context["sections"])
            else:
                allowed = bool(context["events"])
        if not allowed:
            log.sent = False
            log.provider_status = "suppressed"
            log.error = (
                "Labor AI alerts are in-app only. No email was sent."
                if log.event_type in LABOR_AI_IN_APP_ONLY_EVENTS
                else "Email disabled for this recipient in Admin Settings. No email was sent."
            )
            db.commit()
            return {"sent": False, "status": "suppressed"}
        recipient = str(user.email)
        claim_id = str(uuid.uuid4())
        log.provider_status = 'sending'
        log.provider_message_id = claim_id
        log.sent_at = datetime.utcnow()
        log.error = None
        db.commit()
        # Everything handed to SMTP is detached plain data. No pool connection or
        # row lock is retained while awaiting the network.
        retry = False
        try:
            accepted = await email_service.send_email(
                to=recipient,
                subject=subject,
                body=body,
                template=template,
                context=context or {},
                message_id=claim_id,
            )
            outcome = 'accepted' if accepted else 'skipped'
            error = None if accepted else 'SMTP is not configured. No email was sent.'
        except EmailBeforeSubmissionFailure:
            retry = job_try < max_attempts
            outcome = 'retrying' if retry else 'failed'
            error = 'Connection or authentication failed before email submission. ' + (
                f'Automatic retry {job_try + 1} of {max_attempts} is pending.'
                if retry
                else f'Email was not submitted after {max_attempts} attempt(s).'
            )
        except EmailRejected:
            outcome, error = 'failed', 'The mail server rejected this email. No automatic resend will occur.'
        except EmailSubmissionUnknown:
            outcome, error = (
                'unknown',
                'Email submission may have reached the mail server. Check its logs before resending; no automatic retry will occur.',
            )
        except Exception:
            # Template/other failures are not retried blindly. Avoid placing raw
            # exception text (which can contain transport secrets) in user logs.
            outcome, error = (
                'failed',
                'The email could not be prepared or sent. Ask an administrator to review the worker logs.',
            )
            logger.exception('Background email failed for delivery log %s', notification_log_id)
        log = lookup()
        if log is not None and log.provider_status == 'sending' and log.provider_message_id == claim_id:
            log.provider_status = outcome
            log.sent = outcome == 'accepted'
            log.error = error
            notify_background_email_failure(db, log)
            db.commit()
        if retry:
            raise Retry(defer=30 * job_try)
        return {'sent': outcome == 'accepted', 'status': outcome}
    finally:
        db.close()


def _digest_sections(items) -> list:
    """The digest's content, one section per event type in first-seen order: the catalog label and,
    per queued item, the title, body and an ABSOLUTE link (only when ``FRONTEND_BASE_URL`` is set --
    a relative href is useless in a mail client). Renders any catalog key, so a new digest event
    needs no template change. The text is what the dispatcher queued, which already follows
    docs/NOTIFICATIONS.md section 11.1."""
    from app.core.config import settings
    from app.services.notification_catalog import get_entry

    base = (settings.FRONTEND_BASE_URL or "").rstrip("/")
    sections: dict = {}
    for item in items:
        data = item.event_data if isinstance(item.event_data, dict) else {}
        entry = get_entry(item.event_type)
        section = sections.setdefault(
            item.event_type,
            {"event_key": item.event_type, "label": entry.label if entry else item.event_type, "items": []},
        )
        link = data.get("link")
        absolute = f"{base}{link}" if base and isinstance(link, str) and link.startswith("/") else None
        title = data.get("title") or section["label"]
        section["items"].append({"title": title, "body": data.get("body"), "link": absolute})
    return list(sections.values())


def _digest_opted_out(pref) -> bool:
    """A saved preference row that turned the daily digest off. No row means the defaults: on."""
    if pref is None:
        return False
    if pref.digest_enabled is False:
        return True
    return (pref.digest_frequency or "DAILY") != "DAILY"


async def send_daily_digest_task():
    """
    Send the daily digest email to every active user with queued digest items.

    Recipients are the people the dispatcher queued items for (``DigestQueue``), not only the
    people who once saved a preference row: no row means the catalog defaults, digest on. A saved
    row that turned the digest off (``digest_enabled`` false, or a frequency other than DAILY) is
    honoured. Aggregates the last 24 hours of a user's unprocessed items into one email.
    """
    db = SessionLocal()
    try:
        notification_service = NotificationService(db)

        from app.core.config import settings
        from app.models.notification import DigestQueue, NotificationPreference
        from app.models.user import User

        since = datetime.utcnow() - timedelta(days=1)
        queued = (
            db.query(DigestQueue.company_id, DigestQueue.user_id)
            .filter(DigestQueue.processed == False, DigestQueue.created_at >= since)  # noqa: E712
            .distinct()
            .order_by(DigestQueue.user_id, DigestQueue.company_id)
            .all()
        )

        digest_count = 0

        for queued_company_id, queued_user_id in queued:
            pref = (
                db.query(NotificationPreference)
                .filter(
                    NotificationPreference.company_id == queued_company_id,
                    NotificationPreference.user_id == queued_user_id,
                )
                .first()
            )
            if _digest_opted_out(pref):
                continue
            user = (
                db.query(User)
                .filter(
                    User.id == queued_user_id,
                    User.company_id == queued_company_id,
                )
                .with_for_update()
                .first()
            )
            if not user or not user.is_active:
                continue
            # A badge-only account's placeholder address (or none) cannot receive mail; widening the
            # digest to everyone with queued items must not start mailing those.
            from app.services.notification_dispatch import email_deliverable_for_user

            if not email_deliverable_for_user(user):
                db.rollback()  # release the row lock taken above
                continue

            # Get digest items for this user (last 24 hours)
            from app.models.notification import NotificationLog

            items = (
                db.query(DigestQueue)
                .filter(
                    DigestQueue.user_id == user.id,
                    DigestQueue.company_id == user.company_id,
                    DigestQueue.processed == False,
                    DigestQueue.created_at >= since,
                )
                .order_by(DigestQueue.id)
                .limit(1000)
                .all()
            )
            # Recover the immutable item set recorded before SMTP. A worker may
            # die after acceptance but before marking the digest queue processed.
            # related_id is the first snapshot item; that row may already be
            # processed (a Labor AI anchor dropped before delivery settled), so
            # look up claims against every recent queue id, not only unprocessed ones.
            recent_item_ids = [
                row_id
                for (row_id,) in db.query(DigestQueue.id)
                .filter(
                    DigestQueue.user_id == user.id,
                    DigestQueue.company_id == user.company_id,
                    DigestQueue.created_at >= since,
                )
                .all()
            ]
            prior = (
                db.query(NotificationLog)
                .filter(
                    NotificationLog.company_id == user.company_id,
                    NotificationLog.user_id == user.id,
                    NotificationLog.event_type == 'email.daily_digest',
                    NotificationLog.related_type == 'digest_queue',
                    NotificationLog.related_id.in_(recent_item_ids),
                    NotificationLog.provider_status.in_(['queued', 'retrying', 'sending', 'accepted', 'unknown']),
                )
                .order_by(NotificationLog.id)
                .all()
                if recent_item_ids
                else []
            )
            queued_log = None
            for previous in prior:
                try:
                    snapshot_ids = set(json.loads(previous.body or '{}').get('digest_item_ids', []))
                except (TypeError, ValueError):
                    snapshot_ids = set()
                if previous.provider_status in {'sending', 'accepted', 'unknown'}:
                    for item in items:
                        if item.id in snapshot_ids:
                            item.processed = True
                    items = [item for item in items if item.id not in snapshot_ids]
                elif queued_log is None:
                    snapshot_overlap = [item for item in items if item.id in snapshot_ids]
                    if snapshot_overlap:
                        queued_log = previous
                        items = snapshot_overlap
            if not items:
                db.commit()
                continue

            labor_ai_items = [item for item in items if item.event_type in LABOR_AI_IN_APP_ONLY_EVENTS]
            mail_items = [item for item in items if item.event_type not in LABOR_AI_IN_APP_ONLY_EVENTS]
            if not mail_items:
                for item in labor_ai_items:
                    item.processed = True
                db.commit()
                continue

            # Group items by event type
            grouped_events = {}
            for item in mail_items:
                event_type = item.event_type
                if event_type not in grouped_events:
                    grouped_events[event_type] = []
                grouped_events[event_type].append(item.event_data)

            # Freeze template data before committing; no lazy ORM reads or open
            # digest transaction should survive across SMTP awaits.
            user_id, company_id, recipient = user.id, user.company_id, user.email
            item_ids = [item.id for item in mail_items]
            settle_ids = item_ids + [item.id for item in labor_ai_items]
            context = {
                "user": {"first_name": user.first_name, "last_name": user.last_name, "full_name": user.full_name},
                "events": grouped_events,
                "sections": _digest_sections(mail_items),
                "base_url": (settings.FRONTEND_BASE_URL or "").rstrip("/") or None,
                "date": datetime.utcnow().strftime("%Y-%m-%d"),
            }
            subject = f"Werco ERP Daily Digest - {datetime.utcnow().strftime('%B %d, %Y')}"
            log = queued_log or NotificationLog(
                company_id=company_id,
                user_id=user_id,
                event_type='email.daily_digest',
                related_type='digest_queue',
                related_id=item_ids[0],
                body=json.dumps({'digest_item_ids': settle_ids}),
                channel='email',
                subject=subject,
                sent=False,
                provider_status='queued',
            )
            if queued_log is not None:
                log.related_id = item_ids[0]
                log.body = json.dumps({'digest_item_ids': settle_ids})
            db.add(log)
            db.flush()
            log_id = log.id
            db.commit()
            try:
                result = await send_email_task(
                    to=recipient,
                    subject=subject,
                    template='daily_digest',
                    context=context,
                    notification_log_id=log_id,
                    company_id=company_id,
                    user_id=user_id,
                    max_attempts=1,
                )
            except Exception:
                logger.exception('Digest delivery log %s did not finish; a later pass will recover its claim', log_id)
                db.rollback()
                continue
            if result.get("sent") or result.get("status") in {"unknown", "suppressed"}:
                # Do not automatically repeat a digest whose SMTP outcome is
                # unknown. Its delivery warning remains visible for review.
                from app.models.notification import DigestQueue

                delivered_items = (
                    db.query(DigestQueue)
                    .filter(
                        DigestQueue.id.in_(settle_ids),
                        DigestQueue.company_id == company_id,
                        DigestQueue.user_id == user_id,
                    )
                    .all()
                )
                notification_service.mark_digest_processed(delivered_items)
            if result.get('sent'):
                digest_count += 1

        logger.info(f"Sent {digest_count} daily digest emails")
        return {"digests_sent": digest_count}

    except Exception as e:
        logger.error(f"Daily digest job failed: {e}")
        raise
    finally:
        db.close()
