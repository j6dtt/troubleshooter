"""A change to a running system, done carefully.

A fix tool (tools.py) builds a Change: the command, what was checked, what it costs and how to put it back.
This module does the rest, the same way whoever approved it and wherever they sat (./ts or the page): it looks
again just before running, lets only one change at a time run on a host or cluster, keeps a record of who
approved what and how it ended, runs the command, and watches afterwards to say whether it helped. Nothing here
decides what to change, and no command is ever read back from a file: only code in tools.py builds one.

A fix on another host is carried out by that host's own Tracer, with this same code: the hub only names the
fix and the thing, and passes on what the other host says (change.elsewhere)."""
import json
import os
import re
import secrets
import shlex
import time

from . import config
from .redact import mask
from .run import run

WATCH_EVERY = 30     # seconds between looks while watching
FIRST_LOOK = 10      # the first look comes sooner: a container that dies at once shows quickly
TWICE = 2            # something bad must be seen at two looks in a row: one look can catch a passing moment
STALE = 120          # a lock is kept this long past the watch, then anyone may take it
REPEAT = 3600        # the same fix this recently is pointed out before it is approved again

# How each ending is said to a person, and whether the same fix may be tried again in the same conversation.
ENDINGS = {
    "fixed": "Fixed",
    "did not help": "Not fixed",
    "new problem": "A new problem appeared",
    "not finished": "Not settled yet",
    "watch stopped": "Not confirmed",
    "not watched": "Done, not watched",
    "failed to run": "Failed",
    "not run": "Not run",
}
NO_RETRY = ("did not help", "new problem", "failed to run")
RAN = lambda outcome: outcome not in ("", "not run", "failed to run")   # the command was run, so there is something to put back

# A fix runs only when the word shown is typed back: a different word each time, so a "yes" typed out of habit,
# or pasted along with other text, runs nothing. Short, plain, and none is a command or an answer in itself.
WORDS = ("amber", "anchor", "arrow", "basil", "birch", "cedar", "cobalt", "comet", "coral", "delta", "ember", "falcon",
         "fjord", "garnet", "harbor", "hazel", "indigo", "juniper", "kestrel", "lantern", "maple", "marble", "meadow",
         "nickel", "onyx", "orchid", "pebble", "quartz", "raven", "saffron", "sierra", "tundra", "umber", "walnut",
         "willow", "zephyr")


def word():
    return secrets.choice(WORDS)


def typed(answer, shown):
    """True only when the answer is the word that was shown: case and the space around it don't matter."""
    return bool(shown) and str(answer or "").strip().lower() == shown


def _kept(args):
    """A fix's arguments as they go in the record: text that came out of a file is masked."""
    return {k: mask(v) if k in ("old_text", "new_text") and isinstance(v, str) else v for k, v in (args or {}).items()}


def shown(argv):
    """A command as people read it: without the kubeconfig path, the server and the timeout."""
    return re.sub(r"--kubeconfig \S+ |--server \S+ |--request-timeout=\S+ ", "", shlex.join(argv))


def command(change):
    """The command of a change as it is shown to a person."""
    return change.command or shown(change.argv)


def described(change):
    """A change as plain data: what a person is shown before approving it. Another host's Tracer sends this to
    the hub, and the page shows it. The command in it is to read; nothing ever runs from this."""
    return {"title": change.title, "command": command(change), "kind": change.kind, "args": change.args, "lane": change.lane,
            "name": change.name, "own": list(change.own), "checked": list(change.checked), "effect": change.effect,
            "undo": change.undo, "no_undo": change.no_undo, "before": change.before, "diff": list(change.diff)}


def span(seconds):
    seconds = int(seconds)
    return f"{seconds // 60} min" if seconds >= 60 and seconds % 60 == 0 else f"{seconds} s" if seconds < 60 \
        else f"{seconds // 60} min {seconds % 60} s"


# ---------- the record ----------
def folder(settings):
    return os.path.join(settings.log_dir, "fixes")


def note(settings, fix, event, **data):
    """One line in this host's record. The folder is shared, so each host writes only its own file."""
    try:
        os.makedirs(folder(settings), exist_ok=True)
        with open(os.path.join(folder(settings), config.here() + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": fix, "time": int(time.time()), "host": config.here(), "event": event, **data},
                               sort_keys=True) + "\n")
        return True
    except OSError:
        return False


