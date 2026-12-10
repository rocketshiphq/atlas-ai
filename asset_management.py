"""
Asset Management module for Atlas.

Contains functions for parsing and grouping assets for placement customization.
"""
from collections import defaultdict
from typing import Dict, List, Any

from config import PLACEMENT_PATTERNS


def parse_placement_from_filename(filename: str) -> tuple:
    """
    Parse filename for placement suffix.

    Args:
        filename: e.g., "product_launch_916.mp4" or "product_launch_reel.mp4"

    Returns:
        (base_name, placement_info) or (original_name, None)

    Examples:
        "ad_916.mp4" → ("ad", {"aspect": "9:16", "fb_positions": [...], ...})
        "ad_reel.mp4" → ("ad", {"aspect": "9:16", "fb_positions": [...], ...})
        "ad.mp4" → ("ad", None)
    """
    # Remove extension
    name_without_ext = filename.rsplit(".", 1)[0] if "." in filename else filename
    lower_name = name_without_ext.lower()

    # Check each pattern (sorted by length descending for greedy matching)
    for suffix in sorted(PLACEMENT_PATTERNS.keys(), key=len, reverse=True):
        if lower_name.endswith(suffix):
            base_name = name_without_ext[:-len(suffix)]
            return base_name, PLACEMENT_PATTERNS[suffix]

    return name_without_ext, None


def group_assets_for_placement_customization(assets: List[Dict[str, Any]]) -> tuple:
    """
    Separate assets into placement-customizable groups and standalone assets.

    Args:
        assets: List of uploaded assets with 'filename', 'id', 'type' keys

    Returns:
        (placement_groups, standalone_assets)

        placement_groups: List of groups where each group has multiple placement variants
            [{"base_name": "product", "assets": [asset1, asset2, ...]}]

        standalone_assets: Assets that don't have placement suffixes or are alone
    """
    # Group by base name
    groups = defaultdict(list)

    for asset in assets:
        filename = asset.get("filename", "")
        base_name, placement_info = parse_placement_from_filename(filename)

        asset_with_placement = asset.copy()
        asset_with_placement["base_name"] = base_name
        asset_with_placement["placement_info"] = placement_info

        groups[base_name].append(asset_with_placement)

    # Separate into placement-customizable groups and standalone
    placement_groups = []
    standalone_assets = []

    for base_name, group_assets in groups.items():
        # Check if this group has multiple assets with different placement info
        assets_with_placement = [a for a in group_assets if a.get("placement_info")]

        if len(assets_with_placement) >= 2:
            # This group has multiple placement variants - use for customization
            placement_groups.append({
                "base_name": base_name,
                "assets": group_assets  # Include all assets in group
            })
        else:
            # Single asset or no placement info - treat as standalone
            standalone_assets.extend(group_assets)

    return placement_groups, standalone_assets
