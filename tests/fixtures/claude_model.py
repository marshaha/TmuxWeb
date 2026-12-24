"""Loopback Claude Messages fixture shared by structured and ordinary TUI tests."""
import json
from http.server import BaseHTTPRequestHandler


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.split("?")[0] != "/v1/messages":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"input_tokens":8}')
            return
        if hasattr(self.server, "received_messages"):
            self.server.received_messages.extend(request.get("messages", []))
        answered = [part for m in request.get("messages", []) if isinstance(m["content"], list)
                    for part in m["content"] if part.get("tool_use_id") == "toolu_fixture"]
        self.server.tool_results.extend(answered)
        question = self.server.question
        block = ({"type":"text","text":"fixture complete"} if answered else
                 {"type":"tool_use","name":getattr(self.server, "tool_name", "AskUserQuestion"),"id":"toolu_fixture","input":question})
        reason = "end_turn" if answered else "tool_use"
        message = {"id":"msg_fixture","type":"message","role":"assistant","model":request.get("model"),
                   "content":[block],"stop_reason":reason,"stop_sequence":None,
                   "usage":{"input_tokens":8,"output_tokens":8}}
        self.send_response(200)
        if not request.get("stream"):
            self.send_header("Content-Type","application/json")
            self.end_headers()
            self.wfile.write(json.dumps(message).encode())
            return
        self.send_header("Content-Type","text/event-stream")
        self.end_headers()
        def event(name, **kw):
            body = json.dumps(dict(type=name, **kw))
            self.wfile.write(f"event: {name}\ndata: {body}\n\n".encode())
        event("message_start", message=dict(message,content=[],stop_reason=None))
        event("content_block_start", index=0, content_block=dict(block, **({"input":{}} if not answered else {"text":""})))
        delta = ({"type":"text_delta","text":"fixture complete"} if answered else
                 {"type":"input_json_delta","partial_json":json.dumps(question)})
        event("content_block_delta",index=0,delta=delta)
        event("content_block_stop",index=0)
        event("message_delta",delta={"stop_reason":reason,"stop_sequence":None}, usage={"output_tokens":8})
        event("message_stop")