def records(settings, most=30):
    """Every fix, newest first, from every host's file: the lines of one fix folded into one dict."""
    found, later = {}, []
    try:
        names = sorted(n for n in os.listdir(folder(settings)) if n.endswith(".jsonl"))
    except OSError:
        return []
    for name in names:
        try:
            with open(os.path.join(folder(settings), name), encoding="utf-8", errors="replace") as f:
                rows = f.read().splitlines()
        except OSError:
            continue
        for row in rows:
            try:
                line = json.loads(row)
                fix, event = line["id"], line["event"]
            except (ValueError, KeyError, TypeError):
                continue  # a line cut short by a crash: the rest still reads
            if event == "approved":
                found[fix] = {**line, "outcome": "", "detail": "", "undone": 0}
            else:
                later.append(line)  # read after every file: the host that put a fix back may not be the one that made it
    for line in later:
        fix, event = line["id"], line["event"]
        if fix in found and event == "ended":
            found[fix].update(outcome=line.get("outcome", ""), detail=line.get("detail", ""), ended=line.get("time", 0))
        elif fix in found and event == "undone":
            found[fix].update(undone=line.get("time", 0), undone_by=line.get("by", ""))
    # newest first; two fixes written in the same second keep the order they were written in
    order = {fix: n for n, fix in enumerate(found)}
    return sorted(found.values(), key=lambda r: (r.get("time", 0), order[r["id"]]), reverse=True)[:most]


def recent(settings, kind, name, lane, now=None):
    """The newest record of this same fix on this same thing within the hour, or None."""
    now = now or time.time()
    for r in records(settings, most=200):
        if (r.get("kind"), r.get("name"), r.get("lane")) == (kind, name, lane) and now - r.get("time", 0) < REPEAT:
            return r
    return None


def seen_before(settings, change):
    """Point out, in what was checked, that this same fix was made on this same thing within the hour."""
    earlier = recent(settings, change.kind, change.name, change.lane)
    if earlier:
        ago = max(1, int((time.time() - earlier.get("time", 0)) / 60))
        change.checked.append(f"NOTE: the same fix was run {ago} min ago (approved by {earlier.get('by', '?')}) and "
                              f"ended: {earlier.get('outcome') or 'still being watched'}")


def to_undo(settings, host=None):
    """The newest fix made on this host, or from it on another, that ran and has not been put back; or None."""
    host = host or config.here()
    for r in records(settings, most=200):
        if host in (r.get("host"), r.get("via")) and not r.get("undone") and not r.get("puts_back") and RAN(r.get("outcome")):
            return r
    return None


def can_undo(found):
    """The ids, out of these records, of the fixes that may be put back: for each thing only its newest fix,
    and only if that one ran, has something to put back, and is not itself the putting back of another."""
    newest, ids = set(), set()
    for r in sorted(found, key=lambda r: r.get("time", 0), reverse=True):
        thing = (r.get("lane"), r.get("name"))
        if thing in newest or not RAN(r.get("outcome")):
            continue  # a fix that did not run changed nothing: the one before it is still the newest
        newest.add(thing)
        if r.get("undo") and not r.get("undone") and not r.get("puts_back"):
            ids.add(r.get("id"))
    return ids


def ending(record):
    """How a recorded fix ended, in words."""
    said = ENDINGS.get(record.get("outcome"), record.get("outcome"))
    if not said:  # no ending was written: it is being watched right now, or the watch was cut off (a closed terminal)
        said = "Still being watched" if time.time() - record.get("time", 0) < 3600 else "Ending not known: the watch was cut off"
    return said


def line(record):
    """A record as two short lines for a terminal."""
    when = time.strftime("%m-%d %H:%M", time.localtime(record.get("time", 0)))
    detail = f": {record['detail']}" if record.get("detail") else ""
    back = f" Put back by {record.get('undone_by') or 'someone'}." if record.get("undone") else ""
    if record.get("puts_back"):
        back += " (This put an earlier fix back.)"
    via = f", through the hub {record['via']}" if record.get("via") else ""
    return (f"{when}  {record.get('title', '?')}  (on {record.get('lane', '?')})\n"
            f"             approved by {record.get('by', '?')}{via}. {ending(record)}{detail}.{back}")


# ---------- one change at a time ----------
def _lock(settings, lane):
    return os.path.join(folder(settings), "locks", re.sub(r"[^A-Za-z0-9_.-]", "_", lane or "here") + ".json")


