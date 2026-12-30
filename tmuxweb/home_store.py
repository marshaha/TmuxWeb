"""Favourites and dashboard cards for the Home page.

Small sqlite store with two tables:

* ``favorites`` — one row per starred pane (``pane_id`` is host-scoped, e.g.
  ``localhost~%7`` or ``1d7ef54375eaabc3~%69``), with an optional note.
* ``cards`` — free-form cards an agent (or a person) publishes to the board via
  ``publish_home_card`` / ``POST /api/home/cards``.
* ``pins`` — panes the user nailed to the top of the sidebar's 最近 block. Pins
  survive the recents cap, so a pinned pane stays even after 30 other visits.
* ``pane_numbers`` — the short number every pane is addressed by (`#12`). Numbers
  are assigned once, never reused, and outlive the pane: a stale `#12` must 404
  instead of silently pointing at somebody else's session. That is what makes
  "ask #12" usable in the MCP relay across hosts.

The store is deliberately independent of tmux/shares so it can be unit tested
without a server.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path

CARD_KINDS = ("note", "result", "alert", "link")
MAX_TITLE = 200
MAX_BODY = 20000
MAX_CARDS = 200
MAX_RECENT = 30
MAX_PINS = 20
# 编号不回收：给某个 agent 说过 "#12" 之后，这个号码不该变成别人
MAX_PANE_NUMBERS = 5000


def _now() -> float:
    return time.time()


class HomeStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._undo = None
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self.ensure_schema()
        # 历史上的分叉（钉住时没改名、收藏处却有名字，比如 #6）在这里合成一个名字。
        # 只填空白的一侧，不删任何记录。
        changed = self.sync_names()
        if changed:
            logging.getLogger(__name__).info("home: merged %d pin/favourite names", changed)

    def ensure_schema(self) -> None:
        with self._lock:
            self._conn.execute("""CREATE TABLE IF NOT EXISTS pane_projects (
                pane TEXT PRIMARY KEY, project TEXT NOT NULL)""")
            self._conn.execute("CREATE TABLE IF NOT EXISTS workspace_tabs (slot INTEGER PRIMARY KEY, state TEXT NOT NULL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS projects (name TEXT PRIMARY KEY)")
            self._conn.execute("""CREATE TABLE IF NOT EXISTS pane_project_links (
                pane TEXT NOT NULL, project TEXT NOT NULL, PRIMARY KEY(pane, project))""")
            self._conn.execute("INSERT OR IGNORE INTO projects SELECT DISTINCT project FROM pane_projects")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS favorites (
                       pane_id TEXT PRIMARY KEY,
                       note TEXT NOT NULL DEFAULT '',
                       title TEXT NOT NULL DEFAULT '',
                       created_at REAL NOT NULL
                   )"""
            )
            # older databases predate the custom title
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(favorites)")}
            if "title" not in columns:
                self._conn.execute("ALTER TABLE favorites ADD COLUMN title TEXT NOT NULL DEFAULT ''")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS cards (
                       id TEXT PRIMARY KEY,
                       title TEXT NOT NULL,
                       body TEXT NOT NULL DEFAULT '',
                       pane_id TEXT NOT NULL DEFAULT '',
                       kind TEXT NOT NULL DEFAULT 'note',
                       created_at REAL NOT NULL,
                       updated_at REAL NOT NULL
                   )"""
            )
            self._conn.execute("""CREATE TABLE IF NOT EXISTS card_dismissals (
                card_id TEXT, project TEXT, PRIMARY KEY(card_id,project))""")
            self._conn.execute("""CREATE TRIGGER IF NOT EXISTS prune_card_dismissals
                AFTER DELETE ON cards BEGIN DELETE FROM card_dismissals WHERE card_id=OLD.id; END""")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS recent (
                       pane_id TEXT PRIMARY KEY,
                       visited_at REAL NOT NULL
                   )"""
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS pins (
                       pane_id TEXT PRIMARY KEY,
                       label TEXT NOT NULL DEFAULT '',
                       created_at REAL NOT NULL
                   )"""
            )
            self._conn.execute("""CREATE TABLE IF NOT EXISTS bot_chat_titles (
                host TEXT NOT NULL, chat TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
                topic TEXT NOT NULL DEFAULT '', PRIMARY KEY(host, chat))""")
            # small key/value bag for UI preferences that should follow the account, not the browser
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS prefs (
                       key TEXT PRIMARY KEY,
                       value TEXT NOT NULL DEFAULT ''
                   )"""
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS pane_numbers (
                       pane_id TEXT PRIMARY KEY,
                       number INTEGER NOT NULL UNIQUE,
                       assigned_at REAL NOT NULL
                   )"""
            )
            self._conn.commit()

    def remember_bot_title(self, host, chat, title, *, automatic=False):
        """A pane number can change or be reused. Only the host and Bot/Chat token identify a chat."""
        if not chat or (automatic and not title):
            return
        field = "topic" if automatic else "name"
        with self._lock, self._conn:
            self._conn.execute(f"""INSERT INTO bot_chat_titles(host,chat,{field}) VALUES(?,?,?)
                ON CONFLICT(host,chat) DO UPDATE SET {field}=excluded.{field}
                WHERE {field}!=excluded.{field}""", (host, chat, title))

    def apply_bot_titles(self, host, panes):
        chats = [p for p in panes if p.get("bot_chat")]
        if not chats:
            return
        with self._lock:
            saved = {r["chat"]: r for r in self._conn.execute(
                "SELECT chat,name,topic FROM bot_chat_titles WHERE host=?", (host,))}
            for pane in chats:
                chat = pane["bot_chat"]
                row = saved.get(chat)
                if pane.get("custom_name"):
                    if row is None or pane["custom_name"] != row["name"]:
                        self.remember_bot_title(host, chat, pane["custom_name"])
                elif row and row["name"]:
                    pane["custom_name"] = row["name"]
                if row and row["topic"]:
                    pane["bot_topic"] = row["topic"]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------- prefs
    # ---------------------------------------------------------------- pane numbers
    def pane_numbers(self) -> dict[str, int]:
        """pane_id → 编号；没有分过号的 pane 不在里面。"""
        with self._lock:
            rows = self._conn.execute("SELECT pane_id, number FROM pane_numbers").fetchall()
        return {row["pane_id"]: int(row["number"]) for row in rows}

    def existing_number(self, pane_id: str) -> int | None:
        with self._lock:
            row = self._conn.execute("SELECT number FROM pane_numbers WHERE pane_id=?", (pane_id,)).fetchone()
        return int(row["number"]) if row else None

    def number_for(self, pane_id: str) -> int:
        """给这个 pane 一个编号，第一次见到时分配；同一 pane 永远同一个号。"""
        pane_id = (pane_id or "").strip()
        if not pane_id:
            raise ValueError("pane id is required")
        with self._lock:
            row = self._conn.execute(
                "SELECT number FROM pane_numbers WHERE pane_id = ?", (pane_id,)
            ).fetchone()
            if row:
                return int(row["number"])
            row = self._conn.execute("SELECT MAX(number) AS top FROM pane_numbers").fetchone()
            number = int(row["top"] or 0) + 1
            self._conn.execute(
                "INSERT INTO pane_numbers (pane_id, number, assigned_at) VALUES (?, ?, ?)",
                (pane_id, number, _now()),
            )
            self._conn.commit()
            # 老数据库不会无限长：超过上限就丢掉最久没被看到的编号（号码仍然不回收）
            self._conn.execute(
                "DELETE FROM pane_numbers WHERE pane_id NOT IN "
                "(SELECT pane_id FROM pane_numbers ORDER BY assigned_at DESC LIMIT ?)",
                (MAX_PANE_NUMBERS,),
            )
            self._conn.commit()
            return number

    def pane_for_number(self, number: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT pane_id FROM pane_numbers WHERE number = ?", (int(number),)
            ).fetchone()
        return row["pane_id"] if row else None

    def ensure_numbers(self, pane_ids) -> dict[str, int]:
        """一次给一批 pane 分号（侧栏每次刷新都会调，已分过的直接返回）。

        只按主键查这一批：编号表攒到上限 5000 行后，全表扫一遍再建 dict
        是 /api/hosts 热路径上最贵的一步，而它每请求被调四次（pane 编号
        加三个 chat provider 各一次）。"""
        wanted = list(dict.fromkeys(
            str(pane).strip() for pane in pane_ids if str(pane or "").strip()))
        if not wanted:
            return {}
        with self._lock:
            existing = {}
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                marks = ",".join("?" * len(chunk))
                existing.update(
                    (row["pane_id"], int(row["number"]))
                    for row in self._conn.execute(
                        f"SELECT pane_id, number FROM pane_numbers"
                        f" WHERE pane_id IN ({marks})", chunk))
            for pane in wanted:
                if pane not in existing:
                    existing[pane] = self.number_for(pane)
        return {pane: existing[pane] for pane in wanted}

    def pane_projects(self):
        with self._lock:
            return dict(self._conn.execute("SELECT pane, project FROM pane_projects"))

    def project_snapshot(self):
        # The original table retains the primary membership for older clients.
        with self._lock:
            rows = self._conn.execute("""
                SELECT p.name, m.pane, m.is_primary FROM projects p LEFT JOIN (
                    SELECT pane, project, 1 AS is_primary FROM pane_projects
                    UNION ALL SELECT pane, project, 0 FROM pane_project_links
                ) m ON m.project=p.name ORDER BY p.name
            """).fetchall()
        memberships, primary, names = {}, {}, {}
        for name, pane, is_primary in rows:
            names[name] = None
            if pane is not None:
                memberships.setdefault(pane, []).append(name)
                if is_primary:
                    primary[pane] = name
        return {"names": list(names), "memberships": memberships, "projects": primary}

    def create_project(self, name):
        with self._lock, self._conn:
            cursor = self._conn.execute("INSERT OR IGNORE INTO projects VALUES (?)", (name,))
            return {"project": name, "created": bool(cursor.rowcount)}

    def update_memberships(self, pane, add=(), remove=(), *, legacy=None):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute("SELECT project FROM pane_projects WHERE pane=?", (pane,)).fetchone()
            primary = row[0] if row else None
            members = {r[0] for r in self._conn.execute("SELECT project FROM pane_project_links WHERE pane=?", (pane,))}
            if primary:
                members.add(primary)
            if legacy is not None:
                members.discard(primary)
                primary = legacy
                if primary:
                    self._conn.execute("INSERT OR IGNORE INTO projects VALUES (?)", (primary,))
                    members.add(primary)
            else:
                for name in add:
                    if not self._conn.execute("SELECT 1 FROM projects WHERE name=?", (name,)).fetchone():
                        raise KeyError(name)
                members.update(add)
                members.difference_update(remove)
            if primary not in members:
                primary = min(members, default=None)
            self._conn.execute("DELETE FROM pane_project_links WHERE pane=?", (pane,))
            if primary:
                self._conn.execute("INSERT INTO pane_projects VALUES (?, ?) ON CONFLICT(pane) "
                                   "DO UPDATE SET project=excluded.project", (pane, primary))
                self._conn.executemany("INSERT INTO pane_project_links VALUES (?, ?)",
                                       ((pane, name) for name in members if name != primary))
            else:
                self._conn.execute("DELETE FROM pane_projects WHERE pane=?", (pane,))
            return {"pane": pane, "projects": sorted(members)}

    def assign_project(self, pane, project):
        self.update_memberships(pane, legacy=project)

    def rename_project(self, old, new):
        """Rename in place: the projects row, every primary
        membership and every extra link move together, so no
        empty shell of the old name survives (the migration the
        iOS client used to do pane by pane). KeyError when the
        old name is unknown, ValueError when the new name is
        already taken; renaming to itself is a no-op."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not self._conn.execute(
                    "SELECT 1 FROM projects WHERE name=?", (old,)).fetchone():
                raise KeyError(old)
            if new == old:
                return {"project": new, "renamed": False}
            if self._conn.execute(
                    "SELECT 1 FROM projects WHERE name=?", (new,)).fetchone():
                raise ValueError(f"项目已存在：{new}")
            self._conn.execute(
                "UPDATE projects SET name=? WHERE name=?", (new, old))
            self._conn.execute(
                "UPDATE pane_projects SET project=? WHERE project=?",
                (new, old))
            self._conn.execute(
                "UPDATE pane_project_links SET project=? WHERE project=?",
                (new, old))
            self._conn.execute("UPDATE card_dismissals SET project=? WHERE project=?", (new, old))
            return {"project": new, "renamed": True}

    def delete_project(self, name):
        """Delete the project itself plus its memberships; the
        member panes are untouched. A pane whose primary this
        was promotes its smallest remaining membership (the
        update_memberships rule) instead of losing its primary
        while links survive. KeyError when unknown."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not self._conn.execute(
                    "SELECT 1 FROM projects WHERE name=?", (name,)).fetchone():
                raise KeyError(name)
            members = {row[0] for row in self._conn.execute(
                "SELECT pane FROM pane_projects WHERE project=? "
                "UNION SELECT pane FROM pane_project_links WHERE project=?",
                (name, name))}
            primaries = [row[0] for row in self._conn.execute(
                "SELECT pane FROM pane_projects WHERE project=?", (name,))]
            self._conn.execute(
                "DELETE FROM pane_project_links WHERE project=?", (name,))
            self._conn.execute(
                "DELETE FROM projects WHERE name=?", (name,))
            self._conn.execute("DELETE FROM card_dismissals WHERE project=?", (name,))
            for pane in primaries:
                remaining = [row[0] for row in self._conn.execute(
                    "SELECT project FROM pane_project_links WHERE pane=?",
                    (pane,))]
                if remaining:
                    primary = min(remaining)
                    self._conn.execute(
                        "UPDATE pane_projects SET project=? WHERE pane=?",
                        (primary, pane))
                    self._conn.execute(
                        "DELETE FROM pane_project_links "
                        "WHERE pane=? AND project=?", (pane, primary))
                else:
                    self._conn.execute(
                        "DELETE FROM pane_projects WHERE pane=?", (pane,))
            return {"project": name, "deleted": True,
                    "members_removed": len(members)}

    def workspace_tabs(self, seed=(), changes=()):
        """Persist account tabs in visual order, with independent least-recently-used eviction."""
        with self._lock, self._conn:
            if seed or changes:
                self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute("SELECT state FROM workspace_tabs WHERE slot=1").fetchone()
            state = json.loads(row[0]) if row else {"tabs":list(dict.fromkeys(seed))[-10:], "recent":[], "seen":[]}
            tabs, recent, seen = state["tabs"], state["recent"], state["seen"]
            if not row:
                recent.extend(tabs)
            dirty = not row and bool(seed)
            for change in changes:
                if change["key"] in seen:
                    continue
                if "visit" in change:
                    pane = change["visit"]
                    if pane not in tabs:
                        tabs.append(pane)
                    if pane in recent:
                        recent.remove(pane)
                    recent.append(pane)
                    if len(tabs) > 10:
                        tabs.remove(recent.pop(0))
                else:
                    removed = set(change["remove"])
                    tabs[:] = [pane for pane in tabs if pane not in removed]
                    recent[:] = [pane for pane in recent if pane not in removed]
                seen.append(change["key"])
                del seen[:-128]
                dirty = True
            if dirty:
                self._conn.execute("INSERT OR REPLACE INTO workspace_tabs VALUES (1,?)", (json.dumps(state),))
            return {"tabs":tabs,"recent":recent}

    def get_prefs(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM prefs").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def set_pref(self, key: str, value: str) -> dict[str, str]:
        key = (key or "").strip()[:64]
        if not key:
            raise ValueError("pref key is required")
        with self._lock:
            self._conn.execute(
                "INSERT INTO prefs (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, (value or "").strip()[:200]),
            )
            self._conn.commit()
        return self.get_prefs()

    # ---------------------------------------------------------------- favorites
    def add_favorite(self, pane_id: str, note: str = "", title: str = "") -> dict:
        """Star a pane. One pane has one name, so a pin's label is adopted here.

        * explicit ``title`` wins and is mirrored onto the pin;
        * empty ``title`` inherits the pin's label (a pane already named in the
          sidebar must not come back unnamed on the board);
        * neither exists → stays empty and the card shows the generated default.
        """
        pane_id = pane_id.strip()
        if not pane_id:
            raise ValueError("pane_id is required")
        clean = (title or "").strip()[:MAX_TITLE]
        with self._lock:
            if not clean:
                pin = self._conn.execute("SELECT label FROM pins WHERE pane_id = ?", (pane_id,)).fetchone()
                clean = (pin["label"] if pin else "") or ""
            self._conn.execute(
                """INSERT INTO favorites (pane_id, note, title, created_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(pane_id) DO UPDATE SET note = excluded.note,
                       title = CASE WHEN excluded.title = '' THEN favorites.title ELSE excluded.title END""",
                (pane_id, note[:2000], clean, _now()),
            )
            if clean:
                self._conn.execute(
                    "UPDATE pins SET label = ? WHERE pane_id = ? AND label != ?", (clean, pane_id, clean)
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM favorites WHERE pane_id = ?", (pane_id,)).fetchone()
        return dict(row)

    def set_favorite_title(self, pane_id: str, title: str) -> dict:
        """Rename a card. An empty title falls back to the generated default.

        A pane has exactly one name: if it is also pinned, the pin's label follows,
        so the sidebar and the board never disagree.
        """
        pane_id = pane_id.strip()
        clean = (title or "").strip()[:MAX_TITLE]
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE favorites SET title = ? WHERE pane_id = ?", (clean, pane_id)
            )
            self._conn.execute("UPDATE pins SET label = ? WHERE pane_id = ?", (clean, pane_id))
            self._conn.commit()
            if not cursor.rowcount:
                raise KeyError(pane_id)
            row = self._conn.execute("SELECT * FROM favorites WHERE pane_id = ?", (pane_id,)).fetchone()
        return dict(row)

    def remove_favorite(self, pane_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM favorites WHERE pane_id = ?", (pane_id.strip(),))
            self._conn.commit()
            return cursor.rowcount > 0

    def favorites(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM favorites ORDER BY created_at DESC").fetchall()
        return [dict(row) for row in rows]

    def is_favorite(self, pane_id: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM favorites WHERE pane_id = ?", (pane_id.strip(),)).fetchone()
        return row is not None

    # ---------------------------------------------------------------- recent visits
    def touch_recent(self, pane_id: str) -> None:
        """Record that a pane was opened; keeps a bounded, newest-first list."""
        pane_id = (pane_id or "").strip()
        if not pane_id:
            raise ValueError("pane_id is required")
        with self._lock:
            self._conn.execute(
                """INSERT INTO recent (pane_id, visited_at) VALUES (?, ?)
                   ON CONFLICT(pane_id) DO UPDATE SET visited_at = excluded.visited_at""",
                (pane_id, _now()),
            )
            self._conn.execute(
                "DELETE FROM recent WHERE pane_id NOT IN"
                " (SELECT pane_id FROM recent ORDER BY visited_at DESC LIMIT ?)",
                (MAX_RECENT,),
            )
            self._conn.commit()

    def last_visit(self, pane_id: str) -> float:
        with self._lock:
            row = self._conn.execute("SELECT visited_at FROM recent WHERE pane_id=?", (pane_id,)).fetchone()
        return float(row[0]) if row else 0.0

    def recent(self, limit: int = 4) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recent ORDER BY visited_at DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------- pins
    def pin(self, pane_id: str, label: str = "") -> dict:
        """Nail a pane to the top of 最近. Pinning twice just refreshes the label.

        The pin and the board card are two lists but **one name**: an explicit
        ``label`` is mirrored onto the card, and an empty ``label`` inherits the
        card's title (otherwise #6 shows up as `claude · 0: main · oracle` while the
        board already calls it something else).
        """
        pane_id = (pane_id or "").strip()
        if not pane_id:
            raise ValueError("pane_id is required")
        now = _now()
        clean = (label or "").strip()[:MAX_TITLE]
        with self._lock:
            if not clean:
                card = self._conn.execute("SELECT title FROM favorites WHERE pane_id = ?", (pane_id,)).fetchone()
                clean = (card["title"] if card else "") or ""
            self._conn.execute(
                """INSERT INTO pins (pane_id, label, created_at) VALUES (?, ?, ?)
                   ON CONFLICT(pane_id) DO UPDATE SET
                       label = CASE WHEN excluded.label = '' THEN pins.label ELSE excluded.label END""",
                (pane_id, clean, now),
            )
            if clean:
                self._conn.execute(
                    "UPDATE favorites SET title = ? WHERE pane_id = ? AND title != ?", (clean, pane_id, clean)
                )
            self._conn.execute(
                "DELETE FROM pins WHERE pane_id NOT IN"
                " (SELECT pane_id FROM pins ORDER BY created_at DESC LIMIT ?)",
                (MAX_PINS,),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM pins WHERE pane_id = ?", (pane_id,)).fetchone()
        return dict(row)

    def rename_pin(self, pane_id: str, label: str) -> dict:
        """Give a pinned pane its own name; an empty label goes back to the default.

        If the same pane also sits on the board, the card's title is updated in the
        same transaction -- the user asked for one name, not two.
        """
        pane_id = (pane_id or "").strip()
        if not pane_id:
            raise ValueError("pane_id is required")
        clean = (label or "").strip()[:MAX_TITLE]
        with self._lock:
            cursor = self._conn.execute("UPDATE pins SET label = ? WHERE pane_id = ?", (clean, pane_id))
            if not cursor.rowcount:
                raise KeyError(pane_id)
            self._conn.execute("UPDATE favorites SET title = ? WHERE pane_id = ?", (clean, pane_id))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM pins WHERE pane_id = ?", (pane_id,)).fetchone()
        return dict(row)

    def unpin(self, pane_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM pins WHERE pane_id = ?", ((pane_id or "").strip(),))
            self._conn.commit()
            return cursor.rowcount > 0

    def sync_names(self) -> int:
        """Make the pin label and the board title one name (idempotent).

        The two lists stay separate -- pinning does not star and starring does not
        pin -- but a pane has exactly one name. Rows written before the rename
        sync existed can disagree; this fills blanks from the other side and, when
        both sides have a *different* name, keeps the pin's label (the sidebar is
        where names get edited). Returns how many rows changed.
        """
        with self._lock:
            filled_pins = self._conn.execute(
                """UPDATE pins SET label = (SELECT title FROM favorites f WHERE f.pane_id = pins.pane_id)
                   WHERE label = '' AND EXISTS (SELECT 1 FROM favorites f
                                                WHERE f.pane_id = pins.pane_id AND f.title != '')"""
            ).rowcount
            filled_cards = self._conn.execute(
                """UPDATE favorites SET title = (SELECT label FROM pins p WHERE p.pane_id = favorites.pane_id)
                   WHERE title = '' AND EXISTS (SELECT 1 FROM pins p
                                                WHERE p.pane_id = favorites.pane_id AND p.label != '')"""
            ).rowcount
            overwritten = self._conn.execute(
                """UPDATE favorites SET title = (SELECT label FROM pins p WHERE p.pane_id = favorites.pane_id)
                   WHERE EXISTS (SELECT 1 FROM pins p WHERE p.pane_id = favorites.pane_id
                                 AND p.label != '' AND p.label != favorites.title)"""
            ).rowcount
            self._conn.commit()
        return filled_pins + filled_cards + overwritten

    def pins(self) -> list[dict]:
        """Newest pin first: the thing you just nailed to the top is the thing you want to see."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM pins ORDER BY created_at DESC, pane_id ASC").fetchall()
        return [dict(row) for row in rows]

    def is_pinned(self, pane_id: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM pins WHERE pane_id = ?", ((pane_id or "").strip(),)).fetchone()
        return row is not None

    def forget_recent(self, pane_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM recent WHERE pane_id = ?", ((pane_id or "").strip(),))
            self._conn.commit()
            return cursor.rowcount > 0

    # ---------------------------------------------------------------- cards
    def add_card(self, title: str, body: str = "", pane_id: str = "", kind: str = "note") -> dict:
        title = (title or "").strip()[:MAX_TITLE]
        if not title:
            raise ValueError("title is required")
        kind = kind if kind in CARD_KINDS else "note"
        now = _now()
        card = {
            "id": uuid.uuid4().hex[:12],
            "title": title,
            "body": (body or "")[:MAX_BODY],
            "pane_id": (pane_id or "").strip(),
            "kind": kind,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._conn.execute(
                "INSERT INTO cards (id, title, body, pane_id, kind, created_at, updated_at)"
                " VALUES (:id, :title, :body, :pane_id, :kind, :created_at, :updated_at)",
                card,
            )
            # keep the board bounded: drop the oldest beyond MAX_CARDS
            self._conn.execute(
                "DELETE FROM cards WHERE id NOT IN (SELECT id FROM cards ORDER BY created_at DESC LIMIT ?)",
                (MAX_CARDS,),
            )
            self._conn.commit()
        return card

    def card(self, card_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        return dict(row) if row else None

    def cards(self, limit: int = 60) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cards ORDER BY created_at DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_card(self, card_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def card_dismissals(self):
        with self._lock:
            return {tuple(row) for row in self._conn.execute("SELECT card_id,project FROM card_dismissals")}

    def clear_cards(self, ids, project="", resolve=None):
        """Delete only the snapshot the user saw, preserving concurrent publications."""
        if not ids or len(ids) > MAX_CARDS:
            raise ValueError("Invalid card selection")
        marks = ",".join("?" for _ in ids)
        with self._lock:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                rows = self._conn.execute(
                    f"SELECT * FROM cards WHERE id IN ({marks}) ORDER BY created_at DESC", ids).fetchall()
                # A shared publication remains in the other projects. Only its last
                # visible group removes the underlying card. Recheck membership here.
                selected = set(ids)
                prior = {(key, name) for key, name in self.card_dismissals() if key in selected}
                hidden = []
                if project:
                    memberships = self.project_snapshot()["memberships"]
                    drop = []
                    for row in rows:
                        key = row["id"]
                        pane = resolve(row["pane_id"]) if resolve else row["pane_id"]
                        visible = [name for name in memberships.get(pane, ())
                                   if (key, name) not in prior]
                        if project not in visible:
                            continue
                        if len(visible) > 1:
                            hidden.append((key, project))
                        else:
                            drop.append(row)
                    rows = drop
                    self._conn.executemany("INSERT INTO card_dismissals VALUES(?,?)", hidden)
                self._conn.executemany("DELETE FROM cards WHERE id=?", [(row["id"],) for row in rows])
            if not rows and not hidden:
                return {"removed": 0}
            token = uuid.uuid4().hex
            self._undo = (token, time.monotonic()+20, rows, hidden, prior)
            return {"removed": len(rows)+len(hidden), "undo": token}

    def forget_clear(self, token):
        with self._lock:
            if self._undo and self._undo[0] == token:
                self._undo = None

    def undo_clear(self, token):
        with self._lock:
            if not self._undo or self._undo[0] != token or self._undo[1] < time.monotonic():
                raise ValueError("已无法撤销，请刷新动态")
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                available = MAX_CARDS - self._conn.execute("SELECT count(*) FROM cards").fetchone()[0]
                rows = self._undo[2][:max(available, 0)]
                self._conn.executemany("""INSERT INTO cards(id,title,body,pane_id,kind,created_at,updated_at)
                    VALUES (:id,:title,:body,:pane_id,:kind,:created_at,:updated_at)""", rows)
                for key, name in self._undo[4]:
                    if any(row["id"] == key for row in rows):
                        self._conn.execute("""INSERT OR IGNORE INTO card_dismissals
                            SELECT ?,name FROM projects WHERE name=?""", (key,name))
                shown = self._conn.executemany(
                    "DELETE FROM card_dismissals WHERE card_id=? AND project=?", self._undo[3]).rowcount
            self._undo = None
            return {"restored": len(rows)+shown}
