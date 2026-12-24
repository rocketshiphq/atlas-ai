"""
Configuration module for Atlas.

Contains all environment variables and static configuration.
"""
import os

import organization

# ============ Facebook OAuth Configuration ============
FACEBOOK_APP_ID = os.getenv("FACEBOOK_APP_ID")
FACEBOOK_APP_SECRET = os.getenv("FACEBOOK_APP_SECRET")
FACEBOOK_REDIRECT_URI = os.getenv("FACEBOOK_REDIRECT_URI", "http://localhost:5003/api/meta/callback")
FACEBOOK_API_VERSION = os.getenv("FACEBOOK_API_VERSION", "v23.0")
# One-time operator bootstrap only. Normal Atlas logins intentionally omit
# business_management; enable this locally while minting a business-owned
# system-user credential, then leave it unset in production.
FACEBOOK_OAUTH_BOOTSTRAP_BUSINESS_MANAGEMENT = (
    os.getenv("FACEBOOK_OAUTH_BOOTSTRAP_BUSINESS_MANAGEMENT", "")
    .strip()
    .lower()
    in {"1", "true", "yes", "on"}
)

# ============ Meta System User (server-side ad-account writes) ============
# Business-owned system user token. Only used for workspaces in the allow-list
# below (default: the organization configuration's metaSystemUserWorkspaceIds);
# never exposed to clients.
META_SYSTEM_USER_TOKEN = (os.getenv("META_SYSTEM_USER_TOKEN") or "").strip() or None
META_SYSTEM_USER_WORKSPACE_IDS = frozenset(
    part.strip().lower()
    for part in os.getenv(
        "META_SYSTEM_USER_WORKSPACE_IDS", organization.text("metaSystemUserWorkspaceIds")
    ).split(",")
    if part.strip()
)

# ============ Google OAuth Configuration ============
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
GOOGLE_TEAM_CLIENT_ID = os.getenv("GOOGLE_TEAM_CLIENT_ID")
GOOGLE_TEAM_CLIENT_SECRET = os.getenv("GOOGLE_TEAM_CLIENT_SECRET")
GOOGLE_NEW_CONNECTION_CLIENT = os.getenv("GOOGLE_NEW_CONNECTION_CLIENT", "legacy")
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:5003/api/google/callback")
# Use full drive scope to enable downloading from shared drives
GOOGLE_SCOPES = "https://www.googleapis.com/auth/drive"
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")

# ============ Placement Asset Customization ============
# Patterns for detecting placement-specific assets from filenames
# Supports both numeric aspect ratios (916, 11) and word-based (reel, feed)

PLACEMENT_PATTERNS = {
    # Numeric aspect ratio patterns
    "_916": {"aspect": "9:16", "fb_positions": ["facebook_reels", "story"], "ig_positions": ["story", "reels"]},
    "_9x16": {"aspect": "9:16", "fb_positions": ["facebook_reels", "story"], "ig_positions": ["story", "reels"]},
    "_11": {"aspect": "1:1", "fb_positions": ["feed"], "ig_positions": ["stream"]},
    "_1x1": {"aspect": "1:1", "fb_positions": ["feed"], "ig_positions": ["stream"]},
    "_169": {"aspect": "16:9", "fb_positions": ["instream_video", "video_feeds"], "ig_positions": ["stream"]},
    "_16x9": {"aspect": "16:9", "fb_positions": ["instream_video", "video_feeds"], "ig_positions": ["stream"]},
    "_45": {"aspect": "4:5", "fb_positions": ["feed"], "ig_positions": ["stream"]},
    "_4x5": {"aspect": "4:5", "fb_positions": ["feed"], "ig_positions": ["stream"]},

    # Safe-zone variants (reels and stories have different safe zones at same 9:16)
    "_9x16_sz_reel": {"aspect": "9:16", "fb_positions": ["facebook_reels"], "ig_positions": ["reels"]},
    "_9x16_sz_story": {"aspect": "9:16", "fb_positions": ["story"], "ig_positions": ["story"]},
    "_916_sz_reel": {"aspect": "9:16", "fb_positions": ["facebook_reels"], "ig_positions": ["reels"]},
    "_916_sz_story": {"aspect": "9:16", "fb_positions": ["story"], "ig_positions": ["story"]},
    "_sz_reel": {"aspect": "9:16", "fb_positions": ["facebook_reels"], "ig_positions": ["reels"]},
    "_sz_story": {"aspect": "9:16", "fb_positions": ["story"], "ig_positions": ["story"]},
    "_sz_reels": {"aspect": "9:16", "fb_positions": ["facebook_reels"], "ig_positions": ["reels"]},
    "_sz_stories": {"aspect": "9:16", "fb_positions": ["story"], "ig_positions": ["story"]},

    # Word-based patterns (case-insensitive matching happens in function)
    "_reel": {"aspect": "9:16", "fb_positions": ["facebook_reels"], "ig_positions": ["reels"]},
    "_reels": {"aspect": "9:16", "fb_positions": ["facebook_reels"], "ig_positions": ["reels"]},
    "_story": {"aspect": "9:16", "fb_positions": ["story"], "ig_positions": ["story"]},
    "_stories": {"aspect": "9:16", "fb_positions": ["story"], "ig_positions": ["story"]},
    "_feed": {"aspect": "1:1", "fb_positions": ["feed"], "ig_positions": ["stream"]},
    "_square": {"aspect": "1:1", "fb_positions": ["feed"], "ig_positions": ["stream"]},
    "_instream": {"aspect": "16:9", "fb_positions": ["instream_video"], "ig_positions": ["stream"]},
    "_vertical": {"aspect": "9:16", "fb_positions": ["facebook_reels", "story"], "ig_positions": ["story", "reels"]},
    "_horizontal": {"aspect": "16:9", "fb_positions": ["instream_video", "video_feeds"], "ig_positions": ["stream"]},
}
