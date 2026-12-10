#!/usr/bin/env python3
"""
Unit tests for placement asset customization functionality.

Tests:
1. parse_placement_from_filename - filename suffix parsing
2. group_assets_for_placement_customization - asset grouping logic
3. Mixed media type handling
"""

import unittest
import sys
import os

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from asset_management import (
    parse_placement_from_filename,
    group_assets_for_placement_customization,
)
from config import PLACEMENT_PATTERNS


class TestParsePlacementFromFilename(unittest.TestCase):
    """Test filename parsing for placement suffixes."""

    def test_numeric_916_suffix(self):
        """Test 9:16 aspect ratio detection."""
        base, info = parse_placement_from_filename("product_launch_916.mp4")
        self.assertEqual(base, "product_launch")
        self.assertIsNotNone(info)
        self.assertEqual(info["aspect"], "9:16")
        self.assertIn("facebook_reels", info["fb_positions"])
        self.assertIn("story", info["fb_positions"])
        self.assertIn("reels", info["ig_positions"])

    def test_numeric_9x16_suffix(self):
        """Test alternative 9:16 format."""
        base, info = parse_placement_from_filename("ad_9x16.mp4")
        self.assertEqual(base, "ad")
        self.assertEqual(info["aspect"], "9:16")

    def test_numeric_11_suffix(self):
        """Test 1:1 square aspect ratio."""
        base, info = parse_placement_from_filename("creative_11.jpg")
        self.assertEqual(base, "creative")
        self.assertEqual(info["aspect"], "1:1")
        self.assertIn("feed", info["fb_positions"])
        self.assertIn("stream", info["ig_positions"])

    def test_numeric_169_suffix(self):
        """Test 16:9 horizontal aspect ratio."""
        base, info = parse_placement_from_filename("video_169.mp4")
        self.assertEqual(base, "video")
        self.assertEqual(info["aspect"], "16:9")
        self.assertIn("instream_video", info["fb_positions"])

    def test_numeric_45_suffix(self):
        """Test 4:5 aspect ratio."""
        base, info = parse_placement_from_filename("promo_45.png")
        self.assertEqual(base, "promo")
        self.assertEqual(info["aspect"], "4:5")

    def test_word_reel_suffix(self):
        """Test word-based 'reel' suffix."""
        base, info = parse_placement_from_filename("campaign_reel.mp4")
        self.assertEqual(base, "campaign")
        self.assertEqual(info["aspect"], "9:16")
        self.assertIn("facebook_reels", info["fb_positions"])

    def test_word_reels_suffix(self):
        """Test word-based 'reels' suffix (plural)."""
        base, info = parse_placement_from_filename("ad_reels.mp4")
        self.assertEqual(base, "ad")
        self.assertIn("reels", info["ig_positions"])

    def test_word_story_suffix(self):
        """Test word-based 'story' suffix."""
        base, info = parse_placement_from_filename("promo_story.mp4")
        self.assertEqual(base, "promo")
        self.assertIn("story", info["fb_positions"])
        self.assertIn("story", info["ig_positions"])

    def test_word_feed_suffix(self):
        """Test word-based 'feed' suffix."""
        base, info = parse_placement_from_filename("product_feed.jpg")
        self.assertEqual(base, "product")
        self.assertIn("feed", info["fb_positions"])

    def test_word_square_suffix(self):
        """Test word-based 'square' suffix."""
        base, info = parse_placement_from_filename("creative_square.png")
        self.assertEqual(base, "creative")
        self.assertEqual(info["aspect"], "1:1")

    def test_word_vertical_suffix(self):
        """Test word-based 'vertical' suffix."""
        base, info = parse_placement_from_filename("video_vertical.mp4")
        self.assertEqual(base, "video")
        self.assertEqual(info["aspect"], "9:16")

    def test_word_horizontal_suffix(self):
        """Test word-based 'horizontal' suffix."""
        base, info = parse_placement_from_filename("clip_horizontal.mp4")
        self.assertEqual(base, "clip")
        self.assertEqual(info["aspect"], "16:9")

    def test_no_suffix(self):
        """Test filename without placement suffix."""
        base, info = parse_placement_from_filename("regular_video.mp4")
        self.assertEqual(base, "regular_video")
        self.assertIsNone(info)

    def test_case_insensitive(self):
        """Test case insensitivity."""
        base1, info1 = parse_placement_from_filename("ad_REEL.mp4")
        base2, info2 = parse_placement_from_filename("ad_Reel.mp4")
        base3, info3 = parse_placement_from_filename("ad_reel.mp4")

        # All should detect reel suffix
        self.assertIsNotNone(info1)
        self.assertIsNotNone(info2)
        self.assertIsNotNone(info3)

    def test_no_extension(self):
        """Test filename without extension."""
        base, info = parse_placement_from_filename("video_916")
        self.assertEqual(base, "video")
        self.assertIsNotNone(info)

    def test_multiple_dots_in_filename(self):
        """Test filename with multiple dots."""
        base, info = parse_placement_from_filename("my.product.launch_916.mp4")
        self.assertEqual(base, "my.product.launch")
        self.assertIsNotNone(info)

    def test_greedy_matching(self):
        """Test that longer suffixes are matched first (e.g., _reels before _reel)."""
        base1, info1 = parse_placement_from_filename("ad_reels.mp4")
        base2, info2 = parse_placement_from_filename("ad_reel.mp4")

        self.assertEqual(base1, "ad")
        self.assertEqual(base2, "ad")
        # Both should work but _reels should not be parsed as _reel + s


