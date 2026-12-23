"""Brevo (Sendinblue) REST helpers for newsletter outreach."""

from __future__ import annotations

from django.conf import settings
from requests import RequestException, Session


BREVO_API = "https://api.brevo.com/v3"


class BrevoError(Exception):
    pass


def _session() -> Session:
    session = Session()
    session.headers.update({
        "api-key": settings.BREVO_API_KEY,
        "accept": "application/json",
        "content-type": "application/json",
    })
    return session


def request(
    method: str, path: str, *, parse: bool = True, missing_ok: bool = False, **kwargs
):
    url = f"{BREVO_API}{path}"
    timeout = kwargs.pop("timeout", 30)
    try:
        response = _session().request(method, url, timeout=timeout, **kwargs)
        if missing_ok and response.status_code == 404:
            return None
        response.raise_for_status()
    except RequestException as err:
        raise BrevoError(str(err)) from err
    if not parse or response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as err:
        raise BrevoError(f"Invalid answer: {err}") from err


def upsert_contact(*, email: str, attributes: dict, list_ids: list[int]):
    payload = {
        "email": email,
        "attributes": attributes,
        "listIds": list_ids,
        "updateEnabled": True,
    }
    return request("POST", "/contacts", json=payload)


def get_contact(email: str):
    from urllib.parse import quote

    return request("GET", f"/contacts/{quote(email, safe='')}", missing_ok=True)


def send_transactional_email(
    *,
    to_email: str,
    to_name: str,
    template_id: int,
    params: dict,
    sender_name: str,
    sender_email: str,
    subject: str,
    bcc_email: str = "",
):
    payload = {
        "to": [{"email": to_email, "name": to_name}],
        "templateId": template_id,
        "params": params,
        "sender": {"name": sender_name, "email": sender_email},
        "replyTo": {"name": sender_name, "email": sender_email},
        "subject": subject,
    }
    if bcc_email:
        payload["bcc"] = [{"email": bcc_email}]
    # Sent, whatever the answer contains: an error would send it again
    return request("POST", "/smtp/email", json=payload, parse=False)
