"""Lightweight status snapshot shared by TUI shell headers."""

from __future__ import annotations

from dataclasses import dataclass

AUTH_OK = "ok"
AUTH_WARN = "warn"
AUTH_ERR = "error"
AUTH_UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    """Immutable view of the active session displayed in the TUI status bar."""

    site: str
    profile: str
    db_backend: str
    version: str
    dist_name: str = "ofscraper-community"
    auth_status: str = "Unknown"
    auth_level: str = AUTH_UNKNOWN

    def compact_text(self) -> str:
        """Condensed single-line summary for narrow terminals (< 80 cols)."""
        return (
            f"{self.site} | {self.profile} | Auth: {self.auth_status} | v{self.version}"
        )

    def full_text(self) -> str:
        """Full single-line summary for standard terminals."""
        return (
            f"Site: {self.site}  |  Profile: {self.profile}  |  "
            f"Auth: {self.auth_status}  |  DB: {self.db_backend}  |  "
            f"{self.dist_name} {self.version}"
        )


def collect_status_snapshot(
    *,
    auth_status: str | None = None,
    auth_level: str | None = None,
) -> StatusSnapshot:
    """Build a :class:`StatusSnapshot` from the active profile, site, and DB.

    Without ``auth_status``, the login state is read from the auth file, as the
    Settings > Auth tab reads it (no network check).

    Imports scraper runtime modules lazily so importing :mod:`ofscraper.tui.state`
    remains cold-import-safe.
    """
    import ofscraper.db.postgres as postgres
    import ofscraper.sites as sites
    import ofscraper.utils.profiles.data as profile_data
    from ofscraper.__version__ import __dist_name__, __version__

    if auth_status is None:
        from ofscraper.tui.settings_model import collect_auth_summary

        summary = collect_auth_summary()
        auth_status, auth_level = summary.status_label, summary.auth_level

    db_backend = (
        f"PostgreSQL ({postgres.describe()})" if postgres.enabled() else "SQLite"
    )
    return StatusSnapshot(
        site=sites.site_name(),
        profile=profile_data.get_active_profile(),
        db_backend=db_backend,
        version=__version__,
        dist_name=__dist_name__,
        auth_status=auth_status,
        auth_level=auth_level or AUTH_UNKNOWN,
    )