def take(settings, lane, title, who, seconds):
    """"" when the lane is now ours, else a sentence saying who is changing something there."""
    path = _lock(settings, lane)
    mine = {"title": title, "by": who, "host": config.here(), "until": int(time.time()) + int(seconds) + STALE}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError as e:
        return f"the record folder can't be written ({e}), so nothing is changed"
    for _ in range(2):
        try:
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644), "w") as f:
                json.dump(mine, f)
            return ""
        except FileExistsError:
            try:
                with open(path, encoding="utf-8") as f:
                    held = json.load(f)
            except (OSError, ValueError):
                held = {}
            if held.get("until", 0) > time.time():
                return (f"another change on {lane} is still being watched: {held.get('title', '?')}, approved by "
                        f"{held.get('by', '?')} on {held.get('host', '?')}. One change at a time: wait for it to end")
            try:
                os.unlink(path)  # left behind by a run that was killed
            except OSError:
                pass
        except OSError as e:
            return f"the record folder can't be written ({e}), so nothing is changed"
    return f"could not take the turn on {lane}"


def release(settings, lane):
    try:
        os.unlink(_lock(settings, lane))
    except OSError:
        pass


# ---------- running and watching ----------
def moved(then, now):
    """What differs between a thing as it was approved and as it is now, in words; "" when nothing does."""
    return ", ".join(f"{k} was {then.get(k)}, now {now.get(k)}" for k in sorted(set(then) | set(now)) if then.get(k) != now.get(k))


def _problems(change):
    try:
        return dict(change.around()) if change.around else {}
    except Exception:  # the look around is extra: a failure there must not stop the watch of the thing itself
        return None


def watch(change, around, seconds, say, sleep=time.sleep, clock=time.monotonic):
    """Look at what was changed until `seconds` have passed. Returns (outcome, detail).

    did not help   the thing itself was bad at two looks in a row: stops there
    new problem    something else on the same host or cluster went wrong since, and stayed wrong for two looks
    fixed          it was fine at the last look, and nothing new went wrong
    not finished   time is up and it has not settled"""
    if not change.probe or seconds <= 0:
        return "not watched", "nothing was watched afterwards"
    end, bad, said, text, state, news = clock() + seconds, 0, None, "not looked at yet", "wait", {}
    own = [x.lower() for x in (change.own or (change.name,))]   # its own trouble is the look above, not "something else"
    wait = FIRST_LOOK
    try:
        while True:
            sleep(max(0, min(wait, end - clock())))
            wait = WATCH_EVERY
            state, text = change.probe()
            if text != said:
                say(f"{time.strftime('%H:%M:%S')} {text}")
                said = text
            bad = bad + 1 if state == "bad" else 0
            if bad >= TWICE:
                return "did not help", text
            now = _problems(change)
            if now is not None and around is not None:
                fresh = {k: v for k, v in now.items() if k not in around and not any(x in v.lower() for x in own)}
                stayed = {k: v for k, v in fresh.items() if k in news}
                if stayed:
                    return "new problem", "; ".join(list(stayed.values())[:3])
                news = fresh
            if clock() >= end:
                break
    except KeyboardInterrupt:
        return "watch stopped", f"the watch was stopped early; at the last look: {text}"
    return ("fixed", text) if state == "ok" else ("not finished", text)


STOP = "Ctrl-C stops the watch, not the change"


