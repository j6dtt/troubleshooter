"""Run one program with fixed arguments. Never through a shell."""
import os
import subprocess
import sys
from dataclasses import dataclass

# Writes what it is given over an existing file, in place: the file keeps its inode (a container that mounts
# the file itself goes on seeing it), its owner and its mode. It never makes a file and never follows a link.
PUT = """import os, sys
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
data = sys.stdin.buffer.read()
done = 0
while done < len(data):
    done += os.write(fd, data[done:])
os.fsync(fd)
os.close(fd)
"""


@dataclass
class Result:
    ok: bool
    text: str


def run(argv, timeout=30, parsed=False, data=None):
    """parsed=True: the caller parses the output, so warnings on stderr stay out of it.
    kubectl prints some after its JSON, e.g. when the cluster's version is far from its own.
    If the program fails, stderr is still returned: that's the error message.
    data: bytes the program reads as its input; without it, it has no input at all."""
    feed = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE if parsed else subprocess.STDOUT,
                           timeout=timeout, **feed)
    except subprocess.TimeoutExpired:
        return Result(False, f"{argv[0]} gave no answer within {timeout} seconds.")
    except FileNotFoundError:
        return Result(False, f"{argv[0]} is not installed here.")
    text = p.stdout.decode("utf-8", "replace").strip()
    if p.returncode:
        if parsed:
            text = "\n".join(x for x in (text, p.stderr.decode("utf-8", "replace").strip()) if x)
        return Result(False, text or f"{argv[0]} failed with exit code {p.returncode}.")
    return Result(True, text)


def write_as(path, data, uid, gid, timeout=30):
    """Write `data` over the existing file `path` as the user who owns it, never as root: a small program of
    its own, started as that user with no other groups, does the write. Where this process is that user
    already, it just runs as itself."""
    who = {} if os.geteuid() == uid else {"user": uid, "group": gid, "extra_groups": []}
    try:
        p = subprocess.run([sys.executable, "-I", "-c", PUT, path], input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, **who)
    except subprocess.TimeoutExpired:
        return Result(False, f"the write gave no answer within {timeout} seconds")
    except (OSError, subprocess.SubprocessError) as e:   # may not switch user: SETUID and SETGID are missing
        return Result(False, f"could not write as the file's owner: {e}")
    if p.returncode:
        last = (p.stdout.decode("utf-8", "replace").strip().splitlines() or ["it failed"])[-1]
        return Result(False, f"the write failed: {last}")
    return Result(True, "")
