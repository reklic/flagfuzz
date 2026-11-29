"""Small client for the Flagsmith Admin API and SDK API (self-hosted or cloud)."""

from __future__ import annotations

import time
from typing import Any

import requests


class FlagsmithError(RuntimeError):
    pass


class Flagsmith:
    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        master_api_key: str | None = None,
        email: str | None = None,
        password: str | None = None,
        timeout: float = 20,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api = self.base_url + "/api/v1"
        self.email = email
        self.password = password
        self.timeout = timeout
        self.session = requests.Session()
        if master_api_key:
            self.session.headers["Authorization"] = f"Api-Key {master_api_key}"
        elif token:
            self.session.headers["Authorization"] = f"Token {token}"

    # ---- plumbing -------------------------------------------------------
    def _req(self, method: str, path: str, **kwargs: Any) -> Any:
        url = path if path.startswith("http") else self.api + path
        try:
            resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise FlagsmithError(f"{method} {url}: {exc}") from exc
        if resp.status_code >= 400:
            raise FlagsmithError(
                f"{method} {url} -> HTTP {resp.status_code}: {resp.text[:300]}"
            )
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return resp.text

    def _list(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        """GET a list endpoint, following pagination when the API paginates."""
        params = dict(params or {})
        params.setdefault("page_size", 100)
        data = self._req("GET", path, params=params)
        if isinstance(data, list):
            return data
        items = list(data.get("results", []))
        next_url = data.get("next")
        while next_url:
            data = self._req("GET", next_url)
            items.extend(data.get("results", []))
            next_url = data.get("next")
        return items

    # ---- health and auth ------------------------------------------------
    def wait_until_healthy(self, max_wait: float = 300) -> None:
        deadline = time.time() + max_wait
        last = "no response"
        while time.time() < deadline:
            try:
                resp = requests.get(self.base_url + "/health", timeout=5)
                if resp.status_code < 500:
                    return
                last = f"HTTP {resp.status_code}"
            except requests.RequestException as exc:
                last = str(exc)
            time.sleep(2)
        raise FlagsmithError(f"Flagsmith at {self.base_url} is not reachable: {last}")

    @property
    def authenticated(self) -> bool:
        return "Authorization" in self.session.headers

    def login(self) -> None:
        data = self._req(
            "POST", "/auth/login/", json={"email": self.email, "password": self.password}
        )
        key = (data or {}).get("key")
        if not key:
            raise FlagsmithError(
                "Login did not return an API token (is two-factor auth enabled on this account?)"
            )
        self.session.headers["Authorization"] = f"Token {key}"

    def signup(self, first_name: str = "Demo", last_name: str = "Admin") -> None:
        self._req(
            "POST",
            "/auth/users/",
            json={
                "email": self.email,
                "password": self.password,
                "first_name": first_name,
                "last_name": last_name,
            },
        )

    def authenticate(self, allow_signup: bool = False) -> None:
        """Use the configured token, or log in; optionally create the account first."""
        if self.authenticated:
            return
        if not (self.email and self.password):
            raise FlagsmithError(
                "No credentials: set FLAGSMITH_API_TOKEN, FLAGSMITH_MASTER_API_KEY, "
                "or FLAGSMITH_EMAIL and FLAGSMITH_PASSWORD."
            )
        try:
            self.login()
        except FlagsmithError as login_error:
            if not allow_signup:
                raise
            try:
                self.signup()
            except FlagsmithError as signup_error:
                raise FlagsmithError(
                    f"Could not log in ({login_error}) or sign up ({signup_error})"
                ) from signup_error
            self.login()

    # ---- organisations, projects, environments --------------------------
    def organisations(self) -> list[dict[str, Any]]:
        return self._list("/organisations/")

    def create_organisation(self, name: str) -> dict[str, Any]:
        return self._req("POST", "/organisations/", json={"name": name})

    def projects(self) -> list[dict[str, Any]]:
        return self._list("/projects/")

    def create_project(self, name: str, organisation_id: int) -> dict[str, Any]:
        return self._req(
            "POST", "/projects/", json={"name": name, "organisation": organisation_id}
        )

    def find_project(self, name_or_id: str) -> dict[str, Any] | None:
        for project in self.projects():
            if str(project.get("id")) == str(name_or_id) or project.get("name") == name_or_id:
                return project
        return None

    def environments(self, project_id: int) -> list[dict[str, Any]]:
        return self._list("/environments/", {"project": project_id})

    def create_environment(self, name: str, project_id: int) -> dict[str, Any]:
        return self._req(
            "POST", "/environments/", json={"name": name, "project": project_id}
        )

    def find_environment(self, project_id: int, name: str) -> dict[str, Any] | None:
        for env in self.environments(project_id):
            if env.get("name", "").lower() == name.lower():
                return env
        return None

    # ---- features and their states --------------------------------------
    def features(self, project_id: int) -> list[dict[str, Any]]:
        return self._list(f"/projects/{project_id}/features/")

    def create_feature(
        self, project_id: int, name: str, description: str = "", default_enabled: bool = False
    ) -> dict[str, Any]:
        return self._req(
            "POST",
            f"/projects/{project_id}/features/",
            json={
                "name": name,
                "description": description,
                "default_enabled": default_enabled,
            },
        )

    def feature_states(self, env_key: str) -> dict[int, dict[str, Any]]:
        """Environment-level states (no segment or identity overrides), keyed by feature id."""
        states: dict[int, dict[str, Any]] = {}
        for item in self._list(f"/environments/{env_key}/featurestates/"):
            if item.get("feature_segment") or item.get("identity"):
                continue
            feature = item.get("feature")
            feature_id = feature.get("id") if isinstance(feature, dict) else feature
            states[int(feature_id)] = item
        return states

    def set_enabled(self, env_key: str, feature_state_id: int, enabled: bool) -> None:
        self._req(
            "PATCH",
            f"/environments/{env_key}/featurestates/{feature_state_id}/",
            json={"enabled": enabled},
        )

    # ---- SDK API (what applications see) --------------------------------
    def sdk_flags(self, env_key: str) -> dict[str, bool]:
        try:
            resp = requests.get(
                self.api + "/flags/",
                headers={"X-Environment-Key": env_key},
                timeout=self.timeout,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise FlagsmithError(f"SDK API /flags/: {exc}") from exc
        return {item["feature"]["name"]: bool(item["enabled"]) for item in resp.json()}