def carry_out(settings, change, who, reason, say, log, sleep=time.sleep, clock=time.monotonic, puts_back="", stop=STOP,
              via=""):
    """Run an approved change and watch it. Returns (outcome, detail, what the model is told): the outcome is
    a key of ENDINGS, the detail is what was seen, in words for a person.
    puts_back: the id of the earlier fix this one undoes, for the record.
    stop: how the person stops the watch where they sit, to say once it is running.
    via: the hub this was approved at, when it is carried out here for the hub.

    say(text) shows the person a line as things happen. Before anything runs, the thing is looked at once
    more: if it is not as it was when the change was proposed, nothing is run."""
    if change.elsewhere:  # on another host: that host's Tracer does all of this itself, and we pass on what it says
        return change.elsewhere(who, reason, say, log, sleep, puts_back, stop)
    if change.again:
        try:
            fresh = change.again()
        except Exception as e:  # refused now, or it can't be read any more: either way it is not what was approved
            why = f"it was looked at again just before running, and: {e}"
            return "not run", why, f"Not run: {why}"
        differs = moved(change.before, fresh.before)
        if differs:
            why = f"it changed after it was proposed ({differs})"
            return "not run", why, f"Not run: {why}. Look at it again before proposing anything."
    seconds = max(0, int(settings.fix_watch_minutes * 60))
    busy = take(settings, change.lane, change.title, who, seconds)
    if busy:
        return "not run", busy, f"Not run: {busy}."
    fix = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    try:
        around = _problems(change)
        said = command(change)
        # An edit's lines go in the record masked: it is kept to carry the change elsewhere, not to hold a secret.
        if not note(settings, fix, "approved", by=who, lane=change.lane, kind=change.kind, name=change.name,
                    args=_kept(change.args), title=change.title, command=said, reason=reason,
                    checked=list(change.checked), before=change.before, undo=change.undo, puts_back=puts_back,
                    **({"diff": [mask(row) for row in change.diff]} if change.diff else {}),
                    **({"via": via} if via else {})):
            why = f"the record in {folder(settings)} can't be written, and a change that is not recorded is not made"
            return "not run", why, f"Not run: {why}."
        log(f"{who} approved: {change.title}. " + (f"Ran: {said}" if change.argv or not change.do else "Tracer writes the file itself."))
        try:
            result = change.do() if change.do else run(change.argv, timeout=90)
        except KeyboardInterrupt:  # stopped while the command itself ran: say so in the record, never leave it open
            detail = "it was stopped while the command was running, so whether it took effect is not known"
            note(settings, fix, "ended", outcome="watch stopped", detail=detail)
            log(f"Stopped while running: {change.title}")
            return "watch stopped", detail, f"Stopped by the operator: {detail}. Look at it before saying anything about it."
        if not result.ok:
            note(settings, fix, "ended", outcome="failed to run", detail=result.text[-300:])
            log(f"Failed: {change.title}: {result.text[-300:]}")
            return "failed to run", result.text[-300:], (f"Failed. {result.text}\nNothing else was tried. Do not run it "
                                                         "again: find out why it failed, or tell the operator.")
        say((f"Done. {result.text}." if change.do else "Done.")
            + (f" Watching for {span(seconds)}" + (f"; {stop}." if stop else ".") if change.probe and seconds else ""))
        outcome, detail = watch(change, around, seconds, say, sleep, clock)
        if outcome == "not watched" and change.after:   # nothing to watch: say what holds now
            detail = change.after
        note(settings, fix, "ended", outcome=outcome, detail=detail)
        if puts_back:  # the earlier fix is marked as put back by whoever carried this out, here or for the hub
            note(settings, puts_back, "undone", by=who)
        log(f"{ENDINGS[outcome]}: {change.title}: {detail}")
        return outcome, detail, _told(change, outcome, detail, seconds, result.text)
    finally:
        release(settings, change.lane)


def _told(change, outcome, detail, seconds, output):
    back = (" The operator can put it back with /undo." if change.undo else
            f" There is nothing to put back: {change.no_undo}." if change.no_undo else "")
    if outcome == "fixed":
        return (f"Done, and it held for {span(seconds)}: {detail}. Nothing new went wrong on {change.lane}. Say the "
                "symptom is fixed, and say separately whether its cause is dealt with or will bring it back.")
    if outcome == "did not help":
        return (f"Done, but it did not help: {detail}. Do not run this fix again: the cause is still there. "
                f"Say so plainly and look for the cause.{back}")
    if outcome == "new problem":
        return (f"Done, but since then something else went wrong on {change.lane}: {detail}. It may be because of "
                f"this change. Say so plainly and do not change anything else until it is understood.{back}")
    if outcome == "not finished":
        return (f"Done, but after {span(seconds)} it has not settled: {detail}. Do not repeat the fix. Look at it "
                f"once more and report what you see.{back}")
    if outcome == "watch stopped":
        return f"Done. {detail}. The outcome is not confirmed: check it yourself before saying it worked.{back}"
    if change.after:
        again = (" If something must read the file again, offer that as a separate fix: a restart, or compose_up for a "
                 "compose file, which makes the container again from it. Where no fix does it, say what the operator has "
                 "to run themselves.") if change.do else ""
        return f"Done. {output}. {change.after[0].upper()}{change.after[1:]}.{again}{back}"
    return f"Done. {output}\nIt was not watched afterwards: check that it worked.{back}"
