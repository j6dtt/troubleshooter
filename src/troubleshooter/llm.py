"""Client for any OpenAI-compatible chat server (vLLM, NIM, gateways)."""
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import anonymize
from .redact import mask, strip_control

_THINK = re.compile(r"<think>.*?(</think>|\Z)", re.S)
EARLY = 60       # log in again this long before an access token's stated end
LOGIN_WAIT = 30  # the login server gets this long to answer
_tokens = {}     # (token address, client id) -> (token, good until, seconds it lasts); 0 = the login server did not say
_login = threading.Lock()


def note(text):
    """One plain line for the day's log. The command line points this at the log file."""


class LLMError(Exception):
    """A model server problem, worded for the person at the terminal. code: the HTTP status, if any."""
    code = None


class Busy(LLMError):
    """Rate-limited or briefly failing: worth waiting and trying again."""

    def __init__(self, text, retry_after=None):
        super().__init__(text)
        self.retry_after = retry_after


class ThinkFilter:
    """Hide <think>...</think> from streamed text, even split across chunks."""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.buf, self.inside = "", False

    def feed(self, text):
        self.buf += text
        out = ""
        while self.buf:
            tag = self.CLOSE if self.inside else self.OPEN
            at = self.buf.find(tag)
            if at >= 0:
                if not self.inside:
                    out += self.buf[:at]
                self.buf, self.inside = self.buf[at + len(tag):], not self.inside
                continue
            keep = next((n for n in range(len(tag) - 1, 0, -1) if self.buf.endswith(tag[:n])), 0)
            if not self.inside:
                out += self.buf[:len(self.buf) - keep]
            self.buf = self.buf[len(self.buf) - keep:] if keep else ""
            break
        return out

    def flush(self):
        out, self.buf = ("" if self.inside else self.buf), ""
        return out


def strip_think(text):
    text = _THINK.sub("", text)
    if "</think>" in text:  # some templates open the block before the reply starts
        text = text.split("</think>")[-1]
    return text.strip()


def _ssl_context(s, url=None):
    """The llm-verify-tls setting decides whether the model server's certificate is checked (and its login's)."""
    if not (url or s.llm_url).startswith("https"):
        return None
    if not s.llm_verify_tls:
        return ssl._create_unverified_context()
    try:
        return ssl.create_default_context(cafile=s.llm_ca_file or None)
    except (OSError, ssl.SSLError) as e:
        raise LLMError(f"Cannot use the CA file {s.llm_ca_file}: {e}") from None


def _unreachable(e, s, who="model server", where=None, wait=None):
    reason = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return LLMError(f"The {who}'s certificate failed the check: {reason.verify_message}. "
                        "Set llm-ca-file to its CA, or llm-verify-tls to false.")
    if isinstance(reason, TimeoutError):
        return Busy(f"The {who} gave no reply within {wait or s.llm_timeout} seconds.")
    return LLMError(f"Cannot reach the {who} at {where or s.llm_url}: {reason}")


def _lasts(seconds):
    return f"{seconds // 60} minutes" if seconds >= 120 else f"{seconds} seconds"


