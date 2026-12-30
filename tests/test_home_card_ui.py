"""Home card UI: border-only hover, solid top bar, semantic status pills.

Audit item 6 found the home board (``web/home.html``) lifting cards on hover
(``translateY`` + shadow, a repaint per pointer move), a cream translucent
top bar with ``backdrop-filter:blur(10px)`` over scrolling cards, status/kind
pill text and borders hard-coded for light themes (``#3d5f8a`` link text is
1.9:1 on the night accent wash), a fixed terracotta search focus ring, and
loose card density (gap 11, padding 13/14, radius 14).

These tests pin the component-local fix inside ``home.html`` only: hover and
focus-within change border-color alone, the top bar is solid
``var(--surface)`` with no blur, pill text/border/dot are ink/line-mixed
semantic colours, the focus ring mixes ``--accent``, and density is
gap 9 / padding 11/12 / radius 10. Global CSS, ``console-app.js`` and
``index.html`` are untouched; ``theme.css`` still re-points ``.state.*`` on
the two dark themes, which is why the contrast floor below is checked for
every palette anyway.
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOME = (ROOT / "web" / "home.html").read_text()
STYLE = HOME.split("<style>", 1)[1].split("</style>", 1)[0]
# --amber is defined once in home.html's :root; no theme overrides it.
AMBER = "#d89a3c"

PILLS = (
    (".state.busy", "--amber", 16),
    (".state.idle", "--green", 14),
    (".state.offline", "--danger", 12),
    (".kind.result", "--green", 14),
    (".kind.alert", "--danger", 12),
    (".kind.link", "--accent", 12),
)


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
    theme = (ROOT / "web" / "assets" / "theme.css").read_text()
    blocks = dict(re.findall(
        r':root\[data-theme="([a-z-]+)"\]\{(.*?)\}', theme, re.S))
    # No data-theme: theme.css's [data-screen] block re-points home's :root.
    blocks["console-default"] = re.search(
        r':root\[data-screen\]:not\(\[data-theme\]\) \{(.*?)\}', theme, re.S
    ).group(1)
    palettes = {}
    for name, body in blocks.items():
        colors = dict(re.findall(r"(--[a-z-]+):\s*(#[0-9a-fA-F]{3,6})\b", body))
        if {"--surface", "--card", "--ink", "--muted", "--line",
                "--accent", "--green", "--danger"} <= colors.keys():
            colors["--amber"] = AMBER
            palettes[name] = {k: _rgb(v) for k, v in colors.items()}
    return palettes


class HoverAndTopBarTests(unittest.TestCase):
    def test_card_hover_is_border_color_only(self):
        self.assertIn(
            ".card:hover,.card:focus-within{border-color:"
            "color-mix(in srgb,var(--accent) 62%,var(--line))}", STYLE)
        self.assertIn("cursor:pointer;transition:border-color .15s}", STYLE)
        self.assertNotIn("translateY(-1px)", STYLE)
        self.assertNotIn("0 6px 18px rgba(38,37,32,.07)", STYLE)
        self.assertIn(
            ".hit:hover{border-color:"
            "color-mix(in srgb,var(--accent) 62%,var(--line))}", STYLE)

    def test_top_bar_is_solid_surface_without_blur(self):
        self.assertIn("padding:12px 16px;background:var(--surface);"
                      "border-bottom:1px solid var(--line)", STYLE)
        # #shell .content>header.top (1,2,1) must outrank theme.css's
        # @supports blur rule (1,1,0: :is() inherits #input-complete).
        self.assertIn("#shell .content>header.top{background:var(--surface);"
                      "backdrop-filter:none;-webkit-backdrop-filter:none;"
                      "gap:16px}", STYLE)
        self.assertNotIn("rgba(250,249,245,.92)", STYLE)
        self.assertNotIn("blur(10px)", STYLE)
        self.assertNotIn("var(--surface) 92%", STYLE)

    def test_focus_ring_mixes_accent(self):
        ring = ("border-color:color-mix(in srgb,var(--accent) 68%,var(--ink));"
                "box-shadow:0 0 0 3px "
                "color-mix(in srgb,var(--accent) 22%,transparent)")
        # header.top prefix outranks theme.css's dark .search border-color.
        self.assertIn(f"header.top .search:focus-within{{{ring}}}", STYLE)
        self.assertIn(f".rename-dialog input:focus{{outline:none;{ring}}}", STYLE)
        self.assertNotIn("rgba(201,100,66", STYLE)


class PillAndDensityTests(unittest.TestCase):
    def test_pills_use_semantic_mixes_not_light_literals(self):
        self.assertIn("--amber:#D89A3C", STYLE)
        for selector, var, wash in PILLS:
            self.assertIn(
                f"{selector}{{color:color-mix(in srgb,var({var}) 55%,var(--ink));"
                f"border-color:color-mix(in srgb,var({var}) 45%,var(--line));"
                f"background:color-mix(in srgb,var({var}) {wash}%,var(--card))}}",
                STYLE, selector)
        for selector, var in ((".state.busy i", "--amber"),
                              (".state.idle i", "--green"),
                              (".state.offline i", "--danger")):
            self.assertIn(
                f"{selector}{{background:"
                f"color-mix(in srgb,var({var}) 68%,var(--ink))", STYLE)
        for literal in ("#8a5a12", "#eadfc6", "#3b7350", "#d6e6da",
                        "#8d4a3a", "#eed6cf", "#3d5f8a", "#d5e0ee", "#d9c9bd"):
            self.assertNotIn(literal, STYLE)

    def test_card_density_is_tighter(self):
        self.assertIn("1fr));gap:9px;width:100%}", STYLE)
        self.assertIn("gap:8px;padding:11px 12px;border:1px solid var(--line);"
                      "border-radius:10px;background:var(--card)", STYLE)
        # .quick cards are the visible favorites/recent cards: same padding.
        self.assertIn(".quick .card{gap:5px;padding:11px 12px}", STYLE)
        self.assertIn(".hit{padding:11px 12px;border:1px solid var(--line);"
                      "border-radius:10px", STYLE)
        self.assertIn("border:1px dashed var(--line);border-radius:10px", STYLE)


class ContrastTests(unittest.TestCase):
    def test_pill_text_aa_and_dots_non_text_floor_every_palette(self):
        palettes = _palettes()
        self.assertGreaterEqual(len(palettes), 8)
        for name, pal in palettes.items():
            for selector, var, wash in PILLS:
                bg = _mix(pal[var], pal["--card"], wash / 100)
                text = _mix(pal[var], pal["--ink"], 0.55)
                self.assertGreaterEqual(
                    _contrast(text, bg), 4.5, f"{name} {selector} text")
            for var, wash in (("--amber", 16), ("--green", 14),
                              ("--danger", 12)):
                bg = _mix(pal[var], pal["--card"], wash / 100)
                dot = _mix(pal[var], pal["--ink"], 0.68)
                self.assertGreaterEqual(
                    _contrast(dot, bg), 3.0, f"{name} {var} dot")
            # Default state/kind pill and the focus border.
            self.assertGreaterEqual(
                _contrast(pal["--muted"], pal["--surface"]), 4.5,
                f"{name} muted/surface")
            focus = _mix(pal["--accent"], pal["--ink"], 0.68)
            self.assertGreaterEqual(
                _contrast(focus, pal["--card"]), 4.5, f"{name} focus/card")


if __name__ == "__main__":
    unittest.main()
