"""Variant parity for pane transports: local / SSH-remote / federated.

send_input passes source/client_id to whichever transport pane_transport
returns; a transport missing them 500s only on that host type (0.148.0
remote-pane regression). The same failure shape applies to every method
callers invoke generically on ``transport`` -- a missing method or a
narrower signature is an AttributeError/TypeError only for that variant
(fed delete_file / create_session trust_agent were exactly this).

AST-only (no imports, no I/O): the contract is the signature surface.
AgentTransport subclasses SSHRunner, so it inherits the contract; its
overrides must not narrow the parent signature. The muse/dsh Couriers are
the structured-chat variant of send() and follow the same send contract.
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRANSPORTS = [
    ("local", "tmux_web.py", "TmuxBackend"),
    ("ssh", "remote_hosts.py", "SSHRunner"),
    ("fed", "federation.py", "FedTransport"),
]
COURIERS = [
    ("muse", "plugins/muse/plugin.py", "Courier"),
    ("dsh", "plugins/dsh/plugin.py", "Courier"),
]

# Methods callers invoke on a generic transport (pane_transport /
# host_transport result) without a variant guard. Every transport must
# provide all of them; variant-only helpers (cursor_frame, position_menu,
# chat_pane, run, ...) are reached behind hasattr/isinstance guards and
# are deliberately not in this list. ping is remote/fed only: the local
# backend is in-process and probe_host never pings it.
REQUIRED = [
    "answer_shell", "capture", "capture_ansi", "capture_many",
    "capture_screen", "create_session", "delete_file", "delete_path",
    "download_file", "file_size", "find_suffix", "finish_upload",
    "kill_pane", "kill_session", "list_files", "list_panes",
    "rename_path", "rename_session", "rename_window", "send", "send_key",
    "send_keys", "set_pane_name", "stream_file", "transcript",
    "upload_chunk", "upload_file", "wake_sleeping", "zip_files",
]

# Keyword options only the local backend can honour. Callers gate them on
# ``transport is tmux`` (bot creation) before passing, so remote/fed may
# omit them -- but the omission must stay this explicit list, not drift.
LOCAL_ONLY_KW = {"create_session": {"bot", "chat_title"}}


def class_node(filename, class_name):
    tree = ast.parse((ROOT / filename).read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return node
    raise AssertionError(f"{class_name} not found in {filename}")


def methods(filename, class_name):
    """name -> (positional, kwonly, defaults, has_kwargs, has_vararg)."""
    out = {}
    for item in class_node(filename, class_name).body:
        if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args = item.args
        positional = [a.arg for a in args.args]
        kwonly = [a.arg for a in args.kwonlyargs]
        defaults = {}
        for name, default in zip(positional,
                                 [None] * (len(positional) - len(args.defaults))
                                 + list(args.defaults)):
            defaults[name] = default is not None
        for name, default in zip(kwonly, args.kw_defaults):
            defaults[name] = default is not None
        out[item.name] = (positional, kwonly, defaults,
                          args.kwarg is not None, args.vararg is not None)
    return out


def accepts(sig, name):
    positional, kwonly, _defaults, has_kwargs, _vararg = sig
    return name in positional or name in kwonly or has_kwargs


class TransportParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sigs = {label: methods(path, name)
                    for label, path, name in TRANSPORTS}

    def test_every_transport_provides_required_methods(self):
        for label, sigs in self.sigs.items():
            for name in REQUIRED:
                self.assertIn(name, sigs,
                              f"{label} transport missing {name}()")

    def test_send_accepts_source_and_client_id_explicitly(self):
        # Explicit names, not **kwargs: a **_kw swallow hides typos and
        # silently drops the structured-queue dedup key (client_id).
        for label, sigs in self.sigs.items():
            positional, kwonly, defaults, _kw, _va = sigs["send"]
            self.assertEqual(positional[1:5],
                             ["pane_id", "text", "submit", "pane"],
                             f"{label}.send core positional order")
            for kw in ("source", "client_id"):
                self.assertIn(kw, positional + kwonly,
                              f"{label}.send must accept {kw}=")
                self.assertTrue(defaults[kw],
                                f"{label}.send {kw} must have a default")
        for label, path, name in COURIERS:
            positional, kwonly, defaults, _kw, _va = methods(path, name)["send"]
            self.assertEqual(positional[1:5],
                             ["sid", "text", "submit", "pane"],
                             f"{label} courier send core positional order")
            for kw in ("source", "client_id"):
                self.assertIn(kw, positional + kwonly,
                              f"{label} courier send must accept {kw}=")
                self.assertTrue(defaults[kw])

    def test_signatures_accept_local_call_shape(self):
        # Every parameter the local backend declares must be passable by
        # name to ssh/fed (except the explicit local-only list), and any
        # extra parameter a variant adds must have a default so generic
        # callers that omit it keep working.
        local = self.sigs["local"]
        for name in REQUIRED:
            l_pos, l_kw, _d, _k, _v = local[name]
            for label in ("ssh", "fed"):
                sig = self.sigs[label][name]
                for param in l_pos[1:] + l_kw:
                    if param in LOCAL_ONLY_KW.get(name, set()):
                        continue
                    self.assertTrue(
                        accepts(sig, param),
                        f"{label}.{name} must accept {param}= "
                        f"(local signature declares it)")
                positional, kwonly, defaults, _k, _v = sig
                for param in positional[1:] + kwonly:
                    if param not in l_pos and param not in l_kw:
                        self.assertTrue(
                            defaults[param],
                            f"{label}.{name} extra param {param} "
                            f"needs a default")

    def test_core_positional_order_matches(self):
        # Generic callers pass the first arguments positionally; variants
        # may append defaulted extras (ssh send tries/submit_delay) but
        # must not reorder the shared prefix.
        local = self.sigs["local"]
        for name in REQUIRED:
            l_pos = local[name][0][1:]
            for label in ("ssh", "fed"):
                pos = self.sigs[label][name][0][1:]
                shared = [p for p in pos if p in l_pos]
                self.assertEqual(
                    shared, [p for p in l_pos if p in pos],
                    f"{label}.{name} reorders shared positional params")
                n = min(2, len(l_pos))
                self.assertEqual(pos[:n], l_pos[:n],
                                 f"{label}.{name} positional prefix")

    def test_ping_accepts_timeout(self):
        # probe_host passes timeout= to remote runners; fed must accept
        # the same call shape even if it ignores the value.
        for label in ("ssh", "fed"):
            self.assertIn("ping", self.sigs[label])
            self.assertTrue(accepts(self.sigs[label]["ping"], "timeout"),
                            f"{label}.ping must accept timeout=")

    def test_agent_transport_inherits_and_does_not_narrow(self):
        node = class_node("plugins/agent/transport.py", "AgentTransport")
        bases = [b.id for b in node.bases if isinstance(b, ast.Name)]
        self.assertIn("SSHRunner", bases,
                      "AgentTransport must inherit the SSH contract")
        agent = methods("plugins/agent/transport.py", "AgentTransport")
        ssh = self.sigs["ssh"]
        for name, sig in agent.items():
            if name.startswith("_") or name not in ssh:
                continue
            s_pos, s_kw, _d, _k, _v = ssh[name]
            for param in s_pos[1:] + s_kw:
                self.assertTrue(
                    accepts(sig, param),
                    f"AgentTransport.{name} narrows SSHRunner: {param}")
            positional, kwonly, defaults, _k, _v = sig
            for param in positional[1:] + kwonly:
                if param not in s_pos and param not in s_kw:
                    self.assertTrue(
                        defaults[param],
                        f"AgentTransport.{name} extra param {param} "
                        f"needs a default")


if __name__ == "__main__":
    unittest.main()
