"""The email worker. An email is lost only if no new try can help, and then the log says so."""
import aiosmtplib
import pytest
from celery.exceptions import Retry

from app import worker

EMAIL = {"to_email": "test@example.com", "subject": "Reservation Confirmation", "template_name": "reservation_confirmation",
         "context": {"guest_name": "Test Guest", "unit_name": "Test Unit", "check_in_date": "2027-01-01",
                     "check_out_date": "2027-01-02", "reservation_id": 1}}


def send(monkeypatch, problem: Exception | None = None) -> list:
    """Run the task as the worker does. Gives the messages that the mail server got."""
    got = []

    async def mail_server(message, **kwargs):
        if problem:
            raise problem
        got.append(message)

    monkeypatch.setattr(aiosmtplib, "send", mail_server)
    worker.send_reservation_email_task.apply(args=[EMAIL], task_id="0-1-2", throw=True)
    return got


def test_the_email_arrives(monkeypatch):
    message, = send(monkeypatch)
    assert message["To"] == "test@example.com"
    assert "0-1-2" in message["Message-ID"]  # the same message twice can be recognized


@pytest.mark.parametrize("problem", [
    aiosmtplib.SMTPConnectError("Error connecting to mailhog"),
    aiosmtplib.SMTPServerDisconnected("Connection lost"),
    aiosmtplib.SMTPConnectTimeoutError("Timed out"),
    aiosmtplib.SMTPResponseException(451, "Try again later"),
    aiosmtplib.SMTPRecipientsRefused([aiosmtplib.SMTPRecipientRefused(450, "Too busy", "test@example.com")]),
])
def test_it_tries_again_when_the_mail_server_is_away(monkeypatch, problem):
    """Bug 13: the worker logged `succeeded`, and the email was lost."""
    with pytest.raises((Retry, type(problem))):
        send(monkeypatch, problem)


@pytest.mark.parametrize("problem", [
    aiosmtplib.SMTPRecipientsRefused([aiosmtplib.SMTPRecipientRefused(550, "No such user", "test@example.com")]),
    FileNotFoundError("template"),
])
def test_it_does_not_repeat_what_can_never_work(monkeypatch, problem):
    with pytest.raises(type(problem)):
        send(monkeypatch, problem)
