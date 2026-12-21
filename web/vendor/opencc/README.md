The search equivalence groups in `variants.txt` are a modified, reduced form of
[OpenCC TSCharacters.txt](https://github.com/BYVoid/OpenCC/blob/f1b731286914cacc4cd0c3ce636feaa8f186929a/data/dictionary/TSCharacters.txt)
by the OpenCC contributors, distributed under [Apache-2.0](LICENSE).
Each line groups characters for bidirectional matching. This table does not
translate phrases or change the stored text.

To rebuild, download that revision of TSCharacters.txt and run
`python3 scripts/build_search_variants.py /path/to/TSCharacters.txt`.
