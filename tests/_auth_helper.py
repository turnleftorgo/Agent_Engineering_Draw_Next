"""Shared authentication helpers for FastAPI TestClient suites."""
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient


def auth_headers(
    client: TestClient,
    *,
    username: str = "admin",
    display_name: str = "Administrator",
    email: str = "admin@example.com",
    groups: str = "admin",
    user: str = "admin",
    theme: str | None = None,
) -> dict[str, str]:
    payload: dict[str, Any] = {
        "username": username,
        "display_name": display_name,
        "email": email,
        "groups": groups,
        "user": user,
    }
    if theme:
        payload["theme"] = theme
    resp = client.post("/api/auth/session", json=payload)
    assert resp.status_code == 200, resp.text
    ctx = resp.json()["context_id"]
    return {"X-Claw-Context": ctx}


def guest_headers(client: TestClient, *, theme: str | None = None) -> dict[str, str]:
    payload: dict[str, Any] = {}
    if theme:
        payload["theme"] = theme
    resp = client.post("/api/auth/session", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["is_guest"] is True
    return {"X-Claw-Context": data["context_id"]}


def login_admin(client: TestClient) -> dict[str, str]:
    headers = auth_headers(client)
    client.headers.update(headers)
    return headers


def login_user(
    client: TestClient,
    username: str,
    *,
    display_name: str | None = None,
    email: str | None = None,
    groups: str = "EBR",
) -> dict[str, str]:
    headers = auth_headers(
        client,
        username=username,
        display_name=display_name or username.title(),
        email=email or f"{username}@example.com",
        groups=groups,
        user="member",
    )
    client.headers.update(headers)
    return headers


def login_guest(client: TestClient) -> dict[str, str]:
    headers = guest_headers(client)
    client.headers.update(headers)
    return headers
