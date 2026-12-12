# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Isolated Private-Chat Secretary Mode package for VLCBOX."""

from VLCBox.secretary.parser import MediaIntent, parse_intent
from VLCBox.secretary.matcher import (
    CatalogueFile,
    MatchAssessment,
    TitleGroup,
    assess_matches,
    extract_file_metadata,
    normalize_title,
    search_catalogue,
)
from VLCBox.secretary.state import (
    SecretarySession,
    SecretaryStateStore,
    state_store,
)
from VLCBox.secretary.delivery import (
    AccessCheckResult,
    DeliveryResult,
    check_user_access,
    deliver_catalogue_file,
)
from VLCBox.secretary.service import (
    SecretaryService,
    is_secretary_mode_enabled,
    secretary_service,
)

__all__ = [
    "AccessCheckResult",
    "CatalogueFile",
    "DeliveryResult",
    "MatchAssessment",
    "MediaIntent",
    "SecretaryService",
    "SecretarySession",
    "SecretaryStateStore",
    "TitleGroup",
    "assess_matches",
    "check_user_access",
    "deliver_catalogue_file",
    "extract_file_metadata",
    "is_secretary_mode_enabled",
    "normalize_title",
    "parse_intent",
    "search_catalogue",
    "secretary_service",
    "state_store",
]
