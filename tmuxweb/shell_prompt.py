"""Small, cursor-bound line prompts. No navigation, probes or automatic answers."""
import hashlib
import re
import unicodedata

from terminal_selection import _row_pattern

_JOB = re.compile(r"(?:ba|da|a|b|k|z|(?:bsd-)?c|tc|fi)?sh|python[23]?(?:\.\d+)?|node|apt(?:-get)?|git|pip3?")
_SECRET = re.compile(r"pass(?:word|phrase|code|wd)|secret|token|authenticat|verification|credential|private key|api[ _-]?key|\b(?:pin|otp|2fa|mfa)\b|密码|密碼|口令|密钥|金鑰|密鑰|验证码|驗證碼|动态码|動態碼", re.I)
_TEXT = re.compile(r"(?:(?:enter|input|type|please enter) (?:your |a )?(?:name|user ?name|project(?: name)?|filename|path|directory|value|number|choice|answer|color|colour|branch|port)|name|project name|value|choice|answer|(?:请|請)?(?:输入|輸入)(?:姓名|名称|名稱|项目名|專案名|路径|路徑|数字|數字|选项|選項|颜色|顏色|内容|內容|值))[：:]", re.I)
_HEADER = re.compile(r"TW-CURSOR (\d{1,5}) (\d{1,5}) (\d{1,5}) 1 0 0 ([\w./-]{1,200})(?: (%\d+) (\d+) (\d+))?")


def screen(raw, strip_ansi):
    header, sep, content = raw.partition("\n")
    if not sep or not header.startswith("TW-CURSOR "):
        return raw, None
    match = _HEADER.fullmatch(header)
    if not match:
        return content, None
    x, y, height = map(int, match.groups()[:3])
    if y >= height:
        return content, None
    command = match[4].split("/")[-1]
    cursor = {"x": x, "below": height-y-1, "command": command}
    if not match[5] or not _JOB.fullmatch(command.lstrip("-")):
        return content, cursor
    # -J joins wrapped rows above the prompt. Only count blank rows below.
    rows = content[-16384:].removesuffix("\n").rsplit("\n", cursor["below"]+4)
    if len(rows) <= cursor["below"]:
        return content, cursor
    idx = len(rows)-1-cursor["below"]
    if any(strip_ansi.sub("", row).strip() for row in rows[idx+1:]):
        return content, cursor
    line = strip_ansi.sub("", rows[idx]).rstrip()
    if not line or len(line)>160 or not line.isprintable() or line!=line.lstrip():
        return content, cursor
    width = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line)
    if not width <= x <= width+3:
        return content, cursor
    if _SECRET.search(line):
        cursor["sensitive"] = True if line.endswith((":", "：")) else False
        return content, cursor
    if re.fullmatch(r"[\w\u4e00-\u9fff][\w /.,?!？。，:：-]*?\s*(?:\[y/n\]|\(y/n\))\s*[?？:：]?", line, re.I):
        kind = "confirm"
    elif re.fullmatch(r"(?:press (?:enter|return) to (?:continue|proceed|exit)|按(?:下)?(?:回车|回車)(?:键|鍵)?(?:继续|繼續|退出))[ .…:：]*", line, re.I):
        kind = "continue"
    elif _TEXT.fullmatch(line):
        kind = "text"
    else:
        return content, cursor
    context = "\n".join(rows[max(0,idx-min(3,y)):idx+1])
    fingerprint = hashlib.sha256((header+"\n"+context).encode()).hexdigest()
    cursor["question"] = {"kind": kind, "label": line, "id": fingerprint}
    return content, cursor


def answer_args(pane_id, raw, strip_ansi, observed, answer):
    """Re-read before writing. tmux checks the target again in its command queue."""
    _, cursor = screen(raw, strip_ansi)
    question = (cursor or {}).get("question")
    if not question or question["id"] != observed:
        return None
    meta = _HEADER.fullmatch(raw.partition("\n")[0])
    if meta[5] != pane_id:
        return None
    kind = question["kind"]
    if kind == "text":
        if not answer.strip() or not re.fullmatch(r"[\w .@+/-]{1,128}", answer):
            raise ValueError("请只输入一行普通文字、数字或路径")
    elif answer not in (("y","n") if kind == "confirm" else ("",)):
        raise ValueError("请按当前提示作答")
    x,y,height,job,pane,pid,server = meta.groups()
    fields = dict(cursor_x=x, cursor_y=y, pane_height=height, pane_current_command=job,
                  pane_id=pane, pane_pid=pid, pid=server, cursor_flag=1, alternate_on=0, pane_in_mode=0)
    guard = f"#{{==:#{{C/r:{_row_pattern(question['label'])}}},{int(y)+1}}}"
    checks = [f"#{{==:#{{{k}}},{v}}}" for k,v in fields.items()]
    checks += ["#{!=:#{synchronize-panes},1}", "#{!=:#{pane_synchronized},1}", "#{!=:#{pane_input_off},1}"]
    for check in checks:
        guard = f"#{{&&:{check},{guard}}}"
    # Never interpolate user text into a tmux command or shell expression.
    keys = (answer+"\r").encode().hex(" ")
    return ("if-shell", "-F", "-t", pane, guard, f"send-keys -t {pane} -H {keys}", "display-message -p refused")
