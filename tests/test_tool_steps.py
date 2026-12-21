"""Native tool events are metadata. They never count as messages or expose tool payloads."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import remote_hosts
import transcript_reader as tr


def parse(provider, events, limit=500):
    return tr.parse_remote_payload(provider, "jsonl", "\n".join(map(json.dumps, events)), limit, "test")


def call(key, name):
    return dict(id=key, type="function", function=dict(name=name, arguments='{"token":"PRIVATE"}'))


class ToolStepTests(unittest.TestCase):
    def check(self, data, steps):
        self.assertEqual([(x["name"], x["status"]) for x in data["tool_steps"]["items"]], steps)
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.assertEqual(data["tool_steps"]["anchor"], data["messages"][0]["id"])

    def test_claude_parallel_reverse_and_result_only_user(self):
        events = [
            dict(type="user", uuid="u1", message=dict(content="start")),
            dict(type="assistant", uuid="a1", message=dict(content=[
                dict(type="thinking", thinking="PRIVATE"),
                dict(type="tool_use", id="read", name="Read", input=dict(path="PRIVATE")),
                dict(type="tool_use", id="run", name="Bash", input=dict(command="PRIVATE"))])),
            dict(type="user", uuid="u2", message=dict(content=[
                dict(type="tool_result", tool_use_id="run", content="PRIVATE", is_error=True),
                dict(type="tool_result", tool_use_id="read", content="PRIVATE")])),
            dict(type="assistant", uuid="a2", message=dict(content="ok", stop_reason="end_turn"))]
        data = parse("claude", events, 2)
        self.check(data, [("Read", "returned"), ("Bash", "failed")])
        self.assertEqual([x["id"] for x in data["messages"]], ["u1","a2"])
        self.assertTrue(data["messages"][-1]["turn_final"])
        self.assertNotIn("tool_steps", parse("claude", events+[dict(type="user",uuid="next",message=dict(content="next"))]))

    def test_codex_tools_not_prompts_or_output(self):
        def item(kind, **kwargs):
            return dict(type="response_item",payload=dict(type=kind,**kwargs))
        events = [item("message",role="user",content="start",id="start"),
                  item("function_call",call_id="q",name="request_user_input",arguments="{}"),
                  item("function_call",call_id="a",name="exec_command",arguments="PRIVATE"),
                  item("custom_tool_call",call_id="b",name="apply_patch",input="PRIVATE"),
                  item("custom_tool_call_output",call_id="b",output="PRIVATE"),
                  item("function_call_output",call_id="a",output="Process exited with code 2\nOutput:\nPRIVATE"),
                  item("function_call",call_id="c",name="mcp__host__test",arguments="PRIVATE")]
        self.check(parse("codex", events),[("exec_command","failed"),("apply_patch","returned"),("mcp__host__test","called")])
        for i in range(40):
            events.append(item("function_call",call_id="call"+str(i),name="name"+str(i)))
        data = parse("codex", events, 1)
        self.assertEqual(len(data["messages"]),1)
        self.assertTrue(data["tool_steps"]["truncated"])
        self.assertEqual(data["tool_steps"]["items"][0]["name"],"name8")
        self.assertNotIn("tool_steps", parse("codex", events+[item("message",role="user",content="next",id="next")]))

    def test_kimi_stream_never_promotes_tool_registrations_or_thinking(self):
        def loop(kind, **kwargs):
            return dict(type="context.append_loop_event",event=dict(type=kind,**kwargs),time=1780000000000)
        events = [dict(type="context.append_message",message=dict(role="user",content="go",id="u")),
                  dict(type="tools.settled",tools=[call("x","PRIVATE")]),
                  loop("content.part",part=dict(type="think",text="PRIVATE")),
                  loop("tool.call",toolCallId="a",name="ReadFile",args=dict(path="PRIVATE")),
                  loop("tool.call",toolCallId="b",name="Shell",argsRaw="PRIVATE"),
                  loop("tool.result",toolCallId="a",result=dict(output="PRIVATE")),
                  loop("tool.result",toolCallId="b",result=dict(error="PRIVATE"))]
        self.check(parse("kimi", events),[("ReadFile","returned"),("Shell","failed")])

    def test_hermes_jsonl_hides_arguments_and_output(self):
        events = [dict(role="user",content="hello"),dict(role="assistant",tool_calls=[call("a","terminal")]),
                  dict(role="tool",tool_call_id="a",content="PRIVATE")]
        self.check(parse("hermes", events), [("terminal","returned")])

    def test_program_names_agent_count_and_out_of_order_returns(self):
        def event(stamp, kind, **kw):
            return dict(timestamp=stamp, type="response_item", payload=dict(type=kind, **kw))
        data = parse("codex", [
            event(1, "message", role="user", content="go", id="u"),
            event(2, "function_call", call_id="a", name="exec_command", arguments='{"cmd":"python3 PRIVATE"}'),
            event(3, "function_call", call_id="b", name="wait_agent", arguments='{"ids":["PRIVATE","PRIVATE"]}'),
            event(4, "function_call_output", call_id="b", output="PRIVATE"),
            event(5, "function_call_output", call_id="a", output="PRIVATE")])
        self.check(data, [("exec_command","returned"), ("wait_agent","returned")])
        a, b = data["tool_steps"]["items"]
        self.assertEqual((a["program"], a["returned_at"], b["agents"], b["returned_at"]), ("python3",5,2,4))

    def test_short_previews_are_bounded_and_sensitive_values_are_skipped(self):
        self.assertEqual(tr.step_preview("ReadFile", {"path":r"C:\Users\alice\src\report.py"}), "report.py")
        self.assertEqual(tr.step_preview("exec_command", {"cmd":"python3 /home/alice/run.py --check"}), "python3 run.py --check")
        self.assertEqual(tr.step_preview("exec", {"command":"git diff --stat"}), "git diff --stat")
        self.assertEqual(tr.step_metadata("exec", {"command":"git diff --stat"}),
                         ("exec", {"preview":"git diff --stat", "program":"git"}))
        # Codex exec is a custom tool: input is JS wrapping exec_command.
        self.assertEqual(tr.exec_input_args(
            'const r = await tools.exec_command({cmd: "git diff --stat", workdir: "/x"}); text(r.output);'),
            {"command": "git diff --stat"})
        self.assertEqual(tr.exec_input_args("await tools.exec_command({cmd:'ls -la'})"),
                         {"command": "ls -la"})
        self.assertIsNone(tr.exec_input_args("text('no command here')"))
        def event(stamp, kind, **kw):
            return dict(timestamp=stamp, type="response_item", payload=dict(type=kind, **kw))
        data = parse("codex", [
            event(1, "message", role="user", content="go", id="u"),
            event(2, "custom_tool_call", call_id="e", name="exec",
                  input='const r = await tools.exec_command({cmd: "git status --short"}); text(r.output);'),
            event(3, "custom_tool_call_output", call_id="e", output="ok")])
        step = data["tool_steps"]["items"][0]
        self.assertEqual((step["name"], step["preview"], step["program"]),
                         ("exec", "git status --short", "git"))
        self.assertEqual(tr.step_preview("Agent", {"description":"查看日志", "prompt":"PRIVATE"}), "查看日志")
        self.assertEqual(tr.step_preview("delegate_task", {"tasks":[{"goal":"核对数据"*30}]}), "核对数据"*13+"核对数…")
        for tool,args in (("Shell",{"command":"git status --token=abc"}),
                          ("Bash",{"command":"python3 -c 'print(123)'"}),
                          ("terminal",{"command":"curl -u user:pass"}),
                          ("read_file",{"path":"/home/alice/.env.local"}),
                          ("spawn_agent",{"message":"检查"*70+" 密码: unsafe"}),
                          ("spawn_agent",{"message":"http://test.invalid"}),
                          ("unknown",{"path":"hello.py"})):
            self.assertIsNone(tr.step_preview(tool,args))
        data = parse("codex",[dict(type="response_item",payload=dict(type="message",role="user",id="u",content="go")),
                  dict(type="response_item",payload=dict(type="custom_tool_call",call_id="p",name="apply_patch",
                       input="*** Begin Patch\n*** Update File: src/run.py\n+PRIVATE"))])
        self.assertEqual(data["tool_steps"]["items"][0]["preview"], "run.py")
        self.assertNotIn("PRIVATE", str(data))

    def test_hermes_grouped_tools_and_privacy(self):
        calls = [dict(name="process_manage", arguments={"action":"wait", "session_id":"PRIVATE"})]
        def wrapped(key, nested):
            return dict(id=key, function=dict(name="tool_call", arguments=json.dumps({"calls":nested})))
        data = parse("hermes", [dict(role="user",content="go"),
                               dict(role="assistant",tool_calls=[wrapped("a",calls), wrapped("b",calls*2)]),
                               dict(role="tool",tool_call_id="a",timestamp=43,content="PRIVATE")])
        self.check(data, [("process_manage","returned"),("tool_call","called")])
        a,b = data["tool_steps"]["items"]
        self.assertEqual((a["action"],a["returned_at"],b["batch"]), ("wait",43,2))
        self.assertNotIn("PRIVATE", str(tr.step_metadata("terminal", dict(command="PRIVATE echo"))))
        self.assertNotIn("PRIVATE", str(tr.step_metadata("process_manage", dict(action="PRIVATE"))))

    def test_hermes_sqlite_local_and_remote_metadata_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            db = home/".hermes/state.db"
            db.parent.mkdir()
            with sqlite3.connect(db) as con:
                con.executescript("""
                    CREATE TABLE sessions(id,cwd,model);
                    INSERT INTO sessions VALUES ('s1','/example','demo');
                    CREATE TABLE messages(id INTEGER PRIMARY KEY,role,content,tool_calls,tool_call_id,
                        tool_name,finish_reason,timestamp,session_id DEFAULT 's1',active DEFAULT 1);
                """)
                wrapper = dict(id="c",function=dict(name="tool_call", arguments=json.dumps(dict(
                    calls=[dict(name="process_manage",arguments=dict(action="poll",session_id="PRIVATE"))]))))
                terminal = dict(id="a",function=dict(name="terminal",arguments='{"command":"python3 check.py --fast","env":"PRIVATE"}'))
                con.executemany("insert into messages(role,content,tool_calls,tool_call_id,tool_name) values (?,?,?,?,?)",[
                    ("user","hello",None,None,None),
                    ("assistant","",json.dumps([terminal,call("b","read_file"),wrapper]),None,None),
                    ("tool",'{"exit_code":1,"output":"PRIVATE"}',None,"a","terminal"),
                    ("tool","PRIVATE",None,"c","process_manage"),
                    ("assistant","answer",None,None,None)])
                con.execute("UPDATE messages SET timestamp=id")
                con.row_factory = sqlite3.Row
                raw = [dict(x) for x in tr.hermes_rows(con,"s1",2)]
                self.assertNotIn("PRIVATE",json.dumps(raw))
            expected = [("terminal","failed"),("read_file","called"),("process_manage","returned")]
            self.assertIn(("process_manage", "poll"), [(x["name"],x["action"]) for x in raw])
            self.assertIn("python3", [x["program"] for x in raw])
            data = tr.read_hermes(home,"/example",2,hint="s1")
            self.assertEqual([r["text"] for r in data["messages"]],["hello","answer"])
            self.check(data, expected)
            self.assertEqual(data["tool_steps"]["items"][0]["preview"], "python3 check.py --fast")
            last = data["tool_steps"]["items"][-1]
            self.assertEqual((last["action"],last["timestamp"],last["returned_at"]),("poll",2,4))
            # Exercise shell expansion and the generated SQL used on macOS,
            # even when this test host lacks the sqlite3 command-line program.
            script = remote_hosts.REMOTE_TRANSCRIPT_SCRIPT
            part = script[script.index("  final_expr=0"):].split("  exit 0",1)[0]
            shim = home / "sqlite3"
            shim.write_text("#!" + sys.executable + "\n" + """import sqlite3, json, sys
