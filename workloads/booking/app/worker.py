import asyncio
import os

import aiosmtplib
from celery import Celery

from app.email.email_service import EmailService

# Initialize Celery. It has no result backend on purpose: nothing reads the results,
# and with one in Redis, a saved booking hangs when Redis is down. Celery also reads
# the CELERY_RESULT_BACKEND variable by itself, so do not set it.
celery_app = Celery(
    'reservations',
    broker=os.getenv('CELERY_BROKER_URL', 'amqp://admin:admin@rabbitmq:5672//')
)

# Configure Celery
celery_app.conf.update(
    task_serializer='json',
    accept_content=['json'],
    timezone='UTC',
    enable_utc=True,
    # RabbitMQ says that it has the message. Only then the relay deletes it from the outbox
    broker_transport_options={'confirm_publish': True},
)

# Initialize email service
email_service = EmailService()


def can_work_later(error: Exception) -> bool:
    """The mail server is away or busy. If it refuses the address, or our template is broken, no new try can help."""
    codes = [getattr(e, "code", 0) for e in getattr(error, "recipients", [error])]
    return isinstance(error, (ConnectionError, TimeoutError)) or any(400 <= code < 500 for code in codes)


@celery_app.task(
    bind=True,
    name='send_reservation_email',
    acks_late=True,     # RabbitMQ keeps the message until the email is sent, also if this worker is stopped
    max_retries=150,    # about a day
)
def send_reservation_email_task(self, email_data: dict):
    """Task to send reservation confirmation email."""
    try:
        asyncio.run(email_service.send_email(
            to_email=email_data['to_email'],
            subject=email_data['subject'],
            template_name=email_data['template_name'],
            context=email_data['context'],
            message_id=self.request.id,
        ))
    except (aiosmtplib.SMTPException, OSError) as e:
        if not can_work_later(e):
            raise
        # 5, 10, 20 seconds and so on, but at most 10 minutes
        raise self.retry(exc=e, countdown=min(5 * 2 ** min(self.request.retries, 10), 600))
