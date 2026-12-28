"""Install commands for optional extras.

``orchestral`` on PyPI is an unrelated project, so every hint names this
repository: a bare ``pip install 'orchestral[...]'`` fetches someone else's code.
"""

from __future__ import annotations

REPO_URL = "git+https://github.com/duketopceo/orchestral"


def git_install(extra: str) -> str:
    """Shell-ready install command that works without a clone."""
    return f"pip install 'orchestral[{extra}] @ {REPO_URL}'"


def install_hint(extra: str) -> str:
    """Both ways to install an extra: from a clone, and without one."""
    return f"pip install -e '.[{extra}]' from the repository root, or {git_install(extra)}"
