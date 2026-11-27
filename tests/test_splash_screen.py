# -*- coding: utf-8 -*-
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from calendar_app.bootstrap import (
    _STARTUP_PHASE_SPECS,
    _advance_phase_progress,
    _build_startup_phase_ranges,
    _phase_soft_cap,
    _run_splash_phase,
)
from calendar_app.presentation.splash_screen import SplashScreen


class SplashScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    @patch(
        "calendar_app.presentation.splash_screen.t",
        return_value="Planning today",
    )
    def test_headline_uses_current_locale_translation(self, translate):
        splash = SplashScreen()
        self.addCleanup(splash.close)

        self.assertEqual(splash._headline_text, "Planning today")
        translate.assert_any_call("splash.organizing_today", "오늘을 정리하는 중")

    def test_progress_chases_target_in_steps(self):
        splash = SplashScreen()
        self.addCleanup(splash.close)

        splash.set_status("Loading", 0.8)

        self.assertEqual(splash._progress, 0.8)
        self.assertEqual(splash._progress_anim, 0.0)

        splash._advance_progress_display()
        first_step = splash._progress_anim

        self.assertGreater(first_step, 0.0)
        self.assertLess(first_step, 0.8)

        for _ in range(200):
            splash._advance_progress_display()

        self.assertAlmostEqual(splash._progress_anim, 0.8, places=3)

    def test_visible_percent_matches_smoothed_bar_without_early_completion(self):
        splash = SplashScreen()
        self.addCleanup(splash.close)
        splash.set_status("Loading", 0.8)
        self.assertEqual(splash._display_progress_percent(), 0)
        splash._progress_anim = 0.537
        self.assertEqual(splash._display_progress_percent(), 53)
        splash._progress_anim = 0.999
        self.assertEqual(splash._display_progress_percent(), 99)
        splash._progress_anim = 1.0
        self.assertEqual(splash._display_progress_percent(), 100)

    def test_compact_splash_uses_saved_light_and_custom_theme_surfaces(self):
        from PyQt6.QtCore import QSettings

        from calendar_app.presentation.dialogs.dialog_styles import get_dialog_theme_tokens

        with TemporaryDirectory() as directory:
            settings = QSettings(str(Path(directory) / "splash.ini"), QSettings.Format.IniFormat)
            with patch("calendar_app.presentation.splash_screen.QSettings", return_value=settings):
                for mode, base, accent in (
                    ("light", "#f3f1fa", "#7950b8"),
                    ("dark", "#123c38", "#e5b15b"),
                ):
                    with self.subTest(mode=mode):
                        settings.setValue("text_theme", mode)
                        settings.setValue("panel_base_color", base)
                        settings.setValue("theme_color", accent)
                        expected = get_dialog_theme_tokens(settings=settings)
                        splash = SplashScreen()
                        self.addCleanup(splash.close)
                        self.assertEqual((splash.width(), splash.height()), (480, 280))
                        self.assertEqual(
                            splash._theme_tokens["floating_bg"], expected["floating_bg"]
                        )
                        self.assertEqual(splash._theme_tokens["accent"], accent)
                        image = splash.grab().toImage()
                        self.assertEqual(image.size(), splash.size())

    def test_bootstrap_phase_ranges_follow_weighted_distribution(self):
        ranges = _build_startup_phase_ranges()

        self.assertEqual(ranges["preparing_runtime"][0], 0.0)
        self.assertAlmostEqual(ranges["ready"][1], 1.0, places=6)
        self.assertGreater(
            ranges["initializing_db"][1] - ranges["initializing_db"][0],
            ranges["loading_font"][1] - ranges["loading_font"][0],
        )
        self.assertGreater(
            ranges["migrating_data"][1] - ranges["migrating_data"][0],
            ranges["loading_labels"][1] - ranges["loading_labels"][0],
        )
        self.assertLess(
            ranges["ready"][1] - ranges["ready"][0],
            ranges["starting_ui"][1] - ranges["starting_ui"][0],
        )

    def test_bootstrap_phase_progress_helper_stays_within_soft_cap(self):
        soft_cap = _phase_soft_cap(0.2, 0.6)
        progress = 0.2

        for _ in range(80):
            progress = _advance_phase_progress(progress, soft_cap)

        self.assertGreater(progress, 0.2)
        self.assertLess(progress, 0.6)
        self.assertAlmostEqual(progress, soft_cap, places=3)

    def test_startup_phases_end_when_their_work_ends(self):
        statuses = []
        splash = Mock()
        splash.set_status.side_effect = lambda text, progress: statuses.append(progress)
        ranges = _build_startup_phase_ranges()
        started = time.monotonic()
        for name, _weight, threaded in _STARTUP_PHASE_SPECS:
            start, end = ranges[name]
            result = _run_splash_phase(
                self._app,
                splash,
                text=name,
                start=start,
                end=end,
                work=(lambda phase=name: phase) if name != "ready" else None,
                threaded=threaded,
            )
            self.assertEqual(result, None if name == "ready" else name)
        # The old per-phase holds added about 0.5 s; finished work now moves on.
        self.assertLess(time.monotonic() - started, 0.25)
        self.assertEqual(statuses[-1], 1.0)

    def test_finish_hold_starts_only_after_progress_reaches_one(self):
        splash = SplashScreen()
        self.addCleanup(splash.close)

        splash.set_status("Starting", 0.95)
        for _ in range(200):
            splash._advance_progress_display()

        self.assertFalse(splash._finish_hold_timer.isActive())

        splash.set_status("Ready", 1.0)
        self.assertFalse(splash._finish_hold_timer.isActive())

        for _ in range(200):
            splash._advance_progress_display()
            if splash._finish_hold_timer.isActive():
                break

        self.assertTrue(splash._finish_hold_timer.isActive())


if __name__ == "__main__":
    unittest.main()
