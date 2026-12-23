import hashlib
import hmac
import json
import logging
from datetime import datetime

import httpx

from app.core.rate_limiter import check_rate_limit
from app.db.session import SessionLocal
from app.models.webhook import Webhook
from app.services.webhook_service import WebhookService

logger = logging.getLogger(__name__)

# Rate limiting: max 100 deliveries per minute per webhook
RATE_LIMIT = 100
RATE_LIMIT_WINDOW = 60


async def send_webhook_task(webhook_id: int, event: str, payload: dict, company_id: int = None):
    """
    Send webhook delivery

    Args:
        webhook_id: Webhook ID
        event: Event name
        payload: Event payload
        company_id: Owning tenant of the webhook. COMPLIANCE (invariant #1): threaded
            into ``record_delivery`` so the (TenantMixin, non-null) ``WebhookDelivery``
            row is stamped tenant-consistently. ``record_delivery`` prefers the loaded
            ``webhook.company_id``; this is the fallback when the webhook can't be
            reloaded (e.g. rate-limited before load).
    """
    db = SessionLocal()
    try:
        webhook_service = WebhookService(db)

        # Get webhook
        webhook = db.query(Webhook).filter(Webhook.id == webhook_id).first()
        if not webhook or not webhook.is_active:
            logger.warning(f"Webhook {webhook_id} not found or inactive")
            return {"delivered": False, "error": "Webhook not found or inactive"}

        # The webhook's own tenant is authoritative; fall back to the passed value.
        delivery_company_id = webhook.company_id if webhook.company_id is not None else company_id

        # Check rate limit. A throttle is not a failed delivery: do not increment
        # failed_deliveries or deactivate the endpoint. Re-enqueue after the window.
        if not await _check_rate_limit(webhook_id):
            logger.warning(f"Rate limit exceeded for webhook {webhook_id}; retrying after {RATE_LIMIT_WINDOW}s")
            from app.core.queue import enqueue_job

            await enqueue_job(
                "send_webhook_job",
                webhook_id=webhook_id,
                event=event,
                payload=payload,
                company_id=delivery_company_id,
                _defer_by=RATE_LIMIT_WINDOW,
            )
            return {"delivered": False, "throttled": True, "retry": True}

        # Prepare payload
        full_payload = {"event": event, "timestamp": datetime.utcnow().isoformat(), "data": payload}

        # Get secret and sign payload
        secret = webhook_service.get_secret(webhook)
        signature = _sign_payload(full_payload, secret)

        # Send HTTP request
        headers = {
            "Content-Type": "application/json",
            "X-Webhook-Event": event,
            "X-Webhook-Signature": signature,
            "User-Agent": "Werco-ERP-Webhook/1.0",
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                response = await client.post(webhook.url, json=full_payload, headers=headers)

                # Record successful delivery
                if response.status_code in [200, 201, 202, 204]:
                    webhook_service.record_delivery(
                        webhook_id=webhook_id,
                        event=event,
                        payload=full_payload,
                        status_code=response.status_code,
                        response_body=response.text[:1000],  # First 1000 chars
                        delivered=True,
                        company_id=delivery_company_id,
                    )

                    # Reset failure count on success
                    webhook.failed_deliveries = 0
                    db.commit()

                    logger.info(f"Webhook {webhook_id} delivered successfully to {webhook.url}")
                    return {"delivered": True, "status_code": response.status_code}

                else:
                    # Record failed delivery
                    webhook_service.record_delivery(
                        webhook_id=webhook_id,
                        event=event,
                        payload=full_payload,
                        status_code=response.status_code,
                        response_body=response.text[:1000],
                        error=f"HTTP {response.status_code}",
                        delivered=False,
                        company_id=delivery_company_id,
                    )

                    logger.warning(f"Webhook {webhook_id} failed: HTTP {response.status_code}")
                    return {"delivered": False, "status_code": response.status_code}

            except httpx.TimeoutException as e:
                webhook_service.record_delivery(
                    webhook_id=webhook_id,
                    event=event,
                    payload=full_payload,
                    error="Request timeout",
                    delivered=False,
                    company_id=delivery_company_id,
                )
                logger.error(f"Webhook {webhook_id} timeout: {e}")
                return {"delivered": False, "error": "timeout"}

            except httpx.RequestError as e:
                webhook_service.record_delivery(
                    webhook_id=webhook_id,
                    event=event,
                    payload=full_payload,
                    error=str(e)[:500],
                    delivered=False,
                    company_id=delivery_company_id,
                )
                logger.error(f"Webhook {webhook_id} request error: {e}")
                return {"delivered": False, "error": str(e)}

    except Exception as e:
        logger.error(f"Webhook job failed: {e}")
        raise
    finally:
        db.close()


def _sign_payload(payload: dict, secret: str) -> str:
    """Sign webhook payload with HMAC-SHA256"""
    payload_str = json.dumps(payload, sort_keys=True)
    signature = hmac.new(secret.encode(), payload_str.encode(), hashlib.sha256).hexdigest()
    return f"sha256={signature}"


async def _check_rate_limit(webhook_id: int) -> bool:
    """Check if webhook is within the shared Redis (or in-process fallback) rate limit."""
    return check_rate_limit(
        f"webhook:{int(webhook_id)}",
        limit=RATE_LIMIT,
        window_seconds=float(RATE_LIMIT_WINDOW),
    )
