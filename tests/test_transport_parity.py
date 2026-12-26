"""Transport signature parity: send_input passes source/client_id to every
transport; a transport missing them 500s only on that host type (0.148.0
remote-pane regression). AST-check every pane transport's send() signature.
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRANSPORTS = [
    ("tmux_web.py", "TmuxBackend"),
    ("remote_hosts.py", "SSHRunner"),
    ("federation.py", "FedTransport"),
]


def send_params(filename, class_name):
    tree = ast.parse((ROOT / filename).read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "send":
                    args = item.args
                    names = {a.arg for a in args.args + args.kwonlyargs}
                    return names, args.kwarg is not None
    raise AssertionError(f"{class_name}.send not found in {filename}")


class TransportParityTests(unittest.TestCase):
    def test_all_pane_transports_accept_source_and_client_id(self):
        for filename, class_name in TRANSPORTS:
            names, has_kwargs = send_params(filename, class_name)
            for kw in ("source", "client_id"):
                self.assertTrue(
                    kw in names or has_kwargs,
                    f"{class_name}.send must accept {kw}= (send_input passes it)",
                )


if __name__ == "__main__":
    unittest.main()