with sqlite3.connect('file:'+sys.argv[-2]+'?mode=ro',uri=True) as db:
    db.row_factory=sqlite3.Row
    print(json.dumps([dict(x) for x in db.execute(sys.argv[-1])]))
""")
            shim.chmod(0o700)
            shell = 'sid=s1; limit=2; sqlite_bin="$HOME/sqlite3"; emit() { cat; }\n' + part
            result = subprocess.run(["sh","-c",shell],capture_output=True,check=True,env=dict(os.environ,HOME=tmp))
            self.assertNotIn(b"PRIVATE", result.stdout)
            self.assertIn(b"poll", result.stdout)
            self.assertIn(b"python3", result.stdout)
            self.check(tr.parse_hermes_rows(json.loads(result.stdout),2,"s1"),expected)
            # The sqlite CLI host uses the same filter when Python is available.
            preview = script[script.index("  # Filter the short activity hints"):script.index("  final_expr=0")]
            shell = 'sid=s1; limit=2; emit() { cat; }\n' + preview + '\nexit 1'
            result = subprocess.run(["sh","-c",shell],capture_output=True,check=True,env=dict(os.environ,HOME=tmp))
            self.assertIn(b"python3 check.py --fast", result.stdout)
            self.assertNotIn(b"PRIVATE",result.stdout)
            # Exercise the literal remote Python fallback over a private database.
            source = remote_hosts.REMOTE_TRANSCRIPT_SCRIPT.split("<<'PYTHON'\n")[-1].split("\nPYTHON\n")[0]
            result = subprocess.run([sys.executable,"-",str(db),"/example","s1","2","0"],input=source.encode(),
                                    capture_output=True,check=True,env=dict(os.environ,HOME=tmp))
            self.assertIn(b"python3 check.py --fast", result.stdout)
            header, payload = remote_hosts.parse_transcript_response(result.stdout)
            self.assertNotIn("PRIVATE",payload)
            self.check(tr.parse_remote_payload("hermes",header["TMUXWEB_FORMAT"],payload,2,"s1"),expected)
