"""Bot row hierarchy: semantic colours, fine-pointer density, AA badges.

The audit behind this change found plain ``--muted`` small text failing AA
on the console-default sidebar (4.16:1), plain ``--accent`` avatar/plus
glyphs failing AA on light-theme hover surfaces (2.79-3.48:1), amber/green
status marks under the 3:1 non-text floor on light sidebars (2.08-2.99:1),
hard-coded dialog greys (``#0006``/``#8888``), and desktop Bot rows padded
like touch rows. These tests pin the component-local fix in
``sidebar-toolbar.css``: ink-mixed theme variables for colour, density
tightening only under ``(hover:hover) and (pointer:fine)``, coarse-pointer
44px targets kept (heading/manage join them).
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
ASSETS = ROOT / "web" / "assets"
CSS = (ASSETS / "sidebar-toolbar.css").read_text()
# Only the Bot component sections, not the toolbar/workspace-jump rules.
BOT = CSS[CSS.index("#bot-panel {"):CSS.index("#workspace-jump {")] + \
    CSS[CSS.index("#bot-panel .bot-activity-pages"):CSS.index(".tree-group")]

MUTED = "color-mix(in srgb,var(--muted) 80%,var(--ink))"
ACCENT = "color-mix(in srgb,var(--accent) 68%,var(--ink))"
AMBER = "color-mix(in srgb,var(--amber,#d89a3c) 68%,var(--ink))"
GREEN = "color-mix(in srgb,var(--green) 78%,var(--ink))"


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


def _palettes():
    theme = (ASSETS / "theme.css").read_text()
    blocks = dict(re.findall(
        r':root\[data-theme="([a-z-]+)"\]\{(.*?)\}', theme, re.S))
    # The console default palette lives in console-base.css.
    blocks["console-default"] = \
        (ASSETS / "console-base.css").read_text().splitlines()[0]
    palettes = {}
    for name, body in blocks.items():
        colors = dict(re.findall(r"(--[a-z-]+):\s*(#[0-9a-fA-F]{3,6})\b", body))
        if {"--sidebar", "--card", "--card-hover", "--ink",
                "--muted", "--accent", "--green"} <= colors.keys():
            palettes[name] = {k: _rgb(v) for k, v in colors.items()}
    return palettes


class SemanticColourTests(unittest.TestCase):
    def test_bot_text_and_glyphs_use_ink_mixed_theme_variables(self):
        self.assertIn(f".bot-labels small {{font-size:11px;line-height:1.3;color:{MUTED}}}", BOT)
        self.assertIn(f"color:{ACCENT};background:var(--card-hover)", BOT)  # avatar
        self.assertIn(f".bot-plus:hover,.bot-plus:focus-visible {{color:{ACCENT}!important", BOT)
        self.assertIn(f"#bot-list a[aria-current=page] {{color:{ACCENT}", BOT)
        # --amber is undefined in the console themes; every use needs the
        # fallback or the needs mark silently disappears there.
        self.assertNotIn("var(--amber)", BOT)
        self.assertNotIn("#d99a36", BOT)

    def test_dialog_greys_are_semantic(self):
        self.assertNotIn("#0006", BOT)
        self.assertNotIn("#8888", BOT)
        self.assertIn(
            "::backdrop {background:color-mix(in srgb,var(--ink) 40%,transparent)",
            BOT)
        self.assertIn("border:1px solid var(--line-strong);border-radius:14px", BOT)

    def test_hover_and_focus_are_visible_without_hard_coded_washes(self):
        self.assertIn(
            "#bot-manage:hover,.bot-row:hover,.bot-row:focus-within,"
            "#bot-list a:hover {background:var(--card-hover)}", BOT)
        self.assertIn("outline:2px solid var(--accent);outline-offset:-2px", BOT)
        self.assertIn("#bot-back:hover {color:var(--ink);background:var(--card-hover)}", BOT)

    def test_status_badge_and_marks_use_tinted_semantic_washes(self):
        self.assertIn(
            "#bot-panel .bot-activity-count[data-phase=needs] {color:var(--ink);"
            f"border-color:{AMBER};"
            "background:color-mix(in srgb,var(--amber,#d89a3c) 16%,var(--card))}",
            BOT)
        self.assertIn(
            "#bot-panel .bot-activity-count[data-phase=busy] {color:var(--ink);"
            f"border-color:{GREEN};"
            "background:color-mix(in srgb,var(--green) 14%,var(--card))}",
            BOT)
        self.assertIn(f".bot-phase[data-phase=needs] h3::before {{background:{AMBER}", BOT)
        self.assertIn(f".bot-phase[data-phase=busy] h3::before {{background:{GREEN}", BOT)


class DensityTests(unittest.TestCase):
    def test_fine_pointer_rows_are_tighter(self):
        fine = BOT.split("@media (hover:hover) and (pointer:fine){", 1)[1]
        for marker in ("#bot-panel{padding:2px 8px 10px}",
                       ".bot-heading{gap:7px;padding:4px}",
                       ".bot-avatar{width:28px;height:28px",
                       ".bot-plus{width:30px;height:32px}",
                       "#bot-list a{padding:4px 7px}",
                       ".bot-chat-row button{width:28px;min-height:28px}",
                       "#bot-panel .bot-activity-count{padding:2px 6px",
                       ".bot-phase a{gap:2px;padding:6px 7px}"):
            self.assertIn(marker, fine)

    def test_coarse_pointer_targets_are_kept(self):
        # Base metrics stay roomy; every coarse target is at least 44px.
        self.assertIn("padding:6px 4px;text-align:start", BOT)  # heading
        self.assertIn(".bot-avatar {display:grid;place-items:center;flex:none;"
                      "width:30px;height:30px", BOT)
        self.assertIn(
            "@media (pointer:coarse) {.bot-plus {width:44px;height:44px} "
            "#bot-manage,.bot-heading {min-height:44px}}", BOT)
        self.assertIn(
            "#bot-panel .bot-activity-count,#bot-back,.bot-phase a {min-height:44px}",
            BOT)
        self.assertIn(
            "#bot-panel :is(.bot-chat-more,.bot-chat-row > a,.bot-chat-row > button) "
            "{min-height:44px}", BOT)
        self.assertIn(
            "@media (pointer:coarse) {#bot-panel :is(.bot-first-start,"
            ".bot-activity-pages button) {min-height:44px}}", BOT)


class ContrastTests(unittest.TestCase):
    def test_bot_text_and_badge_pass_aa_on_every_theme(self):
        palettes = _palettes()
        self.assertGreaterEqual(len(palettes), 6)
        amber = _rgb("#d89a3c")  # fallback: --amber is unset in console themes
        for name, c in palettes.items():
            muted = _mix(c["--muted"], c["--ink"], 0.80)
            accent = _mix(c["--accent"], c["--ink"], 0.68)
            needs_bg = _mix(amber, c["--card"], 0.16)
            busy_bg = _mix(c["--green"], c["--card"], 0.14)
            cases = {
                "muted80/sidebar": (muted, c["--sidebar"]),
                "muted80/hover": (muted, c["--card-hover"]),
                "muted80/card": (muted, c["--card"]),
                "accent68/hover": (accent, c["--card-hover"]),
                "accent68/card": (accent, c["--card"]),
                "ink/needs-badge": (c["--ink"], needs_bg),
                "ink/busy-badge": (c["--ink"], busy_bg),
            }
            for label, (fg, bg) in cases.items():
                ratio = _contrast(fg, bg)
                with self.subTest(theme=name, pair=label):
                    self.assertGreaterEqual(
                        ratio, 4.5, f"{name} {label}: {ratio:.2f}")

    def test_status_marks_pass_non_text_floor_on_every_theme(self):
        amber = _rgb("#d89a3c")
        for name, c in _palettes().items():
            marks = {
                "amber68/sidebar": (_mix(amber, c["--ink"], 0.68), c["--sidebar"]),
                "amber68/hover": (_mix(amber, c["--ink"], 0.68), c["--card-hover"]),
                "amber68/badge": (_mix(amber, c["--ink"], 0.68),
                                  _mix(amber, c["--card"], 0.16)),
                "green78/sidebar": (_mix(c["--green"], c["--ink"], 0.78), c["--sidebar"]),
                "green78/hover": (_mix(c["--green"], c["--ink"], 0.78), c["--card-hover"]),
                "green78/badge": (_mix(c["--green"], c["--ink"], 0.78),
                                  _mix(c["--green"], c["--card"], 0.14)),
            }
            for label, (fg, bg) in marks.items():
                ratio = _contrast(fg, bg)
                with self.subTest(theme=name, pair=label):
                    self.assertGreaterEqual(
                        ratio, 3.0, f"{name} {label}: {ratio:.2f}")


if __name__ == "__main__":
    unittest.main()
