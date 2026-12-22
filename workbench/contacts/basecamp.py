"""Minimal Basecamp 3 client for newsletter outreach to-dos."""

from __future__ import annotations

import logging
from urllib.parse import urljoin

from django.conf import settings
from requests import RequestException, Session


logger = logging.getLogger(__name__)


class BasecampError(Exception):
    pass


def _session() -> Session:
    session = Session()
    session.headers.update({
        "Authorization": f"Bearer {settings.BASECAMP_ACCESS_TOKEN}",
        "User-Agent": settings.BASECAMP_USER_AGENT,
        "Content-Type": "application/json",
    })
    return session


def _api_root() -> str:
    account = settings.BASECAMP_ACCOUNT_ID
    return f"https://3.basecampapi.com/{account}/"


def request(method: str, path: str, **kwargs):
    """HTTP to Basecamp; ``path`` is absolute URL or path under the account root."""
    url = path if path.startswith("http") else urljoin(_api_root(), path.lstrip("/"))
    timeout = kwargs.pop("timeout", 30)
    try:
        response = _session().request(method, url, timeout=timeout, **kwargs)
        response.raise_for_status()
    except RequestException as err:
        raise BasecampError(str(err)) from err
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError as err:
        raise BasecampError(f"Invalid answer: {err}") from err


def list_project_people():
    project = settings.BASECAMP_PROJECT_ID
    return request("GET", f"buckets/{project}/people.json") or []


def find_person_id(*, email: str = "", full_name: str = "") -> int | None:
    """Match a Basecamp person by email (preferred) or full name."""
    email_l = (email or "").strip().lower()
    name_l = (full_name or "").strip().lower()
    people = list_project_people()
    if email_l:
        for person in people:
            if (person.get("email_address") or "").strip().lower() == email_l:
                return person.get("id")
    if name_l:
        for person in people:
            if (person.get("name") or "").strip().lower() == name_l:
                return person.get("id")
    return None


def create_todo(
    *, content: str, description: str, assignee_ids: list[int], due_on: str
):
    project = settings.BASECAMP_PROJECT_ID
    todolist = settings.BASECAMP_TODOLIST_ID
    payload = {
        "content": content,
        "description": description,
        "due_on": due_on,
        "assignee_ids": assignee_ids,
        "notify": True,
    }
    return request(
        "POST",
        f"buckets/{project}/todolists/{todolist}/todos.json",
        json=payload,
    )


def get_todo(todo_id: int):
    project = settings.BASECAMP_PROJECT_ID
    return request("GET", f"buckets/{project}/todos/{todo_id}.json")


def list_todo_comments(todo_id: int) -> list:
    todo = get_todo(todo_id)
    if not todo:
        return []
    comments_url = todo.get("comments_url")
    if not comments_url:
        return []
    data = request("GET", comments_url)
    return data or []