def _token(s, refused=None):
    """The access token of a model server that wants a login first (llm-token-url): OAuth client credentials.

    Kept in memory only, one per process. A token that says how long it lasts is replaced a minute before
    its end; one that does not is used until the model server refuses it (refused: the token it would not take).
    """
    who, url = (s.llm_token_url, s.llm_client_id), s.llm_token_url
    with _login:  # one login at a time: the others wait for it and use its token
        token, until, _ = _tokens.get(who, ("", 0, 0))
        if token and token != refused and (not until or time.time() < until):
            return token
        if not (s.llm_client_id and s.llm_client_secret):
            raise LLMError("llm-token-url is set, but LLM_CLIENT_ID or LLM_CLIENT_SECRET is missing in .env.")
        form = {"grant_type": "client_credentials", "client_id": s.llm_client_id, "client_secret": s.llm_client_secret}
        if s.llm_token_scope:
            form["scope"] = s.llm_token_scope
        req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), headers={
            "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        wait = min(s.llm_timeout, LOGIN_WAIT)
        try:
            with urllib.request.urlopen(req, timeout=wait, context=_ssl_context(s, url)) as r:
                reply = json.loads(r.read(200_000))
        except urllib.error.HTTPError as e:
            said = _reason(e.read(2000).decode("utf-8", "replace"))
            if e.code in (429, 500, 502, 503, 504):
                raise Busy(f"The login server for the model had a problem (HTTP {e.code}).", e.headers.get("Retry-After")) from None
            if e.code == 404:
                raise LLMError(f"Not found (HTTP 404) at the login address {url}. Check llm-token-url. Server said: {said}") from None
            raise LLMError(f"The login server for the model refused (HTTP {e.code}) at {url}. Check LLM_CLIENT_ID and "
                           f"LLM_CLIENT_SECRET in .env, and llm-token-scope ({s.llm_token_scope or 'empty'}). "
                           f"Server said: {said}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise _unreachable(e, s, "login server for the model", url, wait) from None
        except ValueError:
            raise LLMError(f"The login server at {url} did not answer with JSON. Is llm-token-url the token address?") from None
        token = reply.get("access_token") if isinstance(reply, dict) else None
        if not token or not isinstance(token, str):
            sent = ", ".join(sorted(map(str, reply)))[:200] if isinstance(reply, dict) and reply else "nothing of use"
            raise LLMError(f"The login server at {url} answered without an access_token. It sent: {sent}.")
        try:
            lasts = max(0, int(float(reply.get("expires_in") or 0)))
        except (TypeError, ValueError):
            lasts = 0
        _tokens[who] = (token, time.time() + lasts - min(EARLY, lasts // 2) if lasts else 0, lasts)
        note("Logged in for the model and got a new access token, "
             + (f"good for {_lasts(lasts)}." if lasts else "the login server does not say for how long."))
        return token


def login(s):
    """Log in now, for ./ts check. Returns how many seconds the token lasts; 0 when the login server does not say."""
    _token(s)
    return _tokens[(s.llm_token_url, s.llm_client_id)][2]


def _request(s, path, body=None):
    if not s.llm_token_url:
        return _send(s, path, body, s.llm_api_key)
    token = _token(s)
    try:
        return _send(s, path, body, token)
    except LLMError as e:
        if e.code not in (401, 403):
            raise
    # The token ran out or was withdrawn. Log in once more and send the same call again.
    return _send(s, path, body, _token(s, refused=token))


def _send(s, path, body, key):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(s.llm_url + path, data=data, headers=headers)
    try:
        return urllib.request.urlopen(req, timeout=s.llm_timeout, context=_ssl_context(s))
    except urllib.error.HTTPError as e:
        detail = e.read(2000).decode("utf-8", "replace")
        if e.code in (429, 500, 502, 503, 504):
            err = Busy(_explain(e.code, detail, s, path), e.headers.get("Retry-After"))
        else:
            err = LLMError(_explain(e.code, detail, s, path))
        err.code = e.code
        raise err from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise _unreachable(e, s) from None


def _reason(detail):
    """The server's own words: they usually say exactly what is wrong."""
    try:
        said = json.loads(detail)
        err = said.get("error")
        # A login server says {"error": "invalid_client", "error_description": "..."}.
        text = err.get("message") if isinstance(err, dict) else " ".join(
            str(x) for x in (err, said.get("error_description")) if x)
    except (ValueError, AttributeError):
        text = None
    text = re.sub(r"\s+", " ", strip_control(str(text or detail))).strip()
    return mask(text)[:300] or "nothing"


def _explain(code, detail, s, path=""):
    said = _reason(detail)
    if code in (401, 403) and s.llm_token_url:
        return (f"The model server refused a fresh access token (HTTP {code}). Check that this client may use the "
                f"model, and llm-token-scope ({s.llm_token_scope or 'empty'}). Server said: {said}")
    if code in (401, 403):
        return f"The model server refused access (HTTP {code}). Check LLM_API_KEY in .env. Server said: {said}"
    if code == 404:
        return (f"Not found (HTTP 404) at {s.llm_url}{path}. Server said: {said}. "
                f"Check llm-url (usually ends in /v1) and llm-model ({s.llm_model}).")
    if code == 400 and "reasoning" in detail.lower():
        return (f"The model server refused the thinking setting (llm-reasoning: {s.llm_reasoning or 'empty'}). "
                f"Leave llm-reasoning empty. Server said: {said}")
    if code == 400 and "tool" in detail.lower():
        return ("The model server rejected tool calling (HTTP 400). Tool calling must be switched on "
                f"for this model on the server. Server said: {detail[:200]}")
    if code == 400 and re.search(r"context|too long|maximum", detail, re.I):
        return "The conversation is too long for this model. Type /new, or lower MAX_CONTEXT_CHARS."
    if code == 429:
        return "The model server is rate-limiting (HTTP 429)."
    if code >= 500:
        return f"The model server had a problem (HTTP {code})."
    return f"The model server returned HTTP {code}: {detail[:300]}"


def models(s):
    with _request(s, "/models") as r:
        return [m.get("id", "?") for m in json.load(r).get("data", [])]


def context_tokens(s):
    """The model's context window, if the server says (vLLM does); otherwise None."""
    try:
        with _request(s, "/models") as r:
            for m in json.load(r).get("data", []):
                if m.get("id") == s.llm_model:
                    return m.get("max_model_len")
    except (LLMError, ValueError):
        pass
    return None


def _merge_calls(calls, deltas):
    for d in deltas or []:
        c = calls.setdefault(d.get("index", len(calls)), {"id": "", "name": "", "args": ""})
        fn = d.get("function") or {}
        c["id"] = d.get("id") or c["id"]
        c["name"] += fn.get("name") or ""
        c["args"] += fn.get("arguments") or ""


def _events(resp):
    """Yield parsed stream chunks; also accepts a plain JSON reply from gateways that ignore stream."""
    if "text/event-stream" not in resp.headers.get("Content-Type", ""):
        reply = json.load(resp)
        choice = (reply.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = [dict(c, index=i) for i, c in enumerate(msg.get("tool_calls") or [])]
        yield {"choices": [{"delta": {"content": msg.get("content"), "tool_calls": calls},
                            "finish_reason": choice.get("finish_reason")}]}
        return
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith("data:"):
            line = line[5:].strip()
            if line == "[DONE]":
                return
            yield json.loads(line)


def _body(s, messages, tools):
    body = {"model": s.llm_model, "messages": messages, "stream": True}
    gpt = re.search(r"gpt-5|\bo[134]\b", s.llm_model)
    body["max_completion_tokens" if gpt else "max_tokens"] = s.llm_max_tokens
    if s.llm_reasoning in ("off", "low", "high"):
        if gpt:
            # gpt-5 calls "off" minimal; gpt-5.1 and later call it none and refuse minimal.
            off = "none" if re.search(r"gpt-5\.\d", s.llm_model) else "minimal"
            body["reasoning_effort"] = {"off": off}.get(s.llm_reasoning, s.llm_reasoning)
        else:
            body["chat_template_kwargs"] = {"enable_thinking": s.llm_reasoning != "off"}
    if tools:
        body.update(tools=tools, tool_choice="auto")
    return body


def _once(s, body, on_text):
    started, text, calls, finish = time.monotonic(), "", {}, None
    think = ThinkFilter()
    try:
        with _request(s, "/chat/completions", body) as resp:
            for event in _events(resp):
                if event.get("error"):
                    raise LLMError(f"The model server reported an error: {str(event['error'])[:300]}")
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content") or ""
                    if piece:
                        text += piece
                        shown = think.feed(piece)
                        if shown:
                            on_text(shown)
                    _merge_calls(calls, delta.get("tool_calls"))
                    finish = choice.get("finish_reason") or finish
    except (TimeoutError, OSError) as e:
        said = f"The model server stopped answering after {time.monotonic() - started:.0f} seconds."
        if text:  # part of an answer is already on screen: a retry would repeat it
            raise LLMError(said) from None
        raise Busy(said) from None
    except json.JSONDecodeError:
        raise LLMError("The model server sent a reply that is not valid JSON. Is LLM_URL the API address?") from None
    tail = think.flush()
    if tail:
        on_text(tail)
    message = {"role": "assistant", "content": strip_think(text)}
    if calls:
        message["tool_calls"] = [
            {"id": c["id"] or f"call_{i}", "type": "function",
             "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
            for i, c in sorted(calls.items())]
    return message, finish


def chat(s, messages, tools=None, on_text=lambda t: None, on_wait=lambda text: None, sleep=time.sleep):
    """One model turn, waiting out a busy server. Returns (assistant message, finish reason).

    With anonymize on, the model sees stand-ins for host names, IPs and chosen words, and its answer
    and tool calls come back with the real ones.
    """
    if not s.anonymize:
        return _turn(s, messages, tools, on_text, on_wait, sleep)
    anonymize.setup(s)
    shown = anonymize.Streamed(on_text)
    try:
        message, finish = _turn(s, anonymize.hide_messages(messages), anonymize.hide_tools(tools), shown, on_wait, sleep)
    finally:
        shown.flush()
    return anonymize.show_message(message), finish


def _turn(s, messages, tools, on_text, on_wait, sleep):
    body, waited, delay = _body(s, messages, tools), 0, 5
    while True:
        try:
            return _once(s, body, on_text)
        except Busy as e:
            wait = int(e.retry_after) if str(e.retry_after or "").isdigit() else delay
            if waited + wait > s.llm_busy_wait:
                raise LLMError(f"{e} Gave up after waiting {waited} seconds.") from None
            on_wait(f"{e} Trying again in {wait} seconds.")
            sleep(wait)
            waited, delay = waited + wait, delay * 2
