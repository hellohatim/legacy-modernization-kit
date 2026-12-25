"""GitHost (docs/11 decision 7): host-specific git credentials and remotes.

Clone, fetch, push and merge stay plain git against `deployment.workspace_repo`. Everything that differs by host
(how a token is presented, the API used later for creating a repo or opening a review) sits here, so GitLab and
Azure DevOps are extra implementations.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from urllib.parse import quote, urlparse, urlunparse

from .secret_refs import SecretError, resolve_secret


class GitHostError(RuntimeError):
    pass


class GitHost(ABC):
    name = "host"

    @abstractmethod
    def authenticated_url(self, repo_url: str, token: str | None) -> str:
        """The URL git should use. Tokens are never written to the workspace; they live only in this process."""


class GitHubHost(GitHost):
    """GitHub Enterprise and github.com: HTTPS remotes take `x-access-token` as the username."""

    name = "github"

    def authenticated_url(self, repo_url: str, token: str | None) -> str:
        if not token or not repo_url.startswith("https://"):
            return repo_url
        parsed = urlparse(repo_url)
        netloc = f"x-access-token:{quote(token, safe='')}@{parsed.hostname}"
        if parsed.port:
            netloc += f":{parsed.port}"
        return urlunparse(parsed._replace(netloc=netloc))


class GitLabHost(GitHost):
    """Placeholder for a later GitLab implementation; git itself already works against a GitLab remote."""

    name = "gitlab"

    def authenticated_url(self, repo_url: str, token: str | None) -> str:
        if not token or not repo_url.startswith("https://"):
            return repo_url
        parsed = urlparse(repo_url)
        netloc = f"oauth2:{quote(token, safe='')}@{parsed.hostname}"
        if parsed.port:
            netloc += f":{parsed.port}"
        return urlunparse(parsed._replace(netloc=netloc))


class AzureDevOpsHost(GitHost):
    """Placeholder for a later Azure DevOps implementation."""

    name = "azure-devops"

    def authenticated_url(self, repo_url: str, token: str | None) -> str:
        if not token or not repo_url.startswith("https://"):
            return repo_url
        parsed = urlparse(repo_url)
        netloc = f"pat:{quote(token, safe='')}@{parsed.hostname}"
        if parsed.port:
            netloc += f":{parsed.port}"
        return urlunparse(parsed._replace(netloc=netloc))


HOSTS = {"github": GitHubHost, "gitlab": GitLabHost, "azure-devops": AzureDevOpsHost}


def make_git_host(cfg) -> GitHost:
    kind = (cfg.get("deployment.git_host") or "github").lower()
    if kind not in HOSTS:
        raise GitHostError(f"unknown deployment.git_host '{kind}' ({' | '.join(HOSTS)})")
    return HOSTS[kind]()


def workspace_remote(cfg) -> tuple[str | None, str | None]:
    """(plain remote URL, token or None) from config. The token is resolved from env:// or vault://."""
    url = cfg.get("deployment.workspace_repo")
    if not url:
        return None, None
    ref = cfg.get("deployment.workspace_repo_token")
    token = None
    if ref:
        try:
            token = resolve_secret(ref)
        except SecretError as exc:
            raise GitHostError(str(exc)) from exc
    return str(url), token
