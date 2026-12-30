"""Recent + needs-you row hierarchy: semantic colours, fine-pointer density.

The audit behind this change found hard-coded hover/status/badge colours
(invisible or off-theme in the dark themes), a heavy 16% pinned wash, and
desktop rows padded like touch rows. These tests pin the component-local
fix: theme variables for colour, density tightening only under
``(hover:hover) and (pointer:fine)``, coarse-pointer targets untouched.
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
ASSETS = ROOT / "web" / "assets"
RECENTS = (ASSETS / "recents.css").read_text()
INBOX = (ASSETS / "needs-you-inbox.css").read_text()


def _rgb(hexs):
    h = hexs.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _lum(rgb):
    f = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])


def _contrast(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _mix(a, b, share_a):
    return tuple(share_a * x + (1 - share_a) * y for x, y in zip(a, b))


class SemanticColourTests(unittest.TestCase):
    def test_recent_hover_and_status_use_theme_variables(self):
        self.assertIn(".recent-clear:hover{opacity:1;background:var(--card-hover)}", RECENTS)
        self.assertIn(".recent-act:hover{opacity:1;background:var(--card-hover)", RECENTS)
        self.assertIn(".recent-row .dot.busy{background:var(--amber,#d89a3c)}", RECENTS)
        self.assertIn(".recent-row .dot.idle{background:var(--green)}", RECENTS)
        self.assertIn(".recent-row .dot.offline{background:var(--danger)}", RECENTS)
        for literal in ("rgba(0,0,0,.06)", "rgba(0,0,0,.07)",
                        "#c3c1b8", "#c9a227", "#4f9a65}", "#b8544a"):
            self.assertNotIn(literal, RECENTS)

    def test_pinned_wash_is_ten_percent(self):
        self.assertIn("color-mix(in srgb,var(--green) 10%,transparent)", RECENTS)
        self.assertNotIn("var(--green) 16%", RECENTS)
        self.assertNotIn("var(--green) 13%", RECENTS)

    def test_inbox_badge_drawer_and_backdrop_use_theme_variables(self):
        self.assertIn(
            "background:color-mix(in srgb,var(--danger) 82%,var(--ink));color:var(--card)",
            INBOX)
        self.assertNotIn("#b43e24", INBOX)
        self.assertIn("box-shadow:var(--shadow)}", INBOX)
        self.assertIn("dialog#inbox-drawer.inbox-drawer {border-radius:12px 0 0 12px}", INBOX)
        self.assertIn(
            ".inbox-backdrop{position:fixed;inset:0;z-index:55;"
            "background:color-mix(in srgb,var(--ink) 18%,transparent)}", INBOX)
        self.assertIn(".inbox-item:hover{background:var(--card-hover)}", INBOX)
        # --amber is undefined in the console themes; every use needs the
        # fallback or the unread wash silently disappears there.
        self.assertNotIn("var(--amber)", INBOX)
        self.assertIn("var(--amber,#d89a3c) 10%", INBOX)


class DensityTests(unittest.TestCase):
    def test_fine_pointer_rows_are_tighter(self):
        for css, markers in (
            (RECENTS, (".recent-open{gap:2px;padding-block:6px}",
                       ".recent-heading .label{line-height:1.35}",
                       ".recent-context{line-height:1.3}",
                       "#recent-search{min-height:30px")),
            (INBOX, (".inbox-head{padding:11px 14px}",
                     ".inbox-item{gap:8px;padding:8px 10px}",
                     ".inbox-title{line-height:1.35}",
                     ".inbox-list .inbox-summary{line-height:1.4}")),
        ):
            fine = css.split("@media (hover:hover) and (pointer:fine){", 1)[1]
            for marker in markers:
                self.assertIn(marker, fine)

    def test_coarse_pointer_targets_are_unchanged(self):
        # Base metrics stay roomy; the coarse overrides keep their sizes.
        self.assertIn("padding:8px 4px 8px 8px", RECENTS)
        self.assertIn(".recent-act,.recent-clear{width:31px;height:40px}", RECENTS)
        self.assertIn("#recent-search,.recent-rename{min-height:36px", RECENTS)
        self.assertIn(
            "@media(pointer:coarse){.recent-section>summary,.recent-more{min-height:42px",
            RECENTS)
        self.assertIn("padding:10px 12px", INBOX)
        self.assertIn("min-height:44px", INBOX)
        self.assertIn("#inbox-search{min-height:40px", INBOX)


class BadgeContrastTests(unittest.TestCase):
    def test_status_colors_meet_contrast_on_builtin_palettes(self):
        theme = (ASSETS / "theme.css").read_text()
        blocks = dict(re.findall(
            r':root\[data-theme="([a-z-]+)"\]\{(.*?)\}', theme, re.S))
        # The console default palette lives in console-base.css.
        blocks["console-default"] = (ASSETS / "console-base.css").read_text().splitlines()[0]
        self.assertGreaterEqual(len(blocks), 6)
        for name, body in blocks.items():
            colors = dict(re.findall(r"(--[a-z-]+):\s*(#[0-9a-fA-F]{3,6})\b", body))
            if not {"--card", "--ink", "--danger"} <= colors.keys():
                continue
            badge_bg = _mix(_rgb(colors["--danger"]), _rgb(colors["--ink"]), 0.82)
            ratio = _contrast(_rgb(colors["--card"]), badge_bg)
            with self.subTest(theme=name):
                self.assertGreaterEqual(ratio, 4.5, f"{name}: badge contrast {ratio:.2f}")
                ink, muted, card = (_rgb(colors[k]) for k in ("--ink", "--muted", "--card"))
                amber = _rgb(colors.get("--amber", "#d89a3c"))
                pinned = _mix(_rgb(colors["--green"]), _rgb(colors["--sidebar"]), .10)
                unread = _mix(amber, card, .10)
                self.assertGreaterEqual(_contrast(_mix(muted, ink, .72), pinned), 4.5)
                self.assertGreaterEqual(_contrast(_mix(muted, ink, .78), unread), 4.5)
                self.assertGreaterEqual(_contrast(_mix(amber, ink, .38), unread), 4.5)
                self.assertGreaterEqual(_contrast(_mix(amber, ink, .58), unread), 3)


if __name__ == "__main__":
    unittest.main()
