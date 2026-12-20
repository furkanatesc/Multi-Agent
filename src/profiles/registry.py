"""Registry of available target profiles."""

from __future__ import annotations

from typing import Optional

from src.profiles.cli import CLI_PROFILE
from src.profiles.desktop import DESKTOP_PROFILE
from src.profiles.mobile import MOBILE_PROFILE
from src.profiles.types import TargetProfile
from src.profiles.web import WEB_PROFILE

_PROFILES: tuple[TargetProfile, ...] = (
    MOBILE_PROFILE,
    WEB_PROFILE,
    DESKTOP_PROFILE,
    CLI_PROFILE,
)


def list_profiles() -> tuple[TargetProfile, ...]:
    """Return all registered profiles in canonical order."""
    return _PROFILES


def get_profile(profile_id: Optional[str]) -> TargetProfile:
    """Return the profile for ``profile_id`` (None -> mobile; unknown -> KeyError)."""
    wanted = profile_id or "mobile"
    for profile in _PROFILES:
        if profile.id == wanted:
            return profile
    raise KeyError(f"Unknown profile: {profile_id!r}")


def profile_for_platform(platform: str) -> TargetProfile:
    """Return the profile that owns ``platform`` (KeyError if none)."""
    for profile in _PROFILES:
        if platform in profile.platform_ids():
            return profile
    raise KeyError(f"No profile owns platform: {platform!r}")
