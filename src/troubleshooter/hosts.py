"""Several hosts: the hub asks, and an agent answers about its own host.

Every host runs the same code. The one named in hub-host is the hub; the others are agents. An agent
listens on agent-port and answers only the hub:

  - the traffic is encrypted, and the hub accepts no certificate but the one in ./certs;
  - the caller must send the shared key (AGENT_KEY in .env) and must be the hub's address;
  - it runs the fixed read tools: no Kubernetes tools and no shell;
  - it makes a fix only of its own Docker and Swarm, only one of the named fixes, and only when the hub says a
    person approved it. The hub names the fix and the thing; the agent looks, builds the command itself, runs it
    and watches it with the same code as ./ts on that host (remedy.carry_out). No command is ever taken from the
    hub. With allow-changes "false" on a host, its agent refuses every fix.

./ts setup makes the certificate and the keys.
"""
import base64
import dataclasses
import hmac
import http.server
import json
import os
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request

from . import config
from .redact import mask, strip_control

NOT_ASKED = {"list_runbooks", "read_runbook", "past_cases", "problem_history"}   # shared by every host: the hub reads them itself
MOST_BODY = 200_000
POLL = 3                  # seconds between the hub's looks at a fix another host is carrying out
LOST = 120                # a host silent this long while it watches a fix: the hub stops waiting for it
KEY_FILE = "/tmp/troubleshooter-tls-key.pem"
WEB_KEY_FILE = "/tmp/troubleshooter-web-key.pem"


class Unreachable(Exception):
    """A host did not answer, with the reason in plain words."""


def not_ready(s):
    """Why this host can't talk to the others yet, or "" if it can."""
    if not s.agent_key:
        return "AGENT_KEY is missing from .env. Run ./ts setup, then docker compose up -d."
    if not s.tls_key:
        return "TLS_KEY is missing from .env. Run ./ts setup, then docker compose up -d."
    if not os.path.isfile(s.tls_cert):
        return f"The certificate {s.tls_cert} is missing. Run ./ts setup."
    return ""


def _key_file(encoded, path):
    """A private key is kept in .env, not in the shared folder; ssl wants it as a file."""
    pem = base64.b64decode(encoded)
    try:
        with open(path, "rb") as f:
            if f.read() == pem:
                return path
    except OSError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return path


def own_web_cert(s):
    """True if the page has a certificate of your own (./ts setup --web-cert)."""
    return bool(s.web_tls_key) and os.path.isfile(s.web_cert)