class TestGroupAssetsForPlacementCustomization(unittest.TestCase):
    """Test asset grouping logic."""

    def test_single_group_multiple_placements(self):
        """Test grouping assets with same base name, different placements."""
        assets = [
            {"id": "v1", "type": "video", "filename": "product_916.mp4"},
            {"id": "v2", "type": "video", "filename": "product_11.mp4"},
        ]

        groups, standalone = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 1)
        self.assertEqual(len(standalone), 0)
        self.assertEqual(groups[0]["base_name"], "product")
        self.assertEqual(len(groups[0]["assets"]), 2)

    def test_multiple_groups(self):
        """Test multiple placement groups."""
        assets = [
            {"id": "v1", "type": "video", "filename": "product_916.mp4"},
            {"id": "v2", "type": "video", "filename": "product_11.mp4"},
            {"id": "v3", "type": "video", "filename": "campaign_reel.mp4"},
            {"id": "v4", "type": "video", "filename": "campaign_feed.mp4"},
        ]

        groups, standalone = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 2)
        self.assertEqual(len(standalone), 0)

        base_names = {g["base_name"] for g in groups}
        self.assertIn("product", base_names)
        self.assertIn("campaign", base_names)

    def test_standalone_assets_no_suffix(self):
        """Test that assets without suffixes go to standalone."""
        assets = [
            {"id": "v1", "type": "video", "filename": "random_video.mp4"},
            {"id": "v2", "type": "image", "filename": "another_image.jpg"},
        ]

        groups, standalone = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 0)
        self.assertEqual(len(standalone), 2)

    def test_single_asset_with_suffix_goes_to_standalone(self):
        """Test that single asset with suffix (no pair) goes to standalone."""
        assets = [
            {"id": "v1", "type": "video", "filename": "lonely_916.mp4"},
        ]

        groups, standalone = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 0)
        self.assertEqual(len(standalone), 1)

    def test_mixed_media_types_in_group(self):
        """Test group with both videos and images."""
        assets = [
            {"id": "v1", "type": "video", "filename": "creative_916.mp4"},
            {"id": "i1", "type": "image", "filename": "creative_11.jpg"},
        ]

        groups, standalone = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 1)
        group = groups[0]

        # Check both media types are in the group
        types = {a["type"] for a in group["assets"]}
        self.assertIn("video", types)
        self.assertIn("image", types)

    def test_mixed_placement_and_non_placement_assets(self):
        """Test mix of placement assets and regular assets."""
        assets = [
            {"id": "v1", "type": "video", "filename": "product_916.mp4"},
            {"id": "v2", "type": "video", "filename": "product_11.mp4"},
            {"id": "v3", "type": "video", "filename": "unrelated_video.mp4"},
            {"id": "v4", "type": "image", "filename": "random_image.jpg"},
        ]

        groups, standalone = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 1)  # product group
        self.assertEqual(len(standalone), 2)  # unrelated_video and random_image

    def test_placement_info_attached_to_assets(self):
        """Test that placement info is attached to grouped assets."""
        assets = [
            {"id": "v1", "type": "video", "filename": "ad_916.mp4"},
            {"id": "v2", "type": "video", "filename": "ad_feed.mp4"},
        ]

        groups, _ = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 1)
        for asset in groups[0]["assets"]:
            self.assertIn("placement_info", asset)
            self.assertIn("base_name", asset)

    def test_three_placement_variants(self):
        """Test group with three placement variants."""
        assets = [
            {"id": "v1", "type": "video", "filename": "promo_916.mp4"},
            {"id": "v2", "type": "video", "filename": "promo_11.mp4"},
            {"id": "v3", "type": "video", "filename": "promo_169.mp4"},
        ]

        groups, standalone = group_assets_for_placement_customization(assets)

        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["assets"]), 3)

        # Check all three aspect ratios are represented
        aspects = {a["placement_info"]["aspect"] for a in groups[0]["assets"]}
        self.assertEqual(aspects, {"9:16", "1:1", "16:9"})


