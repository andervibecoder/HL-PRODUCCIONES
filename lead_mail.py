"""Deliver generic lead notifications through Resend."""
import fcntl
import json
import os
import time
from contextlib import closing
from urllib.error import URLError
from urllib.request import Request, urlopen


def mail_config():
    values = tuple(os.getenv(name, "").strip() for name in (
        "HL_RESEND_API_KEY", "HL_LEAD_MAIL_FROM", "HL_LEAD_MAIL_TO",
    ))
    return values if all(values) else None


def send_notice(config, submission, inbox, lead_id):
    key, sender, recipient = config
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps({
            "from": sender,
            "to": [recipient],
            "subject": "Nueva solicitud de cotización | High Level Producciones",
            "text": f"Hay una nueva solicitud. Inicia sesión para consultarla: {inbox}?solicitud={lead_id}",
        }).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "HL-Producciones/1.0",
            "Idempotency-Key": f"hl-lead/{submission}",
        },
        method="POST",
    )
    with urlopen(request, timeout=10):
        pass


def delivery_loop(database, volume, inbox, logger):
    config = mail_config()
    if not config:
        return
    with (volume / "lead-mail.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                time.sleep(30)
                continue
            try:
                deadline = int(time.time()) - 23 * 3600
                with closing(database()) as conn, conn:
                    conn.execute("DELETE FROM lead_mail WHERE queued < ?", (deadline,))
                    notifications = conn.execute(
                        """
                        SELECT lead_mail.submission, leads.id
                        FROM lead_mail JOIN leads USING (submission)
                        ORDER BY lead_mail.queued LIMIT 10
                        """
                    ).fetchall()
                for submission, lead_id in notifications:
                    try:
                        send_notice(config, submission, inbox, lead_id)
                    except (URLError, TimeoutError, OSError) as error:
                        logger.warning("Aviso de cotización pendiente (%s).", type(error).__name__)
                        break
                    with closing(database()) as conn, conn:
                        conn.execute("DELETE FROM lead_mail WHERE submission = ?", (submission,))
                    logger.info("Resend aceptó un aviso de cotización.")
            except Exception:
                logger.exception("No se pudo procesar la cola de avisos.")
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            time.sleep(30)