def server_context(s, web=False):
    """Between hosts: always the certificate ./ts setup made. For the page: your own, if you gave one."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if web and own_web_cert(s):
        ctx.load_cert_chain(s.web_cert, _key_file(s.web_tls_key, WEB_KEY_FILE))
    else:
        ctx.load_cert_chain(s.tls_cert, _key_file(s.tls_key, KEY_FILE))
    return ctx


def days_left(path):
    """Days until a certificate file runs out, or None if that can't be read."""
    try:
        found = ssl._ssl._test_decode_cert(path)  # the only parser in the standard library
        return int((ssl.cert_time_to_seconds(found["notAfter"]) - time.time()) // 86400)
    except Exception:
        return None


def client_context(s):
    """Trusts exactly our own certificate, whatever host name it is served from."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(s.tls_cert)
    return ctx


# ---------- the hub's side ----------
def ask(s, host, tool, args=None, timeout=90):
    """Run a tool on another host and return its text. Raises Unreachable."""
    known = config.agents(s)
    if host not in known:
        raise Unreachable(f"{host} is not one of the agent hosts ({', '.join(known) or 'none set'}).")
    why = not_ready(s)
    if why:
        raise Unreachable(why)
    body = json.dumps({"tool": tool, "args": args or {}}).encode()
    request = urllib.request.Request(
        f"https://{known[host]}:{s.agent_port}/run", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + s.agent_key})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),  # never through a web proxy
                                         urllib.request.HTTPSHandler(context=client_context(s)))
    try:
        with opener.open(request, timeout=timeout) as r:
            return str(json.load(r).get("text", ""))
    except urllib.error.HTTPError as e:
        try:
            said = json.loads(e.read(2000)).get("text", "")
        except ValueError:
            said = ""
        raise Unreachable(f"{host} refused (HTTP {e.code}): {said or e.reason}") from None
    except ssl.SSLError as e:
        raise Unreachable(f"{host}: the encrypted connection failed ({e.reason or e}). Both hosts need the same "
                          f"certificate and TLS_KEY.") from None
    except (OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise Unreachable(f"{host} did not answer on port {s.agent_port}: {reason}") from None


def _fix_ask(s, host, what, args, timeout=30):
    """One question about a fix to another host. Raises Unreachable, or ValueError for an answer that is not one."""
    got = json.loads(ask(s, host, what, args, timeout=timeout))
    if not isinstance(got, dict):
        raise ValueError("not an answer")
    return got


def carry_there(s, host, look, change, who, reason, say, log, sleep=time.sleep, stop=""):
    """Have another host carry out a fix a person approved here, and pass on what it says while it watches.
    Returns what remedy.carry_out returns. `look` is what the fix was asked as (its kind and the thing): the
    other host builds it again from that, and runs it only if the thing is still as it was approved.

    Stopping here (Ctrl-C, or Stop on the page) stops the other host's watch, not the change."""
    ref = secrets.token_hex(8)
    asked = {**look, "before": change.before, "who": who, "reason": reason, "stop": stop, "ref": ref}
    try:
        got = _fix_ask(s, host, "_fix_start", asked, timeout=60)
    except (Unreachable, ValueError) as e:
        # Did it start all the same? An answer lost on the way back must not be reported as "not run".
        got = None
        for _ in range(3):
            try:
                got = _fix_ask(s, host, "_fix_follow", {"job": ref, "after": 0})
                break
            except (Unreachable, ValueError):
                time.sleep(2)
        if got is None:
            why = f"{host} stopped answering just as it was asked ({e}), so whether it ran is not known"
            log(f"Not confirmed: {change.title}: {why}")
            return "watch stopped", why, f"{why}. Look at the thing itself before saying anything about it."
        if got.get("gone"):
            why = f"{host} could not be asked to run it: {e}"
            return "not run", why, f"Not run: {why}."
        got = {"job": ref}
    if got.get("refused"):
        why = str(got["refused"].get("why") or "it was refused")
        return "not run", why, f"Not run: {why}. Look at it again before proposing anything."
    log(f"{who} approved: {change.title}. {host} runs it: {change.command}")
    seen, quiet, stopping = 0, 0, False
    try:
        longest = float(got.get("watch", s.fix_watch_minutes * 60))
    except (TypeError, ValueError):
        longest = s.fix_watch_minutes * 60
    end = time.monotonic() + longest + 300   # the other host's watch, and room for the command and its looks
    while True:
        if time.monotonic() > end:
            why = f"{host} has not said how it ended, long after its watch should be over; its own record of fixes has it"
            log(f"Not confirmed: {change.title}: {why}")
            return "watch stopped", why, f"Done on {host}, but {why}. The outcome is not confirmed: look at the thing itself."
        try:
            (time.sleep if stopping else sleep)(POLL)
            got = _fix_ask(s, host, "_fix_follow", {"job": ref, "after": seen})
            quiet = 0
        except KeyboardInterrupt:  # the person stopped the watch here: tell the other host, then hear how it ended
            if stopping:
                raise
            stopping = True
            try:
                _fix_ask(s, host, "_fix_stop", {"job": ref})
            except (Unreachable, ValueError):
                pass
            continue
        except (Unreachable, ValueError):
            quiet += 1
            if quiet * POLL >= LOST:
                why = f"{host} stopped answering while it watched; its own record of fixes has how it ended"
                log(f"Not confirmed: {change.title}: {why}")
                return "watch stopped", why, (f"Done on {host}, but {why}. The outcome is not confirmed: look at the "
                                              "thing itself before saying it worked.")
            continue
        if got.get("gone"):
            why = f"{host} no longer knows this fix (it was restarted while it watched); its record has what was run"
            return "watch stopped", why, f"{why}. The outcome is not confirmed: look at the thing itself."
        for line in got.get("lines") or []:
            say(strip_control(str(line)))
        seen += len(got.get("lines") or [])
        ended = got.get("ended")
        if ended:
            outcome = ended.get("outcome")
            from . import remedy
            if outcome not in remedy.ENDINGS:
                outcome = "watch stopped"
            detail = mask(strip_control(str(ended.get("detail") or "")))
            log(f"{remedy.ENDINGS[outcome]}: {change.title}: {detail}")
            return outcome, detail, mask(strip_control(str(ended.get("told") or detail)))


# ---------- the agent's side ----------
def hub_addresses(s):
    """The addresses a request may come from: the hub's."""
    where = config.address(s.hub_host)
    found = set()
    try:
        for info in socket.getaddrinfo(where, None):
            found.add(info[4][0])
    except OSError:
        pass
    return found


def _plain(address):
    return address[7:] if address.startswith("::ffff:") else address


class Job:
    """A fix this host is carrying out for the hub: the lines said so far, and how it ended."""

    def __init__(self):
        self.lines, self.ended, self.made = [], None, time.time()
        self.stop = threading.Event()

    def sleep(self, seconds):
        if self.stop.wait(seconds):
            self.stop.clear()   # one stop ends one watch
            raise KeyboardInterrupt


class Agent:
    """Answers the hub with this host's own read tools, and makes a named fix here when the hub says a person
    approved it."""

    def __init__(self, settings, log=lambda line: None):
        from .tools import Toolbox  # late: tools needs this module too
        self.s, self.log = settings, log
        # No Kubernetes here: the hub looks at clusters once, for every host.
        alone = dataclasses.replace(settings, kubernetes=False, hub_host="")
        self.box = Toolbox(dataclasses.replace(alone, allow_changes=False), clusters={})
        self.fixes = Toolbox(alone, clusters={})   # the same, with this host's own fixes (none with allow-changes off)
        self.fix_settings = alone
        self.jobs, self.lock = {}, threading.Lock()
        self.allowed, self.checked = set(), 0.0

    def may_call(self, address):
        if time.monotonic() - self.checked > 300 or _plain(address) not in self.allowed:
            self.allowed, self.checked = hub_addresses(self.s), time.monotonic()
        return _plain(address) in self.allowed

    def run(self, tool, args):
        """(ok, text) for one request from the hub."""
        from . import history, watch
        from .tools import BadInput
        if tool == "_problems":
            return True, json.dumps(watch.local_problems(self.box))
        if tool == "_survey":
            return True, json.dumps(watch.local_survey(self.box))
        if tool == "_record":  # the hub found a new problem here: write the state down now, so the change shows
            history.record(self.box)
            return True, "recorded"
        if tool == "_map":
            return True, json.dumps(watch.local_map(self.box))
        if tool == "_events":
            return True, json.dumps(history.events(self.s, int(args.get("since", 0))))
        if tool == "_coverage":
            return True, json.dumps(history.coverage(self.s, int(args.get("since", 0))))
        if tool.startswith("_fix"):
            return True, json.dumps(self.fix(tool, args))
        found = self.box.tools.get(tool)
        if found is None or tool in NOT_ASKED:
            return False, f"Refused: {tool} is not a tool this agent answers."
        try:
            checked = found.check(args)
            say = found.describe(checked).strip()
            text = self.box.out(str(found.fn(**checked)) or "(no output)")
            self.log(f"The hub asked: {say} ({len(text)} characters back)")
            return True, text
        except BadInput as e:
            self.log(f"Refused a {tool} request from the hub: {e}")
            return False, f"Refused: {e}"
        except Exception as e:  # one failing tool must not take the agent down
            self.log(f"{tool}, asked by the hub, failed: {e}")
            return True, self.box.out(f"The tool failed: {e}")


    # --- fixes, for the hub ---
    def _build(self, kind, args):
        """The Change the hub named, built here with every check; and the id of the fix it puts back, if any."""
        from . import remedy
        from .tools import HOST_FIXES, BadInput, Refused
        if not self.s.allow_changes:
            raise Refused(f"changes are switched off on {config.here()} (allow-changes)")
        if kind == "undo":
            fix = str(args.get("fix") or "")
            record = next((r for r in remedy.records(self.s, most=200) if r.get("id") == fix and r.get("host") == config.here()), None)
            if not record:
                raise Refused(f"{config.here()} has no record of that fix")
            if record.get("undone") or record.get("puts_back") or not remedy.RAN(record.get("outcome")):
                raise Refused("that fix has already been put back, or it never ran")
            change = self.fixes.undo_of(record.get("kind"), record.get("args") or {}, record.get("before") or {})
            if change is None:
                raise Refused("that fix has nothing to put back: it replaced or restarted something")
            return change, fix
        if kind not in HOST_FIXES:
            raise BadInput(f"{kind} is not a fix a host makes for the hub")
        return self.fixes.rebuild(kind, args), ""

    def fix(self, tool, args):
        """One question from the hub about a fix here, answered as plain data."""
        from . import remedy
        from .tools import BadInput, Refused
        with self.lock:
            for ref in [r for r, j in self.jobs.items() if j.ended and time.time() - j.made > 7200]:
                del self.jobs[ref]
            job = self.jobs.get(str(args.get("job") or ""))
        if tool == "_fixes":
            return {"fixes": [r for r in remedy.records(self.s, most=30) if r.get("host") == config.here()]}
        if tool == "_fix_follow":
            if not job:
                return {"gone": True}
            after = max(0, int(args.get("after") or 0))
            return {"lines": job.lines[after:], "ended": job.ended}
        if tool == "_fix_stop":
            if job:
                job.stop.set()
            return {"ok": bool(job)}
        if tool not in ("_fix_look", "_fix_start"):
            return {"refused": {"why": f"{tool} is not something this host answers"}}
        kind, named = strip_control(str(args.get("kind") or "")), args.get("args")
        try:
            change, puts_back = self._build(kind, named if isinstance(named, dict) else {})
        except Refused as e:
            self.log(f"The hub asked for a fix that is not offered: {kind} {named}: {e}")
            return {"refused": {"why": e.why, "instead": e.instead}}
        except BadInput as e:
            self.log(f"Refused a fix request from the hub: {kind} {named}: {e}")
            return {"refused": {"why": str(e).rstrip(".")}}
        except (KeyError, TypeError, ValueError):
            return {"refused": {"why": f"the record of that fix on {config.here()} can't be read"}}
        if tool == "_fix_look":
            self.log(f"The hub asked what this fix would do: {change.title}")
            return {"change": remedy.described(change)}
        # _fix_start: a person at the hub approved it as it was shown to them. If it is not as it was then, nothing runs.
        approved = args.get("before")
        differs = remedy.moved(approved if isinstance(approved, dict) else {}, change.before)
        if differs:
            return {"refused": {"why": f"it changed after it was proposed ({differs})"}}
        ref = str(args.get("ref") or "")
        if not (8 <= len(ref) <= 64 and ref.isalnum()):
            return {"refused": {"why": "the request was not understood"}}
        who = mask(strip_control(str(args.get("who") or "")))[:60] or "someone at the hub"
        reason = mask(strip_control(str(args.get("reason") or "")))[:2000]
        stop = strip_control(str(args.get("stop") or ""))[:80]
        job = Job()
        with self.lock:
            if ref in self.jobs:
                return {"job": ref}   # asked twice (the first answer was lost): it is already running
            self.jobs[ref] = job

        def work():
            try:
                outcome, detail, told = remedy.carry_out(self.fix_settings, change, who, reason, job.lines.append, self.log,
                                                         sleep=job.sleep, puts_back=puts_back, stop=stop,
                                                         via=config.short(self.s.hub_host))
            except BaseException as e:  # the hub must hear an ending, whatever happened
                outcome, detail = "watch stopped", f"it failed while it was carried out on {config.here()}: {e}"
                told = f"{detail}. The outcome is not confirmed: look at the thing itself."
                self.log(f"A fix for the hub failed here: {change.title}: {e}")
            job.ended = {"outcome": outcome, "detail": detail, "told": told}
        threading.Thread(target=work, daemon=True).start()
        return {"job": ref, "watch": max(0, int(self.fix_settings.fix_watch_minutes * 60))}


class Secure(http.server.BaseHTTPRequestHandler):
    """An https request: the handshake happens here, in the request's own thread."""
    timeout = 60
    protocol_version = "HTTP/1.1"
    server_version = "troubleshooter"
    sys_version = ""

    def setup(self):
        self.request.settimeout(self.timeout)
        self.request.do_handshake()
        super().setup()

    def log_message(self, *a):
        pass


def _handler(agent):
    class Handler(Secure):
        timeout = 30

        def _send(self, code, ok, text):
            body = json.dumps({"ok": ok, "text": text}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def do_POST(self):
            caller = self.client_address[0]
            sent = self.headers.get("Authorization", "")
            if not hmac.compare_digest(sent.encode(), ("Bearer " + agent.s.agent_key).encode()):
                agent.log(f"Refused a request from {caller}: wrong key")
                return self._send(401, False, "wrong key")
            if not agent.may_call(caller):
                agent.log(f"Refused a request from {caller}: it is not the hub ({agent.s.hub_host})")
                return self._send(403, False, f"{caller} is not the hub's address. If the hub has several "
                                              f"addresses, write hub-host as name=address.")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/run" or not 0 < size <= MOST_BODY:
                    return self._send(400, False, "bad request")
                asked = json.loads(self.rfile.read(size))
                tool, args = strip_control(str(asked.get("tool", ""))), asked.get("args") or {}
                if not isinstance(args, dict):
                    return self._send(400, False, "bad request")
            except (ValueError, OSError):
                return self._send(400, False, "bad request")
            ok, text = agent.run(tool, args)
            self._send(200, ok, text)

        def do_GET(self):
            self._send(404, False, "not found")

    return Handler


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass  # a scanner or a dropped connection is not worth a traceback


def serve(settings, handler, port, web=False):
    """An https server. The handshake is done per connection, so a slow caller can't hold up the rest."""
    httpd = Server(("", port), handler)
    httpd.socket = server_context(settings, web).wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    httpd.serve_forever()


def serve_agent(settings, log=lambda line: None):
    why = not_ready(settings)
    if why:
        print(f"The agent is not listening: {why}", flush=True)
        return
    print(f"Agent: answering the hub {config.short(settings.hub_host)} on port {settings.agent_port}.", flush=True)
    serve(settings, _handler(Agent(settings, log)), settings.agent_port)
