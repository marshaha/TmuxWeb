"""Regenerate the offline search table with Python 3 from OpenCC's TSCharacters.txt.

Source (Apache-2.0, see web/vendor/opencc/LICENSE):
https://github.com/BYVoid/OpenCC/blob/f1b731286914cacc4cd0c3ce636feaa8f186929a/data/dictionary/TSCharacters.txt
"""
from pathlib import Path
import sys


def groups(lines):
    # Use the default simplification, not every secondary candidate (e.g. 像/象).
    # Include 覆 for 回覆/回复. Merge any overlapping character sets transitively.
    variants = {}
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        key, primary, *others = line.split()
        simplified = "复" if key == "覆" and "复" in others else primary
        if key == simplified:
            continue
        if not all(len(c) == 1 and c.isalpha() for c in (key, simplified)):
            raise ValueError(line)
        group = variants.get(key, {key}) | variants.get(simplified, {simplified})
        for c in group:
            variants[c] = group
    return sorted({"".join(sorted(chars)) for chars in variants.values()})


if __name__ == "__main__":
    source = Path(sys.argv[1]).read_text(encoding="utf-8")
    target = Path(__file__).resolve().parents[1] / "web/vendor/opencc/variants.txt"
    target.write_text("\n".join(groups(source.splitlines())) + "\n", encoding="utf-8")