class TestPlacementPatterns(unittest.TestCase):
    """Test that placement patterns are properly configured."""

    def test_all_patterns_have_required_keys(self):
        """Verify all patterns have required keys."""
        required_keys = {"aspect", "fb_positions", "ig_positions"}

        for suffix, info in PLACEMENT_PATTERNS.items():
            with self.subTest(suffix=suffix):
                self.assertEqual(set(info.keys()), required_keys)

    def test_fb_positions_are_lists(self):
        """Verify fb_positions are lists."""
        for suffix, info in PLACEMENT_PATTERNS.items():
            with self.subTest(suffix=suffix):
                self.assertIsInstance(info["fb_positions"], list)
                self.assertTrue(len(info["fb_positions"]) > 0)

    def test_ig_positions_are_lists(self):
        """Verify ig_positions are lists."""
        for suffix, info in PLACEMENT_PATTERNS.items():
            with self.subTest(suffix=suffix):
                self.assertIsInstance(info["ig_positions"], list)
                self.assertTrue(len(info["ig_positions"]) > 0)

    def test_facebook_reels_uses_correct_api_value(self):
        """Verify Reels uses 'facebook_reels' not 'reels' for Facebook."""
        # This is critical - Facebook API uses 'facebook_reels' not 'reels'
        reel_patterns = ["_916", "_9x16", "_reel", "_reels", "_vertical"]

        for pattern in reel_patterns:
            if pattern in PLACEMENT_PATTERNS:
                fb_positions = PLACEMENT_PATTERNS[pattern]["fb_positions"]
                # If reels is a target, it should be 'facebook_reels'
                if "reels" in str(fb_positions).lower():
                    self.assertIn("facebook_reels", fb_positions)
                    self.assertNotIn("reels", fb_positions)


class TestEdgeCases(unittest.TestCase):
    """Test edge cases and potential error conditions."""

    def test_empty_assets_list(self):
        """Test with empty assets list."""
        groups, standalone = group_assets_for_placement_customization([])
        self.assertEqual(len(groups), 0)
        self.assertEqual(len(standalone), 0)

    def test_empty_filename(self):
        """Test asset with empty filename."""
        assets = [{"id": "v1", "type": "video", "filename": ""}]
        groups, standalone = group_assets_for_placement_customization(assets)

        # Should go to standalone (no valid suffix)
        self.assertEqual(len(groups), 0)
        self.assertEqual(len(standalone), 1)

    def test_underscore_only_filename(self):
        """Test filename that's just underscore."""
        base, info = parse_placement_from_filename("_.mp4")
        self.assertIsNone(info)

    def test_suffix_only_filename(self):
        """Test filename that's just the suffix."""
        base, info = parse_placement_from_filename("_916.mp4")
        self.assertEqual(base, "")  # Empty base name
        self.assertIsNotNone(info)

    def test_very_long_filename(self):
        """Test very long filename."""
        long_name = "a" * 200 + "_916.mp4"
        base, info = parse_placement_from_filename(long_name)
        self.assertEqual(base, "a" * 200)
        self.assertIsNotNone(info)


if __name__ == "__main__":
    # Run with verbosity
    unittest.main(verbosity=2)
