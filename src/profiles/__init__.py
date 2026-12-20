"""Pluggable target profiles (mobile/web/desktop/cli)."""

from src.profiles.registry import get_profile, list_profiles, profile_for_platform
from src.profiles.types import Platform, ProfileId, TargetProfile

__all__ = [
    "Platform",
    "ProfileId",
    "TargetProfile",
    "get_profile",
    "list_profiles",
    "profile_for_platform",
]
