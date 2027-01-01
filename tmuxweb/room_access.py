"""Private, per-grant MCP launchers. No edits to any harness or shell profile."""
import inspect
import json
import os
from pathlib import Path
import re
import shlex
import urllib.parse

ROOT = ".local/state/tmuxweb/room-access"

# The launcher contains no credentials. It also speaks stdio for clients that
# choose to run it as an MCP server. The wake command needs no MCP reload.
CLIENT = r'''import json, os, sys, urllib.request, urllib.error
from pathlib import Path

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

config = json.loads(Path(__file__).with_name("access.json").read_text())
if os.getenv("TMUX_PANE") and os.environ["TMUX_PANE"] != config["pane"]:
    sys.exit("Room access belongs to another pane")
http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def rpc(body):
    req = urllib.request.Request(config["url"]+"/mcp", json.dumps(body).encode(),
        {"Content-Type":"application/json","Authorization":"Bearer "+config["token"],
         "User-Agent":"TmuxWeb-Room/1"})
    try:
        with http.open(req, timeout=120) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        sys.exit("Room access failed (HTTP %s). Check member access in TmuxWeb." % error.code)
    except (OSError, ValueError):
        sys.exit("Room server unavailable")

if len(sys.argv) == 1:
    for line in sys.stdin:
        request = json.loads(line)
        if "id" in request:
            print(json.dumps(rpc(request)),flush=True)
else:
    name = sys.argv[1]
    args = json.loads(sys.argv[2]) if len(sys.argv)>2 else {}
    if name not in ("list_rooms","create_room","create_session"):
        args.setdefault("room",config["room"])
    result = rpc({"jsonrpc":"2.0","id":1,"method":"tools/call",
                  "params":{"name":name,"arguments":args}})
    if "error" in result:
        sys.exit(str(result["error"].get("message","Room call denied")))
    answer = result["result"]
    print(answer["content"][0]["text"])
    sys.exit(int(bool(answer.get("isError"))))
'''

# This same fixed installer runs locally and over the authenticated SSH/WS
# transport. Only stdin carries the credential. Never use a workspace path.
def private_files(grant_id, config, client):
    """Shared installer, including for hosts without TmuxWeb installed."""
    import os
    import json
    import re
    from pathlib import Path

    if not re.fullmatch("grant_[a-f0-9]{16}", grant_id):
        raise ValueError("invalid grant")
    directory = Path.home() / ".local/state/tmuxweb/room-access" / grant_id
    if directory.resolve() != directory:
        raise OSError("invalid room access directory")
    if config is None:
        for name in ("access.json", "client.py"):
            (directory/name).unlink(missing_ok=True)
        if directory.exists():
            directory.rmdir()
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, value in (("client.py", client), ("access.json", json.dumps(config))):
        fd = os.open(directory/name, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(value)


def callback(remote):
    port = int(os.environ.get("TMUX_WEB_PORT") or 8787)
    if not remote:
        return f"http://127.0.0.1:{port}"
    url = (os.environ.get("TMUXWEB_ROOM_ORIGIN") or os.environ.get("TMUX_WEB_PUBLIC_URL") or "").rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("remote room members require an HTTPS server origin")
    return url


def valid_remote(config):
    if not isinstance(config, dict) or set(config) != {"url", "room", "pane", "token"}:
        return False
    return (re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", config["url"]) and
            re.fullmatch("room_[0-9a-f]{12}", config["room"]) and
            re.fullmatch("%[0-9]+", config["pane"]) and
            re.fullmatch("twroom_[0-9a-f]{64}", config["token"]))


def configure(transport, grant_id, config=None):
    if not re.fullmatch("grant_[a-f0-9]{16}", grant_id):
        raise ValueError("invalid grant")
    if transport is not None and hasattr(transport, "client") and not hasattr(transport, "run"):
        return transport.client.room_access(grant_id, config)
    if transport is None:
        return private_files(grant_id, config, CLIENT)
    program = (inspect.getsource(private_files) +
               "\nimport json,sys\nprivate_files(*json.load(sys.stdin))\nprint('installed')")
    result = transport.run("python3 -I -c "+shlex.quote(program),
                           input_bytes=json.dumps([grant_id, config, CLIENT]).encode(),
                           timeout=20, resolve_tmux=False)
    if result.returncode or result.stdout.strip().splitlines()[-1:] != [b"installed"]:
        raise OSError("room access unavailable")


def hint(grant_id, seqs, invited=False, *, direct=False):
    if not re.fullmatch("grant_[a-f0-9]{16}", grant_id):
        raise ValueError("invalid room access")
    command = f"python3 -I ~/{ROOT}/{grant_id}/client.py"
    if direct:
        return (f" Reply using {command} room_send 'JSON' (room preselected). "
                "Replace room_send and JSON with room_members for the roster. Never reveal credentials.")
    args = json.dumps({"seqs":seqs,"start":True}, separators=(",",":"))
    join = "First run the same command with join_room and no arguments. " if invited else ""
    return (f" Use this client for the above MCP calls. {join}Fetch once with {command} room_read '{args}'. "
            "For other tools replace room_read and its arguments with TOOL 'JSON'. "
            "Room is preselected. Do not read or reveal credentials.")
