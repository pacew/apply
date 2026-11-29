"""The sign-in email, sent through the same path as the PHP mailer.

The PHP side sends with PHPMailer over the SMTP credentials kept in the apply
database's ``vars`` table (``smtp_cred`` holds "user password").  This module
uses the same credentials with the standard library, so there is one place the
credentials live and one route out.

``mail_delivery`` in config.json chooses the route:

* ``smtp`` (the default) sends the message.
* ``log`` writes the link to the server log instead.  The development host uses
  this until a real address can receive mail; it must never be used with real
  applicant data.

The message never contains applicant data, only the link.
"""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

import live_data


class MailError(RuntimeError):
    """The sign-in email could not be sent.  The caller shows a plain message."""


def smtp_credentials(cfg):
    """The "user password" pair the PHP mailer uses, from vars.smtp_cred."""
    try:
        rows = live_data.run_mysql(
            "select val from vars where var = 'smtp_cred'", cfg
        )
    except live_data.DataError as exc:
        raise MailError("the mail credentials are not available") from exc
    if not rows or not rows[0]:
        raise MailError("vars has no smtp_cred")
    parts = rows[0][0].split()
    if len(parts) < 2:
        raise MailError("vars.smtp_cred is not 'user password'")
    return parts[0], parts[1]


def send_login_link(cfg, to_email, link):
    """Mail ``link`` to ``to_email``.  Raises MailError on any failure."""
    if cfg.get("mail_delivery") == "log":
        live_data.log("sign-in link for %s: %s" % (to_email, link))
        return

    user, password = smtp_credentials(cfg)
    message = EmailMessage()
    message["From"] = cfg.get("smtp_from") or "program@neffa.org"
    message["To"] = to_email
    message["Subject"] = "NEFFA program sign-in link"
    message.set_content(
        "Here is your sign-in link for the NEFFA program system:\n\n"
        "%s\n\n"
        "It expires in 15 minutes and works once.  If you did not ask for it, "
        "you can ignore this message.\n" % link
    )
    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(
            cfg.get("smtp_host") or "email-smtp.us-east-1.amazonaws.com",
            int(cfg.get("smtp_port") or 587),
            timeout=20,
        ) as smtp:
            smtp.starttls(context=context)
            smtp.login(user, password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        # Log the server's reason (an IAM policy error, a sandbox rejection, a
        # timeout) so the next failure is diagnosable.  The recipient is not
        # logged; the SMTP code and text are.
        detail = ""
        if isinstance(exc, smtplib.SMTPResponseException):
            error = exc.smtp_error
            if isinstance(error, bytes):
                error = error.decode("utf-8", "replace")
            detail = " %s %s" % (exc.smtp_code, str(error or "").strip()[:300])
        elif isinstance(exc, OSError):
            detail = " %s" % str(exc)[:200]
        live_data.log("sign-in email failed: %s%s" % (type(exc).__name__, detail))
        raise MailError("the sign-in email could not be sent") from exc
    live_data.log("sign-in link sent")
