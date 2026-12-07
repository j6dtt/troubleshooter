"""python -m unittest discover tests  (no network, no Docker needed)"""
import dataclasses
import gzip
import hashlib
import inspect
import io
import json
import os
import ssl
import tempfile
import contextlib
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest import mock

from troubleshooter import anonymize, autotrace, cases, cli, config, engine, history, hosts, launcher, learn, links, llm, remedy, tools, watch, web, webpage
from troubleshooter.config import Settings
from troubleshooter.redact import clean, mask, strip_control
from troubleshooter.run import run


ONE = {"a": tools.Cluster("a", "/k/a", "ctx-a")}
TWO = {**ONE, "b": tools.Cluster("b", "/k/b", "ctx-b")}


class Masking(unittest.TestCase):
    def test_secrets_are_masked(self):
        for text, secret in [
            ("DB_PASSWORD=abc123", "abc123"), ('"MYSQL_ROOT_PASSWORD=hunter2",', "hunter2"),
            ('password: "a b c"', "a b c"), ('{"name":"API_TOKEN","value":"zz9"}', "zz9"),
            ("- name: DB_PASS\n  value: s3cret", "s3cret"), ("postgres://u:pw99@db:5432/x", "pw99"),
            ("Authorization: Bearer abcdefgh123", "abcdefgh123"), ("client-key-data: QUJD", "QUJD"),
            ('\\"password\\":\\"esc1\\"', "esc1"), ("curl -H 'X-Api-Key: k3y9' x", "k3y9"),
            ("-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----", "AAAA"),
            ("eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl", "c2lnbmF0dXJl"),
        ]:
            self.assertNotIn(secret, mask(text), text)

    def test_useful_values_survive(self):
        for text in ("secretName: tls-cert", "PASSWORD_FILE=/run/secrets/x", "Passed: 5 tests",
                     "ERROR connection refused to db:5432", "image: nginx:1.27"):
            self.assertEqual(mask(text), text)

    def test_terminal_codes_removed(self):
        self.assertEqual(strip_control("a\x1b[31mred\x1b[0m\x1b]0;title\x07b\x07"), "aredb")

    def test_long_output_keeps_the_end(self):
        out = clean("\n".join(f"line {i}" for i in range(5000)), 500)
        self.assertIn("line 4999", out)
        self.assertIn("lines cut", out)


class ThinkFiltering(unittest.TestCase):
    def test_split_tags(self):
        f = llm.ThinkFilter()
        out = "".join(f.feed(p) for p in ["Hi <th", "ink>secret</thi", "nk> there <", "b>"]) + f.flush()
        self.assertEqual(out, "Hi  there <b>")

    def test_strip(self):
        self.assertEqual(llm.strip_think("<think>x</think>answer"), "answer")
        self.assertEqual(llm.strip_think("reasoning</think>answer"), "answer")


class Arguments(unittest.TestCase):
    def setUp(self):
        self.box = tools.Toolbox(Settings(), clusters=ONE)

    def test_option_injection_refused(self):
        for bad in ("--privileged", "-v", "a b", "a;rm", "$(x)", "a/b", ""):
            with self.assertRaises(tools.BadInput):
                tools.name(bad)

    def test_docker_style_names_accepted(self):
        self.assertEqual(tools.name("uhu-bhr.13.3"), "uhu-bhr.13.3")

    def test_since(self):
        self.assertEqual(tools.since("1d"), "24h")
        with self.assertRaises(tools.BadInput):
            tools.since("--foo")

    def test_secrets_kind_refused(self):
        for kind in ("secrets", "secret", "Secrets", "secrets.v1"):
            with self.assertRaises(tools.BadInput):
                self.box.k8s_get(None, kind, None, None)
            with self.assertRaises(tools.BadInput):
                self.box.k8s_describe(None, kind, "x", None)
        for kind in ("pods,secrets", "secrets/x"):
            with self.assertRaises(tools.BadInput):
                self.box.k8s_get(None, kind, None, None)

    def test_one_cluster_needs_no_name(self):
        self.assertIn("ctx-a", self.box._kubectl(None, "get", "pods"))

    def test_active_context_is_the_default(self):
        box = tools.Toolbox(Settings(), clusters=TWO)
        with World(objects=[load("deployments", "web", ns="n"), rs(ns="n"), owned("p", ns="n")]).on():
            self.assertIn("ctx-a", box.k8s_delete_pod(None, "p", "n").argv)
            with self.assertRaises(tools.BadInput):
                box.k8s_delete_pod("nosuch", "p", "n")
            self.assertIn("ctx-b", box.k8s_delete_pod("b", "p", "n").argv)
            self.assertIn("cluster b", box.k8s_delete_pod("b", "p", "n").title)

    def test_switching_context(self):
        box = tools.Toolbox(Settings(), clusters=TWO)
        box.k8s_use_context("b")
        self.assertIn("ctx-b", box._kubectl(None, "get", "pods"))
        with self.assertRaises(tools.BadInput):
            box.k8s_use_context("nosuch")
        self.assertEqual(box.active, "b")

    def test_context_namespace_is_the_default(self):
        c = {"me": tools.Cluster("me", "", "me", server="http://x", namespace="team1")}
        box = tools.Toolbox(Settings(), clusters=c)
        with World(objects=[load("deployments", "web", ns="team1"), rs(ns="team1"), owned("p", ns="team1")]).on():
            self.assertIn("team1", box.k8s_delete_pod(None, "p", None).argv)

    def test_proxies_read_from_the_launcher(self):
        with mock.patch.dict(os.environ, {"KUBE_PROXIES": "a:b|1234|team1;c|99|", "KUBE_CURRENT": "c"}):
            found = tools.find_clusters("/none")
            box = tools.Toolbox(Settings(kube_dir="/none"))
        self.assertEqual(found["a-b"].server, "http://127.0.0.1:1234")
        self.assertEqual(found["a-b"].namespace, "team1")
        self.assertEqual(box.active, "c")

    def test_own_login_goes_through_the_proxy(self):
        c = {"me": tools.Cluster("me", "", "me", server="http://127.0.0.1:9")}
        box = tools.Toolbox(Settings(), clusters=c)
        argv = box._kubectl(None, "get", "pods")
        self.assertIn("http://127.0.0.1:9", argv)
        self.assertNotIn("--context", argv)

    def test_protected_namespace(self):
        box = tools.Toolbox(Settings(protected_names=("kube-system", "vmware-system-*")), clusters=ONE)
        for ns in ("kube-system", "vmware-system-csi"):
            for change in (lambda: box.k8s_delete_pod(None, "p", ns),
                           lambda: box.k8s_restart(None, "deployments", "d", ns),
                           lambda: box.k8s_scale(None, "deployments", "d", ns, 0)):
                with self.assertRaises(tools.BadInput):
                    change()

    def test_kube_errors_are_short(self):
        self.assertIn("expired", tools.kube_error('E1106 memcache.go noise\nerror: You must be logged in to the server (Unauthorized)'))
        self.assertEqual(tools.kube_error("noise\nUnable to connect"), "Unable to connect")

    def test_no_clusters_hides_k8s_tools(self):
        box = tools.Toolbox(Settings(), clusters={})
        self.assertFalse([n for n in box.tools if n.startswith("k8s") or n == "pod_check"])

    def test_unknown_argument_refused(self):
        with self.assertRaises(tools.BadInput):
            self.box.tools["docker_logs"].check({"container": "x", "shell": "sh"})

    def test_image_names(self):
        for bad in ("--privileged", "a b", "a;b", "$(x)"):
            with self.assertRaises(tools.BadInput):
                self.box.docker_images(bad)

    def test_net_test_arguments(self):
        for container, host, port in (("--x", "h", 80), ("c", "-h", 80), ("c", "h;id", 80), ("c", "h", 0), ("c", "h", 70000)):
            with self.assertRaises(tools.BadInput):
                self.box.container_net_test(container, host, port)

    def test_no_free_command_tool(self):
        self.assertFalse([n for n in self.box.tools if n in ("shell", "exec", "run", "bash")])

    def test_protected_never_changes(self):
        box = tools.Toolbox(Settings(protected_names=("troubleshooter", "db-*")))
        for target in ("troubleshooter", "db-1"):
            with self.assertRaises(tools.BadInput):
                box.docker_restart(target)

    def test_look_only_mode_has_no_change_tools(self):
        box = tools.Toolbox(Settings(allow_changes=False))
        self.assertFalse([t for t in box.tools.values() if t.change])


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        r = self.dir.name
        os.makedirs(f"{r}/apps/x")
        os.makedirs(f"{r}/etc")
        for p in ("apps/x/app.log", "apps/x/.env", "apps/x/tls.key", "etc/passwd"):
            with open(f"{r}/{p}", "w") as f:
                f.write("DB_PASSWORD=abc\nhello\n")
        os.symlink(f"{r}/etc/passwd", f"{r}/apps/x/link")
        self.box = tools.Toolbox(Settings(host_root=r, file_roots=("/apps",)))

    def tearDown(self):
        self.dir.cleanup()

    def test_allowed(self):
        self.assertIn("hello", self.box.read_file("/apps/x/app.log", None, None))

    def test_kubeconfig_never_read(self):
        with open(f"{self.dir.name}/apps/x/c.yaml", "w") as f:
            f.write("apiVersion: v1\nkind: Config\nusers: []\n")
        with self.assertRaises(tools.BadInput):
            self.box.read_file("/apps/x/c.yaml", None, None)

    def test_read_by_line_range(self):
        with open(f"{self.dir.name}/apps/x/big.py", "w") as f:
            f.write("".join(f"row{i}\n" for i in range(1, 1001)))
        one = self.box.read_file("/apps/x/big.py", None, None, 500, 502)
        self.assertEqual(one.splitlines()[0], "500: row500")
        self.assertIn("502: row502", one)
        first = self.box.read_file("/apps/x/big.py", None, None)
        self.assertIn("start_line=301", first)
        self.assertIn("700: row700", self.box.read_file("/apps/x/big.py", None, "row700"))

    def test_search_finds_code_and_skips_secrets(self):
        r = self.dir.name
        os.makedirs(f"{r}/apps/x/node_modules")
        for p, text in (("apps/x/main.py", "def charge_card():\n"), ("apps/x/node_modules/lib.js", "charge_card\n"),
                        ("apps/x/.env", "charge_card=1\n"), ("apps/x/tls.key", "charge_card\n"),
                        ("apps/x/kc.yaml", "kind: Config\ncharge_card\n")):
            with open(f"{r}/{p}", "w") as f:
                f.write(text)
        os.symlink(f"{r}/etc/passwd", f"{r}/apps/x/l.py")
        got = self.box.search_code("/apps/x", "charge_card", None)
        self.assertEqual(got, "/apps/x/main.py:1: def charge_card():")
        self.assertEqual(self.box.search_code("/apps/x", "hello", ".py"), "Nothing found in 1 files.")

    def test_search_stays_inside_roots(self):
        with self.assertRaises(tools.BadInput):
            self.box.search_code("/etc", "root", None)

    def test_refused(self):
        for path in ("/etc/passwd", "/apps/../etc/passwd", "/apps/x/.env", "/apps/x/tls.key", "/apps/x/link"):
            with self.assertRaises(tools.BadInput, msg=path):
                self.box.read_file(path, None, None)


class PastedText(unittest.TestCase):
    def test_secrets_in_pasted_text_are_masked(self):
        sess = engine.Session(Settings(llm_url="http://x", llm_model="m", kube_dir="/none"), UI())
        with mock.patch.object(llm, "chat", lambda *a, **k: ({"role": "assistant", "content": "ok"}, "stop")):
            sess.ask("DB_PASSWORD=hunter22")
        self.assertNotIn("hunter22", str(sess.messages))


class UI:
    who = "pat"

    def __init__(self, approve=False):
        self.answer, self.asked, self.notices, self.steps = approve, [], [], []
        self.changes, self.refusals = [], []

    def text(self, t): pass
    def step(self, t): self.steps.append(t)
    def notice(self, t): self.notices.append(t)

    def approve(self, title, reason, command, change=None):
        self.asked.append(command)
        self.changes.append(change)
        return self.answer

    def refused(self, title, why, instead):
        self.refusals.append((title, why, instead))


def call(tool, **args):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}


class World:
    """A pretend Docker host and cluster. It answers the commands the fix tools run, changes its state when one
    of them changes something, and remembers those in `ran`. Used in place of run()."""

    def __init__(self, containers=(), objects=(), services=None, deny=()):
        self.containers = {c["Name"].lstrip("/"): c for c in containers}
        self.objects = {(kind, (o["metadata"].get("namespace") or ""), o["metadata"]["name"]): o for kind, o in objects}
        self.services = dict(services or {})    # name -> {"replicas": n or None for global, "running": n, "update": ""}
        self.deny = set(deny)                   # what the cluster refuses: "delete", "scale", "patch"
        self.ran, self.asked = [], []           # commands that changed something; every command
        self.after = {}                         # container -> the state a start or restart leaves it in
        self.fail = set()                       # commands (first two words) that fail when run
        self.root, self.images = "", set()      # where the host's files are; the images it has
        self.dry_also = []                      # more lines a compose dry run prints
        self.helpers = []                       # every docker run of a helper, as it was asked

    def __call__(self, argv, timeout=30, parsed=False, data=None):
        self.asked.append(list(argv))
        if argv[:2] == ["docker", "run"] and "/docker-compose" in argv:
            return self.compose(argv, data)
        if argv[0] == "docker":
            return self.docker(argv[1:])
        if argv[0] == "kubectl":
            return self.kubectl(argv[6:])
        return reply(True, "")

    @staticmethod
    def sum_of(service):
        return hashlib.sha256(json.dumps(service, sort_keys=True).encode()).hexdigest()

    def compose(self, argv, data):
        """The host's own docker compose, as a fix asks it from a helper container. A compose file is written as
        JSON in these tests (which is YAML too), so it can be read here without a YAML reader."""
        self.helpers.append(list(argv))
        i = argv.index("-p")
        project, file, args = argv[i + 1], argv[i + 3], argv[i + 6:]
        try:
            if file == "-":
                doc = json.loads(data.decode())
            else:
                with open(self.root + file) as f:
                    doc = json.loads(f.read())
            services = doc["services"]
        except (OSError, ValueError, KeyError, AttributeError):
            return reply(False, "validating compose file\nyaml: line 3: did not find expected key")
        if args[:2] == ["config", "--hash"]:
            return reply(True, f"{args[2]} {self.sum_of(services[args[2]])}") if args[2] in services else reply(False, f"no such service: {args[2]}")
        if args[:3] == ["config", "--format", "json"]:
            return reply(True, json.dumps({"name": project, "services": services}))
        dry = args[0] == "--dry-run"
        service = args[-1]
        names = [n for n, c in self.containers.items() if (c["Config"]["Labels"].get("com.docker.compose.project"),
                                                           c["Config"]["Labels"].get("com.docker.compose.service")) == (project, service)]
        if dry:
            if "compose dry" in self.fail:
                return reply(False, "unknown flag: --dry-run")
            return reply(True, "\n".join([f" DRY-RUN MODE -  Container {n}  Recreate\n DRY-RUN MODE -  Container abc123_{n}  Starting"
                                          for n in names] + self.dry_also))
        self.ran.append(["docker", "compose", *args])
        if "compose up" in self.fail:
            return reply(False, "Error response from daemon: Bind for 0.0.0.0:7443 failed: port is already allocated")
        for n in names:
            c = self.containers[n]
            c["Id"] = self.sum_of(services[service])[:12] + "1" * 52
            c["Config"]["Image"], c["RestartCount"] = services[service].get("image"), 0
            c["Config"]["Labels"]["com.docker.compose.config-hash"] = self.sum_of(services[service])
            c["State"] = {"Status": self.after.get(n, "running"), "ExitCode": 0, "OOMKilled": False}
        return reply(True, "")

    def docker(self, a):
        if a[:2] == ["image", "inspect"]:
            return reply(True, "sha256:abc") if a[-1] in self.images else reply(False, f"Error response from daemon: No such image: {a[-1]}")
        if a[:3] == ["inspect", "--type", "container"] and len(a) > 4:
            return reply(True, json.dumps([self.containers[n] for n in a[3:] if n in self.containers]))
        if a[:3] == ["inspect", "--type", "container"]:
            c = self.containers.get(a[3])
            return reply(True, json.dumps([c])) if c else reply(False, f"Error response from daemon: No such container: {a[3]}")
        if a[:2] == ["ps", "--format"]:
            return reply(True, "\n".join(n for n, c in self.containers.items() if c["State"]["Status"] == "running"))
        if a[0] in ("restart", "start", "stop") and len(a) == 2:
            self.ran.append(["docker", *a])
            if " ".join(a[:1]) in self.fail:
                return reply(False, f"Error response from daemon: cannot {a[0]} container {a[1]}")
            state = self.containers[a[1]]["State"]
            state["Status"] = "exited" if a[0] == "stop" else self.after.get(a[1], "running")
            return reply(True, a[1])
        if a[:2] == ["ps", "-a"]:
            return reply(True, "\n".join(json.dumps({
                "Names": n, "State": c["State"]["Status"], "Image": "img",
                "Status": "Up 2 minutes" if c["State"]["Status"] == "running" else f"Exited ({c['State'].get('ExitCode', 0)}) 1 minute ago"})
                for n, c in self.containers.items()))
        if a[0] == "info":
            return reply(True, "inactive false")
        if a[:2] == ["service", "inspect"]:
            v = self.services.get(a[2])
            if v is None:
                return reply(False, f"Error: no such service: {a[2]}")
            if "--format" in a:
                return reply(True, v.get("update", ""))
            mode = {"Global": {}} if v["replicas"] is None else {"Replicated": {"Replicas": v["replicas"]}}
            return reply(True, json.dumps([{"Spec": {"Name": a[2], "Mode": mode, "UpdateConfig": v.get("config", {})},
                                            "UpdateStatus": {"State": v.get("update", "")}}]))
        if a[:2] == ["service", "ls"]:
            return reply(True, "\n".join(f"{n} {v.get('running', v['replicas'])}/{v['replicas']}" for n, v in self.services.items()))
        if a[:2] == ["service", "scale"]:
            self.ran.append(["docker", *a])
            name, count = a[-1].split("=")
            self.services[name].update(replicas=int(count), running=int(count))
            return reply(True, "scaled")
        if a[:2] == ["service", "update"]:
            self.ran.append(["docker", *a])
            return reply(True, a[-1])
        return reply(True, "")

    def kubectl(self, a):
        def flag(name):
            return a[a.index(name) + 1] if name in a else None
        ns, dry = flag("-n") or "", "--dry-run=server" in a
        if a[:2] == ["get", "--raw"]:   # only asked to tell a Supervisor from a workload cluster: this is no Supervisor
            return reply(False, "Error from server (NotFound): the server could not find the requested resource")
        if a[0] == "get":
            words = [x for i, x in enumerate(a[1:], 1) if not x.startswith("-") and a[i - 1] not in ("-n", "-o", "-l")]
            kind = {"pod": "pods", "replicaset": "replicasets"}.get(words[0], words[0])
            if len(words) > 1:
                o = self.objects.get((kind, ns, words[1]))
                return reply(True, json.dumps(o)) if o else reply(False, f'Error from server (NotFound): {kind} "{words[1]}" not found')
            want = dict(x.split("=") for x in (flag("-l") or "").split(",") if x)
            items = [o for (k, n, _), o in self.objects.items() if k == kind and (not ns or n == ns)
                     and all((o["metadata"].get("labels") or {}).get(x) == y for x, y in want.items())]
            return reply(True, json.dumps({"items": items}))
        if a[:2] == ["auth", "can-i"]:
            return reply(False, "no") if a[2] in self.deny else reply(True, "yes")
        if a[0] in ("delete", "scale") and a[0] in self.deny:
            return reply(False, f"Error from server (Forbidden): this login cannot {a[0]} that in namespace {ns}")
        if a[0] == "delete":
            if not dry:
                self.ran.append(["kubectl", *a])
                self.objects.pop(("pods", ns, a[2]), None)
            return reply(True, f'pod "{a[2]}" deleted' + (" (server dry run)" if dry else ""))
        if a[0] == "scale":
            kind, name = a[1].split("/")
            count = int(next(x for x in a if x.startswith("--replicas=")).split("=")[1])
            if not dry:
                self.ran.append(["kubectl", *a])
                o = self.objects[(kind, ns, name)]
                o["spec"]["replicas"] = count
                o["status"].update(readyReplicas=count, updatedReplicas=count)
            return reply(True, "scaled" + (" (server dry run)" if dry else ""))
        if a[:2] == ["rollout", "restart"]:
            self.ran.append(["kubectl", *a])
            return reply(True, "restarted")
        if a[:2] == ["rollout", "undo"]:
            if "rollout" in self.deny:
                return reply(False, "error: failed restoring revision: admission webhook denied the request: change freeze")
            kind, name = a[2].split("/")
            to = next(x for x in a if x.startswith("--to-revision=")).split("=")[1]
            if not dry:
                self.ran.append(["kubectl", *a])
                o = self.objects[(kind, ns, name)]
                sets = [s for (k, n, _), s in self.objects.items() if k == "replicasets" and n == ns
                        and any(r.get("uid") == o["metadata"]["uid"] for r in s["metadata"].get("ownerReferences") or [])]
                top = str(max(int(s["metadata"]["annotations"][tools.REVISION]) for s in sets) + 1)
                then = next(s for s in sets if s["metadata"]["annotations"][tools.REVISION] == to)
                template = json.loads(json.dumps(then["spec"]["template"]))
                template["metadata"]["labels"].pop("pod-template-hash", None)
                o["spec"]["template"] = template
                o["metadata"]["annotations"][tools.REVISION] = then["metadata"]["annotations"][tools.REVISION] = top
                for (k, n, _), pod in list(self.objects.items()):   # the pods of the version left behind are taken away
                    if k == "pods" and n == ns and (pod["metadata"].get("labels") or {}).get("pod-template-hash") not in (
                            None, then["metadata"]["labels"]["pod-template-hash"]):
                        del self.objects[(k, n, pod["metadata"]["name"])]
                o["status"].update(readyReplicas=o["spec"]["replicas"], updatedReplicas=o["spec"]["replicas"])
            return reply(True, "rolled back" + (" (server dry run)" if dry else ""))
        if a[0] in ("cordon", "uncordon"):
            if a[0] in self.deny:
                return reply(False, f'Error from server (Forbidden): nodes "{a[1]}" is forbidden')
            if not dry:
                self.ran.append(["kubectl", *a])
                spec = self.objects[("nodes", "", a[1])]["spec"]
                spec["unschedulable"] = a[0] == "cordon"
                spec["taints"] = [x for x in spec.get("taints") or [] if x["key"] != tools.UNSCHEDULABLE] + (
                    [{"key": tools.UNSCHEDULABLE, "effect": "NoSchedule", "timeAdded": kube_time(0)}] if a[0] == "cordon" else [])
            return reply(True, f"node/{a[1]} {a[0]}ed" + (" (server dry run)" if dry else ""))
        return reply(True, "")

    def on(self):
        """Patch every place a fix tool or the fix module runs a command."""
        stack = contextlib.ExitStack()
        for module in (tools, remedy):
            stack.enter_context(mock.patch.object(module, "run", self))
        return stack


def box_of(name, state="running", code=0, oom=False, labels=None, health=None, restarts=0):
    """A container as docker inspect shows it."""
    st = {"Status": state, "ExitCode": code, "OOMKilled": oom}
    if health:
        st["Health"] = {"Status": health}
    return {"Id": (name * 12)[:12] + "0" * 52, "Name": "/" + name, "RestartCount": restarts, "State": st,
            "Config": {"Labels": labels or {}}, "HostConfig": {"RestartPolicy": {"Name": "no"}}}


def composed(name, text, folder="/apps/shop", file="compose.yaml", project="shop", state="running", **labels):
    """A container as docker compose made it from a compose file (written as JSON: see World.compose)."""
    service = json.loads(text)["services"][name]
    c = box_of(name, state, labels={"com.docker.compose.project": project, "com.docker.compose.service": name,
                                    "com.docker.compose.project.working_dir": folder,
                                    "com.docker.compose.project.config_files": f"{folder}/{file}",
                                    "com.docker.compose.config-hash": World.sum_of(service), **labels})
    c["Config"]["Image"] = service.get("image")
    return c


def load(kind, name, want=3, ready=None, ns="shop", new=None, spec=None, generation=1, seen=None):
    """A deployment, statefulset or daemonset. ready: pods ready; new: pods on the newest version."""
    ready = want if ready is None else ready
    new = want if new is None else new
    status = {"observedGeneration": generation if seen is None else seen}
    if kind == "daemonsets":
        status.update(desiredNumberScheduled=want, numberReady=ready, updatedNumberScheduled=new)
        body = {}
    else:
        status.update(readyReplicas=ready, updatedReplicas=new)
        body = {"replicas": want}
    return kind, {"metadata": {"name": name, "namespace": ns, "uid": f"uid-{name}", "generation": generation},
                  "spec": {**body, "selector": {"matchLabels": {"app": name}}, **(spec or {})}, "status": status}


def owned(name, owner=("ReplicaSet", "web-abc"), ready=True, ns="shop", app="web", waiting=None):
    """A pod with a controller. owner=None: a bare pod."""
    state = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
    meta = {"name": name, "namespace": ns, "uid": f"uid-{name}", "labels": {"app": app}}
    if owner:
        meta["ownerReferences"] = [{"kind": owner[0], "name": owner[1], "controller": True}]
    return "pods", {"metadata": meta, "spec": {},
                    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
                               "containerStatuses": [{"name": "app", "ready": ready, "restartCount": 0, "state": state}]}}


def rs(name="web-abc", deployment="web", ns="shop"):
    return "replicasets", {"metadata": {"name": name, "namespace": ns,
                                        "ownerReferences": [{"kind": "Deployment", "name": deployment, "controller": True}]}}


def kube_time(ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))


def template(image, env=None, restarted=None, args=None, app="web"):
    """A pod template. restarted: the time a rolling restart wrote into it."""
    box = {"name": "app", "image": image, "env": [{"name": k, "value": v} for k, v in (env or {}).items()]}
    if args:
        box["args"] = list(args)
    meta = {"labels": {"app": app}}
    if restarted:
        meta["annotations"] = {"kubectl.kubernetes.io/restartedAt": restarted}
    return {"metadata": meta, "spec": {"containers": [box]}}


def versions(*templates, name="web", ns="shop", ready=3, new=None, spec=None, marks=None, made=None, owner=None):
    """A deployment and a replicaset for each of its versions, oldest first: the last one runs now.
    made: how long ago each first ran, in seconds; marks: labels put on the deployment by whatever keeps it."""
    kind, d = load("deployments", name, want=3, ready=ready, ns=ns, new=new,
                   spec={"template": json.loads(json.dumps(templates[-1])), **(spec or {})})
    d["metadata"].update(annotations={tools.REVISION: str(len(templates))}, labels=dict(marks or {}))
    if owner:
        d["metadata"]["ownerReferences"] = [{"kind": owner[0], "name": owner[1], "controller": True}]
    out = [(kind, d)]
    for n, body in enumerate(templates, 1):
        kept = json.loads(json.dumps(body))
        kept["metadata"]["labels"]["pod-template-hash"] = f"h{n}"
        out.append(("replicasets", {
            "metadata": {"name": f"{name}-h{n}", "namespace": ns, "labels": {"app": name, "pod-template-hash": f"h{n}"},
                         "annotations": {tools.REVISION: str(n)},
                         "creationTimestamp": kube_time((made or [(len(templates) - n + 1) * 86400] * len(templates))[n - 1]),
                         "ownerReferences": [{"kind": "Deployment", "name": name, "uid": d["metadata"]["uid"], "controller": True}]},
            "spec": {"template": kept}}))
    return out


def node(name="n1", cordoned=3 * 86400, ready="True", pressure=(), taints=(), by="kubectl", marks=None, timed=True):
    """A node. cordoned: how long ago, in seconds, or None for a node that takes pods; by: what set that."""
    spec, fields = {}, []
    if cordoned is not None:
        spec = {"unschedulable": True, "taints": [{"key": tools.UNSCHEDULABLE, "effect": "NoSchedule",
                                                   **({"timeAdded": kube_time(cordoned)} if timed else {})}]}
        if by:
            fields = [{"manager": by, "time": kube_time(cordoned), "fieldsV1": {"f:spec": {"f:unschedulable": {}}}}]
    spec.setdefault("taints", []).extend({"key": k, "effect": "NoSchedule"} for k in taints)
    found = [{"type": "Ready", "status": ready}] + [{"type": k, "status": "True"} for k in pressure]
    return "nodes", {"metadata": {"name": name, "uid": f"uid-{name}", "annotations": dict(marks or {}), "managedFields": fields},
                     "spec": spec, "status": {"conditions": found}}


def waiting_pod(name, ns="shop"):
    """A pod no node fits."""
    return "pods", {"metadata": {"name": name, "namespace": ns, "uid": f"uid-{name}", "labels": {}}, "spec": {},
                    "status": {"phase": "Pending", "conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}]}}


def machine(name, phase="Running", going=False, ns="team-a"):
    meta = {"name": name, "namespace": ns, "labels": {}}
    if going:
        meta["deletionTimestamp"] = kube_time(60)
    return tools.VKS_KINDS["machines"], {"metadata": meta, "status": {"phase": phase, "nodeRef": {"name": name}}}


def shop(ready=3, **more):
    """Deployment web with its replica set and one pod, web-1."""
    return [load("deployments", "web", ready=ready, **more), rs(), owned("web-1")]


class Gate(unittest.TestCase):
    def go(self, replies, ui, **kw):
        s = Settings(llm_url="http://x", llm_model="m", kube_dir="/none", log_dir=tempfile.mkdtemp(), fix_watch_minutes=0, **kw)
        it = iter(replies)
        sess = engine.Session(s, ui)
        world = World([box_of("web"), box_of("troubleshooter")])
        with mock.patch.object(llm, "chat", lambda *a, **k: (next(it), "stop")), world.on():
            sess.ask("q")
        return sess, world

    def done(self):
        return {"role": "assistant", "content": "finished"}

    def test_declined_change_never_runs(self):
        ui = UI(False)
        sess, world = self.go([call("docker_restart", container="web", reason="r"), self.done()], ui)
        self.assertEqual(ui.asked, ["docker restart web"])
        self.assertEqual(world.ran, [])
        self.assertIn("declined", [m for m in sess.messages if m["role"] == "tool"][0]["content"])
        self.assertEqual(remedy.records(sess.s), [])

    def test_approved_change_runs_exactly(self):
        ui = UI(True)
        _, world = self.go([call("docker_restart", container="web", reason="r"), self.done()], ui)
        self.assertEqual(world.ran, [["docker", "restart", "web"]])

    def test_protected_never_reaches_approval(self):
        ui = UI(True)
        _, world = self.go([call("docker_stop", container="troubleshooter", reason="r"), self.done()],
                           ui, protected_names=("troubleshooter",))
        self.assertEqual(ui.asked, [])
        self.assertEqual(world.asked, [])

    def test_bad_calls_return_errors_to_the_model(self):
        ui = UI()
        bad = call("nope")
        broken = call("docker_logs")
        broken["tool_calls"][0]["function"]["arguments"] = "{not json"
        sess, _ = self.go([bad, broken, self.done()], ui)
        got = [m["content"] for m in sess.messages if m["role"] == "tool"]
        self.assertIn("No such tool", got[0])
        self.assertIn("not valid JSON", got[1])

    def test_step_limit_ends_with_a_summary(self):
        ui = UI()
        replies = [call("docker_logs", container=f"c{i}") for i in range(3)] + [self.done()]
        sess, _ = self.go(replies, ui, max_steps=3)
        self.assertEqual(sess.messages[-1]["content"], "finished")
        self.assertTrue(ui.notices)

    def test_time_limit_ends_with_a_summary(self):
        ui = UI()
        sess, _ = self.go([self.done()], ui, max_seconds=-1)
        self.assertEqual(sess.messages[-1]["content"], "finished")
        self.assertTrue(ui.notices)

    def test_model_failure_keeps_conversation_usable(self):
        ui = UI()
        sess = engine.Session(Settings(llm_url="http://x", llm_model="m", kube_dir="/none"), ui)
        with mock.patch.object(llm, "chat", side_effect=llm.LLMError("down")):
            sess.ask("q")
        self.assertEqual(sess.messages[-1]["role"], "assistant")
        self.assertEqual(ui.notices, ["down"])

    def test_old_output_dropped_when_too_long(self):
        sess = engine.Session(Settings(max_context_chars=100, kube_dir="/none"), UI())
        sess.messages += [{"role": "tool", "tool_call_id": "1", "content": "x" * 5000}]
        sess._trim()
        self.assertEqual(sess.messages[-1]["content"], engine.STUB)


class CertSetting(unittest.TestCase):
    def test_on_and_off(self):
        off = llm._ssl_context(Settings(llm_url="https://x", llm_verify_tls=False))
        on = llm._ssl_context(Settings(llm_url="https://x", llm_verify_tls=True))
        self.assertEqual(off.verify_mode, ssl.CERT_NONE)
        self.assertEqual(on.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(on.check_hostname)
        self.assertIsNone(llm._ssl_context(Settings(llm_url="http://x")))

    def test_missing_ca_file_is_explained(self):
        with self.assertRaises(llm.LLMError):
            llm._ssl_context(Settings(llm_url="https://x", llm_verify_tls=True, llm_ca_file="/none"))


class Retry(unittest.TestCase):
    def test_waits_out_busy_then_gives_up(self):
        s = Settings(llm_url="http://x", llm_model="m", llm_busy_wait=10)
        waits = []
        with mock.patch.object(llm, "_once", side_effect=llm.Busy("busy")):
            with self.assertRaises(llm.LLMError):
                llm.chat(s, [], on_wait=waits.append, sleep=lambda n: None)
        self.assertEqual(len(waits), 1)

    def test_gpt5_parameters(self):
        body = llm._body(Settings(llm_model="gpt-5.4", llm_reasoning="off"), [], None)
        self.assertIn("max_completion_tokens", body)
        self.assertNotIn("max_tokens", body)
        self.assertEqual(body["reasoning_effort"], "none")  # gpt-5.4 refuses "minimal"

    def test_first_gpt5_still_says_minimal(self):
        body = llm._body(Settings(llm_model="gpt-5", llm_reasoning="off"), [], None)
        self.assertEqual(body["reasoning_effort"], "minimal")

    def test_404_says_where_and_what_the_server_said(self):
        s = Settings(llm_url="https://gw/v1", llm_model="gpt-5.4")
        text = llm._explain(404, '{"error": {"message": "The model gpt-5.4 does not exist"}}', s, "/chat/completions")
        self.assertIn("https://gw/v1/chat/completions", text)
        self.assertIn("does not exist", text)

    def test_server_reason_is_masked(self):
        text = llm._explain(401, '{"error": "bad api_key=sk-abcdefghijklmnopqrstuvwxyz"}', Settings())
        self.assertNotIn("abcdefghijklmnop", text)

    def test_reasoning_refusal_says_which_setting(self):
        s = Settings(llm_model="gpt-5.4", llm_reasoning="high")
        detail = '{"error": {"message": "Function tools with reasoning_effort are not supported for gpt-5.4"}}'
        self.assertIn("Leave llm-reasoning empty", llm._explain(400, detail, s))

    def test_check_goes_on_when_the_model_list_is_missing(self):
        def missing(s):
            err = llm.LLMError("Not found")
            err.code = 404
            raise err
        called = {"overview": True}
        out = io.StringIO()
        with mock.patch.object(llm, "models", missing), mock.patch.object(llm, "context_tokens", lambda s: None), \
                mock.patch.object(llm, "chat", lambda *a, **k: ({"tool_calls": [called]}, "tool_calls")), \
                redirect_stdout(out):
            cli.check(Settings(llm_url="https://gw/v1", llm_model="gpt-5.4"))
        self.assertIn("[warn] Model list", out.getvalue())
        self.assertIn("[ok] Tool calling", out.getvalue())


class Answer(io.BytesIO):
    """What a made-up server sends back, read the way a reply from urlopen is."""

    def __init__(self, said):
        super().__init__(said if isinstance(said, bytes) else json.dumps(said).encode())
        self.headers = {"Content-Type": "application/json"}


class ModelLogin(unittest.TestCase):
    """A model server that wants a login first: a client id and secret buy an access token (llm-token-url)."""
    LOGIN, MODEL = "https://login.example/oauth2/token", "https://gpt.example/v1"
    S = dict(llm_url=MODEL, llm_model="gpt-5.4", llm_token_url=LOGIN, llm_token_scope="models:use",
             llm_client_id="tracer-client", llm_client_secret="s3cr3t-value")

    def setUp(self):
        llm._tokens.clear()
        self.sent, self.notes, self.given, self.lasts, self.now, self.code = [], [], 0, 3600, 1000.0, 401
        self.refused = lambda token: False   # the tokens the model server will not take
        self.login_says = []                 # (status, reply) for the next logins, before the usual answer
        for target, name, new in ((llm.urllib.request, "urlopen", self.server), (llm, "note", self.notes.append),
                                  (llm.time, "time", lambda: self.now)):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(llm._tokens.clear)

    def no(self, url, code, said):
        return llm.urllib.error.HTTPError(url, code, "refused", {}, Answer(said))

    def server(self, req, timeout=None, context=None):
        url = req.full_url
        if url == self.LOGIN:
            form = dict(llm.urllib.parse.parse_qsl(req.data.decode(), keep_blank_values=True))
            self.sent.append(("login", form, req.get_header("Content-type"), context))
            if self.login_says:
                code, said = self.login_says.pop(0)
                if code != 200:
                    raise self.no(url, code, said)
                return Answer(said)
            self.given += 1
            lasts = {"expires_in": self.lasts} if self.lasts else {}
            return Answer({"access_token": f"token-{self.given}", "token_type": "bearer", **lasts})
        token = (req.get_header("Authorization") or "").replace("Bearer ", "")
        self.sent.append(("model", url, token))
        if self.refused(token):
            raise self.no(url, self.code, {"error": {"message": "This token is not valid any more"}})
        if url.endswith("/models"):
            return Answer({"data": [{"id": "gpt-5.4"}]})
        return Answer({"choices": [{"message": {"content": "ready"}, "finish_reason": "stop"}]})

    def logins(self):
        return [x for x in self.sent if x[0] == "login"]

    def tokens(self):
        return [x[2] for x in self.sent if x[0] == "model"]

    def test_a_fixed_key_goes_as_before_and_nobody_logs_in(self):
        llm.models(Settings(llm_url=self.MODEL, llm_model="gpt-5.4", llm_api_key="fixed-key"))
        llm.models(Settings(llm_url=self.MODEL, llm_model="gpt-5.4"))
        self.assertEqual((self.tokens(), self.logins(), self.notes), (["fixed-key", ""], [], []))

    def test_it_logs_in_once_and_sends_the_token_with_every_call(self):
        s = Settings(**self.S)
        self.assertEqual(llm.models(s), ["gpt-5.4"])
        message, _ = llm.chat(s, [{"role": "user", "content": "Say ready."}])
        self.assertEqual(message["content"], "ready")
        (_, form, kind, _), = self.logins()
        self.assertEqual(form, {"grant_type": "client_credentials", "scope": "models:use",
                                "client_id": "tracer-client", "client_secret": "s3cr3t-value"})
        self.assertEqual(kind, "application/x-www-form-urlencoded")
        self.assertEqual(self.tokens(), ["token-1", "token-1"])
        self.assertEqual(self.notes, ["Logged in for the model and got a new access token, good for 60 minutes."])

    def test_no_scope_is_sent_when_none_is_set(self):
        llm.models(Settings(**{**self.S, "llm_token_scope": ""}))
        self.assertNotIn("scope", self.logins()[0][1])

    def test_it_logs_in_again_a_minute_before_the_token_ends(self):
        s = Settings(**self.S)
        for after, want in ((0, "token-1"), (3530, "token-1"), (3541, "token-2"), (3600, "token-2")):
            self.now = 1000.0 + after
            llm.models(s)
            self.assertEqual(self.tokens()[-1], want, after)

    def test_a_short_token_is_used_for_half_its_life(self):
        self.lasts = 60
        s = Settings(**self.S)
        for after, want in ((0, "token-1"), (29, "token-1"), (31, "token-2")):
            self.now = 1000.0 + after
            llm.models(s)
            self.assertEqual(self.tokens()[-1], want, after)
        self.assertIn("good for 60 seconds.", self.notes[0])

    def test_a_token_the_model_refuses_is_replaced_and_the_same_call_sent_again(self):
        self.lasts = 0   # this login server does not say how long a token lasts
        s = Settings(**self.S)
        for self.code in (401, 403):
            llm._tokens.clear()
            del self.sent[:], self.notes[:]
            first, self.refused = f"token-{self.given + 1}", lambda token: False
            llm.models(s)
            self.now += 86400 * 30   # never replaced by the clock: nobody said when it ends
            llm.models(s)
            self.assertEqual(len(self.logins()), 1)
            self.refused = lambda token: token == first
            self.assertEqual(llm.models(s), ["gpt-5.4"])
            self.assertEqual(self.tokens(), [first, first, first, f"token-{self.given}"])
            self.assertEqual(len(self.logins()), 2)
            self.assertIn("the login server does not say for how long.", self.notes[0])
            llm.models(s)
            self.assertEqual((len(self.logins()), self.tokens()[-1]), (2, f"token-{self.given}"))   # the new one is kept

    def test_a_fresh_token_refused_is_said_and_not_tried_for_ever(self):
        self.refused, self.code = lambda token: True, 403
        with self.assertRaises(llm.LLMError) as e:
            llm.models(Settings(**self.S))
        self.assertEqual((e.exception.code, len(self.logins()), self.tokens()), (403, 2, ["token-1", "token-2"]))
        self.assertIn("refused a fresh access token (HTTP 403)", str(e.exception))
        self.assertIn("llm-token-scope (models:use)", str(e.exception))
        self.assertIn("not valid any more", str(e.exception))
        self.assertNotIn("LLM_API_KEY", str(e.exception))

    def test_any_other_answer_from_the_model_brings_no_new_login(self):
        self.refused, self.code = lambda token: True, 404
        with self.assertRaises(llm.LLMError):
            llm.models(Settings(**self.S))
        self.assertEqual((len(self.logins()), self.tokens()), (1, ["token-1"]))

    def test_two_calls_refused_with_the_same_token_make_one_login(self):
        s = Settings(**self.S)
        old = llm._token(s)
        self.assertEqual([llm._token(s, refused=old), llm._token(s, refused=old)], ["token-2", "token-2"])
        self.assertEqual(len(self.logins()), 2)

    def test_many_calls_at_once_make_one_login(self):
        s, got = Settings(**self.S), []
        workers = [threading.Thread(target=lambda: got.append(llm.models(s))) for _ in range(8)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        self.assertEqual((len(got), len(self.logins()), set(self.tokens())), (8, 1, {"token-1"}))

    def test_a_missing_id_or_secret_is_said_before_anything_is_sent(self):
        for gone in ("llm_client_id", "llm_client_secret"):
            with self.assertRaises(llm.LLMError) as e:
                llm.models(Settings(**{**self.S, gone: ""}))
            self.assertIn("LLM_CLIENT_ID or LLM_CLIENT_SECRET is missing in .env", str(e.exception))
        self.assertEqual(self.sent, [])

    def test_a_refused_login_names_what_to_check_and_never_the_secret(self):
        self.login_says = [(401, {"error": "invalid_client", "error_description": "Client authentication failed"})]
        with self.assertRaises(llm.LLMError) as e:
            llm.models(Settings(**self.S))
        said = str(e.exception)
        for part in ("refused (HTTP 401)", self.LOGIN, "LLM_CLIENT_ID", "LLM_CLIENT_SECRET", "llm-token-scope (models:use)",
                     "invalid_client Client authentication failed"):
            self.assertIn(part, said)
        self.assertNotIn("s3cr3t-value", said)
        self.assertNotIsInstance(e.exception, llm.Busy)
        self.assertEqual((self.tokens(), self.notes), ([], []))   # the model server was never asked

    def test_a_login_server_in_trouble_is_waited_out(self):
        self.login_says = [(503, {"error": "temporarily_unavailable"})]
        waits = []
        message, _ = llm.chat(Settings(**self.S), [{"role": "user", "content": "Say ready."}],
                              on_wait=waits.append, sleep=lambda n: None)
        self.assertEqual((message["content"], len(waits), len(self.logins())), ("ready", 1, 2))
        self.assertIn("The login server for the model had a problem (HTTP 503).", waits[0])

    def test_a_login_reply_without_a_token_names_its_fields_and_not_what_is_in_them(self):
        self.login_says = [(200, {"id_token": "kept-out-of-sight", "why": "wrong grant"})]
        with self.assertRaises(llm.LLMError) as e:
            llm.models(Settings(**self.S))
        self.assertIn("answered without an access_token. It sent: id_token, why.", str(e.exception))
        self.assertNotIn("kept-out-of-sight", str(e.exception))
        self.assertEqual(self.tokens(), [])

    def test_a_login_address_that_is_a_web_page_is_said(self):
        self.login_says = [(200, b"<html>Sign in</html>")]
        with self.assertRaises(llm.LLMError) as e:
            llm.models(Settings(**self.S))
        self.assertIn("did not answer with JSON. Is llm-token-url the token address?", str(e.exception))
        self.login_says = [(404, {"error": "no such page"})]
        with self.assertRaises(llm.LLMError) as e:
            llm.models(Settings(**self.S))
        self.assertIn(f"Not found (HTTP 404) at the login address {self.LOGIN}. Check llm-token-url.", str(e.exception))
        self.assertNotIn("LLM_CLIENT_ID", str(e.exception))

    def test_the_learn_model_on_another_server_gets_neither_the_login_nor_the_token(self):
        other = config.for_learning(Settings(**self.S, learn_llm_url="http://vllm.example/v1", learn_llm_model="nemotron"))
        llm.models(other)
        self.assertEqual(self.sent, [("model", "http://vllm.example/v1/models", "")])
        same = config.for_learning(Settings(**self.S, learn_llm_model="gpt-5.4-mini"))
        self.assertEqual((same.llm_url, same.llm_token_url), (self.MODEL, self.LOGIN))

    def test_the_id_and_secret_are_never_in_a_printout_of_the_settings(self):
        shown = repr(Settings(**self.S))
        self.assertNotIn("s3cr3t-value", shown)
        self.assertNotIn("tracer-client", shown)

    def test_the_login_server_certificate_follows_the_same_setting_as_the_model_server(self):
        llm.models(Settings(**self.S, llm_verify_tls=True))
        self.assertEqual(self.logins()[0][3].verify_mode, ssl.CERT_REQUIRED)
        llm._tokens.clear()
        llm.models(Settings(**{**self.S, "llm_url": "http://vllm.example/v1"}))   # a plain model address, an https login
        self.assertEqual(self.logins()[1][3].verify_mode, ssl.CERT_NONE)

    def test_the_settings_come_from_compose_and_env(self):
        env = {"LLM_TOKEN_URL": self.LOGIN, "LLM_TOKEN_SCOPE": "models:use",
               "LLM_CLIENT_ID": "tracer-client", "LLM_CLIENT_SECRET": "s3cr3t-value"}
        with mock.patch.dict(os.environ, env):
            s = config.load()
        self.assertEqual((s.llm_token_url, s.llm_token_scope, s.llm_client_id, s.llm_client_secret), tuple(env.values()))
        with mock.patch.dict(os.environ):
            for name in env:
                os.environ.pop(name, None)
            self.assertEqual(config.load().llm_token_url, "")   # the default: no login
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "compose.example.yaml"), encoding="utf-8") as f:
            example = f.read()
        for line in ('llm-token-url:   &llm-token-url ""', 'llm-token-scope: &llm-token-scope ""',
                     "LLM_TOKEN_URL: *llm-token-url", "LLM_TOKEN_SCOPE: *llm-token-scope"):
            self.assertIn(line, example)

    def test_check_shows_the_login_and_how_long_a_token_lasts(self):
        out = io.StringIO()
        with mock.patch.object(llm, "chat", lambda *a, **k: ({"tool_calls": [{"overview": True}]}, "tool_calls")), \
                redirect_stdout(out):
            cli.check(Settings(**self.S))
        self.assertIn(f"[ok] Model login: {self.LOGIN} (the token is good for 60 minutes)", out.getvalue())
        self.assertIn("[ok] Model server", out.getvalue())
        self.assertNotIn("token-1", out.getvalue())

    def test_check_says_when_the_login_server_does_not_tell_how_long(self):
        self.lasts = 0
        out = io.StringIO()
        with mock.patch.object(llm, "chat", lambda *a, **k: ({"tool_calls": [{"overview": True}]}, "tool_calls")), \
                redirect_stdout(out):
            cli.check(Settings(**self.S))
        self.assertIn(f"[ok] Model login: {self.LOGIN} (it does not say how long the token lasts)", out.getvalue())

    def test_check_stops_at_a_login_that_fails(self):
        self.login_says = [(401, {"error": "invalid_client"})]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.check(Settings(**self.S)), 1)
        self.assertIn("[FAIL] Model login: The login server for the model refused (HTTP 401)", out.getvalue())
        self.assertNotIn("Model server", out.getvalue())

    def test_every_command_but_check_writes_each_login_to_the_days_log(self):
        folder = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"LOG_DIR": folder}), mock.patch.object(cli.sys, "argv", ["ts", "tools"]), \
                mock.patch.object(cli, "Toolbox", lambda s: None), mock.patch.object(cli, "list_tools", lambda box: None):
            self.assertEqual(cli.main(), 0)
        llm.models(Settings(**self.S))
        (name,) = os.listdir(folder)
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            self.assertIn("Logged in for the model and got a new access token, good for 60 minutes.", f.read())


class KubectlWarnings(unittest.TestCase):
    """kubectl writes version-skew warnings to stderr, after its JSON."""

    def fake(self, body):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "fakecmd")
        with open(p, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(p, 0o755)
        return p

    def test_warning_stays_out_of_parsed_output(self):
        p = self.fake("echo '{\"a\": 1}'; echo 'WARNING: version difference' >&2")
        self.assertEqual(json.loads(run([p], parsed=True).text), {"a": 1})

    def test_text_tools_still_see_stderr(self):
        p = self.fake("echo out; echo err >&2")
        self.assertIn("err", run([p]).text)

    def test_failure_keeps_the_error_message(self):
        p = self.fake("echo 'pods is forbidden' >&2; exit 1")
        r = run([p], parsed=True)
        self.assertFalse(r.ok)
        self.assertIn("forbidden", r.text)

    def test_check_survives_skew_warning(self):
        skew = self.fake(
            """case "$*" in
*version*) echo '{"clientVersion":{"minor":"34"},"serverVersion":{"minor":"31+"}}'
  echo 'WARNING: version difference between client (1.34) and server (1.31)' >&2;;
*can-i*) echo no;;
*) echo node1;;
esac""")
        os.rename(skew, os.path.join(os.path.dirname(skew), "kubectl"))
        box = tools.Toolbox.__new__(tools.Toolbox)
        c = tools.Cluster("vks", "", "vks")
        box.clusters = {"vks": c}
        box.active = "vks"
        out = io.StringIO()
        path = os.path.dirname(skew) + os.pathsep + os.environ["PATH"]
        with mock.patch.dict(os.environ, {"PATH": path}), redirect_stdout(out):
            cli.check_cluster(box, c, lambda *a: None)
        self.assertIn("1.34 and cluster 1.31", out.getvalue())


def vks_item(name, labels=None, spec=None, status=None, ns="team-a"):
    return {"metadata": {"name": name, "namespace": ns, "labels": labels or {}}, "spec": spec or {}, "status": status or {}}


OF = {"cluster.x-k8s.io/cluster-name": "prod1"}
NO_VM = {"type": "VirtualMachineCreated", "status": "False", "reason": "NotEnoughResources",
         "message": "no host has enough memory"}
VKS = {
    "clusters.cluster.x-k8s.io": [vks_item("prod1", spec={"topology": {"version": "v1.33.1"}}, status={"phase": "Provisioned"}),
                                  vks_item("other", status={"phase": "Provisioned"})],
    "kubeadmcontrolplanes.controlplane.cluster.x-k8s.io": [vks_item("prod1-cp", OF, {"replicas": 3}, {"readyReplicas": 3})],
    "machinedeployments.cluster.x-k8s.io": [vks_item("prod1-pool", OF, {"replicas": 2}, {"readyReplicas": 1})],
    "machines.cluster.x-k8s.io": [
        vks_item("prod1-cp-1", OF, {"clusterName": "prod1"}, {"phase": "Running", "nodeRef": {"name": "prod1-cp-1"}}),
        vks_item("prod1-w-1", OF, {"clusterName": "prod1"}, {"phase": "Running", "nodeRef": {"name": "prod1-w-1"}}),
        vks_item("prod1-w-2", OF, {"clusterName": "prod1", "infrastructureRef": {"name": "prod1-w-2"}},
                 {"phase": "Provisioning", "conditions": [
                     {"type": "InfrastructureReady", "status": "False", "reason": "WaitingForInfrastructure"},
                     {"type": "Deleting", "status": "False"}]})],
    "virtualmachines.vmoperator.vmware.com": [
        vks_item("prod1-cp-1", status={"powerState": "PoweredOn", "network": {"primaryIP4": "10.0.0.5"}}),
        vks_item("prod1-w-1", status={"powerState": "poweredOn", "vmIp": "10.0.0.6"}),
        vks_item("prod1-w-2", status={"powerState": "PoweredOff", "conditions": [NO_VM]})],
}


class Vks(unittest.TestCase):
    """A fake kubectl: the context named super offers the Cluster API, the one named work does not."""

    def setUp(self):
        self.calls = []
        self.forbid_all = False
        self.box = tools.Toolbox(Settings(), clusters={
            "work": tools.Cluster("work", "", "work"), "super": tools.Cluster("super", "", "super", namespace="team-a")})
        patch = mock.patch.object(tools, "run", self.kubectl)
        patch.start()
        self.addCleanup(patch.stop)

    def kubectl(self, argv, timeout=30, parsed=False):
        self.calls.append(argv)
        supervisor = argv[argv.index("--context") + 1] == "super"
        if "/version" in argv:
            return self.say("{}")
        if "/apis/cluster.x-k8s.io" in argv:
            return self.say("{}") if supervisor else self.fail_with("Error from server (NotFound): the server could not find the requested resource")
        if "events" in argv:
            return self.say("LAST SEEN  TYPE  REASON\n2m  Warning  CreateFailed  no host has enough memory")
        kind = argv[argv.index("get") + 1]
        if not supervisor:
            return self.fail_with(f'error: the server doesn\'t have a resource type "{kind}"')
        if self.forbid_all and "--all-namespaces" in argv:
            return self.fail_with(f"Error from server (Forbidden): {kind} is forbidden")
        return self.say(json.dumps({"items": VKS[kind]}))

    @staticmethod
    def say(text):
        return type("R", (), {"ok": True, "text": text})()

    @staticmethod
    def fail_with(text):
        return type("R", (), {"ok": False, "text": text})()

    def test_contexts_mark_the_supervisor(self):
        rows = self.box.k8s_contexts().splitlines()
        self.assertEqual(rows[0], "* work: ok")
        self.assertIn("super (namespace team-a): ok, supervisor", rows[1])

    def test_role_is_asked_once(self):
        self.box.k8s_contexts()
        self.box.k8s_contexts()
        self.assertEqual(sum("/apis/cluster.x-k8s.io" in c for c in self.calls), 2)  # once per context

    def test_finds_the_supervisor_from_a_workload_context(self):
        out = self.box.vks_cluster_health(None, None, "prod1")
        self.assertIn("(Asked the Supervisor context super, which holds work", out)
        self.assertEqual(self.box.active, "work")  # looking does not switch

    def test_reports_only_what_is_wrong_with_the_reason(self):
        out = self.box.vks_cluster_health(None, None, "prod1")
        self.assertIn("VKS CLUSTER team-a/prod1 (v1.33.1): 2 of 3 machines running; 3 need a look", out)
        self.assertIn("- worker pool prod1-pool: 1 of 2 ready", out)
        self.assertIn("- machine prod1-w-2 (node no node yet): phase Provisioning; "
                      "InfrastructureReady=False (WaitingForInfrastructure)", out)
        self.assertIn("  - VM prod1-w-2: power PoweredOff; no IP address; "
                      "VirtualMachineCreated=False (NotEnoughResources no host has enough memory)", out)
        self.assertIn("Newest warning events in namespace team-a:", out)
        for healthy in ("prod1-cp-1", "prod1-w-1", "control plane", "Deleting", "other"):
            self.assertNotIn(healthy, out)

    def test_healthy_cluster_is_one_line(self):
        out = self.box.vks_cluster_health("super", None, "other")
        self.assertIn("VKS CLUSTER team-a/other: 0 of 0 machines running; nothing wrong found", out)

    def test_namespace_login_falls_back_to_its_own_namespace(self):
        self.forbid_all = True
        out = self.box.vks_cluster_health("super", None, None)
        self.assertIn("2 VKS cluster(s)", out)
        self.assertTrue(any(c[-2:] == ["-n", "team-a"] for c in self.calls))

    def test_a_workload_context_given_is_asked_through_its_supervisor(self):
        out = self.box.vks_cluster_health("work", None, None)
        self.assertIn("(Asked the Supervisor context super, which holds work", out)
        self.assertNotIn("Could not list VKS clusters in context work", out)

    def test_no_supervisor_at_all(self):
        box = tools.Toolbox(Settings(), clusters={"work": tools.Cluster("work", "", "work")})
        with self.assertRaises(tools.BadInput) as e:
            box.vks_cluster_health(None, None, None)
        self.assertIn("log in to the Supervisor", str(e.exception))

    def test_bad_names_refused(self):
        for args in ((None, "a;b", None), (None, None, "--all")):
            with self.assertRaises(tools.BadInput):
                self.box.vks_cluster_health(*args)

    def test_reachable_through_the_tool_list(self):
        t = self.box.tools["vks_cluster_health"]
        self.assertIn("VKS CLUSTER team-a/prod1", t.fn(**t.check({"name": "prod1"})))
        self.assertEqual(t.describe({"name": "prod1"}), "Checked VKS cluster health prod1")


def reply(ok, text):
    return type("R", (), {"ok": ok, "text": text})()


def pod(name, ready=True, node="n1", labels=None, ports=(8080,), restarts=0, ended=None):
    box = {"name": "app", "ready": ready, "restartCount": restarts, "state": {"running": {}} if ready else {"waiting": {"reason": "CrashLoopBackOff"}}}
    if ended:
        box["lastState"] = {"terminated": {"finishedAt": ended, "reason": "OOMKilled", "exitCode": 137}}
    return {"metadata": {"name": name, "namespace": "shop", "labels": labels or {"app": "web"}},
            "spec": {"nodeName": node, "containers": [{"name": "app", "ports": [{"containerPort": p} for p in ports]}]},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
                       "containerStatuses": [box]}}


class KubeTools(unittest.TestCase):
    """Tools that follow Kubernetes objects, against canned kubectl answers."""

    def setUp(self):
        self.calls, self.answers = [], {}
        self.box = tools.Toolbox(Settings(), clusters=ONE)
        patch = mock.patch.object(tools, "run", self.kubectl)
        patch.start()
        self.addCleanup(patch.stop)

    def kubectl(self, argv, timeout=30, parsed=False):
        self.calls.append(argv)
        for words, answer in self.answers.items():
            if all(w in argv for w in words.split()):
                return reply(True, answer if isinstance(answer, str) else json.dumps(answer))
        return reply(False, "Error from server (NotFound): not found")

    def service(self, target=8080, kind="ClusterIP", selector=None):
        self.answers["services web"] = {"spec": {"type": kind, "clusterIP": "10.96.0.9", "selector": selector or {"app": "web"},
                                                 "ports": [{"port": 80, "targetPort": target}]}, "status": {}}

    def test_service_with_no_matching_pods(self):
        self.service()
        self.answers["endpointslices"] = {"items": []}
        self.answers["pods"] = {"items": []}
        out = self.box.k8s_service_check(None, "web", "shop")
        self.assertIn("SERVICE shop/web: type ClusterIP, cluster IP 10.96.0.9, ports 80 to 8080", out)
        self.assertIn("- no ready endpoints", out)
        self.assertIn("- the selector app=web matches no pods in namespace shop", out)

    def test_service_names_the_broken_pod_and_node(self):
        self.service()
        self.answers["endpointslices"] = {"items": [{"endpoints": [{"conditions": {"ready": True}}, {"conditions": {"ready": False}}]}]}
        self.answers["pods"] = {"items": [pod("web-1"), pod("web-2", ready=False, node="n2")]}
        self.answers["nodes"] = {"items": [
            {"metadata": {"name": "n1"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}},
            {"metadata": {"name": "n2"}, "status": {"conditions": [{"type": "Ready", "status": "Unknown"}]}}]}
        out = self.box.k8s_service_check(None, "web", "shop")
        self.assertIn("Endpoints: 1 ready, 1 not ready", out)
        self.assertIn("Pods matching app=web: 2, of which 1 ready", out)
        self.assertIn("- pod web-2 on node n2: CrashLoopBackOff", out)
        self.assertIn("- node n2, which runs some of these pods: Ready=Unknown", out)
        self.assertNotIn("web-1", out)

    def test_service_port_mismatches(self):
        self.answers["endpointslices"] = {"items": [{"endpoints": [{"conditions": {"ready": True}}]}]}
        self.answers["pods"] = {"items": [pod("web-1")]}
        self.service(target=9000)
        self.assertIn("targetPort 9000 is not a port the pods declare (8080)", self.box.k8s_service_check(None, "web", "shop"))
        self.service(target="http")
        self.assertIn("targetPort 'http' is a port name that no pod defines", self.box.k8s_service_check(None, "web", "shop"))
        self.service()
        self.assertIn("Nothing wrong found in the chain", self.box.k8s_service_check(None, "web", "shop"))

    def test_load_balancer_without_an_address(self):
        self.service(kind="LoadBalancer")
        self.answers["endpointslices"] = {"items": [{"endpoints": [{"conditions": {"ready": True}}]}]}
        self.answers["pods"] = {"items": [pod("web-1")]}
        self.assertIn("- no external address yet", self.box.k8s_service_check(None, "web", "shop"))

    def test_workload_logs_use_the_workloads_own_selector(self):
        self.answers["deployments web"] = {"spec": {"selector": {"matchLabels": {"app": "web", "tier": "front"}}}}
        self.answers["logs"] = "[pod/web-1/app] 2026 started\n[pod/web-2/app] 2026 ERROR no database"
        out = self.box.k8s_workload_logs(None, "deployments", "web", "shop", None, "2h", "error", False)
        self.assertEqual(out, "[pod/web-2/app] 2026 ERROR no database")
        sent = self.calls[-1]
        self.assertEqual(sent[sent.index("-l") + 1], "app=web,tier=front")
        for word in ("--prefix", "--tail=50", "--since=2h", "-n", "shop"):
            self.assertIn(word, sent)

    def test_pod_net_test_passes_host_and_port_as_arguments(self):
        self.answers["exec"] = "DNS: db is 10.0.0.9\nTCP: connected to db port 5432 (tested with nc)"
        self.assertIn("TCP: connected", self.box.pod_net_test(None, "web-1", "shop", "db", 5432, None))
        sent = self.calls[-1]
        self.assertEqual(sent[-5:-2], ["-c", tools.POD_NET_TEST, "sh"])
        self.assertEqual(sent[-2:], ["db", "5432"])
        self.assertNotIn("db", tools.POD_NET_TEST)
        for host, port in (("a;rm -rf /", 80), ("$(id)", 80), ("db", 0), ("db", 70000)):
            with self.assertRaises(tools.BadInput):
                self.box.pod_net_test(None, "web-1", "shop", host, port, None)

    def test_pod_without_a_shell(self):
        self.answers["exec"] = 'OCI runtime exec failed: exec: "sh": executable file not found in $PATH'
        self.assertIn("has no shell", self.box.pod_net_test(None, "web-1", "shop", "db", 5432, None))

    def test_the_net_test_script_runs(self):
        patch_off = run(["sh", "-c", tools.POD_NET_TEST, "sh", "127.0.0.1", "1"])
        self.assertIn("TCP: could not connect to 127.0.0.1 port 1", patch_off.text)


class VksVolumes(unittest.TestCase):
    """The claim lives in the workload context; VMware's copy of it lives in the Supervisor."""

    UID = "1111-2222"
    HANDLE = "cluster-uid-1111-2222"

    def setUp(self):
        self.work, self.sup, self.calls = {}, {}, []
        self.box = tools.Toolbox(Settings(), clusters={
            "work": tools.Cluster("work", "", "work"), "super": tools.Cluster("super", "", "super", namespace="team-a")})
        patch = mock.patch.object(tools, "run", self.kubectl)
        patch.start()
        self.addCleanup(patch.stop)
        self.claim()

    def kubectl(self, argv, timeout=30, parsed=False):
        self.calls.append(argv)
        supervisor = argv[argv.index("--context") + 1] == "super"
        if "/apis/cluster.x-k8s.io" in argv:
            return reply(supervisor, "{}" if supervisor else "Error from server (NotFound): the server could not find the requested resource")
        for words, answer in (self.sup if supervisor else self.work).items():
            if all(w in argv for w in words.split()):
                return reply(True, answer if isinstance(answer, str) else json.dumps(answer))
        return reply(False, "Error from server (NotFound): not found")

    def claim(self, phase="Bound", sup_phase="Bound", attached=True, error=""):
        meta = {"name": "data", "namespace": "shop", "uid": self.UID}
        self.work["persistentvolumeclaims data"] = {"metadata": meta, "status": {"phase": phase}, "spec": {
            "volumeName": "pvc-9" if phase == "Bound" else None, "storageClassName": "gold", "resources": {"requests": {"storage": "20Gi"}}}}
        self.work["persistentvolumes pvc-9"] = {"spec": {"csi": {"volumeHandle": self.HANDLE}}, "status": {"phase": "Bound"}}
        self.work["volumeattachments"] = {"items": [{"spec": {"nodeName": "w-1", "source": {"persistentVolumeName": "pvc-9"}},
                                                     "status": {"attached": attached, **({"attachError": {"message": error}} if error else {})}}]}
        self.work["pods"] = {"items": [{**pod("db-0", ready=attached, node="w-1"), "spec": {
            "nodeName": "w-1", "volumes": [{"persistentVolumeClaim": {"claimName": "data"}}]}}]}
        self.work["events"] = "LAST SEEN TYPE REASON\n1m Warning ProvisioningFailed storage policy quota exceeded"
        self.sup["persistentvolumeclaims"] = {"items": [
            {"metadata": {"name": self.HANDLE, "namespace": "team-a"}, "status": {"phase": sup_phase}},
            {"metadata": {"name": "someone-elses", "namespace": "team-a"}, "status": {"phase": "Pending"}}]}
        self.sup["cnsnodevmattachments.cns.vmware.com"] = {"items": [
            {"metadata": {"name": "w-1-" + self.HANDLE, "namespace": "team-a"}, "spec": {"volumeName": self.HANDLE},
             "status": {"attached": attached, **({"error": "disk is locked by another VM"} if not attached else {})}}]}
        self.sup["resourcequotas"] = {"items": [{"status": {
            "hard": {"gold.storageclass.storage.k8s.io/requests.storage": "100Gi", "requests.cpu": "10"},
            "used": {"gold.storageclass.storage.k8s.io/requests.storage": "95Gi", "requests.cpu": "10"}}}]}
        self.sup["events"] = "LAST SEEN TYPE REASON\n1m Warning ProvisioningFailed datastore is out of space"

    def test_healthy_volume_shows_the_whole_chain(self):
        out = self.box.vks_volume_check("work", "data", "shop")
        for line in ("CLAIM shop/data (context work): Bound, 20Gi, storage class gold",
                     f"Volume pvc-9: Bound, known to VMware as {self.HANDLE}",
                     "Attached to node w-1", "Used by pod db-0 on node w-1",
                     f"SUPERVISOR context super, namespace team-a: claim {self.HANDLE} is Bound",
                     f"Attached to VM, by w-1-{self.HANDLE}"):
            self.assertIn(line, out)
        self.assertNotIn("someone-elses", out)

    def test_attach_failure_shows_both_sides(self):
        self.claim(attached=False, error="rpc error: failed to attach disk")
        out = self.box.vks_volume_check("work", "data", "shop")
        self.assertIn("- NOT attached to node w-1: rpc error: failed to attach disk", out)
        self.assertIn(f"- NOT attached to VM, by w-1-{self.HANDLE}: disk is locked by another VM", out)
        self.assertIn("- pod db-0 on node w-1: CrashLoopBackOff", out)

    def test_pending_claim_is_found_in_the_supervisor_by_its_id(self):
        self.claim(phase="Pending", sup_phase="Pending")
        out = self.box.vks_volume_check("work", "data", "shop")
        self.assertIn("- the claim is Pending: no volume has been made for it yet", out)
        self.assertIn("storage policy quota exceeded", out)
        self.assertIn("- VMware has not provided the volume (Pending)", out)
        self.assertIn("datastore is out of space", out)
        self.assertIn("- storage limit gold.storageclass.storage.k8s.io/requests.storage in namespace team-a: 95Gi used of 100Gi", out)
        self.assertNotIn("requests.cpu", out)

    def test_without_a_supervisor_login(self):
        box = tools.Toolbox(Settings(), clusters={"work": tools.Cluster("work", "", "work")})
        out = box.vks_volume_check(None, "data", "shop")
        self.assertIn("CLAIM shop/data", out)
        self.assertIn("no Supervisor context found that holds this cluster", out)

    def test_overview_lists_only_problems(self):
        self.claim(attached=False)
        self.work["persistentvolumeclaims"] = {"items": [
            {"metadata": {"name": "data", "namespace": "shop"}, "status": {"phase": "Bound"}},
            {"metadata": {"name": "cache", "namespace": "shop"}, "status": {"phase": "Pending"}}]}
        out = self.box.vks_volume_check("work", None, None)
        self.assertIn("CONTEXT work: 2 claims; 2 volume problems", out)
        self.assertIn("- claim shop/cache: Pending", out)
        self.assertIn("- volume pvc-9 not attached to node w-1", out)
        self.assertIn("- claim team-a/someone-elses: Pending", out)
        self.assertIn(f"- team-a/w-1-{self.HANDLE} not attached to its VM: disk is locked by another VM", out)
        self.assertNotIn("shop/data:", out)

    def test_a_claim_in_the_vsphere_namespace_is_read_there(self):
        """The same name can live in the vSphere namespace and inside a workload cluster: they are not the same."""
        self.sup["persistentvolumeclaims shopdb -n team-a"] = {
            "metadata": {"name": "shopdb", "namespace": "team-a", "creationTimestamp": stamp(98 * 86400)},
            "spec": {"volumeName": "shopdb-pv", "storageClassName": "vks-sp"}, "status": {"phase": "Pending"}}
        self.sup["persistentvolumes shopdb-pv"] = "Error from server (Forbidden): persistentvolumes is forbidden"
        self.sup["pods -n team-a"] = {"items": []}
        self.sup["virtualmachines.vmoperator.vmware.com -n team-a"] = {"items": []}
        self.sup["events"] = "LAST SEEN TYPE REASON"
        first = ("persistentvolumeclaims shopdb -n team-a", "pods -n team-a", "virtualmachines.vmoperator.vmware.com -n team-a")
        self.sup = {**{k: self.sup[k] for k in first}, **{k: v for k, v in self.sup.items() if k not in first}}
        real = self.kubectl

        def forbid(argv, timeout=30, parsed=False):
            if "persistentvolumes" in argv and "shopdb-pv" in argv:
                return reply(False, "Error from server (Forbidden): persistentvolumes is forbidden")
            return real(argv, timeout, parsed)
        with mock.patch.object(tools, "run", forbid):
            out = self.box.vks_volume_check("super", "shopdb", None)
        for line in ("SUPERVISOR CLAIM team-a/shopdb (context super: a claim in the vSphere namespace itself",
                     "Pending", "storage class vks-sp", "made 98 days ago", "Used by: nothing",
                     "- It asks for the volume shopdb-pv by name", "can't read volumes on the Supervisor",
                     "No events for it", "most likely left over"):
            self.assertIn(line, out)

    def test_with_several_supervisors_the_one_holding_the_cluster_is_used(self):
        self.box = tools.Toolbox(Settings(), clusters={
            "work": tools.Cluster("work", "", "work", api="https://10.9.9.9:6443"),
            "super": tools.Cluster("super", "", "super", namespace="team-a", api="https://sup"),
            "other": tools.Cluster("other", "", "other", namespace="team-b", api="https://sup")})
        real = self.kubectl

        def two(argv, timeout=30, parsed=False):
            ctx = argv[argv.index("--context") + 1]
            if "/apis/cluster.x-k8s.io" in argv:
                return reply(ctx != "work", "{}" if ctx != "work" else "Error from server (NotFound): not found")
            if "clusters.cluster.x-k8s.io" in argv:
                host = "10.9.9.9" if ctx == "super" else "10.1.1.1"
                return reply(True, json.dumps({"items": [{"metadata": {"name": "c-" + ctx, "namespace": "x"},
                                                          "spec": {"controlPlaneEndpoint": {"host": host}}}]}))
            return real(argv if ctx != "other" else argv, timeout, parsed)
        with mock.patch.object(tools, "run", two):
            self.assertEqual(self.box._find_supervisor("work"), "super")
            out = self.box.vks_volume_check("work", "data", "shop")
        self.assertIn(f"SUPERVISOR context super, namespace team-a: claim {self.HANDLE} is Bound", out)

    def test_vks_health_asked_about_a_workload_cluster_goes_to_its_supervisor(self):
        """The model names the workload cluster; the tool asks the vSphere namespace that holds it."""
        self.box = tools.Toolbox(Settings(), clusters={
            "work": tools.Cluster("work", "", "work", api="https://10.9.9.9:6443"),
            "super": tools.Cluster("super", "", "super", namespace="team-a", api="https://sup"),
            "other": tools.Cluster("other", "", "other", namespace="team-b", api="https://sup")})
        asked = []

        def fake(argv, timeout=30, parsed=False):
            ctx = argv[argv.index("--context") + 1]
            asked.append((ctx, argv))
            if "/apis/cluster.x-k8s.io" in argv:
                return reply(ctx != "work", "{}" if ctx != "work" else "Error from server (NotFound): not found")
            if ctx == "work":
                return reply(False, 'error: the server doesn\'t have a resource type "clusters"')
            if "clusters.cluster.x-k8s.io" in argv:
                host = "10.9.9.9" if ctx == "super" else "10.1.1.1"
                items = [vks_item("prod1", spec={"controlPlaneEndpoint": {"host": host}}, status={"phase": "Provisioned"}),
                         vks_item("devx", status={"phase": "Provisioned"})] if ctx == "super" else []
                return reply(True, json.dumps({"items": items}))
            if "events" in argv:
                return reply(True, "")
            return reply(True, json.dumps({"items": []}))
        with mock.patch.object(tools, "run", fake):
            out = self.box.vks_cluster_health("work", None, None)
        self.assertIn("(Asked the Supervisor context super, which holds work", out)
        self.assertIn("VKS CLUSTER team-a/prod1", out)
        self.assertNotIn("devx", out)  # only the cluster that was asked about
        self.assertFalse(any(c == "work" and "clusters.cluster.x-k8s.io" in a for c, a in asked))

    def test_a_bad_claim_name_is_refused(self):
        with self.assertRaises(tools.BadInput):
            self.box.vks_volume_check("work", "a;b", "shop")

    def test_quantities(self):
        self.assertEqual(tools.amount("20Gi"), 20 * 2 ** 30)
        self.assertEqual(tools.amount("1500M"), 1.5e9)
        self.assertEqual(tools.amount("10"), 10)
        self.assertIsNone(tools.amount("lots"))

    def test_host_log_units_still_there(self):
        self.assertIn("docker.service", tools.UNITS["docker"])


def snapshot(when, image="shop/web:1.2", ready=3, restarts=None, config="100", machine="Running", docker=None):
    return {"time": when, "docker": docker if docker is not None else {
                "relay": {"image": "relay:4", "build": "abc", "state": "running", "restarts": 0, "started": "2026-11-01T00:00:00Z"}},
            "k8s": {"a": {
                "workloads": {"deployment shop/web": {"images": [image], "replicas": 3, "ready": ready, "version": 4}},
                "nodes": {"n1": {"ready": "True", "kubelet": "v1.33.1"}},
                "restarts": restarts or {},
                "configmaps": {"shop/web-config": config},
                "vks": {"machine team-a/prod1-w-2 of cluster prod1": machine}}}}


class History(unittest.TestCase):
    def setUp(self):
        self.s = Settings(log_dir=tempfile.mkdtemp())

    def test_names_each_difference(self):
        then = snapshot(1000)
        now = snapshot(5000, image="shop/web:1.3", ready=1, restarts={"shop/web-7": 6}, config="250", machine="Provisioning")
        now["docker"]["relay"].update(image="relay:5", started="2026-11-15T03:00:00Z")
        now["docker"]["extra"] = {"image": "tool:1", "state": "running", "created": "1970-01-01T01:00:00Z"}
        out = "\n".join(history.differences(then, now))
        for line in ("- container relay: image relay:4 -> relay:5; started again at 2026-11-15 03:00 UTC",
                     "- new container extra: image tool:1, running (made 1970-01-01 01:00 UTC)",
                     "- deployment shop/web: image shop/web:1.2 -> shop/web:1.3; ready 3 -> 1",
                     "- pod shop/web-7: restarted 6 times",
                     "- configmap shop/web-config: its content changed",
                     "- VKS machine team-a/prod1-w-2 of cluster prod1: Running -> Provisioning"):
            self.assertIn(line, out)
        self.assertNotIn("node", out)

    def test_new_needs_the_sources_own_proof(self):
        """Only the source's made-time makes a thing "new": a record that missed it does not."""
        then, now = snapshot(10000), snapshot(20000)
        vm_old, vm_new, vm_unknown = ("VM team-a/old-1 of cluster prod1", "VM team-a/new-1 of cluster prod1",
                                      "VM team-a/what-1 of cluster prod1")
        now["k8s"]["a"]["vks"].update({vm_old: "PoweredOn", vm_new: "PoweredOn", vm_unknown: "PoweredOn"})
        now["k8s"]["a"]["vks_born"] = {vm_old: 500, vm_new: 15000}        # made long before / between the two records
        now["docker"]["old-box"] = {"image": "a:1", "state": "running", "created": "1970-01-01T00:10:00Z"}
        rows = {r["line"]: r for r in history.changes(then, now)}
        text = "\n".join(rows)
        self.assertNotIn("old-1", text)                                   # there all along: no change, no line
        self.assertNotIn("old-box", text)
        new = rows[f"- new VKS {vm_new}: PoweredOn"]
        self.assertEqual(new["when"], 15000)                              # the source's time, not ours
        unknown = rows[f"- first seen: VKS {vm_unknown} (PoweredOn)"]     # no made-time: never called new
        self.assertIsNone(unknown["when"])
        self.assertNotIn("first seen", "\n".join(r["line"] for r in history.changes(then, now, quiet=True)))
        self.assertIn(f"- new VKS {vm_new}: PoweredOn (made 1970-01-01 04:10 UTC)", history.differences(then, now))

    def test_a_change_carries_dockers_or_the_clusters_own_time(self):
        then, now = snapshot(10000), snapshot(20000, restarts={"shop/web-7": 2})
        now["docker"]["relay"].update(state="exited", finished="1970-01-01T04:00:00Z", exit=137)
        now["k8s"]["a"]["nodes"]["n1"].update(ready="False", ready_at=16000)
        now["k8s"]["a"]["configmaps"]["shop/web-config"] = "999"
        now["k8s"]["a"]["restart_last"] = {"shop/web-7": {"at": 17000, "why": "OOMKilled", "code": 137}}
        when = {r["line"]: r["when"] for r in history.changes(then, now)}
        self.assertEqual(when["- container relay: state running -> exited (exit code 137)"], 14400)
        self.assertEqual(when["- node n1: Ready True -> False"], 16000)
        self.assertEqual(when["- pod shop/web-7: restarted 2 times; the last run ended OOMKilled, exit code 137"], 17000)
        self.assertIsNone(when["- configmap shop/web-config: its content changed"])   # nothing dates it: a window
        now["k8s"]["a"]["nodes"]["n1"]["ready_at"] = 5                    # a time outside the two records is not used
        self.assertIsNone({r["line"]: r["when"] for r in history.changes(then, now)}["- node n1: Ready True -> False"])

    def test_after_a_gap_the_log_gives_a_window_not_a_moment(self):
        first, later = snapshot(1000000), snapshot(1050000, config="250")
        later["docker"]["relay"].update(state="exited", finished=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1020000)))
        for snap in (first, later):
            history.save(self.s, snap)
        names = history._files(self.s)
        os.utime(os.path.join(history.folder(self.s), names[0]), (1003000, 1003000))   # last seen unchanged then
        found = {e["text"].split(" (")[0]: e for e in history.events(self.s, 0)}
        vague = found["configmap shop/web-config: its content changed"]
        self.assertFalse(vague["exact"])
        self.assertIn("nothing was recording then)", vague["text"])
        self.assertIn("sometime between", vague["text"])
        self.assertEqual((vague["after"], vague["seen"], vague["time"]), (1003000, 1050000, 1050000))
        exact = found["container relay: state running -> exited"]
        self.assertEqual((exact["exact"], exact["time"]), (True, 1020000))   # Docker's own time, inside the gap
        self.assertNotIn("sometime", exact["text"])
        later_only = [e["text"].split(" (")[0] for e in history.events(self.s, 1030000)]
        self.assertEqual(later_only, ["configmap shop/web-config: its content changed"])   # 1020000 is before the period

    def test_the_pages_log_holds_only_what_could_explain_a_problem(self):
        then = snapshot(10000)
        now = snapshot(20000, image="shop/web:1.3", ready=1, restarts={"shop/web-7": 6}, config="250")
        for snap, rv, ready in ((then, "1", 2), (now, "2", 1)):
            part = snap["k8s"]["a"]
            part["configmaps"].update({"vmware-system-tkg/prod1-antrea": rv, "kube-system/leader": rv,
                                       "shop/kapp-thing.app": rv, "shop/kapp-thing.app-change-ab1" + rv: rv})
            part["workloads"]["daemonset kube-system/dns"] = {"images": ["dns:1"], "replicas": None, "ready": ready, "version": int(rv)}
            part["workloads"]["deployment kube-system/proxy"] = {"images": ["proxy:" + rv], "replicas": 1, "ready": 1, "version": 1}
        now["k8s"]["a"]["vks"]["VM team-a/what-1 of cluster prod1"] = "PoweredOn"   # no made-time: only first seen
        now["k8s"]["a"]["nodes"]["n1"]["ready"] = "False"
        then["docker"]["chrome-test"] = {"image": "x", "state": "exited", "oneoff": True}   # docker run --rm: gone again
        now["docker"]["job-run-1"] = {"image": "x", "state": "running", "oneoff": True, "created": "1970-01-01T04:00:00Z"}
        quiet = history.changes(then, now, quiet=True)
        self.assertEqual(sorted(r["line"] for r in quiet), sorted([
            "- deployment shop/web: image shop/web:1.2 -> shop/web:1.3",          # your rollout
            "- deployment kube-system/proxy: image proxy:1 -> proxy:2",            # a system upgrade still shows
            "- node n1: Ready True -> False",
            "- pod shop/web-7: restarted 6 times",
            "- configmap shop/web-config: its content changed"]))                  # your app's settings
        full = "\n".join(r["line"] for r in history.changes(then, now))
        for kept in ("ready 3 -> 1", "restarted 6 times", "first seen: VKS VM team-a/what-1", "chrome-test is gone"):
            self.assertIn(kept, full)                                              # the chat's tool still gets the detail
        for never in ("vmware-system-tkg", "kube-system/leader", "kapp-thing"):
            self.assertNotIn(never, full)                                          # they rewrite themselves all day

    def test_each_row_says_what_it_is_about(self):
        then = snapshot(10000)
        now = snapshot(20000, image="shop/web:1.3", restarts={"shop/web-7": 6}, config="250", machine="Deleting")
        now["k8s"]["a"]["nodes"]["n1"]["ready"] = "False"
        now["docker"]["relay"].update(state="exited")
        rows = {r["line"]: r for r in history.changes(then, now, quiet=True)}
        web = rows["- deployment shop/web: image shop/web:1.2 -> shop/web:1.3"]
        self.assertEqual((web["about"], web["name"], web["symptom"], web["key"]),
                         (["rollout", "deployment shop/web"], "shop/web", False, None))   # a new image is never folded
        pod = rows["- pod shop/web-7: restarted 6 times"]
        self.assertEqual((pod["about"], pod["name"], pod["symptom"]), (["restart", "pod shop/web-7"], "shop/web-7", True))
        node = rows["- node n1: Ready True -> False"]
        self.assertEqual((node["about"], node["symptom"]), (["ready", "node n1"], True))
        settings = rows["- configmap shop/web-config: its content changed"]
        self.assertEqual((settings["about"], settings["symptom"], settings["key"]), (None, False, "configmap shop/web-config content"))
        machine = rows["- VKS machine team-a/prod1-w-2 of cluster prod1: Running -> Deleting"]
        self.assertFalse(machine["symptom"])                                       # a machine going away can be a cause
        self.assertTrue(rows["- container relay: state running -> exited"]["symptom"])

    def test_scaling_and_settings_are_rows_of_their_own(self):
        then, now = snapshot(10000), snapshot(20000)
        now["k8s"]["a"]["workloads"]["deployment shop/web"].update(replicas=5, version=5)   # scaled: the version moves too
        self.assertEqual([r["line"] for r in history.changes(then, now, quiet=True)], ["- deployment shop/web: scaled from 3 to 5"])
        now = snapshot(20000)
        now["k8s"]["a"]["workloads"]["deployment shop/web"]["version"] = 5              # e.g. kubectl rollout restart
        rows = history.changes(then, now, quiet=True)
        self.assertEqual([r["line"] for r in rows], ["- deployment shop/web: its settings or spec changed, same image"])
        self.assertEqual(rows[0]["about"], ["rollout", "deployment shop/web"])
        now = snapshot(20000)
        now["k8s"]["a"]["workloads"]["deployment shop/new"] = {"images": ["shop/new:1"], "replicas": 2, "ready": 2, "version": 1, "born": 15000}
        del now["k8s"]["a"]["workloads"]["deployment shop/web"]
        self.assertEqual([r["line"] for r in history.changes(then, now, quiet=True)],
                         ["- new deployment shop/new: image shop/new:1", "- deployment shop/web is gone"])

    def test_a_vks_clusters_line_says_which_part_changed(self):
        key = "cluster team-a/prod1 of cluster prod1"
        then, now = snapshot(10000), snapshot(20000)
        then["k8s"]["a"]["vks"][key] = "Provisioned v1.33.6+vmware.1-fips"
        for state, said in (("Provisioned v1.33.6+vmware.1-fips paused", "paused: VMware won't repair, scale or upgrade it"),
                            ("Provisioned v1.34.1+vmware.1-fips", "version v1.33.6+vmware.1-fips -> v1.34.1+vmware.1-fips"),
                            ("Failed v1.33.6+vmware.1-fips", "phase Provisioned -> Failed")):
            now["k8s"]["a"]["vks"][key] = state
            self.assertEqual([r["line"] for r in history.changes(then, now, quiet=True)], [f"- VKS cluster team-a/prod1: {said}"])
        then["k8s"]["a"]["vks"][key] = "Provisioned v1.33.6+vmware.1-fips paused"
        now["k8s"]["a"]["vks"][key] = "Provisioned v1.33.6+vmware.1-fips"
        rows = history.changes(then, now, quiet=True)
        self.assertEqual([(r["line"], r["name"]) for r in rows], [("- VKS cluster team-a/prod1: unpaused", "team-a/prod1")])

    def test_one_line_per_happening_the_clusters_own_line_wins(self):
        def change(about, after, seen, lane="a"):
            return {"lane": lane, "about": about, "after": after, "seen": seen, "time": seen, "text": str(about)}
        rollout, restart = ["rollout", "deployment shop/web"], ["restart", "pod shop/web-7"]
        found = [change(rollout, 1700, 2000), change(restart, 4700, 5000), change(None, 1700, 2000),
                 change(rollout, 1700, 2000, lane="b")]
        cluster = [{"lane": "a", "about": rollout, "time": 1850},      # the same rollout, with the cluster's own time
                   {"lane": "a", "about": restart, "time": 9000},      # a later restart: says nothing about the one at 5000
                   {"lane": "a", "about": None, "time": 1850}]
        kept = history.fold(found, cluster)
        self.assertEqual([(e["lane"], e["about"]) for e in kept], [("a", restart), ("a", None), ("b", rollout)])
        self.assertEqual(history.fold(found, []), found)

    def test_the_same_thing_over_and_over_is_one_line_with_a_count(self):
        for n in range(6):   # a setting that something keeps rewriting, and five real rollouts
            history.save(self.s, snapshot(1000000 + n * 300, config=str(100 + n), image=f"shop/web:1.{n}"))
        found = history.events(self.s, 0)
        settings = [e for e in found if e["text"].startswith("configmap shop/web-config")]
        self.assertEqual(len(settings), 1)
        self.assertEqual(settings[0]["repeats"], 5)
        self.assertEqual(settings[0]["time"], 1000000 + 5 * 300)                        # the newest one
        self.assertIn("(5 such changes since 13:51 UTC; only the newest is shown)", settings[0]["text"])
        self.assertEqual(len([e for e in found if "image shop/web" in e["text"]]), 5)   # a new image is never folded
        change = {**settings[0], "lane": "a"}
        self.assertIsNone(links.find({"time": 1000000 + 5 * 300 + 60, "lane": "a", "text": "web-config is broken"}, [change], 30))

    def test_a_link_uses_the_rows_own_name_and_kind(self):
        problem = {"time": 5000, "lane": "a", "text": "pod shop/web-7 is CrashLoopBackOff"}
        row = {"time": 4900, "after": 4600, "lane": "a", "name": "shop/web",
               "text": "deployment shop/web: image a -> b (sometime between 11-20 18:02 and 23:15 UTC: nothing was recording then)"}
        self.assertEqual(links.find(problem, [{**row, "symptom": False}], 30)["strength"], "linked")
        self.assertIsNone(links.find(problem, [{**row, "symptom": True}], 30))          # a symptom is never a cause
        gone = {"time": 4900, "lane": "a", "name": "shop/web-7", "symptom": False, "text": "pod shop/web-7 is gone"}
        self.assertEqual(links.find(problem, [gone], 30)["strength"], "linked")

    def test_nothing_changed_is_empty(self):
        self.assertEqual(history.differences(snapshot(1000), snapshot(5000)), [])

    def test_unreadable_part_is_not_a_change(self):
        now = snapshot(5000)
        now["k8s"]["a"], now["docker"] = None, None
        self.assertEqual(history.differences(snapshot(1000), now), [])

    def test_saved_only_when_different_and_login_loss_keeps_last_state(self):
        self.assertTrue(history.save(self.s, snapshot(1000)))
        self.assertFalse(history.save(self.s, snapshot(1300)))
        lost = snapshot(1600)
        lost["k8s"]["a"] = None
        self.assertFalse(history.save(self.s, lost))
        self.assertTrue(history.save(self.s, snapshot(1900, image="shop/web:1.3")))
        self.assertEqual(len(os.listdir(history.folder(self.s))), 2)

    def test_picks_the_state_from_before_the_period(self):
        history.save(self.s, snapshot(1000))
        history.save(self.s, snapshot(2000, image="shop/web:1.3"))
        history.save(self.s, snapshot(3000, image="shop/web:1.4"))
        got, _ = history.before(self.s, 2500)
        self.assertEqual(got["k8s"]["a"]["workloads"]["deployment shop/web"]["images"], ["shop/web:1.3"])
        self.assertEqual(history.before(self.s, 500), (None, None))

    def test_old_snapshots_are_removed(self):
        history.save(self.s, snapshot(1000))
        first = os.path.join(history.folder(self.s), os.listdir(history.folder(self.s))[0])
        os.utime(first, (0, 0))
        history.save(self.s, snapshot(2000, image="shop/web:1.3"))
        self.assertEqual(len(os.listdir(history.folder(self.s))), 1)

    def test_each_host_keeps_its_own_snapshots_in_the_shared_folder(self):
        shared = os.path.join(self.s.log_dir, "snapshots")
        os.makedirs(shared)
        with open(os.path.join(shared, "19700101-000500.json"), "w") as f:   # from before: every host's, mixed
            json.dump(snapshot(300, image="shop/web:0.9"), f)
        for host, image in (("host-01", "shop/web:1.1"), ("host-02", "shop/web:2.2")):
            with mock.patch.object(config.socket, "gethostname", lambda h=host: h):
                history.save(self.s, {**snapshot(1000, image=image), "host": host})
        self.assertEqual(sorted(os.listdir(shared)), ["host-01", "host-02"])   # the mixed one is gone
        with mock.patch.object(config.socket, "gethostname", lambda: "host-01"):
            got, _ = history.before(self.s, 2000)
            self.assertEqual(got["k8s"]["a"]["workloads"]["deployment shop/web"]["images"], ["shop/web:1.1"])
            self.assertEqual(got["host"], "host-01")
            mine = os.path.join(shared, "host-01", os.listdir(os.path.join(shared, "host-01"))[0])
        with gzip.open(mine, "wt") as f:   # another host's snapshot in this one's folder is never used
            json.dump({**snapshot(1000), "host": "host-02"}, f)
        with mock.patch.object(config.socket, "gethostname", lambda: "host-01"):
            self.assertEqual(history.before(self.s, 2000), (None, None))

    def test_folder_never_passes_its_size_limit(self):
        with mock.patch.object(history, "MOST_BYTES", 2500):
            for n in range(12):
                history.save(self.s, snapshot(1000 + n * 300, image=f"shop/web:1.{n}", docker={"pad": {"image": os.urandom(300).hex()}}))
        names = sorted(os.listdir(history.folder(self.s)))
        size = sum(os.path.getsize(os.path.join(history.folder(self.s), n)) for n in names)
        self.assertLess(len(names), 12)
        self.assertLessEqual(size, 2500 + 1000)  # the newest file is always kept, so one file over at most
        self.assertTrue(names[-1].startswith(time.strftime("%Y%m%d-%H%M%S", time.gmtime(1000 + 11 * 300))))

    def test_files_are_compressed_and_old_plain_ones_still_read(self):
        history.save(self.s, snapshot(1000))
        name = os.listdir(history.folder(self.s))[0]
        self.assertTrue(name.endswith(".json.gz"))
        with open(os.path.join(history.folder(self.s), name), "rb") as f:
            self.assertEqual(f.read(2), b"\x1f\x8b")
        with open(os.path.join(history.folder(self.s), "19700101-000500.json"), "w") as f:
            json.dump(snapshot(300, image="shop/web:1.0"), f)
        got, _ = history.before(self.s, 500)
        self.assertEqual(got["k8s"]["a"]["workloads"]["deployment shop/web"]["images"], ["shop/web:1.0"])

    def test_snapshot_holds_no_settings_or_secret_values(self):
        inspect = [{"Name": "/relay", "Image": "sha256:" + "a" * 64, "RestartCount": 2,
                    "Config": {"Image": "relay:4", "Env": ["DB_PASSWORD=hunter2"], "Labels": {}},
                    "State": {"Status": "running", "StartedAt": "2026-11-01T00:00:00Z"}}]
        with mock.patch.object(history, "run", lambda argv, **k: reply(True, "id1" if "ps" in argv else json.dumps(inspect))):
            got = history._docker()
        self.assertEqual(got["relay"]["restarts"], 2)
        self.assertNotIn("hunter2", json.dumps(got))

    def test_timeline_from_the_cluster(self):
        def rs(name, rev, image, made):
            return {"metadata": {"name": name, "namespace": "shop", "creationTimestamp": made,
                                 "annotations": {"deployment.kubernetes.io/revision": str(rev)},
                                 "ownerReferences": [{"kind": "Deployment", "name": "web"}]},
                    "spec": {"template": {"spec": {"containers": [{"image": image}]}}}}
        items = {"replicasets.apps": [rs("web-a", 4, "shop/web:1.2", "2026-11-10T00:00:00Z"), rs("web-b", 5, "shop/web:1.3", "2026-11-15T03:02:00Z")],
                 "pods": [pod("web-7", restarts=6, ended="2026-11-15T03:05:10Z"), pod("web-8", ended="2026-11-01T00:00:00Z")],
                 "nodes": [{"metadata": {"name": "n1"}, "status": {"conditions": [
                     {"type": "Ready", "status": "False", "reason": "KubeletNotReady", "lastTransitionTime": "2026-11-15T03:20:00Z"}]}}]}
        with mock.patch.object(history, "_items", lambda box, cid, kind: items[kind]):
            rows = history.timeline(None, "a", history.stamp("2026-11-15T03:00:00Z"))
        self.assertEqual(rows, [
            "- 03:02 UTC deployment shop/web rolled out revision 5: image shop/web:1.2 -> shop/web:1.3",
            "- 03:05 UTC pod shop/web-7 container app ended (OOMKilled, exit code 137) and was restarted; 6 restarts in all",
            "- 03:20 UTC node n1: Ready became False (KubeletNotReady)"])

    def test_tool_says_when_there_is_nothing_to_compare(self):
        box = tools.Toolbox(self.s, clusters={})
        with mock.patch.object(history, "take", lambda b: {"time": 5000, "docker": {}, "k8s": {}}):
            self.assertIn("Nothing was recorded before now", box.what_changed("1h"))
            with self.assertRaises(tools.BadInput):
                box.what_changed("yesterday")


class Watch(unittest.TestCase):
    def test_each_problem_belongs_to_a_lane(self):
        agents = {"host-02": "host-02"}
        for k, want in (("host-01 DOCKER|relay|x", "host-01"), ("host-02 agent", "host-02"), ("KUBERNETES vks-a|pod|x", "vks-a"),
                        ("vks sup prod1|machine|x", "sup"), ("DOCKER|web|x", "host-01")):
            self.assertEqual(watch.lane(k, "host-01", agents), want)

    def test_map_lists_each_container_with_its_state(self):
        box = mock.Mock(_docker_rows=lambda: [
            {"Names": "web", "State": "running", "Status": "Up 2 hours", "Image": "web:1"},
            {"Names": "relay", "State": "running", "Status": "Up 1 minute (unhealthy)", "Image": "relay:5"},
            {"Names": "helper", "State": "running", "Status": "Up 1 second", "Image": "ts:1"},
            {"Names": "old", "State": "exited", "Status": "Exited (1) 2 days ago", "Image": "old:1"}],
            _meminfo=lambda: {"MemTotal": 1000, "MemAvailable": 250}, _disks=lambda: [(91, "/data: 91% used")])
        detail = {"web": {"restarts": 0}, "relay": {"restarts": 7}, "old": {}}
        with mock.patch.object(history, "_docker", lambda: detail):
            got = watch.local_map(box)
        self.assertEqual([(c["name"], c["state"]) for c in got["containers"]], [("old", "exited"), ("relay", "unhealthy"), ("web", "running")])
        self.assertEqual(got["containers"][1]["restarts"], 7)
        self.assertEqual(got["memory"], [750, 1000])
        self.assertEqual(got["disks"], [[91, "/data"]])

    def run_watch(self, docker_rounds, argv=(), kube=None, agents=None):
        box = mock.Mock(clusters={"vks": None} if kube else {}, roles={"vks": "workload"}, agents=agents or {}, here="host-01", s=Settings())
        box._disks.return_value = [(95, "/data: 95% used, 1.0 GB free of 20.0 GB"), (40, "/: 40% used")]
        box._meminfo.return_value = {"MemAvailable": 8000, "MemTotal": 16000}
        box._docker_summary.side_effect = docker_rounds
        box._swarm_summary.return_value = "SWARM: not active"
        box._k8s_summary.return_value = kube
        out, logged = io.StringIO(), []
        with redirect_stdout(out), mock.patch.object(history, "record", lambda b: None):
            code = watch.main(Settings(), box, list(argv), logged.append, sleep=lambda s: None, rounds=len(docker_rounds))
        return code, out.getvalue(), logged

    def test_speaks_only_on_change(self):
        bad = "DOCKER: 1 of 2 containers running; 1 need a look\n- relay: Exited (1) {} minutes ago"
        code, out, logged = self.run_watch([
            "DOCKER: 2 of 2 containers running; 0 need a look", bad.format(2), bad.format(9),
            "DOCKER: 2 of 2 containers running; 0 need a look"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("PROBLEM   host: disk /data: 95% used"), 1)
        self.assertEqual(out.count("NEW       docker: relay: Exited (1) 2 minutes ago"), 1)
        self.assertEqual(out.count("NEW "), 1)  # the same problem getting older is not news
        self.assertEqual(out.count("OK AGAIN  docker: relay"), 1)
        self.assertIn("Watch found a new problem: docker: relay: Exited (1) 2 minutes ago", logged)

    def test_unreachable_cluster_is_a_problem(self):
        _, out, _ = self.run_watch(["DOCKER: 1 of 1 containers running; 0 need a look"],
                                   kube="KUBERNETES vks: not reachable: the login was refused: the token has expired or is wrong.")
        self.assertIn("PROBLEM   kubernetes vks: not reachable: the login was refused", out)

    def test_a_failed_round_does_not_end_the_watch(self):
        _, out, _ = self.run_watch([RuntimeError("docker is down"), "DOCKER: 1 of 1 containers running; 0 need a look"])
        self.assertIn("This round of checks failed (docker is down)", out)

    def test_bad_arguments(self):
        self.assertEqual(self.run_watch([], argv=["--often"])[0], 2)

    def test_hub_names_the_host_of_each_problem(self):
        def ask(settings, host, tool, args=None, timeout=90):
            if host == "host-03":
                raise hosts.Unreachable("connection refused")
            return json.dumps({"problems": {"docker|relay exited": "docker: relay: Exited (1) 2 minutes ago"},
                               "lines": [{"kind": "Docker", "where": "", "line": "1 of 2 containers running", "problems": 1}]})
        with mock.patch.object(hosts, "ask", ask):
            _, out, _ = self.run_watch(["DOCKER: 1 of 1 containers running; 0 need a look"],
                                       agents={"host-02": "host-02", "host-03": "host-03"})
        self.assertIn("PROBLEM   host-01 host: disk /data", out)
        self.assertIn("PROBLEM   host-02 docker: relay: Exited (1) 2 minutes ago", out)
        self.assertIn("PROBLEM   host-03 its agent did not answer: connection refused", out)
        self.assertIn("and 2 other host(s)", out)


class Report(unittest.TestCase):
    def test_report_uses_the_conversation_and_is_saved(self):
        s = Settings(llm_url="http://x", llm_model="m", kube_dir="/none", log_dir=tempfile.mkdtemp())
        ui = UI()
        ui.spinner, ui.done = mock.Mock(), lambda: None
        sess = engine.Session(s, ui)
        self.assertIsNone(sess.report())
        self.assertIn("Nothing to write up yet", ui.notices[0])
        sess.messages += [{"role": "user", "content": "why is relay down?"}, call("docker_list"),
                          {"role": "tool", "tool_call_id": "1", "content": "relay Exited (1)"},
                          {"role": "assistant", "content": "It exited."}]
        seen = {}

        def fake(settings, messages, tools=None, **kw):
            seen["last"], seen["tools"] = messages[-1]["content"], tools
            return {"role": "assistant", "content": "SUMMARY\nrelay exited."}, "stop"
        out = io.StringIO()
        with mock.patch.object(llm, "chat", fake), redirect_stdout(out):
            cli.report(s, sess, ui)
        self.assertIn("incident report", seen["last"])
        self.assertIsNone(seen["tools"])
        name = os.listdir(os.path.join(s.log_dir, "reports"))[0]
        self.assertIn(f"Saved in the log folder: reports/{name}", out.getvalue())
        with open(os.path.join(s.log_dir, "reports", name)) as f:
            text = f.read()
        self.assertIn("SUMMARY\nrelay exited.", text)
        self.assertIn("Check it before passing it on", text)

    def test_a_report_is_named_after_the_problem_as_a_case_is(self):
        s = Settings(llm_model="m", log_dir=tempfile.mkdtemp(), runbook_dir=tempfile.mkdtemp(), web_users="a:x")
        self.assertIn("First line: TITLE:", engine.REPORT)
        text = "TITLE: web-1 down on host-02: killed for memory after image 2.4.1\nSUMMARY\nweb-1 was down. token=abcdef123456\nCAUSE\nmemory"
        name = cases.save_report(s, text)
        self.assertRegex(name, r"^\d{8}-\d{6}-web-1-down-on-host-02-killed-for-memory-after-imag\.md$")
        saved = cases.read_report(s, name)
        self.assertTrue(saved.startswith("# web-1 down on host-02: killed for memory after image 2.4.1\nIncident report\nHost: "))
        self.assertEqual(saved.count("web-1 down on host-02: killed"), 1)   # the name is at the top once, not twice
        self.assertIn("SUMMARY\nweb-1 was down.", saved)
        self.assertNotIn("abcdef123456", saved)
        self.assertEqual(cases.report_title(saved), "web-1 down on host-02: killed for memory after image 2.4.1")
        for said, want in (("**TITLE:** `relay` restarts every minute", "relay restarts every minute"),
                           ("Here is the report.\n\nTITLE: db volume full on host-03\n\nSUMMARY\nx", "db volume full on host-03"),
                           ("## Title: Swarm node edge-3 Down\nSUMMARY\nx", "Swarm node edge-3 Down")):
            self.assertEqual(cases.report_title(said), want)

    def test_a_report_made_before_reports_had_names_is_named_from_its_summary(self):
        s = Settings(llm_model="m", log_dir=tempfile.mkdtemp(), runbook_dir=tempfile.mkdtemp(), web_users="a:x")
        os.makedirs(os.path.join(s.log_dir, "reports"))
        old = ("Incident report\nHost: host-07\nMade: 2026-11-27 20:26, by the model m from a troubleshooter chat. Check it "
               "before passing it on.\n\nSUMMARY\nedge-3 was shown as Down in the swarm on host-07.\nIt is unreachable.\n\nTIMELINE\nx\n")
        with open(os.path.join(s.log_dir, "reports", "20261127-202641.md"), "w") as f:
            f.write(old)
        self.assertEqual(cases.report_title(old), "edge-3 was shown as Down in the swarm on host-07")
        self.assertEqual(cases.report_title("Incident report\nHost: h\n\nnothing with headings"), "Incident report")
        long = cases.report_title("SUMMARY\n" + "the relay container kept restarting " * 9)
        self.assertLessEqual(len(long), 111)
        self.assertTrue(long.endswith("…"))
        cases.save_report(s, "SUMMARY\nall fine")                        # the model forgot the title line: still named
        with mock.patch.object(web.AutoTrace, "_work", lambda self: None):
            rows = web.Site(s, lambda line: None).library()["reports"]
        self.assertEqual(sorted(r["title"] for r in rows), ["all fine", "edge-3 was shown as Down in the swarm on host-07"])
        byname = {r["title"]: r for r in rows}
        self.assertEqual((byname["edge-3 was shown as Down in the swarm on host-07"]["host"], byname["edge-3 was shown as Down in the swarm on host-07"]["saved"]),
                         ("host-07", "2026-11-27 20:26"))
        self.assertIn("unreachable", byname["edge-3 was shown as Down in the swarm on host-07"]["find"])   # Find looks in the text too
        self.assertFalse(any("Incident report 20" in r["title"] for r in rows))
        for bad in ("../x.md", "20261127-202641-../../x.md", "20261127-202641-UPPER.md", "x.md", "20261127-202641-.md"):
            self.assertIsNone(cases.read_report(s, bad), bad)

    def test_the_page_says_where_the_report_went_by_its_name(self):
        s = Settings(llm_url="http://x", llm_model="m", kube_dir="/none", log_dir=tempfile.mkdtemp())
        chat = autotrace.Chat("c1", "alice", s, lambda line: None)
        chat.session.messages += [{"role": "user", "content": "why?"}, call("docker_list"),
                                  {"role": "tool", "tool_call_id": "1", "content": "relay Exited (1)"}]
        reply = {"role": "assistant", "content": "TITLE: relay exited with code 1\nSUMMARY\nrelay exited."}
        with mock.patch.object(llm, "chat", lambda *a, **k: (reply, "stop")):
            chat.report()
        saved = [e["d"] for e in chat.events if e["t"] == "saved"][0]
        self.assertIn("Saved in the Library, under Reports: relay exited with code 1", saved)
        self.assertRegex(saved, r"\(reports/\d{8}-\d{6}-relay-exited-with-code-1\.md\)$")


NOTE = """TITLE: web pods crash after rollout: missing PAYMENT_URL
SYMPTOM
Pods of deployment shop/web in CrashLoopBackOff. Log: FATAL: missing required setting PAYMENT_URL
CAUSE
Image 1.3 needs PAYMENT_URL; the configmap did not have it. password=hunter2hunter2
FIX
Added PAYMENT_URL to configmap web-config and restarted. Confirmed.
CHECK
k8s_workload_logs on deployment web, match FATAL
WORDS: web shop CrashLoopBackOff PAYMENT_URL configmap rollout"""


class Cases(unittest.TestCase):
    def setUp(self):
        base = tempfile.mkdtemp()
        self.s = Settings(llm_url="http://x", llm_model="m", kube_dir="/none",
                          log_dir=os.path.join(base, "logs"), runbook_dir=os.path.join(base, "runbooks"))
        os.makedirs(self.s.log_dir)
        os.makedirs(self.s.runbook_dir)

    def share(self):
        """What ./ts does on the host after a chat."""
        todo = cases.waiting(self.s)
        for key in todo["delete"]:
            host, name = key.split("/")
            os.unlink(os.path.join(self.s.runbook_dir, "_cases", host, name))
        for key, text in todo["save"].items():
            host, name = key.split("/")
            os.makedirs(os.path.join(self.s.runbook_dir, "_cases", host), exist_ok=True)
            with open(os.path.join(self.s.runbook_dir, "_cases", host, name), "w") as f:
                f.write(text)
        cases.sent(self.s, list(todo["save"]) + todo["delete"])

    def test_saved_case_is_found_by_its_words_and_masked(self):
        name = cases.save(self.s, NOTE, "work")
        self.assertRegex(name, r"^\d{8}-\d{6}-web-pods-crash-after-rollout-missing-payment-url\.md$")
        out = cases.search(self.s, "PAYMENT_URL crashloopbackoff")
        self.assertIn("Each is a lead, not proof", out)
        self.assertIn("# web pods crash after rollout: missing PAYMENT_URL", out)
        self.assertIn("context work", out)
        self.assertNotIn("hunter2", out)
        self.assertIn("None of the 1 saved cases", cases.search(self.s, "postgres"))
        self.assertIn("- web pods crash after rollout: missing PAYMENT_URL", cases.search(self.s, ""))

    def test_best_match_first_and_only_a_few_in_full(self):
        for n in range(5):
            cases.save(self.s, f"TITLE: disk full on node {n}\nSYMPTOM\nno space left on device\nWORDS: disk node", "")
            os.rename(os.path.join(self.s.log_dir, "cases", os.listdir(os.path.join(self.s.log_dir, "cases"))[0],
                                   sorted(os.listdir(os.path.join(self.s.log_dir, "cases", os.listdir(os.path.join(self.s.log_dir, "cases"))[0])))[-1]),
                      os.path.join(self.s.log_dir, "cases", os.listdir(os.path.join(self.s.log_dir, "cases"))[0], f"2026010{n}-000000-disk-{n}.md"))
        cases.save(self.s, NOTE, "")
        out = cases.search(self.s, "PAYMENT_URL disk")
        self.assertEqual(out.count("--- case from host"), 3)
        self.assertIn("Also matching: ", out)
        self.assertLess(out.index("disk full on node 4"), out.index("disk full on node 3"))

    def test_copied_to_the_shared_folder_once_and_then_read_from_there(self):
        name = cases.save(self.s, NOTE, "")
        host = os.listdir(os.path.join(self.s.log_dir, "cases"))[0]
        self.assertEqual(list(cases.waiting(self.s)["save"]), [f"{host}/{name}"])
        self.share()
        self.assertEqual(cases.waiting(self.s), {"save": {}, "delete": []})
        self.assertEqual(os.listdir(os.path.join(self.s.log_dir, "cases", host)), [])
        self.assertEqual(len(cases.all_cases(self.s)), 1)
        os.unlink(os.path.join(self.s.runbook_dir, "_cases", host, name))  # the operator deletes a case
        self.assertEqual(cases.all_cases(self.s), [])                      # ... and it does not come back

    def test_local_copy_is_kept_until_the_shared_one_exists(self):
        name = cases.save(self.s, NOTE, "")
        host = os.listdir(os.path.join(self.s.log_dir, "cases"))[0]
        cases.sent(self.s, [f"{host}/{name}", "../../etc/passwd", "x"])
        self.assertEqual(len(cases.all_cases(self.s)), 1)

    def test_edit_and_delete_from_the_page_reach_the_shared_folder(self):
        name = cases.save(self.s, NOTE, "")
        host = os.listdir(os.path.join(self.s.log_dir, "cases"))[0]
        key = f"{host}/{name}"
        self.share()
        shared = os.path.join(self.s.runbook_dir, "_cases", host, name)
        cases.rewrite(self.s, key, "TITLE: corrected\nCAUSE\nthe real one, token=abcdefgh12345678")
        self.assertIn("corrected", cases.find(self.s, key))        # at once on this host
        self.assertNotIn("abcdefgh12345678", cases.find(self.s, key))
        with open(shared) as f:
            self.assertIn("PAYMENT_URL", f.read())                  # the shared copy waits for ./ts
        self.share()
        with open(shared) as f:
            self.assertIn("corrected", f.read())
        self.assertEqual(cases.waiting(self.s), {"save": {}, "delete": []})
        cases.remove(self.s, key)
        self.assertEqual(cases.all_cases(self.s), [])
        self.assertTrue(os.path.exists(shared))
        self.share()
        self.assertFalse(os.path.exists(shared))
        self.assertEqual(cases.waiting(self.s), {"save": {}, "delete": []})
        for bad in ("../x/y.md", "host/../../etc.md", "nohost"):
            with self.assertRaises(ValueError):
                cases.remove(self.s, bad)

    def test_a_case_not_yet_shared_is_edited_and_deleted_in_place(self):
        name = cases.save(self.s, NOTE, "")
        key = f"{os.listdir(os.path.join(self.s.log_dir, 'cases'))[0]}/{name}"
        cases.rewrite(self.s, key, "TITLE: corrected")
        self.assertEqual(cases.find(self.s, key).strip(), "TITLE: corrected")
        cases.remove(self.s, key)
        self.assertEqual(cases.waiting(self.s), {"save": {}, "delete": []})

    def test_cases_are_not_runbooks_and_other_files_are_ignored(self):
        cases.save(self.s, NOTE, "")
        self.share()
        folder = os.path.join(self.s.runbook_dir, "_cases", os.listdir(os.path.join(self.s.runbook_dir, "_cases"))[0])
        for bad in (".hidden.md", "notes.txt"):
            with open(os.path.join(folder, bad), "w") as f:
                f.write("x")
        box = tools.Toolbox(self.s, clusters={})
        self.assertEqual(box._runbooks(), [])
        self.assertEqual(len(cases.all_cases(self.s)), 1)
        self.assertIn("PAYMENT_URL", box.tools["past_cases"].fn(words="payment_url"))

    def test_chat_is_told_about_cases_only_when_there_are_some(self):
        sess = engine.Session(self.s, UI())
        self.assertNotIn("past_cases", sess.messages[0]["content"])
        self.assertIn("/case", sess.messages[0]["content"])
        cases.save(self.s, NOTE, "")
        sess.reset()
        self.assertIn("1 past cases are saved", sess.messages[0]["content"])

    def run_case(self, answer):
        ui = UI()
        ui.spinner, ui.done = mock.Mock(), lambda: None
        sess = engine.Session(self.s, ui)
        sess.messages += [{"role": "user", "content": "why is web down?"}, call("docker_list"),
                          {"role": "tool", "tool_call_id": "1", "content": "x"}, {"role": "assistant", "content": "y"}]
        out, logged = io.StringIO(), []
        with mock.patch.object(llm, "chat", lambda *a, **k: ({"role": "assistant", "content": NOTE}, "stop")), \
                mock.patch("builtins.input", lambda prompt: answer), redirect_stdout(out):
            cli.case(self.s, sess, ui, logged.append)
        return out.getvalue(), logged

    def test_case_command_saves_only_on_yes(self):
        out, logged = self.run_case("no")
        self.assertIn("Not saved.", out)
        self.assertEqual(cases.all_cases(self.s), [])
        out, logged = self.run_case("yes")
        self.assertIn("Saved: web pods crash after rollout: missing PAYMENT_URL", out)
        self.assertEqual(len(cases.all_cases(self.s)), 1)
        self.assertTrue(logged[0].startswith("You saved a case: "))

    def test_launcher_writes_cases_to_the_shared_folder(self):
        home, calls = tempfile.mkdtemp(), []
        found = {"save": {"host-a/20261115-000000-web.md": "# web\ntext", "../x/evil.md": "bad", "host-a/.hid.md": "bad",
                          "host-a/a b.md": "bad", "host-a/notes.txt": "bad"},
                 "delete": ["host-a/20260101-000000-old.md", "../../etc/passwd"]}
        os.makedirs(os.path.join(home, "runbooks", "_cases", "host-a"))
        with open(os.path.join(home, "runbooks", "_cases", "host-a", "20260101-000000-old.md"), "w") as f:
            f.write("old")

        def quiet(argv):
            calls.append(argv)
            return "" if "--sent" in argv else json.dumps(found)
        out, here = io.StringIO(), os.getcwd()
        os.chdir(home)
        try:
            with mock.patch.object(launcher, "quiet", quiet), redirect_stdout(out):
                launcher.share_cases()
        finally:
            os.chdir(here)
        self.assertEqual(os.listdir(os.path.join(home, "runbooks", "_cases")), ["host-a"])
        self.assertEqual(os.listdir(os.path.join(home, "runbooks", "_cases", "host-a")), ["20261115-000000-web.md"])
        self.assertEqual(calls[-1][-3:], ["--sent", "host-a/20260101-000000-old.md", "host-a/20261115-000000-web.md"])
        self.assertIn("Updated 2 case(s) for every host", out.getvalue())
        self.assertEqual(os.stat(os.path.join(home, "runbooks", "_cases", "host-a", "20261115-000000-web.md")).st_mode & 0o777, 0o644)


class LearnModel(unittest.TestCase):
    CHAT = dict(llm_url="https://gpt.example/v1", llm_model="gpt-5.4", llm_api_key="chat-key")

    def test_same_as_chat_when_not_set(self):
        s = Settings(**self.CHAT)
        self.assertIs(config.for_learning(s), s)

    def test_other_server_never_gets_the_chat_key(self):
        got = config.for_learning(Settings(**self.CHAT, learn_llm_url="http://vllm.example/v1", learn_llm_model="nemotron"))
        self.assertEqual((got.llm_url, got.llm_model, got.llm_api_key), ("http://vllm.example/v1", "nemotron", ""))
        got = config.for_learning(Settings(**self.CHAT, learn_llm_url="http://vllm.example/v1", learn_llm_model="nemotron",
                                           learn_llm_api_key="learn-key"))
        self.assertEqual(got.llm_api_key, "learn-key")

    def test_other_model_on_the_same_server_keeps_the_key(self):
        got = config.for_learning(Settings(**self.CHAT, learn_llm_model="gpt-5.4-mini"))
        self.assertEqual((got.llm_url, got.llm_model, got.llm_api_key), ("https://gpt.example/v1", "gpt-5.4-mini", "chat-key"))

    def test_learn_talks_to_the_learn_model(self):
        seen = {}

        def fake(settings, argv, log):
            seen["model"], seen["reasoning"] = settings.llm_model, settings.llm_reasoning
            return 0
        with mock.patch.object(learn, "_learn", fake):
            learn.main(Settings(**self.CHAT, learn_llm_model="nemotron"), ["/apps/x"], lambda line: None)
        self.assertEqual(seen, {"model": "nemotron", "reasoning": "off"})


class SupervisorIsNotChanged(unittest.TestCase):
    def test_fix_tools_refuse_a_supervisor(self):
        box = tools.Toolbox(Settings(), clusters={"work": tools.Cluster("work", "", "work"), "super": tools.Cluster("super", "", "super")})
        box.roles = {"work": "workload", "super": "supervisor"}
        self.addCleanup(World(objects=shop()).on().close)
        for change in (lambda c: box.k8s_delete_pod(c, "web-1", "shop"), lambda c: box.k8s_restart(c, "deployments", "web", "shop"),
                       lambda c: box.k8s_scale(c, "deployments", "web", "shop", 5)):
            self.assertIsInstance(change("work"), tools.Change)
            with self.assertRaises(tools.BadInput) as e:
                change("super")
            self.assertIn("nothing there is changed from here", str(e.exception))

    def test_refusal_reaches_the_model_and_nothing_is_asked(self):
        ui = UI(approve=True)
        sess = engine.Session(Settings(llm_url="http://x", llm_model="m", kube_dir="/none"), ui,
                              toolbox=tools.Toolbox(Settings(), clusters={"super": tools.Cluster("super", "", "super")}))
        sess.box.roles = {"super": "supervisor"}
        text = sess._run_one(call("k8s_restart", **{"kind": "deployments", "name": "web", "namespace": "shop", "reason": "it is stuck"})["tool_calls"][0], {})
        self.assertIn("Refused: super is a VMware Supervisor", text)
        self.assertEqual(ui.asked, [])


class Recorder(unittest.TestCase):
    def test_records_on_its_timer_and_can_be_turned_off(self):
        taken, slept, out = [], [], io.StringIO()
        with mock.patch.object(history, "record", taken.append), redirect_stdout(out):
            history.record_forever("box", 5, sleep=slept.append, rounds=3)
            history.record_forever("box", 0, sleep=slept.append, rounds=3)
        self.assertEqual((taken, slept), (["box"] * 3, [300] * 3))
        self.assertIn("Background recording is off", out.getvalue())

    def test_snapshot_without_a_login_keeps_the_clusters_last_state(self):
        s = Settings(log_dir=tempfile.mkdtemp())
        history.save(s, snapshot(1000))
        no_login = {"time": 1300, "docker": snapshot(1300)["docker"], "k8s": {}}
        self.assertFalse(history.save(s, no_login))            # not a change: nothing new was seen
        self.assertFalse(history.save(s, snapshot(1600)))      # the chat comes back: still the same
        self.assertEqual(len(os.listdir(history.folder(s))), 1)
        got, _ = history.before(s, 2000)
        self.assertIn("a", got["k8s"])


def on(host, **more):
    """Settings as seen on the host named `host`."""
    return mock.patch.object(config.socket, "gethostname", lambda: host), Settings(**more)


class Roles(unittest.TestCase):
    def test_one_setting_decides_what_each_host_is(self):
        for host, want in (("host-01", "hub"), ("HOST-01.example.com", "hub"), ("host-02", "agent")):
            patch, s = on(host, hub_host="host-01", agent_hosts=("host-01", "host-02", "host-03=10.0.0.13"))
            with patch:
                self.assertEqual(config.role(s), want)
                self.assertEqual(config.agents(s), {"host-02": "host-02", "host-03": "10.0.0.13"} if want == "hub" else {})
        patch, s = on("host-01")
        with patch:
            self.assertEqual(config.role(s), "alone")

    def test_only_the_hub_gets_a_host_choice_and_never_on_cluster_tools(self):
        patch, s = on("host-01", hub_host="host-01", agent_hosts=("host-02",))
        with patch:
            box = tools.Toolbox(s, clusters=ONE)
        self.assertEqual(box.tools["docker_logs"].params["host"].enum, ("host-01", "host-02"))
        for name in tools.HOST_FIXES:                                    # a host's own Docker and Swarm can be fixed from the hub
            self.assertEqual(box.tools[name].params["host"].enum, ("host-01", "host-02"))
        for name in ("k8s_get", "k8s_delete_pod", "k8s_restart", "k8s_scale", "vks_cluster_health", "past_cases", "k8s_contexts"):
            self.assertNotIn("host", box.tools[name].params)
        self.assertEqual(box.tools["read_runbook"].params["host"].enum, ())  # its own argument: whose runbook
        patch, s = on("host-02", hub_host="host-01", agent_hosts=("host-02",))
        with patch:
            self.assertNotIn("host", tools.Toolbox(s, clusters={}).tools["docker_logs"].params)

    def test_a_tool_goes_to_the_other_host_only_when_asked(self):
        patch, s = on("host-01", hub_host="host-01", agent_hosts=("host-02",))
        asked = []

        def ask(settings, host, tool, args=None, timeout=90):
            asked.append((host, tool, args))
            if host == "host-02":
                return "from host-02"
            raise hosts.Unreachable("no answer")
        with patch, mock.patch.object(hosts, "ask", ask), mock.patch.object(tools, "run", lambda *a, **k: reply(True, "from here")):
            box = tools.Toolbox(s, clusters={})
            t = box.tools["docker_logs"]
            self.assertEqual(t.fn(**t.check({"container": "web", "host": "host-02", "tail": 5})), "from host-02")
            self.assertEqual(asked, [("host-02", "docker_logs", {"container": "web", "tail": 5})])
            self.assertEqual(t.fn(**t.check({"container": "web"})), "from here")
            self.assertEqual(t.fn(**t.check({"container": "web", "host": "host-01"})), "from here")
            self.assertEqual(len(asked), 1)
            self.assertEqual(t.describe({"container": "web", "host": "host-02"}), "Read logs of container web on host-02")
            with self.assertRaises(tools.BadInput):
                t.check({"container": "web", "host": "host-99"})

    def test_what_changed_on_the_hub_looks_at_every_host_each_under_its_name(self):
        patch, s = on("host-01", hub_host="host-01", agent_hosts=("host-02", "host-03"))
        asked = []

        def ask(settings, host, tool, args=None, timeout=90):
            asked.append((host, tool))
            if host == "host-02":
                return "- new container relay"
            raise hosts.Unreachable("no answer")
        with patch, mock.patch.object(hosts, "ask", ask), mock.patch.object(history, "what_changed", lambda box, since: "- new container web"):
            box = tools.Toolbox(s, clusters={})
            t = box.tools["what_changed"]
            out = t.fn(**t.check({"since": "6h"}))
            self.assertEqual(sorted(asked), [("host-02", "what_changed"), ("host-03", "what_changed")])
            self.assertLess(out.index("=== HOST host-01"), out.index("- new container web"))
            self.assertLess(out.index("- new container web"), out.index("=== HOST host-02"))
            self.assertLess(out.index("=== HOST host-02"), out.index("- new container relay"))
            self.assertIn("Could not look at host-03: no answer", out)
            asked.clear()
            self.assertEqual(t.fn(**t.check({"since": "6h", "host": "host-01"})), "- new container web")
            self.assertEqual(t.fn(**t.check({"since": "6h", "host": "host-02"})), "- new container relay")
            self.assertEqual(asked, [("host-02", "what_changed")])

    def test_model_is_told_about_the_other_hosts(self):
        patch, s = on("host-01", hub_host="host-01", agent_hosts=("host-02",), llm_url="http://x", llm_model="m", kube_dir="/none")
        with patch:
            sess = engine.Session(s, UI())
        self.assertIn("You are on the hub host host-01", sess.messages[0]["content"])
        self.assertIn("The Docker and Swarm fix tools take host too", sess.messages[0]["content"])
        self.assertIn("Kubernetes fixes always go from host-01", sess.messages[0]["content"])


class AgentAnswers(unittest.TestCase):
    def setUp(self):
        patch, s = on("host-02", hub_host="host-01=10.0.0.11", agent_key="k", log_dir=tempfile.mkdtemp())
        with patch:
            self.logged = []
            self.agent = hosts.Agent(s, self.logged.append)

    def test_looks_only_and_only_at_its_own_machine(self):
        for tool in ("docker_restart", "docker_stop", "k8s_get", "k8s_delete_pod", "vks_cluster_health", "past_cases", "read_runbook", "nonsense"):
            ok, text = self.agent.run(tool, {})
            self.assertFalse(ok)
            self.assertIn("not a tool this agent answers", text)

    def test_arguments_are_checked_as_in_a_chat(self):
        ok, text = self.agent.run("docker_inspect", {"container": "a;rm -rf /"})
        self.assertFalse(ok)
        self.assertIn("Refused", text)
        ok, text = self.agent.run("read_file", {"path": "/etc/shadow"})
        self.assertIn("Refused", text)
        self.assertTrue(any("Refused a read_file request from the hub" in line for line in self.logged))

    def test_runs_a_read_tool_and_logs_it(self):
        with mock.patch.object(tools, "run", lambda *a, **k: reply(True, "NAMES\nweb")):
            ok, text = self.agent.run("docker_list", {"include_stopped": False})
        self.assertTrue(ok)
        self.assertIn("web", text)
        self.assertIn("The hub asked: Listed containers", self.logged[-1])

    def test_only_the_hubs_address_may_call(self):
        self.assertTrue(self.agent.may_call("10.0.0.11"))
        self.assertTrue(self.agent.may_call("::ffff:10.0.0.11"))
        self.assertFalse(self.agent.may_call("10.0.0.99"))

    def test_not_ready_says_what_to_do(self):
        self.assertIn("./ts setup", hosts.not_ready(Settings()))
        self.assertIn("TLS_KEY", hosts.not_ready(Settings(agent_key="k")))
        self.assertIn("certificate", hosts.not_ready(Settings(agent_key="k", tls_key="x", tls_cert="/nowhere.pem")))

    def test_asking_an_unknown_host_is_refused_before_any_connection(self):
        patch, s = on("host-01", hub_host="host-01", agent_hosts=("host-02",))
        with patch, self.assertRaises(hosts.Unreachable) as e:
            hosts.ask(s, "host-99", "docker_list")
        self.assertIn("not one of the agent hosts", str(e.exception))


class DockerOnly(unittest.TestCase):
    def test_off_means_no_cluster_tools_and_no_word_of_clusters(self):
        with mock.patch.dict(os.environ, {"KUBE_PROXIES": "vks|7001|;", "KUBE_CURRENT": "vks"}):
            self.assertIn("k8s_get", tools.Toolbox(Settings(kube_dir="/none")).tools)
            s = Settings(kubernetes=False, kube_dir="/none", llm_url="http://x", llm_model="m")
            box = tools.Toolbox(s)
            sess = engine.Session(s, UI())
        self.assertEqual([n for n in box.tools if n.startswith(("k8s_", "vks_", "pod_"))], [])
        self.assertNotIn("Kubernetes", sess.messages[0]["content"])
        self.assertIn("docker_list", box.tools)

    def test_launcher_reads_the_setting_and_starts_no_proxies(self):
        home = tempfile.mkdtemp()
        for text, want in (('  kubernetes: &kubernetes "off"\n', True), ('  kubernetes: &kubernetes "on"\n', False),
                           ('  # kubernetes: &kubernetes "off"\n  kubernetes: &kubernetes "on"\n', False), ("", False)):
            with open(os.path.join(home, "compose.yaml"), "w") as f:
                f.write("x-settings:\n" + text)
            with mock.patch.object(launcher, "HOME", home):
                self.assertEqual(launcher.kubernetes_off(), want)


class Setup(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        with open(os.path.join(self.home, ".env"), "w") as f:
            f.write("# Secrets only.\nLLM_API_KEY=keep-me\n")
        patches = [mock.patch.object(launcher, "ENV", os.path.join(self.home, ".env")),
                   mock.patch.object(launcher, "CERT", os.path.join(self.home, "certs", "troubleshooter-cert.pem"))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_it(self, fn, *args, passwords=()):
        given, out = list(passwords), io.StringIO()
        with mock.patch.object(launcher.getpass, "getpass", lambda prompt: given.pop(0)), redirect_stdout(out):
            code = fn(*args)
        return code, out.getvalue()

    def env(self):
        return launcher.env_read()[1]

    def test_setup_writes_keys_once_and_never_shows_them(self):
        code, out = self.run_it(launcher.setup, ["setup"])
        self.assertEqual(code, 0)
        env = self.env()
        self.assertEqual(env["LLM_API_KEY"], "keep-me")
        self.assertGreater(len(env["AGENT_KEY"]), 30)
        self.assertIn("PRIVATE KEY", __import__("base64").b64decode(env["TLS_KEY"]).decode())
        self.assertTrue(os.path.isfile(launcher.CERT))
        self.assertEqual(os.stat(launcher.ENV).st_mode & 0o777, 0o600)
        self.assertNotIn(env["AGENT_KEY"], out)
        self.assertNotIn(env["TLS_KEY"][:40], out)
        self.assertEqual(os.listdir(os.path.dirname(launcher.CERT)), ["troubleshooter-cert.pem"])
        code, out = self.run_it(launcher.setup, ["setup"])
        self.assertIn("Nothing to do", out)
        self.assertEqual(self.env()["AGENT_KEY"], env["AGENT_KEY"])

    def test_made_certificate_works_between_a_hub_and_an_agent(self):
        self.run_it(launcher.setup, ["setup"])
        env = self.env()
        s = Settings(agent_key=env["AGENT_KEY"], tls_key=env["TLS_KEY"], tls_cert=launcher.CERT)
        with mock.patch.object(hosts, "KEY_FILE", os.path.join(self.home, "key.pem")):
            self.assertEqual(hosts.not_ready(s), "")
            hosts.server_context(s)
            hosts.client_context(s)
            self.assertEqual(os.stat(os.path.join(self.home, "key.pem")).st_mode & 0o777, 0o600)

    def make(self, name, subject):
        key, cert = os.path.join(self.home, name + ".key"), os.path.join(self.home, name + ".pem")
        __import__("subprocess").run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "5", "-subj", subject,
                                      "-keyout", key, "-out", cert], check=True, capture_output=True)
        return cert, key

    def test_own_certificate_for_the_page_only(self):
        web_cert = os.path.join(self.home, "certs", "web-cert.pem")
        self.run_it(launcher.setup, ["setup"])
        cert, key = self.make("mine", "/CN=hub.example")
        other_cert, other_key = self.make("other", "/CN=other")
        with mock.patch.object(launcher, "WEB_CERT", web_cert), mock.patch.object(launcher, "START", self.home):
            for args, word in (([cert, other_key], "do not belong together"), ([key, key], "not a certificate"),
                               (["missing.pem", key], "Could not read"), ([cert], "Usage")):
                code, out = self.run_it(launcher.setup, ["setup", "--web-cert"] + args)
                self.assertNotEqual(code, 0)
                self.assertIn(word, out)
            self.assertNotIn("WEB_TLS_KEY", self.env())
            code, out = self.run_it(launcher.setup, ["setup", "--web-cert", "mine.pem", "mine.key"])  # names as typed
            self.assertEqual(code, 0)
            env = self.env()
            self.assertNotIn(env["WEB_TLS_KEY"][:40], out)
            s = Settings(agent_key=env["AGENT_KEY"], tls_key=env["TLS_KEY"], tls_cert=launcher.CERT,
                         web_tls_key=env["WEB_TLS_KEY"], web_cert=web_cert)
            self.assertTrue(hosts.own_web_cert(s))
            self.assertIn(hosts.days_left(web_cert), (4, 5))
            with mock.patch.object(hosts, "KEY_FILE", os.path.join(self.home, "k1")), \
                    mock.patch.object(hosts, "WEB_KEY_FILE", os.path.join(self.home, "k2")):
                hosts.server_context(s, web=True)
                self.assertTrue(os.path.exists(os.path.join(self.home, "k2")))
                self.assertFalse(os.path.exists(os.path.join(self.home, "k1")))   # the page did not touch the hosts' key
                hosts.server_context(s)                                            # agents: still the one setup made
                self.assertTrue(os.path.exists(os.path.join(self.home, "k1")))
            code, out = self.run_it(launcher.setup, ["setup", "--web-cert", "remove"])
            self.assertEqual(code, 0)
            self.assertFalse(os.path.exists(web_cert))
            self.assertFalse(hosts.own_web_cert(Settings(web_tls_key=self.env()["WEB_TLS_KEY"], web_cert=web_cert)))

    def test_a_key_with_a_passphrase_is_refused_with_the_way_out(self):
        cert, key = self.make("mine", "/CN=hub.example")
        locked = os.path.join(self.home, "locked.key")
        __import__("subprocess").run(["openssl", "pkey", "-in", key, "-aes256", "-passout", "pass:secret123", "-out", locked],
                                      check=True, capture_output=True)
        with mock.patch.object(launcher, "START", self.home):
            code, out = self.run_it(launcher.setup, ["setup", "--web-cert", cert, locked])
        self.assertEqual(code, 1)
        self.assertIn("openssl pkey -in", out)

    def test_accounts_are_kept_as_hashes(self):
        code, out = self.run_it(launcher.user, ["user", "add", "alice"], passwords=["correct horse 1", "correct horse 1"])
        self.assertEqual(code, 0)
        stored = web.users(Settings(web_users=self.env()["WEB_USERS"]))
        self.assertNotIn("correct horse", self.env()["WEB_USERS"])
        self.assertTrue(web.password_ok(stored["alice"], "correct horse 1"))
        self.assertFalse(web.password_ok(stored["alice"], "correct horse 2"))
        self.assertFalse(web.password_ok("nonsense", "x"))
        self.run_it(launcher.user, ["user", "add", "bob"], passwords=["another long one", "another long one"])
        self.assertEqual(sorted(web.users(Settings(web_users=self.env()["WEB_USERS"]))), ["alice", "bob"])
        self.assertIn("alice\nbob", self.run_it(launcher.user, ["user", "list"])[1])
        self.run_it(launcher.user, ["user", "remove", "alice"])
        self.assertEqual(list(web.users(Settings(web_users=self.env()["WEB_USERS"]))), ["bob"])

    def test_bad_passwords_and_names_change_nothing(self):
        for args, passwords in ((["user", "add", "al"], ["short", "short"]), (["user", "add", "al"], ["long enough 1", "different 22"]),
                                (["user", "add", "a b"], []), (["user", "add", "a,b:c"], []), (["user", "remove", "ghost"], [])):
            code, _ = self.run_it(launcher.user, args, passwords=passwords)
            self.assertNotEqual(code, 0)
        self.assertNotIn("WEB_USERS", self.env())


class Page(unittest.TestCase):
    def setUp(self):
        base = tempfile.mkdtemp()
        salt = "00" * 16
        import hashlib
        stored = "pbkdf2$1000$" + salt + "$" + hashlib.pbkdf2_hmac("sha256", b"right password", bytes.fromhex(salt), 1000).hex()
        self.s = Settings(llm_url="", llm_model="m", kube_dir="/none", log_dir=os.path.join(base, "logs"),
                          runbook_dir=os.path.join(base, "runbooks"), web_users="alice:" + stored + ",bob:" + stored)
        os.makedirs(self.s.log_dir)
        os.makedirs(os.path.join(self.s.runbook_dir, "host-01"))
        self.logged = []
        self.site = web.Site(self.s, self.logged.append)

    def test_a_hash_written_by_user_add_survives_docker_compose(self):
        """Compose reads "$ab12" in .env as a variable: ./ts user add writes dots, and old "$" hashes still work."""
        salt = "ab" * 16
        digest = hashlib.pbkdf2_hmac("sha256", b"right password", bytes.fromhex(salt), 1000).hex()
        self.assertTrue(web.password_ok(f"pbkdf2.1000.{salt}.{digest}", "right password"))
        self.assertTrue(web.password_ok(f"pbkdf2$1000${salt}${digest}", "right password"))
        self.assertTrue(web.account_whole(f"pbkdf2.1000.{salt}.{digest}"))
        self.assertFalse(web.account_whole(f"pbkdf2$1000$${digest}"))  # what Compose left of it
        env = os.path.join(tempfile.mkdtemp(), ".env")
        with mock.patch.object(launcher, "ENV", env), mock.patch.object(launcher.getpass, "getpass", lambda prompt: "a-long-password"), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.user(["user", "add", "carol"]), 0)
        with open(env) as f:
            row = f.read().strip()
        self.assertNotIn("$", row)
        self.assertTrue(web.password_ok(row.split(":", 1)[1], "a-long-password"))

    def test_the_model_name_is_hidden_unless_asked_for(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WEB_SHOW_MODEL", None)
            self.assertFalse(config.load().web_show_model)
        with mock.patch.dict(os.environ, {"WEB_SHOW_MODEL": "on"}):
            self.assertTrue(config.load().web_show_model)
        src = inspect.getsource(web)
        self.assertIn('"model": s.llm_model if s.web_show_model else ""', src)
        self.assertIn('(me.model ? " · " + me.model : "")', webpage.JS)

    def test_the_page_learns_of_new_logins_without_a_reload(self):
        """The Context list on Trace was read once, when the page loaded: a login made later never showed."""
        self.assertIn('"contexts": list(site.health.box.clusters)', inspect.getsource(web))
        self.assertIn("h.contexts.join", webpage.JS)
        self.assertIn('$("context-pick").hidden = !me.kubernetes;', webpage.JS)

    def test_sign_in_and_lockout(self):
        token, why = self.site.sign_in("alice", "right password", "10.0.0.5")
        self.assertEqual(self.site.who(token), "alice")
        self.assertIsNone(self.site.who("made-up"))
        self.site.sign_out(token)
        self.assertIsNone(self.site.who(token))
        for _ in range(5):
            self.assertEqual(self.site.sign_in("alice", "wrong", "10.0.0.6"), (None, "Wrong name or password."))
        self.assertIn("Too many wrong tries", self.site.sign_in("alice", "right password", "10.0.0.6")[1])
        self.assertIsNotNone(self.site.sign_in("alice", "right password", "10.0.0.7")[0])  # another address is not locked
        self.assertEqual(self.site.sign_in("ghost", "right password", "10.0.0.8"), (None, "Wrong name or password."))
        self.assertTrue(any("signed in to the page" in line for line in self.logged))

    def pod_site(self):
        """A page whose hub has one cluster, prod1, with a namespace shop."""
        box = self.site.health.box
        box.clusters = {"prod1": tools.Cluster("prod1", "", "prod1")}
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 86400))
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 240))
        def pod(name, owner, kind="ReplicaSet", hash_="7f9c6b8d4", ready=True, waiting="", restarts=0, phase="Running", last=None):
            meta = {"name": name, "namespace": "shop", "labels": {"pod-template-hash": hash_} if hash_ else {},
                    "ownerReferences": [{"kind": kind, "name": owner}] if owner else []}
            c = {"name": "app", "ready": ready, "restartCount": restarts,
                 "state": {"waiting": {"reason": waiting}} if waiting else {"running": {}}}
            if last:
                c["lastState"] = {"terminated": {"finishedAt": last, "exitCode": 1}}
            return {"metadata": meta, "spec": {"nodeName": "w-3", "containers": [{"name": "app", "image": "shop/api:2.1"}]},
                    "status": {"phase": phase, "startTime": old, "containerStatuses": [c]}}
        self.items = [pod("api-7f9c6b8d4-x2kqv", "api-7f9c6b8d4"), pod("api-7f9c6b8d4-p8wn2", "api-7f9c6b8d4"),
                      pod("worker-5d9f8-q7mzk", "worker-5d9f8", hash_="5d9f8", ready=False, waiting="CrashLoopBackOff",
                          restarts=9, last=recent),
                      pod("db-0", "db", kind="StatefulSet", hash_=None, restarts=6, last=old),
                      pod("report-29001-abcde", "report-29001234", kind="Job", hash_=None, phase="Succeeded", ready=False)]
        self.asked = []

        def fake(argv, timeout=30, parsed=False):
            self.asked.append(argv)
            if "logs" in argv:
                return reply(True, "2026-11-20T02:49:07.1Z ERROR Connection refused, password=hunter2\n")
            if "pod" in argv:
                return reply(True, json.dumps(self.items[2]))
            return reply(True, json.dumps({"items": self.items}))
        return fake

    def test_a_namespace_lists_its_pods_by_workload_with_trouble_first(self):
        fake = self.pod_site()
        with mock.patch.object(tools, "run", fake):
            d = self.site.pods("prod1", "shop")
        self.assertEqual(d["count"], 5)
        first = d["workloads"][0]
        self.assertEqual((first["kind"], first["name"], first["trouble"]), ("deployment", "worker", 1))
        self.assertIn("CrashLoopBackOff", first["pods"][0]["trouble"])
        names = {(g["kind"], g["name"]): g for g in d["workloads"]}
        self.assertEqual(names[("deployment", "api")]["ready"], 2)
        self.assertIn(("statefulset", "db"), names)
        self.assertIn(("cronjob", "report"), names)    # a CronJob's job keeps its CronJob's name
        db = names[("statefulset", "db")]["pods"][0]
        self.assertEqual((db["trouble"], db["restarts"]), ("", 6))   # restarts days ago are history, as in the watch
        self.assertEqual(names[("cronjob", "report")]["ready"], 1)   # a finished job counts as fine
        self.assertTrue(any("-n" in a and a[a.index("-n") + 1] == "shop" for a in self.asked))

    def test_one_pod_with_its_log_masked_and_the_previous_run(self):
        fake = self.pod_site()
        with mock.patch.object(tools, "run", fake):
            d = self.site.pod("prod1", "shop", "worker-5d9f8-q7mzk", previous=True)
        self.assertEqual(d["state"], "CrashLoopBackOff")
        self.assertEqual((d["restarts"], d["exit_code"], d["node"], d["images"]), (9, 1, "w-3", ["shop/api:2.1"]))
        self.assertEqual(d["workload"], "deployment worker")
        self.assertIn("Connection refused", d["logs"])
        self.assertNotIn("hunter2", d["logs"])   # secrets are masked, as in container logs
        logs = next(a for a in self.asked if "logs" in a)
        self.assertIn("--previous", logs)

    def test_pods_only_for_known_clusters_and_plain_names(self):
        self.pod_site()
        for args in (("elsewhere", "shop"), ("prod1", "shop; rm -rf /"), ("prod1", "")):
            with self.assertRaises(tools.BadInput):
                self.site.pods(*args)
        with self.assertRaises(tools.BadInput):
            self.site.pod("prod1", "shop", "../etc")

    def test_page_looks_only(self):
        chat = self.site.chat("alice")
        names = list(chat.session.box.tools)
        self.assertIn("docker_logs", names)
        self.assertEqual([n for n in names if n in ("docker_restart", "docker_stop", "k8s_restart", "k8s_scale", "swarm_scale")], [])
        self.assertFalse(chat.approve("x", "y", "z"))

    def test_a_chat_belongs_to_the_person_who_started_it(self):
        chat = self.site.chat("alice")
        self.assertIs(self.site.chat("alice", chat.id), chat)
        self.assertIsNone(self.site.chat("bob", chat.id))
        self.assertIsNone(self.site.chat("alice", "no-such-chat"))

    def test_a_question_becomes_events_with_each_steps_output_kept(self):
        chat = self.site.chat("alice")
        replies = [call("docker_list"), {"role": "assistant", "content": "web is **down**."}]

        def fake(settings, messages, tools=None, on_text=None, **kw):
            r = replies.pop(0)
            if r["content"] and on_text:
                on_text(r["content"])
            return r, "stop"
        with mock.patch.object(llm, "chat", fake), mock.patch.object(tools, "run", lambda *a, **k: reply(True, "NAMES\nweb Exited")):
            self.assertTrue(chat.run(lambda: chat.ask("why is web down?", "")))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                rows, busy = chat.since(0)
                if not busy:
                    break
                time.sleep(0.01)
        kinds = [e["t"] for e in rows]
        self.assertEqual(kinds, ["ask", "turn", "step", "result", "turn", "text", "done"])
        self.assertEqual(rows[2]["d"], "Listed containers")
        self.assertIn("web Exited", chat.outputs[1])
        self.assertEqual(chat.since(5)[0][0]["d"], "web is **down**.")
        self.assertTrue(any("[page, alice] You asked: why is web down?" in line for line in self.logged))

    def test_only_one_answer_at_a_time_and_stop_ends_it(self):
        chat = self.site.chat("alice")
        gate = __import__("threading").Event()
        self.assertTrue(chat.run(gate.wait))
        self.assertFalse(chat.run(lambda: None))
        gate.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and chat.since(0)[1]:
            time.sleep(0.01)
        chat.stopped = True
        with self.assertRaises(KeyboardInterrupt):
            chat.text("more")
        with self.assertRaises(KeyboardInterrupt):
            chat.step("a step")

    def test_library_reads_only_inside_its_folders(self):
        with open(os.path.join(self.s.runbook_dir, "host-01", "web.md"), "w") as f:
            f.write("# Runbook: web\nStatus: REVIEWED\n")
        name = cases.save(self.s, NOTE, "")
        report = cases.save_report(self.s, "SUMMARY\nall fine")
        got = self.site.library()
        self.assertEqual([r["id"] for r in got["runbooks"]], ["host-01/web"])
        self.assertEqual(got["runbooks"][0]["status"], "REVIEWED")
        self.assertEqual(len(got["cases"]), 1)
        self.assertEqual([r["id"] for r in got["reports"]], [report])
        self.assertIn("Status: REVIEWED", self.site.document("runbooks", "host-01/web"))
        self.assertIn("all fine", self.site.document("reports", report))
        self.assertIn("PAYMENT_URL", self.site.document("cases", got["cases"][0]["id"]))
        for kind, key in (("runbooks", "../../etc/passwd"), ("runbooks", "host-01/../../x"), ("runbooks", "_cases/x/" + name[:-3]),
                          ("reports", "../../etc/passwd"), ("reports", "x.md"), ("cases", "../x"), ("secrets", "x")):
            self.assertIsNone(self.site.document(kind, key))

    def test_health_keeps_when_each_problem_started_and_what_came_and_went(self):
        rounds = [{"problems": {"a": "host: disk /data 95% used"}, "lines": []},
                  {"problems": {"a": "host: disk /data 96% used", "b": "docker: web: Exited (1)"}, "lines": []},
                  {"problems": {"a": "host: disk /data 96% used"}, "lines": []}]
        with mock.patch.object(watch, "survey", lambda box: rounds.pop(0)):
            for _ in range(3):
                self.site.health.round()
        state = self.site.health.state()
        self.assertEqual([(p["text"], p["known"], p["early"]) for p in state["problems"]], [("host: disk /data 96% used", False, True)])
        self.assertEqual([(e["kind"], e["text"]) for e in state["events"]],   # the one that was there at the start is said at the second look
                         [("ok", "docker: web: Exited (1)"), ("new", "docker: web: Exited (1)"), ("new", "host: disk /data 96% used")])
        self.assertEqual(len(web.Health(self.s, lambda line: None).events), 3)  # kept across a restart

    def test_timeline_merges_changes_and_problems_newest_first(self):
        now = int(__import__("time").time())
        history.save(self.s, snapshot(now - 7200))
        history.save(self.s, snapshot(now - 1800, image="shop/web:1.3"))
        self.site.health.events = [{"time": now - 900, "kind": "new", "text": "pod shop/web-1: CrashLoopBackOff"}]
        got = self.site.changes(6)
        self.assertEqual([e["kind"] for e in got["events"]], ["problem", "change"])
        self.assertEqual(got["events"][1]["where"], "a")
        self.assertEqual(got["events"][1]["lane"], "a")
        self.assertEqual(got["lanes"], [self.site.health.box.here])
        self.assertIn(self.site.health.box.here, got["coverage"])
        self.assertIn("image shop/web:1.2 -> shop/web:1.3", got["events"][1]["text"])
        self.assertEqual(self.site.changes(0)["since"], now - 3600 if got["now"] == now else self.site.changes(0)["since"])
        self.assertTrue(got["coverage"][self.site.health.box.here])

    def test_map_shows_each_host_with_its_containers_and_problems_by_lane(self):
        with mock.patch.object(watch, "survey", lambda box: {"problems": {"DOCKER|relay|restarting": "docker: relay: Restarting"},
                                                             "lines": [{"kind": "Kubernetes", "where": "vks-a", "line": "3 nodes", "problems": 0}]}), \
                mock.patch.object(web.Health, "_hosts", lambda self: [{"name": self.box.here, "containers": []}]):
            self.site.health.round()
        state = self.site.health.state()
        self.assertEqual(state["problems"][0]["lane"], self.site.health.box.here)
        self.assertEqual(state["hosts"][0]["name"], self.site.health.box.here)
        self.assertEqual(state["clusters"], [{"name": "vks-a", "kind": "Kubernetes", "line": "3 nodes", "problems": 0,
                                              "role": "", "expired": False, "expires": 0, "paused": False, "blind": False,
                                              "context": "", "parent": "", "spaces": [], "more_spaces": 0}])

    def test_a_host_that_cannot_say_is_shown_with_the_reason(self):
        patch, s = on("host-01", hub_host="host-01", agent_hosts=("host-02", "host-03"), kube_dir="/none", log_dir=self.s.log_dir)

        def ask(settings, host, tool, args=None, timeout=90):
            if host == "host-02":
                return json.dumps({"containers": [{"name": "relay", "state": "restarting"}]})
            if host == "host-03":
                return "Refused: _map is not a tool this agent answers."
            raise AssertionError
        with patch, mock.patch.object(hosts, "ask", ask), mock.patch.object(watch, "local_map", lambda box: {"containers": []}):
            got = {h["name"]: h for h in web.Health(s, lambda line: None)._hosts()}
        self.assertEqual(got["host-01"]["role"], "hub")
        self.assertEqual(got["host-02"]["containers"][0]["name"], "relay")
        self.assertIn("older than this page", got["host-03"]["error"])

    def test_one_container_shows_its_logs_and_changes(self):
        box = self.site.health.box
        box.tools["docker_logs"].fn = lambda **a: "line 1\nline 2" if a["container"] == "relay" else "?"
        now = int(__import__("time").time())
        self.site.health.events = [{"time": now - 60, "kind": "new", "text": "docker: relay: Restarting", "lane": box.here},
                                   {"time": now - 60, "kind": "new", "text": "docker: web: Exited", "lane": box.here}]
        got = self.site.container(box.here, "relay")
        self.assertEqual(got["logs"], "line 1\nline 2")
        self.assertEqual([e["text"] for e in got["changes"]], ["docker: relay: Restarting"])
        with self.assertRaises(tools.BadInput):
            self.site.container("host-99", "relay")
        with self.assertRaises(tools.BadInput):
            self.site.container(box.here, "../x")

    def test_the_page_loads_nothing_from_elsewhere_and_never_writes_markup(self):
        for text in (webpage.INDEX, webpage.CSS, webpage.JS):
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)
        for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "alert(", "confirm(", "prompt("):
            self.assertNotIn(risky, webpage.JS)
        self.assertNotIn(" style=", webpage.INDEX)
        self.assertNotIn("onclick", webpage.INDEX.lower())


class Links(unittest.TestCase):
    def change(self, t, text, lane="host-02", after=None):
        return {"time": t, "after": t if after is None else after, "lane": lane, "text": text}

    def test_a_change_just_before_on_the_same_thing_is_linked(self):
        p = {"time": 1000, "lane": "host-02", "text": "host-02 docker: relay: Up 1 minute (unhealthy)"}
        got = links.find(p, [self.change(940, "container relay: image relay:4 -> relay:5"),
                             self.change(990, "container cache: image cache:1 -> cache:2")], 10)
        self.assertEqual((got["strength"], got["gap"]), ("linked", 60))
        self.assertEqual(links.say(got), "1 min after: container relay: image relay:4 -> relay:5")

    def test_same_host_other_name_is_only_maybe(self):
        p = {"time": 1000, "lane": "host-03", "text": "host-03 docker: web: Exited (1)"}
        got = links.find(p, [self.change(880, "container cache: image cache:1 -> cache:2", "host-03")], 10)
        self.assertEqual(got["strength"], "maybe")
        self.assertTrue(links.say(got).startswith("maybe: 2 min after"))

    def test_no_link_for_another_lane_too_long_before_after_or_a_restart(self):
        p = {"time": 2000, "lane": "host-02", "text": "docker: relay: Restarting"}
        for c in (self.change(1990, "container relay: image a -> b", "host-03"),     # another host
                  self.change(2000 - 16 * 60, "container relay: image a -> b"),      # 16 min before
                  self.change(2300, "container relay: image a -> b", after=2100),    # after the problem
                  self.change(1990, "container relay: started again at 2026-11-17 13:52 UTC"),  # a symptom
                  self.change(1990, "pod shop/relay-1: restarted 6 times"),
                  self.change(1990, "new pod shop/relay-2: restarted 3 times"),
                  self.change(1990, "container relay: state running -> exited; restarted by Docker 2 more times"),
                  self.change(1990, "deployment shop/relay: ready 3 -> 1")):
            self.assertIsNone(links.find(p, [c], 10), c["text"])

    def test_a_real_change_counts_even_beside_a_symptom(self):
        p = {"time": 2000, "lane": "host-02", "text": "docker: relay: Exited (1)"}
        for text in ("container relay: image a -> b; state running -> exited", "new container relay: image a, exited",
                     "container relay is gone", "configmap shop/relay-config: its content changed"):
            self.assertIsNotNone(links.find(p, [self.change(1990, text)], 10), text)

    def test_a_change_seen_only_at_the_next_snapshot_still_counts(self):
        p = {"time": 1000, "lane": "vks-a", "text": "kubernetes vks-a: pod shop/web-7c9: CrashLoopBackOff"}
        got = links.find(p, [self.change(1200, "deployment shop/web: image shop/web:1.2 -> shop/web:1.3", "vks-a", after=900)], 10)
        self.assertEqual((got["strength"], got["gap"]), ("linked", 0))
        self.assertTrue(links.say(got).startswith("at about the same time as"))

    def test_names_of_each_kind(self):
        for text, want in (("container relay: image a -> b", "relay"), ("new container extra: image x", "extra"),
                           ("deployment shop/web: ready 3 -> 1", "shop/web"),
                           ("VKS machine team-a/prod1-w-2 of cluster prod1: Running -> Provisioning", "team-a/prod1-w-2")):
            self.assertEqual(links.subject(text), want)


class Auto(unittest.TestCase):
    def setUp(self):
        base = tempfile.mkdtemp()
        self.s = Settings(llm_url="http://model", llm_model="m", kube_dir="/none", log_dir=os.path.join(base, "logs"),
                          runbook_dir=os.path.join(base, "runbooks"), web_users="alice:x", auto_trace_per_hour=2)
        os.makedirs(self.s.log_dir)
        self.logged = []
        with mock.patch.object(web.AutoTrace, "_work", lambda self: None):
            self.site = web.Site(self.s, self.logged.append)
        self.here = self.site.health.box.here

    def rounds(self, *found):
        rounds = [{"problems": p, "lines": []} for p in found]
        with mock.patch.object(watch, "survey", lambda box: rounds.pop(0)), \
                mock.patch.object(web.Health, "_hosts", lambda self: []):
            for _ in found:
                self.site.health.round()

    def test_a_new_problem_is_linked_and_queued_within_the_hourly_limit(self):
        now = int(__import__("time").time())
        changes = [{"time": now - 120, "after": now - 400, "where": "Docker", "text": "container relay: image relay:4 -> relay:5"}]
        self.site.health.before = {"old": {"state": "done", "id": "t" * 16, "cause": "the disk"}}   # the record: open, and traced, before the restart
        with mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: changes):
            self.rounds({"old": "docker: db: Exited"},
                        {"old": "docker: db: Exited", "a": "docker: relay: unhealthy", "b": "docker: web: Exited",
                         "c": "docker: cache: Exited"})
        got = {p["text"]: p for p in self.site.health.state()["problems"]}
        self.assertEqual(got["docker: db: Exited"]["trace"]["state"], "done")       # traced before the restart: not traced again
        self.assertTrue(got["docker: db: Exited"]["known"])
        self.assertEqual(got["docker: relay: unhealthy"]["link"]["strength"], "linked")
        self.assertEqual(got["docker: web: Exited"]["link"]["strength"], "maybe")
        states = sorted(p["trace"]["state"] for t, p in got.items() if t != "docker: db: Exited")
        self.assertEqual(states, ["waiting", "waiting", "waiting"])                 # they came together on one host:
        self.assertEqual(self.site.health.auto.waiting.qsize(), 1)                  # one trace between them
        self.assertTrue(any("started 2 min after: container relay" in line for line in self.logged))
        job = self.site.health.auto.waiting.get()
        self.assertEqual((job["keys"], len(job["problem"]["texts"])), (["a", "b", "c"], 3))
        self.assertEqual(job["problem"]["link"]["strength"], "linked")              # the change that names one of them goes with it

    def kube(self, *names):
        return {f"KUBERNETES {n}|pod|x": f"kubernetes {n}: pod shop/web: CrashLoopBackOff" for n in names}

    def test_the_hourly_limit_counts_traces_not_problems(self):
        quiet = (mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: []))
        many = {f"vks sup team-a/prod|machine {n}": f"VKS cluster team-a/prod: machine prod-{n}: Failed" for n in range(34)}
        with quiet[0], quiet[1]:
            self.rounds({}, {**many, **self.kube("prod1")}, {**many, **self.kube("prod1", "dev1")})
        got = self.site.health.state()["problems"]
        by = lambda lane: sorted({p["trace"]["state"] for p in got if p["lane"] == lane})
        self.assertEqual((by("sup"), by("prod1"), by("dev1")), (["waiting"], ["waiting"], ["limit"]))   # 2 an hour: two clusters' worth
        self.assertEqual(self.site.health.auto.waiting.qsize(), 2)                  # 36 problems, two traces
        self.assertTrue(any(line.startswith("Did not auto-trace kubernetes dev1: pod shop/web: CrashLoopBackOff: 2 were already started")
                            for line in self.logged))

    def test_what_follows_on_a_cluster_joins_the_trace_that_has_not_started(self):
        quiet = (mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: []))
        first = {"vks sup a|m1": "VKS cluster a: machine m1: Failed"}
        later = {**first, "vks sup a|m2": "VKS cluster a: machine m2: Failed", "vks sup a|m3": "VKS cluster a: machine m3: Failed"}
        auto = self.site.health.auto
        with quiet[0], quiet[1]:
            self.rounds({}, first, later)                                # they trickle in while the trace waits for its turn
            self.assertEqual((auto.waiting.qsize(), len(auto.started)), (1, 1))   # still one trace, and one of the hour's
            job = auto.waiting.get()
            self.assertEqual(len(job["keys"]), 3)
            asked = auto.question(job["problem"])
            self.assertIn("The watch found 3 new problems at once at ", asked)
            for text in later.values():
                self.assertIn("- " + text, asked)
            self.assertIn("They came together, so look first for what they have in common", asked)
            auto.queued.clear()                                          # as _work does when a trace starts
            self.rounds({**later, "vks sup a|m4": "VKS cluster a: machine m4: Failed"})
            self.assertEqual(auto.waiting.qsize(), 1)                    # once it has started, what follows is a trace of its own
        long = auto.question({"text": "p0", "since": 1000, "lane": "sup", "texts": {str(n): f"p{n}" for n in range(40)}})
        self.assertIn("- p14" + chr(10) + "and 25 more like them.", long)
        self.assertNotIn("- p15", long)

    def test_one_trace_marks_every_problem_it_was_for(self):
        texts = {"a": "VKS cluster a: machine m1: Failed", "b": "VKS cluster a: machine m2: Failed"}
        for k, text in texts.items():
            self.site.health.open[k] = {"text": text, "since": 1000, "lane": self.here, "known": False}

        def ask(chat, question, host):
            chat.text("Cause: the datastore under both machines is full." + chr(10) + "Fix: free space on it.")
        with mock.patch.object(web.Chat, "ask", ask):
            self.site.health.auto.run(["a", "b"], {"text": texts["a"], "since": 1000, "lane": self.here, "texts": texts})
        got = self.site.health.state()["problems"]
        self.assertEqual({p["trace"]["cause"] for p in got}, {"the datastore under both machines is full."})
        self.assertEqual(len({p["trace"]["id"] for p in got}), 1)        # one trace, opened from either
        said = [e for e in self.site.health.events if e["kind"] == "traced"]
        self.assertEqual(sorted((e["key"], e["text"].split(": likely")[0]) for e in said), sorted(texts.items()))
        self.assertEqual(autotrace.listing(self.s)[0]["problem"], texts["a"] + " (and 1 more at the same time)")
        self.assertTrue(any("Auto-traced VKS cluster a: machine m1: Failed (and 1 more at the same time)" in line for line in self.logged))

    def test_a_side_step_that_fails_or_is_slow_never_stops_the_trace(self):
        """Looking for the change before a problem snapshots every cluster: with a platform fault that can fail or take minutes."""
        def broken(self, fresh, now):
            raise KeyError("machine")
        with mock.patch.object(web.Health, "_link", broken):
            self.rounds({}, {"a": "docker: relay: unhealthy"})
        got = self.site.health.state()["problems"][0]
        self.assertEqual((got["trace"], got["link"]), ({"state": "waiting"}, None))
        self.assertEqual([e["kind"] for e in self.site.health.events], ["new"])   # and the record has it
        self.assertTrue(any(line.startswith("Could not look for a change before 1 new problem(s): ") for line in self.logged))
        release = threading.Event()

        def slow(self, fresh, now):
            release.wait(5)
            return {}
        with mock.patch.object(web.Health, "_link", slow), mock.patch.object(autotrace, "LINK_WAIT", 0.05):
            self.rounds({"a": "docker: relay: unhealthy", "b": "docker: web: Exited"},
                        {"a": "docker: relay: unhealthy", "b": "docker: web: Exited", "c": "docker: cache: Exited"})
            release.set()
        states = {p["text"]: p["trace"]["state"] for p in self.site.health.state()["problems"]}
        self.assertEqual(set(states.values()), {"waiting"})              # nothing waited for the search
        self.assertTrue(any("took over 0.05 s: they are traced without it" in line for line in self.logged))

    def test_a_problem_a_failed_round_left_without_a_trace_gets_one_at_the_next(self):
        self.rounds({})
        self.site.health.open["a"] = {"text": "docker: relay: unhealthy", "since": 1000, "known": False, "lane": self.here}   # seen, then the round broke
        with mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: []):
            self.rounds({"a": "docker: relay: unhealthy"})
        self.assertEqual(self.site.health.state()["problems"][0]["trace"], {"state": "waiting"})

    def restart(self):
        """The hub's container starts again: a new watch, reading the same record."""
        with mock.patch.object(web.AutoTrace, "_work", lambda self: None):
            self.site = web.Site(self.s, self.logged.append)

    def test_what_is_wrong_when_the_watch_starts_is_traced_unless_the_record_knew_it(self):
        """On prod the hub was restarted while a vCenter fault was open: every problem showed, and none was traced."""
        quiet = lambda: (mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: []))
        k, text = "KUBERNETES prod1|node|n2", "kubernetes prod1: node n2: NotReady"
        with quiet()[0], quiet()[1]:
            self.rounds({k: text})                                       # the first look after a start
            got = self.site.health.state()["problems"][0]
            self.assertEqual((got["known"], got["early"], got["trace"]), (False, True, None))   # not yet: it may be the start-up
            self.assertEqual((self.site.health.auto.waiting.qsize(), self.site.health.events), (0, []))
            self.rounds({k: text})                                       # still there at the second look: news, and traced
            got = self.site.health.state()["problems"][0]
            self.assertEqual((got["known"], got["early"], got["trace"]), (False, True, {"state": "waiting"}))
            self.assertIsNone(got["link"])                               # when it began is not known: no change is tied to it
            self.assertEqual([(e["kind"], e["key"]) for e in self.site.health.events], [("new", k)])
            self.assertIn("When the watch started this was already wrong: " + text, self.logged)
            asked = self.site.health.auto.question({**got, "since": 1000})
            self.assertIn("this was already wrong on prod1", asked)
            self.assertIn("When it began is not known: find that out first", asked)
            self.site.health.note({"time": int(time.time()), "kind": "traced", "lane": "prod1", "id": "abcdefgh12345678", "key": k,
                                   "text": text + ": likely the node's VM was powered off"})
            self.restart()                                               # again, with the same problem still open
            self.rounds({k: text}, {k: text})
            got = self.site.health.state()["problems"][0]
            self.assertTrue(got["known"])                                # the record knew it: shown, not traced a second time
            self.assertEqual(got["trace"], {"state": "done", "id": "abcdefgh12345678", "cause": "the node's VM was powered off"})
            self.assertEqual(self.site.health.auto.waiting.qsize(), 0)
            self.rounds({})                                              # it clears, and later comes back: that is new again
            self.restart()
            self.rounds({k: text}, {k: text})
            self.assertEqual(self.site.health.state()["problems"][0]["trace"], {"state": "waiting"})
            said = len(self.site.health.events)
            self.restart()                                               # restarted before that trace ended: it is traced after all
            self.rounds({k: text}, {k: text})
            self.assertEqual(self.site.health.state()["problems"][0]["trace"], {"state": "waiting"})
            self.assertEqual(len(self.site.health.events), said)         # and the record does not say "new" a second time

    def test_no_change_is_tied_to_a_problem_whose_start_is_not_known(self):
        now = int(time.time())
        changes = [{"time": now - 120, "after": now - 400, "where": "Docker", "text": "container relay: image relay:4 -> relay:5"}]
        with mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: changes):
            self.rounds({"a": "docker: relay: unhealthy"}, {"a": "docker: relay: unhealthy"})   # there at the start: for how long is not known
            got = self.site.health.state()["problems"][0]
            self.assertEqual((got["early"], got["link"], got["trace"]), (True, None, {"state": "waiting"}))
            self.assertFalse(any("started 2 min after" in line for line in self.logged))
            self.rounds({"a": "docker: relay: unhealthy", "b": "docker: relay: Exited (1)"})   # one that appears later is tied to it
            later = [p for p in self.site.health.state()["problems"] if p["text"] == "docker: relay: Exited (1)"][0]
            self.assertEqual((later["early"], later["link"]["strength"]), (False, "linked"))

    def test_what_a_start_up_brings_and_takes_away_is_never_said(self):
        with mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: []):
            self.rounds({"KUBERNETES prod1|unreachable": "kubernetes prod1: not reachable: connection refused"}, {})
        self.assertEqual((self.site.health.state()["problems"], self.site.health.events), ([], []))   # no "new", no "ok again", no trace
        self.assertEqual(self.site.health.auto.waiting.qsize(), 0)

    def test_a_new_login_brings_problems_that_are_shown_not_traced(self):
        box = self.site.health.box
        with mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: []):
            self.rounds({})
            box.first_seen = {**box.first_seen, "prod1": time.time() + 1}  # a login added after the last round
            self.rounds({"KUBERNETES prod1|pod|x": "kubernetes prod1: pod shop/web: CrashLoopBackOff"})
        got = self.site.health.state()["problems"][0]
        self.assertEqual((got["lane"], got["known"], got["trace"]), ("prod1", True, None))
        self.assertEqual(self.site.health.auto.waiting.qsize(), 0)

    def test_off_means_no_trace_at_all(self):
        self.site.health.auto.s = dataclasses.replace(self.site.health.auto.s, auto_trace=False)
        with mock.patch.object(history, "record", lambda box: None), mock.patch.object(history, "events", lambda s, since: []):
            self.rounds({}, {"a": "docker: relay: unhealthy"})
        self.assertIsNone(self.site.health.state()["problems"][0]["trace"])
        self.assertEqual(self.site.health.auto.waiting.qsize(), 0)

    def test_the_trace_runs_and_everyone_can_open_it(self):
        problem = {"text": "docker: relay: unhealthy", "since": 1000, "lane": self.here, "known": False,
                   "link": {"strength": "linked", "text": "container relay: image relay:4 -> relay:5", "time": 940, "gap": 60}}
        self.site.health.open["a"] = dict(problem)
        asked = []

        def ask(chat, question, host):
            asked.append(question)
            chat.step("Read logs of container relay")
            chat.result("connect refused")
            chat.text("Cause: relay:5 needs DB_URL, which is not set.\nFix: add DB_URL and restart relay.")
        with mock.patch.object(web.Chat, "ask", ask):
            self.site.health.auto.run("a", problem)
        trace = self.site.health.state()["problems"][0]["trace"]
        self.assertEqual((trace["state"], trace["cause"]), ("done", "relay:5 needs DB_URL, which is not set."))
        self.assertIn("That change names the same thing: check it first.", asked[0])
        self.assertIn("1 min after: container relay", asked[0])
        self.assertIs(self.site.chat("alice", trace["id"]).user, web.AUTO)       # anyone signed in may open it
        traced = self.site.changes(6)["events"][0]
        self.assertEqual((traced["kind"], traced["id"]), ("traced", trace["id"]))
        self.assertTrue(any("Auto-traced docker: relay: unhealthy" in line for line in self.logged))

    def test_a_trace_is_saved_and_read_back_after_a_restart(self):
        problem = {"text": "docker: relay: unhealthy", "since": 1000, "lane": self.here, "known": False, "link": None}
        self.site.health.open["a"] = dict(problem)

        def ask(chat, question, host):
            chat.add("ask", d=question)
            chat.step("Read logs of container relay")
            chat.result("connect refused")
            chat.text("Cause: DB_URL is not set.\nFix: set DB_URL.")
            chat.session.messages.append({"role": "assistant", "content": "Cause: DB_URL is not set."})
        with mock.patch.object(web.Chat, "ask", ask):
            self.site.health.auto.run("a", problem)
        cid = self.site.health.state()["problems"][0]["trace"]["id"]
        files = os.listdir(os.path.join(self.s.log_dir, "traces", self.here))
        self.assertEqual(len(files), 1)
        listed = autotrace.listing(self.s)[0]
        self.assertEqual((listed["id"], listed["state"], listed["cause"], listed["fix"]),
                         (cid, "done", "DB_URL is not set.", "set DB_URL."))
        with mock.patch.object(web.AutoTrace, "_work", lambda self: None):
            later = web.Site(self.s, self.logged.append)            # a restart: nothing in memory
        chat = later.chat("bob", cid)
        self.assertEqual(chat.outputs[1], "connect refused")
        self.assertEqual(chat.session.messages[-1]["content"], "Cause: DB_URL is not set.")
        self.assertIsNone(later.chat("bob", "x" * 16))

    def test_the_traces_folder_is_capped(self):
        where = autotrace.folder(self.s, "h1")
        os.makedirs(where)
        for n in range(autotrace.TRACES_KEPT + 5):
            with open(os.path.join(where, f"2026{n:06d}-id{n:06d}.json"), "w") as f:
                f.write('{"id": "x"}')
        autotrace._tidy(where)
        left = sorted(os.listdir(where))
        self.assertEqual(len(left), autotrace.TRACES_KEPT)
        self.assertEqual(left[0], "2026000005-id000005.json")    # the oldest went

    def test_alone_runs_the_watch_only_with_a_model_and_auto_trace_on(self):
        started = []
        with mock.patch.object(threading, "Thread", lambda target, args=(), daemon=None: mock.Mock(start=lambda: started.append(args[0]))), \
                mock.patch.object(threading, "Event", lambda: mock.Mock(wait=lambda: None)), \
                mock.patch.object(autotrace, "start", lambda s, log, mapping: mock.Mock()), \
                mock.patch("builtins.print"):
            cli.background(self.s)
            self.assertEqual(started, ["The recorder", "The watch"])
            started.clear()
            cli.background(dataclasses.replace(self.s, auto_trace=False))
            self.assertEqual(started, ["The recorder"])

    def test_cause_line_is_found_and_not_yet_means_none(self):
        self.assertEqual(web.cause_in("**Cause:** disk full\nFix: clean"), "disk full")
        self.assertEqual(web.cause_in("Cause: not found yet"), "")


class Anonymize(unittest.TestCase):
    def setUp(self):
        self.t = anonymize.Table()
        self.t.known(["web-prod-07", "dbhost"], "host")
        self.t.known(["admin@prod-cluster"], "cluster")
        self.t.known(["acme", "lab.example.org"], "name")

    def test_names_and_addresses_go_and_come_back(self):
        text = ("web-prod-07 cannot reach dbhost.lab.example.org at 10.20.1.5:5432 or 10.20.1.9; "
                "context admin@prod-cluster; ACME relay; localhost 127.0.0.1; mask 255.255.255.0")
        hidden = self.t.hide(text)
        for real in ("web-prod-07", "dbhost", "lab.example.org", "10.20.1", "prod-cluster", "ACME"):
            self.assertNotIn(real, hidden)
        self.assertIn("hostA cannot reach hostB.corpA.example at 198.18.0.5:5432 or 198.18.0.9", hidden)  # same /24
        self.assertIn("127.0.0.1", hidden)
        self.assertIn("255.255.255.0", hidden)
        self.assertEqual(self.t.show(hidden), text.replace("ACME", "acme"))

    def test_other_subnets_and_versions(self):
        hidden = self.t.hide("10.20.2.5 and 172.16.0.1 run relay 1.2.3 and 4.5.6.7.8")
        self.assertEqual(hidden, "198.18.0.5 and 198.18.1.1 run relay 1.2.3 and 4.5.6.7.8")
        self.assertEqual(self.t.show("hostA and 198.18.9.9 and hostZ"), "web-prod-07 and 198.18.9.9 and hostZ")

    def test_the_model_sees_stand_ins_and_the_answer_has_real_names(self):
        sent, shown = [], []
        s = Settings(llm_url="http://model", llm_model="m", anonymize=True, anonymize_words="acme", hub_host="")

        def once(settings, body, on_text):
            sent.append(json.dumps(body))
            for piece in ("Restart con", "tainer relay on ho", "stA (198.18", ".0.5)."):
                on_text(piece)
            return {"role": "assistant", "content": "Restart container relay on hostA (198.18.0.5).",
                    "tool_calls": [{"id": "1", "type": "function",
                                    "function": {"name": "docker_logs", "arguments": '{"host": "hostA"}'}}]}, "stop"
        with mock.patch.object(anonymize, "TABLE", self.t), mock.patch.object(llm, "_once", once), \
                mock.patch.object(config, "here", lambda: "web-prod-07"):
            msg, _ = llm.chat(s, [{"role": "system", "content": "You are Tracer on web-prod-07."},
                                  {"role": "tool", "content": "acme relay at 10.20.1.5"}],
                              [{"type": "function", "function": {"name": "x", "description": "on web-prod-07"}}], shown.append)
        self.assertNotIn("web-prod-07", sent[0])
        self.assertNotIn("10.20.1.5", sent[0])
        self.assertNotIn("acme", sent[0])
        self.assertIn("stand for real ones", sent[0])
        self.assertEqual(msg["content"], "Restart container relay on web-prod-07 (10.20.1.5).")
        self.assertEqual(json.loads(msg["tool_calls"][0]["function"]["arguments"]), {"host": "web-prod-07"})
        self.assertEqual("".join(shown), "Restart container relay on web-prod-07 (10.20.1.5).")

    def test_off_sends_everything_as_it_is(self):
        sent = []
        with mock.patch.object(llm, "_once", lambda s, body, on_text: (sent.append(json.dumps(body)), ({"content": "ok"}, "stop"))[1]):
            llm.chat(Settings(llm_url="http://m", llm_model="m"), [{"role": "user", "content": "10.20.1.5"}])
        self.assertIn("10.20.1.5", sent[0])


class Traces(unittest.TestCase):
    def test_list_and_open_a_trace_in_the_terminal(self):
        base = tempfile.mkdtemp()
        s = Settings(llm_url="http://m", llm_model="m", kube_dir="/none", log_dir=base, runbook_dir=base)
        chat = mock.Mock(events=[{"t": "step", "n": 1, "d": "Read logs of container relay"},
                                 {"t": "text", "d": "Cause: DB_URL is not set.\nFix: set DB_URL."}],
                         outputs={1: "connect refused"}, steps=1,
                         record={"id": "abcdefgh123", "host": "h1", "lane": "h1", "problem": "docker: relay: Exited (1)",
                                 "since": 100, "started": 1000, "state": "done", "cause": "DB_URL is not set.",
                                 "link": {"strength": "linked", "text": "container relay: image a -> b", "time": 90, "gap": 10}})
        chat.session.messages = [{"role": "system", "content": "old"}, {"role": "user", "content": "Auto-trace."},
                                 {"role": "assistant", "content": "Cause: DB_URL is not set."}]
        chat.session.box.active = None
        autotrace.save(s, chat)
        session = mock.Mock(messages=[{"role": "system", "content": "new"}])
        session.box.clusters, session.box.agents = {}, []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.traces(s, session, [], lambda line: None)
            cli.traces(s, session, ["1"], lambda line: None)
        said = out.getvalue()
        self.assertIn("docker: relay: Exited (1)", said)
        self.assertIn("likely: DB_URL is not set.", said)
        self.assertIn("1. Read logs of container relay", said)
        self.assertEqual([m["content"] for m in session.messages], ["new", "Auto-trace.", "Cause: DB_URL is not set."])


class Launcher(unittest.TestCase):
    """Runs on the host with its own python3, which may be as old as 3.6."""

    def test_parses_as_python_36(self):
        import ast
        path = os.path.join(os.path.dirname(learn.__file__), "launcher.py")
        with open(path) as f:
            ast.parse(f.read(), feature_version=(3, 6))

    def test_names_match_the_container(self):
        from troubleshooter import launcher
        for raw in ("myapp", "my app", "x.y_z", "ünï"):
            self.assertEqual(launcher.safe(raw), learn.app_name("/apps/" + raw))

    def test_reads_the_proxy_port(self):
        from troubleshooter import launcher
        d = tempfile.mkdtemp()
        log = os.path.join(d, "0")
        with open(log, "w") as f:
            f.write("Starting to serve on 127.0.0.1:45991\n")
        alive = mock.Mock(poll=lambda: None)
        self.assertEqual(launcher.Proxies._port(alive, log), "45991")


class Runbooks(unittest.TestCase):
    def tree(self, files):
        d = tempfile.mkdtemp()
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
            with open(os.path.join(d, rel), "w") as f:
                f.write(text)
        return d

    def test_picks_key_files_and_never_secrets(self):
        d = self.tree({"compose.yaml": "x", "README.md": "x", "app/main.py": "x", ".env": "x", "tls.key": "x",
                       "tests/test_a.py": "x", "backup/compose.yaml": "x", ".claude/notes.md": "x",
                       "logs/a.log": "x", "package-lock.json": "x", "photo.png": "x"})
        chosen, _, _ = learn.pick_files(d, 40)
        self.assertEqual(sorted(chosen), ["README.md", "app/main.py", "compose.yaml"])

    def test_docs_cannot_use_up_the_budget(self):
        files = {f"docs/{i}.md": "x" for i in range(50)}
        files.update({"compose.yaml": "x", "main.py": "x"})
        chosen, left, _ = learn.pick_files(self.tree(files), 10)
        self.assertIn("compose.yaml", chosen)
        self.assertIn("main.py", chosen)
        self.assertEqual(left, 42)

    def test_invented_facts_are_dropped(self):
        rows = ["import x", "PORT = 8080", "connect('db1:5432')"]
        reply = ("PORT | 2 | PORT = 8080 | Listens on 8080.\n"
                 "DEPENDS | 3 | connect to redis cluster | Needs Redis on port 6379.\n")
        facts, dropped = learn.verify(reply, "a.py", rows)
        self.assertEqual([f.text for f in facts], ["Listens on 8080."])
        self.assertEqual(dropped, 1)

    def test_wrong_line_number_is_corrected(self):
        facts, _ = learn.verify("PORT | 1 | PORT = 8080 | Listens on 8080.", "a.py", ["import x", "", "PORT = 8080"])
        self.assertEqual(facts[0].line, 3)

    def test_chatter_and_unknown_topics_are_ignored(self):
        facts, _ = learn.verify("Here are the facts:\nNONE\nWEATHER | 1 | import x y | It is sunny today.", "a", ["import x y"])
        self.assertEqual(facts, [])

    def test_line_numbers_survive_masking(self):
        d = self.tree({"a.txt": "one\n-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----\npassword=hunter2\nlast"})
        rows = learn.load(os.path.join(d, "a.txt"))
        self.assertEqual(rows[5], "last")
        self.assertNotIn("AAAA", "\n".join(rows))
        self.assertNotIn("hunter2", "\n".join(rows))

    def test_a_long_line_in_a_document_is_kept(self):
        d = self.tree({"a.md": "short\n" * 50 + "x" * 6000 + "\n"})
        self.assertIsNotNone(learn.load(os.path.join(d, "a.md")))

    def test_minified_file_is_skipped(self):
        d = self.tree({"a.js": "x" * 6000})
        self.assertIsNone(learn.load(os.path.join(d, "a.js")))

    def test_learn_turns_thinking_off_and_reports_no_answer(self):
        d = self.tree({"myapp/compose.yaml": "services:\n  web:\n    image: nginx\n", "myapp/main.py": "PORT = 8080\n"})
        s = replace(Settings(), host_root=d, file_roots=("/myapp",), llm_url="http://x", llm_model="m",
                    llm_reasoning="high", runbook_dir=d + "/none")
        seen = []

        def fake(settings, messages, tools=None):
            seen.append(settings.llm_reasoning)
            if "compose.yaml" in messages[-1]["content"]:
                return {"content": ""}, "length"
            if "main.py" in messages[-1]["content"]:
                return {"content": "PORT | 1 | PORT = 8080 | Listens on 8080."}, "stop"
            return {"content": "OVERVIEW: A web app [1]"}, "stop"
        out = io.StringIO()
        with mock.patch.object(llm, "chat", fake), mock.patch.object(llm, "context_tokens", lambda s: None), \
                mock.patch.object(tools.Toolbox, "_docker_rows", lambda self: []), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(learn.main(s, ["/myapp"]), 0)
        self.assertEqual(set(seen), {"off"})
        self.assertIn("No answer for compose.yaml", out.getvalue())

    def test_one_file_cannot_fill_a_section(self):
        many = [learn.Fact("PORT", "big.md", i, f"Fact {i}") for i in range(1, 20)]
        text = learn.render("a", "h", "/a", "m", many + [learn.Fact("PORT", "main.py", 5, "The real port")], [], [], [], [])
        self.assertIn("The real port", text)

    def test_app_code_comes_before_helper_scripts(self):
        d = self.tree({"tools/probe.py": "raise X\n" * 50, "app/worker.py": "x = 1\n"})
        chosen, _, _ = learn.pick_files(d, 1)
        self.assertEqual(chosen, ["app/worker.py"])

    def test_kubeconfig_is_not_sent(self):
        d = self.tree({"a.yaml": "apiVersion: v1\nkind: Config\nusers: []\n"})
        self.assertIsNone(learn.load(os.path.join(d, "a.yaml")))

    def test_chunks_keep_every_line_once(self):
        rows = [f"row {i}" for i in range(100)]
        parts = learn.chunks(rows, 200)
        self.assertGreater(len(parts), 1)
        self.assertEqual(parts[0][0], 1)
        self.assertEqual(parts[-1][1], 100)
        self.assertTrue(all(a[1] + 1 == b[0] for a, b in zip(parts, parts[1:])))

    def book(self, status="DRAFT", source="/apps/myapp"):
        return f"# Runbook: myapp\n\nStatus: {status}\nHost: a\nSource: {source}\n"

    def test_reviewed_runbook_is_not_replaced(self):
        d = self.tree({"host-a/myapp.md": self.book("REVIEWED")})
        s = replace(Settings(), runbook_dir=d)
        self.assertIn("REVIEWED", learn.blocked(s, "host-a", "myapp", "/apps/myapp"))

    def test_draft_is_replaced_and_other_hosts_are_separate(self):
        d = self.tree({"host-a/myapp.md": self.book("REVIEWED"), "host-b/myapp.md": self.book()})
        s = replace(Settings(), runbook_dir=d)
        self.assertIsNone(learn.blocked(s, "host-b", "myapp", "/apps/myapp"))
        self.assertIsNone(learn.blocked(s, "host-c", "myapp", "/apps/myapp"))

    def test_same_name_from_another_folder_is_refused(self):
        d = self.tree({"host-a/myapp.md": self.book(source="/apps2/myapp")})
        s = replace(Settings(), runbook_dir=d)
        self.assertIn("/apps2/myapp", learn.blocked(s, "host-a", "myapp", "/apps/myapp"))

    def test_chat_is_told_a_draft_is_unconfirmed(self):
        d = self.tree({"host-a/myapp.md": self.book(), "host-a/done.md": self.book("REVIEWED")})
        box = tools.Toolbox(replace(Settings(), runbook_dir=d))
        self.assertIn("UNCONFIRMED", box.read_runbook("myapp", "host-a"))
        self.assertNotIn("UNCONFIRMED", box.read_runbook("done", "host-a"))
        self.assertIn("host-a/myapp (DRAFT)", box.list_runbooks())

    def test_this_hosts_runbooks_come_first(self):
        d = self.tree({"aaa/x.md": self.book(), "here/x.md": self.book()})
        box = tools.Toolbox(replace(Settings(), runbook_dir=d))
        with mock.patch("socket.gethostname", return_value="here"):
            self.assertEqual(box._runbooks()[0][0], "here")

    def test_runbook_path_cannot_escape(self):
        d = self.tree({"host-a/myapp.md": self.book()})
        box = tools.Toolbox(replace(Settings(), runbook_dir=d))
        for app, host in (("../../etc/passwd", "host-a"), ("myapp", "../..")):
            with self.assertRaises(tools.BadInput):
                box.read_runbook(app, host)

    def test_nothing_on_stdout_but_the_runbook(self):
        d = self.tree({"myapp/compose.yaml": "services:\n  web:\n    ports: ['8080:80']\n"})
        s = replace(Settings(), host_root=d, file_roots=("/myapp",), llm_url="http://x", llm_model="m",
                    runbook_dir=d + "/none")
        replies = iter([({"content": "PORT | 3 | ports: ['8080:80'] | Web listens on 8080."}, "stop"),
                        ({"content": "OVERVIEW: A web app [1]\nCHECK: Port 8080 [1]\nCHECK: Made up [99]"}, "stop")])
        out = io.StringIO()
        with mock.patch.object(llm, "chat", lambda *a, **k: next(replies)), \
                mock.patch.object(llm, "context_tokens", lambda s: None), \
                mock.patch.object(tools.Toolbox, "_docker_rows", lambda self: []), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(learn.main(s, ["/myapp"]), 0)
        text = out.getvalue()
        self.assertTrue(text.startswith("# Runbook: myapp"))
        self.assertIn("Status: DRAFT", text)
        self.assertIn("(compose.yaml:3)", text)
        self.assertNotIn("Made up", text)

    def test_outside_file_roots_is_refused(self):
        d = self.tree({"etc/x.conf": "x"})
        s = replace(Settings(), host_root=d, file_roots=("/apps",), llm_url="http://x", llm_model="m")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(learn.main(s, ["/etc"]), 2)


def stamp(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


class VsphereScope(unittest.TestCase):
    """Three logins, as kubectl vsphere login writes them: the Supervisor itself (named by its address, no
    namespace), a vSphere namespace (team-a, twice: two contexts on the same namespace), and a VKS workload cluster."""

    def setUp(self):
        self.calls, self.expired = [], set()
        self.box = tools.Toolbox(Settings(), clusters={
            "sup-ip": tools.Cluster("sup-ip", "/k", "sup-ip", api="https://sup"),
            "team-a": tools.Cluster("team-a", "/k", "team-a", namespace="team-a", api="https://sup"),
            "team-a-again": tools.Cluster("team-a-again", "/k", "team-a-again", namespace="team-a", api="https://sup"),
            "prod1": tools.Cluster("prod1", "/k", "prod1", api="https://prod1")})
        patch = mock.patch.object(tools, "run", self.kubectl)
        patch.start()
        self.addCleanup(patch.stop)

    def kubectl(self, argv, timeout=30, parsed=False):
        self.calls.append(argv)
        ctx = argv[argv.index("--context") + 1]
        if ctx in self.expired:
            return reply(False, "error: You must be logged in to the server (Unauthorized)")
        supervisor = ctx != "prod1"
        if "/apis/cluster.x-k8s.io" in argv:
            return reply(True, "{}") if supervisor else reply(False, "Error from server (NotFound): not found")
        if "events" in argv:
            return reply(True, "")
        if "get" not in argv:  # describe, logs, top, api-resources: the fake only needs them to answer
            return reply(True, "NAME  STATUS\nsomething  fine")
        kind = argv[argv.index("get") + 1]
        if supervisor:  # a namespace user: nothing across the Supervisor, everything in team-a
            if "--all-namespaces" in argv or kind == "nodes" or ("-n" in argv and argv[argv.index("-n") + 1] != "team-a"):
                return reply(False, f"Error from server (Forbidden): {kind} is forbidden")
            items = {"persistentvolumeclaims": [vks_item("data-1", status={"phase": "Bound"}),
                                                vks_item("data-2", status={"phase": "Pending"})],
                     "pods": []}.get(kind, VKS.get(kind, []))
            return reply(True, json.dumps({"items": items}))
        if kind in ("deployments", "services"):
            return reply(True, json.dumps({"items": []}))
        if kind == "nodes":
            return reply(True, json.dumps({"items": [{"metadata": {"name": "n1"}, "status": {"conditions": [
                {"type": "Ready", "status": "True"}]}}]}))
        old = pod("old-restarts", restarts=9, ended=stamp(40 * 86400))
        crash = pod("crashing", ready=False, restarts=6, ended=stamp(120))
        evicted = {"metadata": {"name": "evicted", "namespace": "shop"},
                   "status": {"phase": "Failed", "reason": "Evicted", "startTime": stamp(30 * 86400)}}
        fresh = {"metadata": {"name": "just-failed", "namespace": "shop"},
                 "status": {"phase": "Failed", "reason": "Error", "startTime": stamp(600)}}
        return reply(True, json.dumps({"items": [old, crash, evicted, fresh, pod("fine")]}))

    def survey(self):
        got = watch.kube_survey(self.box)
        return got, {row["where"]: row for row in got["lines"]}

    def test_a_namespace_names_the_supervisor_it_is_on(self):
        """The map draws a vSphere namespace under its Supervisor: the two logins share the Supervisor's address."""
        _, lines = self.survey()
        self.assertEqual(lines["team-a"]["parent"], "sup-ip")
        self.assertNotIn("parent", lines["sup-ip"])
        self.assertNotIn("parent", lines["prod1"])                       # a workload cluster is tied to its VKS cluster by name
        del self.box.clusters["sup-ip"]                                  # only the namespace login: it stands by itself
        _, lines = self.survey()
        self.assertEqual(lines["team-a"]["parent"], "")

    def test_each_login_gets_its_own_kind_of_card(self):
        got, cards = self.survey()
        self.assertEqual(cards["sup-ip"]["role"], "supervisor")
        self.assertIn("sees only its vSphere namespaces", cards["sup-ip"]["line"])
        self.assertEqual(cards["sup-ip"]["problems"], 0)
        ns = cards["team-a"]
        self.assertEqual(ns["role"], "namespace")
        self.assertIn("2 VKS cluster(s) (other, prod1)", ns["line"])
        self.assertIn("3 VMs", ns["line"])
        self.assertEqual(ns["problems"], 1)  # the claim that is not bound; Forbidden is never one
        self.assertEqual([v for v in got["problems"].values() if "claim" in v],
                         ["kubernetes team-a: claim data-2 (in the vSphere namespace): Pending, used by nothing"])
        self.assertNotIn("team-a-again", cards)  # the same namespace through a second context: one card
        self.assertEqual(cards["team-a/prod1"]["role"], "vks")
        self.assertEqual(cards["team-a/prod1"]["context"], "team-a")
        self.assertGreater(cards["team-a/prod1"]["problems"], 0)
        self.assertEqual(cards["prod1"]["role"], "cluster")
        self.assertNotIn("forbidden", " ".join(got["problems"].values()).lower())

    def test_a_vsphere_namespace_is_looked_at_once(self):
        self.survey()
        scans = [c for c in self.calls if "clusters.cluster.x-k8s.io" in c and "-n" in c]
        self.assertEqual({c[c.index("--context") + 1] for c in scans}, {"team-a"})
        health = [c for c in self.calls if "kubeadmcontrolplanes.controlplane.cluster.x-k8s.io" in c and "-n" in c]
        self.assertEqual(len(health), 1)

    def test_old_restarts_and_old_failed_pods_are_not_problems(self):
        got, cards = self.survey()
        said = [v for k, v in got["problems"].items() if k.startswith("KUBERNETES prod1")]
        self.assertTrue(any("crashing" in v and "restarted 6 times, last 2 min ago" in v for v in said), said)
        self.assertTrue(any("just-failed" in v for v in said))
        self.assertFalse(any("old-restarts" in v or "evicted" in v for v in said))
        self.assertIn("1 old failed pod(s) left over", cards["prod1"]["line"])
        # a tool, asked about the pod, still says it
        self.assertIn("restarted 9 times, last 40 days ago", tools.Toolbox._pod_trouble(pod("old-restarts", restarts=9, ended=stamp(40 * 86400))))

    def test_an_old_unused_claim_is_left_over_not_a_problem(self):
        real = self.kubectl

        def old(argv, timeout=30, parsed=False):
            if "persistentvolumeclaims" in argv and "--context" in argv and argv[argv.index("--context") + 1] != "prod1":
                return reply(True, json.dumps({"items": [
                    vks_item("left", spec={"volumeName": "gone"}, status={"phase": "Pending"}) | {
                        "metadata": {"name": "left", "namespace": "team-a", "creationTimestamp": stamp(98 * 86400)}}]}))
            return real(argv, timeout, parsed)
        self.kubectl = old
        with mock.patch.object(tools, "run", old):
            got, cards = self.survey()
        self.assertEqual(cards["team-a"]["problems"], 0)
        self.assertIn("1 old unused claim(s) not bound", cards["team-a"]["line"])

    def test_a_namespace_this_login_cannot_see_is_not_called_healthy(self):
        real = self.kubectl

        def blind(argv, timeout=30, parsed=False):
            ctx = argv[argv.index("--context") + 1]
            if ctx.startswith("team-a") and "get" in argv and "--raw" not in argv and "events" not in argv:
                return reply(False, "Error from server (Forbidden): forbidden")
            return real(argv, timeout, parsed)
        with mock.patch.object(tools, "run", blind):
            got, cards = self.survey()
        self.assertTrue(cards["team-a"]["blind"])
        self.assertFalse(cards["prod1"]["blind"])

    def test_a_namespace_login_looks_in_its_own_namespace_when_none_is_given(self):
        """The model often leaves namespace out: --all-namespaces would only get Forbidden on this login."""
        self.calls = []
        for tool, args in (("k8s_get", {"kind": "pods"}), ("k8s_events", {}), ("k8s_top", {"what": "pods"})):
            t = self.box.tools[tool]
            with mock.patch.object(tools, "run", lambda argv, **k: self.calls.append(argv) or reply(True, "")):
                t.fn(**t.check({"cluster": "team-a", **args}))
        asked = [a for a in self.calls if "pods" in a or "events" in a]
        self.assertEqual(len(asked), 3, self.calls)
        for argv in asked:
            self.assertNotIn("--all-namespaces", argv)
            self.assertEqual(argv[argv.index("-n") + 1], "team-a")

    def test_a_cluster_card_counts_pods_per_namespace(self):
        part = self.box._k8s_summary("prod1")
        row = next(r for r in part.splitlines() if r.startswith("NAMESPACES "))
        spaces, more = tools.read_namespace_line(row)
        self.assertEqual(sum(s["pods"] for s in spaces), 5)  # every pod, the left-over ones too
        self.assertEqual(more, 0)
        self.assertTrue(spaces[0]["problems"])  # the namespace with trouble comes first
        found = watch.kube_survey(self.box)
        card = next(x for x in found["lines"] if x.get("where") == "prod1")
        self.assertEqual(card["spaces"], spaces)
        self.assertFalse(any("NAMESPACES" in k for k in found["problems"]))  # a count, never a problem

    def test_deep_check_runs_every_tool_on_every_login(self):
        said = []
        with mock.patch.object(history, "timeline_rows", lambda box, cid, start: []):
            code = cli.deep_check(Settings(), said.append, box=self.box)
        text = "\n".join(said)
        for cid in ("sup-ip", "team-a", "prod1"):
            self.assertIn(f"\n{cid}  (", text)
        self.assertIn("vks_cluster_health", text)
        self.assertEqual(code, 0, text)
        self.assertIn("DENIED k8s_get nodes", text)  # a namespace login may not list nodes: expected, not a bug

    def test_vks_that_could_not_be_read_is_not_gone_then_new(self):
        """A failed list was recorded as empty: every VM showed as gone, then as "new ...: PoweredOn"."""
        vms = {"VM team-a/prod1-w1 of cluster prod1": "PoweredOn"}
        first = {"time": 1, "host": "h", "docker": {}, "k8s": {"sup": {"nodes": {}, "vks": dict(vms)}}}
        unread = {"time": 2, "host": "h", "docker": {}, "k8s": {"sup": {"nodes": {}, "vks": None}}}
        kept = history._merge(first, unread)
        self.assertEqual(kept["k8s"]["sup"]["vks"], vms)                 # last known, not empty
        self.assertEqual(history.differences(first, kept), [])
        back = {"time": 3, "host": "h", "docker": {}, "k8s": {"sup": {"nodes": {}, "vks": dict(vms)}}}
        self.assertEqual(history.differences(kept, history._merge(kept, back)), [])
        off = {"time": 4, "host": "h", "docker": {}, "k8s": {"sup": {"nodes": {}, "vks": {**vms, "VM team-a/prod1-w1 of cluster prod1": "PoweredOff"}}}}
        self.assertIn("PoweredOff", "\n".join(history.differences(kept, off)))   # a real change still shows

        class Box:
            def _kubectl(self, cid, *args):
                return ["kubectl", *args]

            def _role(self, cid):
                return "supervisor"

            def _cluster(self, cid):
                return tools.Cluster(cid, "", cid)

        def fake(argv, timeout=30, parsed=False):
            if "/version" in argv:
                return reply(True, "{}")
            if "configmaps" in argv:
                return reply(True, "ns a.app 1 2026-01-01T00:00:00Z\nns a.app-change-ab12c 2 2026-01-01T00:00:00Z\n"
                                   "ns settings 3 2026-01-01T00:00:00Z")
            if any("virtualmachine" in a for a in argv):
                return reply(False, "Unable to connect to the server: timeout")
            return reply(True, json.dumps({"items": []}))
        with mock.patch.object(history, "run", fake):
            snap = history._kube(Box(), "sup")
        self.assertIsNone(snap["vks"])
        self.assertEqual(list(snap["configmaps"]), ["ns/settings"])       # kapp's reconcile notes are left out

    def test_an_expired_login_is_said_not_counted(self):
        self.expired = {"team-a", "team-a-again", "prod1"}
        self.box.roles.pop("prod1", None)
        got, cards = self.survey()
        self.assertTrue(cards["prod1"]["expired"])
        self.assertIn("login expired", cards["prod1"]["line"])
        self.assertTrue(cards["team-a"]["expired"])
        self.assertEqual(cards["team-a"]["problems"], 0)
        self.assertFalse(any(k.startswith(("KUBERNETES prod1", "KUBERNETES team-a")) for k in got["problems"]))


class OldConditions(unittest.TestCase):
    def test_an_info_severity_condition_is_not_a_fault(self):
        obj = {"status": {"conditions": [
            {"type": "Ready", "status": "False", "severity": "Info", "reason": "WaitingForControlPlane"},
            {"type": "InfrastructureReady", "status": "False", "severity": "Error", "reason": "VMCreateFailed"}]}}
        self.assertEqual(tools.conditions(obj), ["InfrastructureReady=False (VMCreateFailed)"])


class PausedVks(unittest.TestCase):
    """A paused VKS cluster runs fine: VMware just stops managing it. Said once, never per part."""

    def got(self, paused):
        cond = [{"type": "Paused", "status": "True" if paused else "False", "reason": "Paused" if paused else "NotPaused"},
                {"type": "Updating", "status": "False", "reason": "NotUpdating"}]
        machine = vks_item("dev-cp-1", OF, {"clusterName": "prod1"}, {"phase": "Running", "nodeRef": {"name": "dev-cp-1"},
                                                                         "v1beta2": {"conditions": cond}})
        return {"clusters": ([], ""), "planes": ([vks_item("prod1-cp", OF, {"replicas": 1}, {"readyReplicas": 1, "conditions": cond})], ""),
                "pools": ([vks_item("prod1-pool", OF, {"replicas": 1}, {"readyReplicas": 1, "conditions": cond})], ""),
                "machines": ([machine], ""),
                "vms": ([vks_item("dev-cp-1", status={"powerState": "PoweredOn", "vmIp": "10.0.0.7"})], "")}

    def cluster(self, paused):
        return vks_item("prod1", spec={"paused": paused}, status={"phase": "Provisioned", "conditions": [
            {"type": "Paused", "status": "True" if paused else "False"}]})

    def test_paused_is_said_once_and_machines_still_count(self):
        rows = tools.Toolbox._vks_cluster(self.cluster(True), self.got(True))
        self.assertTrue(rows[0].startswith("VKS CLUSTER team-a/prod1: paused: VMware won't repair"), rows[0])
        self.assertIn("1 of 1 machines running; nothing wrong found", rows[0])
        self.assertEqual(rows[1:], [])

    def test_what_the_pause_causes_is_not_said_again(self):
        c = self.cluster(True)
        c["status"]["conditions"] += [{"type": "TopologyReconciled", "status": "False", "reason": "Paused",
                                       "message": "Cluster spec.paused is set to true"},
                                      {"type": "UpdatesAvailable", "status": "False", "reason": "AlreadyUpToDate"}]
        rows = tools.Toolbox._vks_cluster(c, self.got(True))
        self.assertEqual(rows[1:], [])
        c = self.cluster(False)
        c["status"]["conditions"] += [{"type": "UpdatesAvailable", "status": "False", "reason": "AlreadyUpToDate"},
                                      {"type": "Available", "status": "False", "reason": "NotAvailable"}]
        rows = tools.Toolbox._vks_cluster(c, self.got(False))
        self.assertEqual(rows[1:], ["- cluster: Available=False (NotAvailable)"])  # a real one still shows

    def test_who_paused_it_and_when(self):
        c = self.cluster(True)
        c["metadata"]["managedFields"] = [
            {"manager": "capi-controller", "operation": "Update", "time": "2026-11-01T01:00:00Z",
             "fieldsV1": {"f:status": {"f:phase": {}}}},
            {"manager": "kubectl-patch", "operation": "Update", "time": "2026-08-10T14:02:33Z",
             "fieldsV1": {"f:spec": {"f:paused": {}}}}]
        rows = tools.Toolbox._vks_cluster(c, self.got(True))
        self.assertIn("unpaused (set by kubectl-patch, its last change 2026-08-10 14:02 UTC);", rows[0])
        self.assertEqual(tools.paused_by(self.cluster(True)), "")

    def test_an_unpause_leaves_no_note_on_the_card(self):
        """The unpause is in What changed; the card says only how the cluster is now."""
        c = self.cluster(False)
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 3600))
        c["metadata"]["managedFields"] = [{"manager": "kubectl-patch", "operation": "Update", "time": recent,
                                           "fieldsV1": {"f:spec": {"f:paused": {}}}}]
        rows = tools.Toolbox._vks_cluster(c, self.got(False))
        self.assertNotIn("paused", rows[0])
        self.assertIn("1 of 1 machines running; nothing wrong found", rows[0])

    def test_the_record_keeps_the_pause_so_what_changed_shows_it(self):
        old = {"k8s": {"team-a": {"vks": {"cluster team-a/prod1": "Provisioned v1.33.6 paused"}}}}
        new = {"k8s": {"team-a": {"vks": {"cluster team-a/prod1": "Provisioned v1.33.6"}}}}
        text = "\n".join(history.differences(old, new))
        self.assertIn("prod1", text)
        self.assertIn("paused", text)

    def test_updating_false_is_normal(self):
        rows = tools.Toolbox._vks_cluster(self.cluster(False), self.got(False))
        self.assertEqual(rows, ["VKS CLUSTER team-a/prod1: 1 of 1 machines running; nothing wrong found"])
        self.assertEqual(tools.conditions({"status": {"conditions": [{"type": "Updating", "status": "True"}]}}), ["Updating=True"])


class KubeHome(unittest.TestCase):
    """Your ~/.kube/config, mounted: its contexts keep their names and namespaces, and a new login is read again."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.dir = tempfile.mkdtemp()
        self.cfg = {"clusters": [{"name": "sup", "cluster": {"server": "https://sup"}}],
                    "users": [{"name": "me", "user": {}}],
                    "contexts": [{"name": "10.0.0.9", "context": {"cluster": "sup", "user": "me"}},
                                 {"name": "team-a", "context": {"cluster": "sup", "user": "me", "namespace": "team-a"}}]}
        self.write()
        patch = mock.patch.object(tools, "_read_kubeconfig", lambda path: self.cfg)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, extra=""):
        path = os.path.join(self.home, "config")
        with open(path, "w") as f:
            f.write("x" + extra)
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9 * len(extra)))

    def test_contexts_keep_their_names_namespaces_and_server(self):
        found = tools.find_clusters(self.dir, self.home)
        self.assertEqual(sorted(found), ["10.0.0.9", "team-a"])
        self.assertEqual(found["team-a"].namespace, "team-a")
        self.assertEqual(found["team-a"].api, "https://sup")
        self.assertEqual(found["10.0.0.9"].namespace, "")

    def test_a_new_login_shows_up_without_a_restart(self):
        logged = []
        box = tools.Toolbox(Settings(kube_dir=self.dir, kube_home=self.home))
        box.log = logged.append
        self.assertEqual(sorted(box.clusters), ["10.0.0.9", "team-a"])
        self.assertFalse(box.refresh())  # nothing changed: nothing read
        self.cfg["contexts"].append({"name": "prod1", "context": {"cluster": "sup", "user": "me"}})
        self.write("more")
        self.assertTrue(box.refresh())
        self.assertIn("prod1", box.clusters)
        self.assertIn("prod1", box.tools["k8s_use_context"].params["context"].enum)
        self.assertEqual(logged, ["The Kubernetes logins changed: added prod1"])

    def test_a_folder_file_wins_over_the_same_name_at_home(self):
        with open(os.path.join(self.dir, "team-a.yaml"), "w") as f:
            f.write("x")
        one = {**self.cfg, "contexts": self.cfg["contexts"][1:]}
        with mock.patch.object(tools, "_read_kubeconfig", lambda path: one if path.endswith(".yaml") else self.cfg):
            found = tools.find_clusters(self.dir, self.home)
        self.assertEqual(found["team-a"].file, os.path.join(self.dir, "team-a.yaml"))


def made_token(end=None):
    """A token shaped like a login token: three parts, the middle one says when it ends."""
    import base64
    claims = {"sub": "someone"} if end is None else {"sub": "someone", "exp": end}
    return "aaa." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".zzz"


VSPHERE_CONFIG = {
    "current-context": "team-a",
    "clusters": [{"name": "10.0.0.1", "cluster": {"server": "https://10.0.0.1:6443", "insecure-skip-tls-verify": True}},
                 {"name": "10.0.0.9", "cluster": {"server": "https://10.0.0.9:6443"}},
                 {"name": "other", "cluster": {"server": "https://10.0.0.50:6443"}}],
    "users": [{"name": "wcp:10.0.0.1:ann@corp.local"}, {"name": "wcp:10.0.0.9:ann@corp.local"}, {"name": "robot"}],
    "contexts": [{"name": "10.0.0.1", "context": {"cluster": "10.0.0.1", "user": "wcp:10.0.0.1:ann@corp.local"}},
                 {"name": "team-a", "context": {"cluster": "10.0.0.1", "user": "wcp:10.0.0.1:ann@corp.local", "namespace": "team-a"}},
                 {"name": "prod1", "context": {"cluster": "10.0.0.9", "user": "wcp:10.0.0.9:ann@corp.local"}},
                 {"name": "robot", "context": {"cluster": "other", "user": "robot"}}]}


class Login(unittest.TestCase):
    def test_a_token_says_when_it_ends(self):
        for read in (tools.token_expiry, launcher.token_end):
            self.assertEqual(read(made_token(1900000000)), 1900000000)
            for none in (made_token(), "not-a-token", "", "a.b.c", None, made_token("soon")):
                self.assertEqual(read(none), 0)

    def test_what_to_log_in_to_again_is_read_from_the_kubeconfig(self):
        supervisors, clusters = launcher.login_plan(VSPHERE_CONFIG)
        self.assertEqual(len(supervisors), 1)
        s = supervisors[0]
        self.assertEqual((s["server"], s["user"], s["insecure"]), ("10.0.0.1", "ann@corp.local", True))
        self.assertEqual((s["contexts"], s["namespaces"]), (["10.0.0.1", "team-a"], [("team-a", "team-a")]))
        self.assertEqual(clusters, [{"name": "prod1", "user": "ann@corp.local"}])   # the service account login is left alone
        self.assertEqual(launcher.login_plan({}), ([], []))

    def test_the_password_goes_to_kubectl_in_its_environment_only(self):
        seen = {}

        class Fake:
            returncode = 1

            def __init__(self, argv, **kw):
                seen["argv"], seen["env"] = argv, kw["env"]

            def communicate(self, timeout=None):
                return ("Logging in\nerror: wrong password s3cret-pw for ann\n", None)
        with mock.patch.object(launcher.subprocess, "Popen", Fake):
            good, why = launcher.vsphere_login("10.0.0.1", "ann@corp.local", "s3cret-pw", True, {}, "team-a", "prod1")
        self.assertFalse(good)
        self.assertNotIn("s3cret-pw", " ".join(seen["argv"]) + why)
        self.assertEqual(seen["env"]["KUBECTL_VSPHERE_PASSWORD"], "s3cret-pw")
        self.assertIn("--insecure-skip-tls-verify", seen["argv"])
        self.assertEqual(seen["argv"][-4:], ["--tanzu-kubernetes-cluster-namespace", "team-a", "--tanzu-kubernetes-cluster-name", "prod1"])

    def run_login(self, answers):
        calls, asked, out = [], [], io.StringIO()

        def fake_login(server, user, password, insecure, env, namespace="", cluster=""):
            calls.append(cluster or server)
            return answers.get(cluster or server, (True, ""))
        with mock.patch.object(launcher, "kubernetes_off", lambda: False), mock.patch.object(launcher.shutil, "which", lambda n: "/bin/" + n), \
                mock.patch.object(launcher, "login_files", lambda: [("~/.kube/config", {})]), \
                mock.patch.object(launcher, "kube_view", lambda raw=False, env=None: VSPHERE_CONFIG), \
                mock.patch.object(launcher, "login_ends", lambda env=None: {}), \
                mock.patch.object(launcher, "vsphere_login", fake_login), \
                mock.patch.object(launcher, "cluster_homes", lambda sup, env: {"prod1": (sup[0], "team-a")} if sup else {}), \
                mock.patch.object(launcher.subprocess, "call", lambda argv, **kw: calls.append("back to " + argv[-1]) or 0), \
                mock.patch.object(launcher.getpass, "getpass", lambda prompt: asked.append(prompt) or "s3cret-pw"), redirect_stdout(out):
            code = launcher.login(["login"])
        return code, calls, asked, out.getvalue()

    def test_one_password_renews_every_login_and_puts_your_context_back(self):
        code, calls, asked, said = self.run_login({})
        self.assertEqual((code, calls), (0, ["10.0.0.1", "prod1", "back to team-a"]))
        self.assertEqual(asked, ["Password for ann@corp.local: "])
        self.assertIn("2 logins renewed.", said)
        self.assertIn("Logged in to VKS cluster prod1 (vSphere namespace team-a).", said)
        self.assertNotIn("s3cret-pw", said)

    def test_a_refused_password_is_not_tried_again(self):
        code, calls, asked, said = self.run_login({"10.0.0.1": (False, "Invalid credentials")})
        self.assertEqual((code, calls), (1, ["10.0.0.1"]))   # the cluster login is never tried: no lockout
        self.assertIn("could lock the account", said)

    def test_ts_says_at_the_start_when_a_login_ends_soon(self):
        now = 1000000
        self.assertEqual(launcher.ending_soon({"a": now + 9 * 3600}, now), "")
        said = launcher.ending_soon({"team-a": now + 1800, "prod1": now - 5, "later": now + 9 * 3600}, now)
        self.assertEqual(said, "The login to prod1 has ended. The login to team-a ends in 30 min. "
                               "./ts login renews every login with one password.")

    def test_your_own_logins_end_time_reaches_the_container(self):
        with mock.patch.dict(os.environ, {"KUBE_PROXIES": "team-a|40001|team-a|1900000000;old|40002|;"}):
            found = tools.find_clusters("/none")
        self.assertEqual((found["team-a"].expires, found["old"].expires), (1900000000, 0))

    def test_the_page_is_told_when_a_login_ends(self):
        self.assertIn('"expires": c.get("expires", 0)', inspect.getsource(autotrace))
        self.assertIn('lines[-1]["expires"]', inspect.getsource(watch))
        self.assertIn("login ends in", webpage.JS)
        self.assertIn('id="top-login"', webpage.INDEX)


class Ticks:
    """Time for the watch tests: sleeping moves the clock and nothing waits."""

    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def clock(self):
        return self.now


class FixChecks(unittest.TestCase):
    """Each fix looks first, and says what it saw, what it costs and how to put it back."""

    def box(self, world, clusters=None, **settings):
        self.addCleanup(world.on().close)
        return tools.Toolbox(Settings(**settings), clusters=ONE if clusters is None else clusters)

    def refused(self, fn, *words):
        with self.assertRaises(tools.Refused) as e:
            fn()
        for word in words:
            self.assertIn(word, str(e.exception))
        return e.exception

    # --- Docker ---
    def test_restart_of_a_stopped_container_says_what_it_saw_and_can_be_put_back(self):
        box = self.box(World([box_of("web", "exited", 137, oom=True)]))
        change = box.docker_restart("web")
        self.assertEqual(change.argv, ["docker", "restart", "web"])
        self.assertIn("exited with exit code 137, killed for memory", change.checked[0])
        self.assertIn("starts it again", change.effect)
        self.assertIn("docker stop web", change.undo)
        self.assertEqual((change.kind, change.name, change.lane), ("docker_restart", "web", box.here))

    def test_restart_of_a_running_container_says_the_downtime_and_that_it_cannot_be_undone(self):
        change = self.box(World([box_of("web")])).docker_restart("web")
        self.assertIn("down for a moment", change.effect)
        self.assertEqual(change.undo, "")
        self.assertIn("can't be undone", change.no_undo)

    def test_a_missing_container_is_refused(self):
        self.refused(lambda: self.box(World()).docker_restart("ghost"), "there is no container ghost")

    def test_start_and_stop_refuse_what_would_do_nothing(self):
        box = self.box(World([box_of("up"), box_of("down", "exited", 1)]))
        self.refused(lambda: box.docker_start("up"), "already running")
        self.refused(lambda: box.docker_stop("down"), "nothing to stop")
        self.assertEqual(box.docker_start("down").undo, "docker stop down")
        self.assertEqual(box.docker_stop("up").undo, "docker start up")
        self.assertIn("down until it is started again", box.docker_stop("up").effect)

    def test_a_swarm_task_is_left_to_swarm(self):
        box = self.box(World([box_of("web.1.x", labels={"com.docker.swarm.service.name": "web"})]))
        e = self.refused(lambda: box.docker_restart("web.1.x"), "Swarm service web")
        self.assertIn("Swarm service web", e.instead)

    def test_container_watch_tells_running_from_dying(self):
        world = World([box_of("web", "exited", 1)])
        probe = self.box(world).docker_restart("web").probe
        world.containers["web"]["State"]["Status"] = "running"
        self.assertEqual(probe()[0], "ok")
        world.containers["web"]["RestartCount"] = 2          # Docker's own restart policy brought it back twice
        state, text = probe()
        self.assertEqual(state, "bad")
        self.assertIn("restarted it 2 more times", text)
        world.containers["web"]["State"]["Status"] = "exited"
        self.assertEqual(probe()[0], "bad")
        world.containers["web"]["State"].update(Status="running", Health={"Status": "starting"})
        world.containers["web"]["RestartCount"] = 0
        self.assertEqual(probe()[0], "wait")

    def test_a_stopped_container_that_stays_stopped_is_what_was_asked(self):
        world = World([box_of("web")])
        probe = self.box(world).docker_stop("web").probe
        world.containers["web"]["State"]["Status"] = "exited"
        self.assertEqual(probe()[0], "ok")

    # --- Swarm ---
    def test_swarm_scale_looks_first(self):
        world = World(services={"web": {"replicas": 3}, "agent": {"replicas": None}, "busy": {"replicas": 2, "update": "updating"}})
        box = self.box(world)
        self.refused(lambda: box.swarm_scale("web", 3), "already wants 3")
        self.refused(lambda: box.swarm_scale("agent", 2), "global")
        self.refused(lambda: box.swarm_scale("busy", 4), "being updated")
        self.refused(lambda: box.swarm_scale("nosuch", 1), "could not be looked at")
        change = box.swarm_scale("web", 5)
        self.assertEqual(change.argv, ["docker", "service", "scale", "--detach", "web=5"])
        self.assertEqual(change.undo, "docker service scale web=3")
        self.assertIn("adds 2", change.effect)
        self.assertIn("stops the service", box.swarm_scale("web", 0).effect)

    def test_swarm_restart_says_the_cost_and_refuses_a_second_update(self):
        world = World(services={"one": {"replicas": 1}, "safe": {"replicas": 1, "config": {"Order": "start-first"}},
                                "busy": {"replicas": 2, "update": "updating"}})
        box = self.box(world)
        self.assertIn("the service is down meanwhile", box.swarm_restart("one").effect)
        self.assertIn("a new task starts before the old one stops", box.swarm_restart("safe").effect)
        self.assertNotIn("down meanwhile", box.swarm_restart("safe").effect)
        self.refused(lambda: box.swarm_restart("busy"), "already being updated")

    def test_swarm_watch_waits_for_every_task(self):
        world = World(services={"web": {"replicas": 3}})
        probe = self.box(world).swarm_scale("web", 5).probe
        world.services["web"].update(replicas=5, running=3)
        self.assertEqual(probe()[0], "wait")
        world.services["web"]["running"] = 5
        self.assertEqual(probe()[0], "ok")
        world.services["web"]["update"] = "rollback_started"
        self.assertEqual(probe()[0], "bad")

    # --- Kubernetes: delete a pod ---
    def test_a_pod_with_no_controller_is_never_deleted(self):
        box = self.box(World(objects=[owned("lonely", owner=None)]))
        self.refused(lambda: box.k8s_delete_pod(None, "lonely", "shop"), "no controller", "for good")

    def test_the_only_ready_pod_is_not_deleted_and_a_safer_way_is_named(self):
        box = self.box(World(objects=shop(ready=1)))
        e = self.refused(lambda: box.k8s_delete_pod(None, "web-1", "shop"), "only ready pod of deployment shop/web")
        self.assertIn("rolling restart of deployment web", e.instead)

    def test_a_broken_pod_may_go_even_when_nothing_else_is_ready(self):
        world = World(objects=[load("deployments", "web", want=1, ready=0), rs(), owned("web-1", ready=False, waiting="CrashLoopBackOff")])
        change = self.box(world).k8s_delete_pod(None, "web-1", "shop")
        self.assertIn("not ready (CrashLoopBackOff)", change.checked[0])
        self.assertIn("deleting it loses nothing", change.checked[1])
        self.assertIn("dry run", change.checked[2])
        self.assertEqual(change.argv[-6:], ["delete", "pod", "web-1", "-n", "shop", "--wait=false"])
        self.assertEqual(world.ran, [])   # looking and the dry run changed nothing

    def test_a_ready_pod_with_others_ready_says_who_keeps_serving(self):
        change = self.box(World(objects=shop(ready=3))).k8s_delete_pod(None, "web-1", "shop")
        self.assertIn("2 other ready pod(s) keep serving", change.effect)
        self.assertIn("not brought back", change.no_undo)

    def test_what_the_cluster_would_refuse_is_not_offered(self):
        box = self.box(World(objects=shop(), deny=["delete"]))
        self.refused(lambda: box.k8s_delete_pod(None, "web-1", "shop"), "the cluster would refuse it", "Forbidden")

    def test_a_pod_that_is_not_there_is_refused(self):
        self.refused(lambda: self.box(World()).k8s_delete_pod(None, "gone", "shop"), "could not be read", "not found")

    def test_a_pod_of_an_unknown_controller_is_left_alone(self):
        box = self.box(World(objects=[owned("etcd-n1", owner=("Node", "n1"))]))
        self.refused(lambda: box.k8s_delete_pod(None, "etcd-n1", "shop"), "belongs to a Node")

    # --- Kubernetes: restart ---
    def test_restart_says_whether_there_is_downtime(self):
        cases_ = (({}, "no downtime is expected"),
                  ({"strategy": {"type": "Recreate"}}, "the app is down in between"),
                  ({"strategy": {"rollingUpdate": {"maxUnavailable": 2}}}, "up to 2 of them down at a time"),
                  ({"strategy": {"rollingUpdate": {"maxUnavailable": "50%"}}}, "up to 1 of them down at a time"))
        for spec, words in cases_:
            box = self.box(World(objects=[load("deployments", "web", want=3, spec=spec)]))
            self.assertIn(words, box.k8s_restart(None, "deployments", "web", "shop").effect)
        box = self.box(World(objects=[load("statefulsets", "db", want=1), load("daemonsets", "agent", want=4)]))
        self.assertIn("with 1 pod, the app is down meanwhile", box.k8s_restart(None, "statefulsets", "db", "shop").effect)
        self.assertIn("each of its 4 node(s)", box.k8s_restart(None, "daemonsets", "agent", "shop").effect)

    def test_restart_is_refused_on_top_of_a_rollout_or_a_pause_or_without_the_right(self):
        rolling = World(objects=[load("deployments", "web", want=3, new=1)])
        self.refused(lambda: self.box(rolling).k8s_restart(None, "deployments", "web", "shop"), "a rollout is under way", "1 of 3")
        unseen = World(objects=[load("deployments", "web", generation=5, seen=4)])
        self.refused(lambda: self.box(unseen).k8s_restart(None, "deployments", "web", "shop"), "not been picked up yet")
        paused = World(objects=[load("deployments", "web", spec={"paused": True})])
        self.refused(lambda: self.box(paused).k8s_restart(None, "deployments", "web", "shop"), "rollouts paused")
        denied = World(objects=[load("deployments", "web")], deny=["patch"])
        self.refused(lambda: self.box(denied).k8s_restart(None, "deployments", "web", "shop"), "may not restart", "no right to patch")

    def test_a_broken_workload_that_is_not_rolling_may_be_restarted(self):
        change = self.box(World(objects=[load("deployments", "web", want=3, ready=0)])).k8s_restart(None, "deployments", "web", "shop")
        self.assertIn("0 of its 3 pods are ready", change.checked[0])
        self.assertEqual(change.argv[-4:], ["restart", "deployments/web", "-n", "shop"])

    # --- Kubernetes: scale ---
    def test_scale_looks_first_and_can_be_put_back(self):
        world = World(objects=[load("deployments", "web", want=3)])
        box = self.box(world)
        self.refused(lambda: box.k8s_scale(None, "deployments", "web", "shop", 3), "already wants 3")
        change = box.k8s_scale(None, "deployments", "web", "shop", 5)
        self.assertEqual(change.undo, "kubectl scale deployments/web --replicas=3 -n shop")
        self.assertIn("adds 2 pod(s)", change.effect)
        self.assertIn("no autoscaler sets its size", change.checked[0])
        self.assertIn("stops the app", box.k8s_scale(None, "deployments", "web", "shop", 0).effect)
        self.assertEqual(world.ran, [])
        with self.assertRaises(tools.BadInput):
            box.k8s_scale(None, "deployments", "web", "shop", -1)

    def test_scale_is_refused_when_an_autoscaler_would_undo_it(self):
        hpa = ("horizontalpodautoscalers", {"metadata": {"name": "web-hpa", "namespace": "shop"},
                                            "spec": {"scaleTargetRef": {"kind": "Deployment", "name": "web"}, "minReplicas": 2, "maxReplicas": 9}})
        box = self.box(World(objects=[load("deployments", "web"), hpa]))
        self.refused(lambda: box.k8s_scale(None, "deployments", "web", "shop", 5), "autoscaler (web-hpa)", "between 2 and 9")

    # --- Kubernetes: back to the version before ---
    V1 = template("shop/web:1", {"LOG_LEVEL": "info"})
    V2 = template("shop/web:2", {"LOG_LEVEL": "debug", "MODE": "fast"})

    def test_rollback_goes_to_the_version_before_and_says_what_goes_back(self):
        world = World(objects=versions(self.V1, self.V2, ready=1, new=1, made=[12 * 86400, 900])
                      + [owned("web-9", owner=("ReplicaSet", "web-h2"), ready=False, waiting="CrashLoopBackOff")])
        change = self.box(world).k8s_rollback(None, "deployments", "web", "shop")
        self.assertEqual(change.argv[-5:], ["undo", "deployments/web", "--to-revision=1", "-n", "shop"])
        self.assertEqual(change.title, "On cluster a: roll back deployment shop/web to revision 1")
        self.assertIn("runs revision 2, first rolled out 15 min ago", change.checked[0])
        self.assertIn("1 of 3 pods ready; pod web-9 is CrashLoopBackOff", change.checked[0])
        self.assertEqual(change.checked[1], "revision 1 is the version before it and ran for 11 days")
        self.assertEqual(change.checked[2], "going back changes: container app image: shop/web:2 -> shop/web:1; "
                                            "container app env LOG_LEVEL: debug -> info; container app env MODE: fast -> (not set)")
        self.assertIn("asked with a dry run", change.checked[-1])
        self.assertIn("puts its pods back on revision 1", change.effect)
        self.assertIn("no downtime is expected", change.effect)
        self.assertIn("ConfigMaps, secrets and stored data stay as they are now", change.effect)
        self.assertEqual(change.undo, "kubectl rollout undo deployments/web --to-revision=2 -n shop")
        self.assertEqual(change.before, {"uid": "uid-web", "revision": 2})
        self.assertEqual(change.args, {"cluster": "a", "kind": "deployments", "resource": "web", "namespace": "shop", "revision": 1})
        self.assertEqual((change.kind, change.name, change.lane, change.own), ("k8s_rollback", "web", "a", ("pod shop/web-",)))
        self.assertEqual(world.ran, [])

    def test_rollback_goes_past_a_version_that_was_only_restarted(self):
        again = template("shop/web:2", {"LOG_LEVEL": "debug", "MODE": "fast"}, restarted="2026-11-27T10:00:00Z")
        change = self.box(World(objects=versions(self.V1, self.V2, again))).k8s_rollback(None, "deployments", "web", "shop")
        self.assertEqual(change.args["revision"], 1)
        self.assertIn("(revision 2 is the same as now, only restarted)", change.checked[1])
        self.assertNotIn("restartedAt", " ".join(change.checked))        # a restart time is not a change worth reading
        only = self.box(World(objects=versions(self.V2, again)))
        self.refused(lambda: only.k8s_rollback(None, "deployments", "web", "shop"), "no earlier version", "differs from what runs now")

    def test_rollback_says_when_the_cluster_sees_nothing_wrong_and_when_the_age_is_not_known(self):
        sets = versions(self.V1, self.V2)
        sets[2][1]["metadata"]["annotations"][tools.REUSED] = "1"        # this replicaset was current before: its age says nothing
        change = self.box(World(objects=sets)).k8s_rollback(None, "deployments", "web", "shop")
        self.assertEqual(change.checked[0], "it exists and runs revision 2. Now: 3 of 3 pods ready. The cluster sees nothing wrong with this version")
        self.assertEqual(change.checked[1], "revision 1 is the version before it")

    def test_rollback_never_shows_a_secret_that_is_in_the_template(self):
        old = template("shop/web:1", {"API_TOKEN": "tok-one", "DB_URL": "postgres://app:pw-one@db/x"}, args=["--password=alpha9"])
        new = template("shop/web:2", {"API_TOKEN": "tok-two", "DB_URL": "postgres://app:pw-two@db/x"}, args=["--password=bravo9"])
        change = self.box(World(objects=versions(old, new))).k8s_rollback(None, "deployments", "web", "shop")
        text = " ".join(change.checked)
        for secret in ("tok-one", "tok-two", "pw-one", "pw-two", "alpha9", "bravo9"):
            self.assertNotIn(secret, text)
        self.assertIn("container app env API_TOKEN: *** -> ***", text)
        self.assertIn("container app image: shop/web:2 -> shop/web:1", text)

    def test_rollback_spells_out_a_few_differences_and_counts_the_rest(self):
        new = template("shop/web:2", {f"SETTING_{n}": "on" for n in range(9)})
        change = self.box(World(objects=versions(template("shop/web:1"), new))).k8s_rollback(None, "deployments", "web", "shop")
        self.assertEqual(change.checked[2].count(";"), tools.CHANGES_SHOWN)
        self.assertTrue(change.checked[2].endswith("; and 4 more"))

    def test_rollback_is_refused_when_it_can_not_work_or_would_not_last(self):
        go = lambda objects, **kw: (lambda: self.box(World(objects=objects, **kw)).k8s_rollback(None, "deployments", "web", "shop"))
        self.refused(go(versions(self.V1)), "no earlier version", "revision 1", "what_changed")
        self.refused(go(versions(self.V1, self.V2, spec={"paused": True})), "rollouts paused")
        self.refused(go(versions(self.V1, self.V2, owner=("Rollout", "web"))), "made and kept by Rollout web", "at once")
        self.refused(go(versions(self.V1, self.V2), deny=["patch"]), "may not roll back", "no right to patch deployments in shop")
        self.refused(go(versions(self.V1, self.V2), deny=["rollout"]), "the cluster would refuse it", "change freeze")
        fresh = versions(self.V1, self.V2)
        del fresh[0][1]["metadata"]["annotations"]
        self.refused(go(fresh), "has not rolled out once yet")
        self.refused(lambda: self.box(World()).k8s_rollback(None, "deployments", "web", "shop"), "could not be read")

    def test_rollback_only_counts_the_versions_of_this_deployment(self):
        other = versions(self.V1, self.V2, name="web")                   # same labels, another deployment's replicasets
        for _, s in other[1:]:
            s["metadata"]["ownerReferences"][0]["uid"] = "uid-someone-else"
        mine = versions(self.V1, self.V2)[:1]                            # its own are gone: the others' are not its history
        self.refused(lambda: self.box(World(objects=other[1:] + mine)).k8s_rollback(None, "deployments", "web", "shop"), "no earlier version")

    def test_rollback_goes_back_never_forward(self):
        sets = versions(self.V1, self.V2, template("shop/web:3"))
        sets[0][1]["metadata"]["annotations"][tools.REVISION] = "2"      # a newer version is kept, and 2 is what runs
        sets[0][1]["spec"]["template"] = json.loads(json.dumps(self.V2))
        self.assertEqual(self.box(World(objects=sets)).k8s_rollback(None, "deployments", "web", "shop").args["revision"], 1)

    def test_only_a_deployment_is_rolled_back(self):
        sets = versions(self.V1, self.V2)
        world = World(objects=sets + [("statefulsets", sets[0][1])])    # a statefulset that has all a deployment has
        for build in (lambda: self.box(world).k8s_rollback(None, "statefulsets", "web", "shop"),
                      lambda: self.box(world).rebuild("k8s_rollback", {"cluster": "a", "kind": "statefulsets", "resource": "web", "namespace": "shop"})):
            with self.assertRaises(tools.BadInput) as e:
                build()
            self.assertIn("kind must be one of: deployments", str(e.exception))

    def test_rollback_notes_what_else_decides_the_version(self):
        notes = (({"meta.helm.sh/release-name": "shop-web"}, "NOTE: Helm installed it (release shop-web)", "helm rollback shop-web"),
                 ({"argocd.argoproj.io/instance": "shop"}, "NOTE: Argo CD keeps it in step with git (app shop)", "revert the change in git"),
                 ({"kustomize.toolkit.fluxcd.io/name": "apps"}, "NOTE: Flux keeps it in step with git (apps)", "revert the change in git"),
                 ({"kapp.k14s.io/app": "1700000000"}, "NOTE: a package install keeps it (kapp)", "change the package"))
        for marks, *words in notes:
            change = self.box(World(objects=versions(self.V1, self.V2, marks=marks))).k8s_rollback(None, "deployments", "web", "shop")
            for word in words:
                self.assertIn(word, change.checked[3])
        plain = self.box(World(objects=versions(self.V1, self.V2))).k8s_rollback(None, "deployments", "web", "shop")
        self.assertFalse([c for c in plain.checked if c.startswith("NOTE")])

    def test_rollback_to_a_named_revision_is_checked_like_any_other(self):
        again = template("shop/web:2", {"LOG_LEVEL": "debug", "MODE": "fast"}, restarted="2026-11-27T10:00:00Z")
        box = self.box(World(objects=versions(self.V1, self.V2, again)))
        self.assertEqual(box.k8s_rollback(None, "deployments", "web", "shop", 1).argv[-3], "--to-revision=1")
        self.refused(lambda: box.k8s_rollback(None, "deployments", "web", "shop", 3), "is on revision 3 already")
        self.refused(lambda: box.k8s_rollback(None, "deployments", "web", "shop", 7), "revision 7", "not kept any more")
        self.refused(lambda: box.k8s_rollback(None, "deployments", "web", "shop", 2), "same version as what runs now")

    def test_rollback_watch_does_not_blame_the_pods_of_the_version_it_left(self):
        world = World(objects=versions(self.V1, self.V2, ready=2, new=1))
        probe = self.box(world).k8s_rollback(None, "deployments", "web", "shop").probe
        kind, leaving = owned("web-old", ready=False, waiting="CrashLoopBackOff")
        leaving["metadata"]["labels"]["pod-template-hash"] = "h2"         # of the version being left: still failing as it goes
        world.objects[(kind, "shop", "web-old")] = leaving
        self.assertEqual(probe()[0], "wait")
        kind, back = owned("web-new", ready=False, waiting="ImagePullBackOff")
        back["metadata"]["labels"]["pod-template-hash"] = "h1"            # of the version gone back to: that is a verdict
        world.objects[(kind, "shop", "web-new")] = back
        state, text = probe()
        self.assertEqual(state, "bad")
        self.assertIn("pod web-new is ImagePullBackOff", text)

    # --- Kubernetes: a node that takes pods again ---
    def test_uncordon_says_how_long_it_was_cordoned_and_what_waits_for_it(self):
        world = World(objects=[node("n1"), waiting_pod("a"), waiting_pod("b"), owned("web-1")])
        change = self.box(world).k8s_uncordon(None, "n1")
        self.assertEqual(change.argv[-2:], ["uncordon", "n1"])
        self.assertEqual(change.checked[0], "it exists, is ready, and has been cordoned for 3 days, by hand with kubectl")
        self.assertEqual(change.checked[1], "2 pod(s) wait for a node now")
        self.assertIn("asked with a dry run", change.checked[-1])
        self.assertEqual(change.effect, "new pods may be placed on it again; the 2 waiting now may go there. Pods that run on other nodes are not moved")
        self.assertEqual(change.undo, "kubectl cordon n1")
        self.assertEqual((change.kind, change.name, change.lane, change.own), ("k8s_uncordon", "n1", "a", ("node n1:",)))
        self.assertEqual(change.args, {"cluster": "a", "node": "n1"})
        self.assertEqual(world.ran, [])

    def test_uncordon_says_when_nothing_waits_and_what_else_keeps_pods_off(self):
        change = self.box(World(objects=[node("n1", taints=("node-role.kubernetes.io/control-plane",))])).k8s_uncordon(None, "n1")
        self.assertIn("it keeps its other taint(s), node-role.kubernetes.io/control-plane", change.checked[1])
        self.assertEqual(change.checked[2], "no pod waits for a node now: nothing is held up by this node being cordoned")
        self.assertEqual(change.effect, "new pods may be placed on it again. Pods that run on other nodes are not moved")

    def test_uncordon_is_refused_when_the_node_was_cordoned_on_purpose_or_is_not_well(self):
        go = lambda *objects, **kw: (lambda: self.box(World(objects=list(objects), **kw)).k8s_uncordon(None, "n1"))
        self.refused(go(node("n1", cordoned=None)), "is not cordoned", "takes pods already")
        self.refused(go(node("n1", cordoned=tools.JUST_CORDONED - 30)), "cordoned only 9 min ago", "working on it now")
        self.refused(go(node("n1", ready="False")), "not ready (Ready=False)", "cordoned or not")
        self.refused(go(node("n1", ready="Unknown")), "not ready (Ready=Unknown)")
        self.refused(go(node("n1", pressure=("DiskPressure",))), "reports DiskPressure", "pushed off again")
        self.refused(go(node("n1", taints=("ToBeDeletedByClusterAutoscaler",))), "on purpose", "the cluster autoscaler is removing it")
        self.refused(go(node("n1", taints=("karpenter.sh/disrupted",))), "on purpose", "Karpenter is replacing it")
        self.refused(go(node("n1", marks={"weave.works/kured-reboot-in-progress": "2026-11-27"})), "on purpose", "kured is rebooting it")
        self.refused(go(node("n1"), deny=["patch"]), "may not uncordon node n1", "no right to patch nodes", "k8s/fix.yaml")
        self.refused(go(node("n1"), deny=["uncordon"]), "the cluster would refuse it", "Forbidden")
        self.refused(go(), "node n1 could not be read", "not found")
        self.assertIsNotNone(go(node("n1", cordoned=tools.JUST_CORDONED + 30))())

    def test_uncordon_notes_a_program_that_cordoned_it_and_an_age_it_can_not_tell(self):
        change = self.box(World(objects=[node("n1", by="manager")])).k8s_uncordon(None, "n1")
        self.assertEqual(change.checked[0], "it exists, is ready, and has been cordoned for 3 days")
        self.assertEqual(change.checked[1], "NOTE: it was cordoned by a program (manager), not by hand with kubectl: that program may cordon it again")
        change = self.box(World(objects=[node("n1", by="", timed=False)])).k8s_uncordon(None, "n1")
        self.assertEqual(change.checked[0], "it exists, is ready, and has been cordoned since a time it does not say")
        late = self.box(World(objects=[node("n1", cordoned=60, timed=False)]))     # no time on the taint: who set it says when
        self.refused(lambda: late.k8s_uncordon(None, "n1"), "cordoned only 1 min ago")

    def test_uncordon_asks_the_supervisor_whether_vks_is_taking_the_node_away(self):
        both = {**ONE, "sup": tools.Cluster("sup", "/k/sup", "ctx-sup")}
        def box(*objects):
            made = self.box(World(objects=[node("n1"), *objects]), clusters=both)
            made.roles = {"a": "workload", "sup": "supervisor"}
            return made
        self.refused(lambda: box(machine("n1", "Deleting", going=True)).k8s_uncordon(None, "n1"),
                     "on purpose", "VKS is removing its machine n1 (phase Deleting)", "vks_cluster_health")
        self.refused(lambda: box(machine("n1", "Failed")).k8s_uncordon(None, "n1"), "VKS is removing its machine n1 (phase Failed)")
        self.assertIn("VKS is not replacing its machine (n1 is Running)", box(machine("n1")).k8s_uncordon(None, "n1").checked)
        self.assertFalse([c for c in box(machine("other")).k8s_uncordon(None, "n1").checked if "VKS" in c])   # not a machine of this node

    def test_node_watch_tells_a_node_that_takes_pods_from_one_cordoned_again(self):
        world = World(objects=[node("n1"), waiting_pod("a")])
        probe = self.box(world).k8s_uncordon(None, "n1").probe
        self.assertEqual(probe(), ("bad", "node n1 is cordoned again: something else keeps it cordoned"))
        world.objects[("nodes", "", "n1")]["spec"] = {}
        self.assertEqual(probe(), ("ok", "node n1 takes pods again; 1 pod(s) still wait for a node"))
        del world.objects[("pods", "shop", "a")]
        self.assertEqual(probe(), ("ok", "node n1 takes pods again; no pod waits for a node"))
        world.objects[("nodes", "", "n1")]["status"]["conditions"] = [{"type": "Ready", "status": "Unknown"}]
        self.assertEqual(probe(), ("bad", "node n1 takes pods but is not well: Ready=Unknown"))

    def test_cordon_is_only_ever_the_way_back_and_never_a_tool(self):
        world = World(objects=[node("n1", cordoned=None), node("n2")])
        box = self.box(world)
        back = box.k8s_cordon(None, "n1")
        self.assertEqual((back.kind, back.argv[-2:], back.undo), ("k8s_cordon", ["cordon", "n1"], ""))
        self.assertIn("pods on it now stay", back.effect)
        self.assertIsNone(back.probe)
        self.refused(lambda: box.k8s_cordon(None, "n2"), "cordoned already")
        self.assertNotIn("k8s_cordon", box.tools)
        self.assertNotIn("k8s_cordon", tools.FIXES)
        with self.assertRaises(tools.BadInput):
            box.rebuild("k8s_cordon", {"cluster": "a", "node": "n1"})   # a proposal can't name it either

    def test_workload_watch_tells_settling_from_failing(self):
        world = World(objects=[load("deployments", "web", want=3, ready=3)])
        probe = self.box(world).k8s_restart(None, "deployments", "web", "shop").probe
        self.assertEqual(probe(), ("ok", "deployment shop/web: 3 of 3 pods ready"))
        world.objects[("deployments", "shop", "web")]["status"].update(readyReplicas=2, updatedReplicas=2)
        self.assertEqual(probe()[0], "wait")
        kind, bad = owned("web-9", ready=False, waiting="CrashLoopBackOff")
        world.objects[(kind, "shop", "web-9")] = bad
        state, text = probe()
        self.assertEqual(state, "bad")
        self.assertIn("pod web-9 is CrashLoopBackOff", text)

    def test_protected_and_supervisor_are_refused_before_anything_is_read(self):
        world = World(objects=shop())
        box = self.box(world, clusters={"super": tools.Cluster("super", "", "super")}, protected_names=("kube-system",))
        box.roles = {"super": "supervisor"}
        with self.assertRaises(tools.BadInput):
            box.k8s_delete_pod(None, "web-1", "shop")
        with self.assertRaises(tools.BadInput):
            box.k8s_scale(None, "deployments", "web", "kube-system", 1)
        for fix in (lambda: box.k8s_rollback(None, "deployments", "web", "shop"), lambda: box.k8s_uncordon(None, "n1"),
                    lambda: box.k8s_cordon(None, "n1")):
            with self.assertRaises(tools.BadInput):
                fix()
        guarded = self.box(World(objects=[node("n1")]), protected_names=("n1", "kube-system"))
        for fix in (lambda: guarded.k8s_uncordon(None, "n1"), lambda: guarded.k8s_rollback(None, "deployments", "web", "kube-system")):
            with self.assertRaises(tools.BadInput) as e:
                fix()
            self.assertIn("protected", str(e.exception))
        self.assertEqual(world.asked, [])

    def test_undo_is_built_from_what_was_changed_never_from_a_stored_command(self):
        world = World([box_of("web", "running"), box_of("old", "exited", 1)], objects=[load("deployments", "web", want=5)],
                      services={"api": {"replicas": 4}})
        box = self.box(world)
        self.assertEqual(box.undo_of("docker_start", {"container": "web"}, {"state": "exited"}).argv, ["docker", "stop", "web"])
        self.assertEqual(box.undo_of("docker_stop", {"container": "old"}, {"state": "running"}).argv, ["docker", "start", "old"])
        self.assertEqual(box.undo_of("docker_restart", {"container": "web"}, {"state": "exited"}).argv, ["docker", "stop", "web"])
        self.assertIsNone(box.undo_of("docker_restart", {"container": "web"}, {"state": "running"}))
        self.assertEqual(box.undo_of("swarm_scale", {"service": "api"}, {"replicas": 2}).argv[-1], "api=2")
        back = box.undo_of("k8s_scale", {"cluster": "a", "kind": "deployments", "resource": "web", "namespace": "shop"}, {"replicas": 3})
        self.assertIn("--replicas=3", back.argv)
        for kind in ("k8s_delete_pod", "k8s_restart", "swarm_restart"):
            self.assertIsNone(box.undo_of(kind, {}, {}))
        kube = self.box(World(objects=versions(template("shop/web:1"), template("shop/web:2"), template("shop/web:3")) + [node("n1", cordoned=None)]))
        back = kube.undo_of("k8s_rollback", {"cluster": "a", "kind": "deployments", "resource": "web", "namespace": "shop", "revision": 2},
                            {"uid": "uid-web", "revision": 1})
        self.assertIn("--to-revision=1", back.argv)                      # the version it was on, whatever "the one before" is now
        self.assertEqual(kube.undo_of("k8s_uncordon", {"cluster": "a", "node": "n1"}, {}).argv[-2:], ["cordon", "n1"])
        again = kube.rebuild("k8s_rollback", {"cluster": "a", "kind": "deployments", "resource": "web", "namespace": "shop", "revision": 1})
        self.assertIn("--to-revision=1", again.argv)
        self.assertIn("--to-revision=2", kube.rebuild("k8s_rollback", {"cluster": "a", "kind": "deployments", "resource": "web",
                                                                       "namespace": "shop"}).argv)
        for wrong in ({"cluster": "a", "kind": "statefulsets", "resource": "web", "namespace": "shop"}, {"cluster": "a"}):
            with self.assertRaises(tools.BadInput):
                kube.rebuild("k8s_rollback", wrong)
        with self.assertRaises(tools.BadInput):   # the record names a protected thing: the undo is checked like any fix
            tools.Toolbox(Settings(protected_names=("web",))).undo_of("docker_start", {"container": "web"}, {})


class FixRuns(unittest.TestCase):
    """What happens once a fix is approved: looked at again, one at a time, recorded, run, watched."""

    def setUp(self):
        self.s = Settings(log_dir=tempfile.mkdtemp(), fix_watch_minutes=5)
        self.said, self.logged, self.time = [], [], Ticks()

    def box(self, world, **more):
        self.addCleanup(world.on().close)
        return tools.Toolbox(replace(self.s, **more), clusters=ONE)

    def run_it(self, change, who="pat", s=None, **more):
        return remedy.carry_out(s or self.s, change, who, "because", self.said.append, self.logged.append,
                                sleep=self.time.sleep, clock=self.time.clock, **more)

    def test_a_fix_that_holds_is_recorded_as_fixed(self):
        world = World([box_of("web", "exited", 137)])
        change = self.box(world).docker_restart("web")
        outcome, detail, told = self.run_it(change)
        self.assertEqual(world.ran, [["docker", "restart", "web"]])
        self.assertEqual(outcome, "fixed")
        self.assertIn("web is running", detail)
        self.assertIn("held for 5 min", told)
        self.assertGreaterEqual(self.time.now, 300)                      # the whole watch, not the first good look
        record = remedy.records(self.s)[0]
        self.assertEqual((record["by"], record["outcome"], record["command"], record["kind"]),
                         ("pat", "fixed", "docker restart web", "docker_restart"))
        self.assertEqual(record["before"]["state"], "exited")
        self.assertIn("pat approved: Restart container web. Ran: docker restart web", self.logged)
        self.assertFalse(os.listdir(os.path.join(remedy.folder(self.s), "locks")))   # the turn is given back

    def test_the_watch_says_a_line_only_when_something_changes(self):
        world = World([box_of("web", "exited", 1)])
        self.run_it(self.box(world).docker_restart("web"))
        self.assertEqual(len([x for x in self.said if "web is running" in x]), 1)

    def test_a_fix_that_does_not_hold_ends_early_and_says_not_to_repeat_it(self):
        world = World([box_of("web", "exited", 137)])
        world.after["web"] = "exited"                                    # it dies again at once
        outcome, detail, told = self.run_it(self.box(world).docker_restart("web"))
        self.assertEqual(outcome, "did not help")
        self.assertIn("exited", detail)
        self.assertIn("Do not run this fix again", told)
        self.assertIn("/undo", told)                                     # it was stopped before: that can be put back
        self.assertLess(self.time.now, 60)                               # two looks, not five minutes
        self.assertEqual(remedy.records(self.s)[0]["outcome"], "did not help")

    def test_one_bad_look_is_not_a_verdict(self):
        world = World([box_of("web", "exited", 1)])
        change = self.box(world).docker_restart("web")
        looks = iter([("bad", "web is restarting"), ("ok", "web is running")])
        change.probe = lambda: next(looks, ("ok", "web is running"))
        self.assertEqual(self.run_it(change)[0], "fixed")

    def test_it_is_looked_at_again_and_not_run_if_it_changed(self):
        world = World([box_of("web", "exited", 137)])
        change = self.box(world).docker_restart("web")
        world.containers["web"]["State"]["Status"] = "running"           # someone started it while the prompt was open
        outcome, detail, told = self.run_it(change)
        self.assertEqual((outcome, world.ran), ("not run", []))
        self.assertIn("state was exited, now running", told)
        self.assertEqual(remedy.records(self.s), [])

    def test_a_thing_that_went_away_is_not_changed(self):
        world = World(objects=[load("deployments", "web", want=1, ready=0), rs(), owned("web-1", ready=False, waiting="CrashLoopBackOff")])
        change = self.box(world).k8s_delete_pod(None, "web-1", "shop")
        del world.objects[("pods", "shop", "web-1")]                     # its controller already replaced it
        outcome, _, told = self.run_it(change)
        self.assertEqual((outcome, world.ran), ("not run", []))
        self.assertIn("looked at again", told)

    def test_a_new_pod_with_the_same_name_is_another_pod(self):
        world = World(objects=[load("statefulsets", "db", want=3), owned("db-0", owner=("StatefulSet", "db"), app="db")])
        change = self.box(world).k8s_delete_pod(None, "db-0", "shop")
        world.objects[("pods", "shop", "db-0")]["metadata"]["uid"] = "uid-new"
        self.assertEqual(self.run_it(change)[0], "not run")
        self.assertEqual(world.ran, [])

    def test_a_rollback_runs_is_watched_and_is_put_back_on_the_version_it_was_on(self):
        v1, v2 = template("shop/web:1"), template("shop/web:2")
        kind, bad = owned("web-9", owner=("ReplicaSet", "web-h2"), ready=False, waiting="CrashLoopBackOff")
        bad["metadata"]["labels"]["pod-template-hash"] = "h2"
        world = World(objects=versions(v1, v2, ready=1, new=1) + [(kind, bad)])
        box = self.box(world)
        outcome, detail, told = self.run_it(box.k8s_rollback(None, "deployments", "web", "shop"))
        self.assertEqual(world.ran, [["kubectl", "rollout", "undo", "deployments/web", "--to-revision=1", "-n", "shop"]])
        self.assertEqual((outcome, detail), ("fixed", "deployment shop/web: 3 of 3 pods ready"))
        self.assertEqual(world.objects[("deployments", "shop", "web")]["spec"]["template"]["spec"]["containers"][0]["image"], "shop/web:1")
        record = remedy.records(self.s)[0]
        self.assertEqual((record["kind"], record["before"], record["args"]["revision"], record["undo"]),
                         ("k8s_rollback", {"uid": "uid-web", "revision": 2}, 1, "kubectl rollout undo deployments/web --to-revision=2 -n shop"))
        self.assertEqual(record["command"], "kubectl --context ctx-a rollout undo deployments/web --to-revision=1 -n shop")
        self.assertEqual(remedy.can_undo([record]), {record["id"]})
        back = box.undo_for(record)
        self.assertIn("--to-revision=2", back.argv)
        self.run_it(back, puts_back=record["id"])
        self.assertEqual(world.objects[("deployments", "shop", "web")]["spec"]["template"]["spec"]["containers"][0]["image"], "shop/web:2")
        self.assertTrue(remedy.records(self.s)[1]["undone"])

    def test_a_rollout_made_while_the_prompt_was_open_stops_the_rollback(self):
        world = World(objects=versions(template("shop/web:1"), template("shop/web:2")))
        change = self.box(world).k8s_rollback(None, "deployments", "web", "shop")
        newer = versions(template("shop/web:1"), template("shop/web:2"), template("shop/web:3"))
        world.objects.update({(k, "shop", o["metadata"]["name"]): o for k, o in newer})   # someone rolled out a third version
        outcome, _, told = self.run_it(change)
        self.assertEqual((outcome, world.ran), ("not run", []))
        self.assertIn("revision was 2, now 3", told)

    def test_an_uncordon_runs_is_watched_and_is_put_back_by_a_cordon(self):
        world = World(objects=[node("n1"), waiting_pod("a")])
        box = self.box(world)
        change = box.k8s_uncordon(None, "n1")
        del world.objects[("pods", "shop", "a")]                          # it is placed as soon as the node takes pods
        outcome, detail, told = self.run_it(change)
        self.assertEqual(world.ran, [["kubectl", "uncordon", "n1"]])
        self.assertEqual((outcome, detail), ("fixed", "node n1 takes pods again; no pod waits for a node"))
        record = remedy.records(self.s)[0]
        self.assertEqual((record["kind"], record["undo"], record["name"]), ("k8s_uncordon", "kubectl cordon n1", "n1"))
        back = box.undo_for(record)
        outcome, detail, told = self.run_it(back, puts_back=record["id"])
        self.assertEqual(world.ran[-1], ["kubectl", "cordon", "n1"])
        self.assertEqual((outcome, detail), ("not watched", "the node takes no new pods; the pods on it stay"))
        self.assertIn("The node takes no new pods", told)
        self.assertNotIn("file", told)                                    # that advice is for an edit, not for a node
        self.assertTrue(world.objects[("nodes", "", "n1")]["spec"]["unschedulable"])

    def test_a_node_cordoned_again_during_the_watch_is_not_called_fixed(self):
        world = World(objects=[node("n1")])
        change = self.box(world).k8s_uncordon(None, "n1")
        keeps = change.probe
        def probe():
            world.objects[("nodes", "", "n1")]["spec"]["unschedulable"] = True   # whatever cordoned it does so again
            return keeps()
        change.probe = probe
        outcome, detail, told = self.run_it(change)
        self.assertEqual(outcome, "did not help")
        self.assertIn("cordoned again", detail)
        self.assertIn("Do not run this fix again", told)

    def test_one_change_at_a_time_on_a_host(self):
        world = World([box_of("web", "exited", 1), box_of("db", "exited", 1)])
        box = self.box(world)
        self.assertEqual(remedy.take(self.s, box.here, "Restart container db", "sam", 300), "")
        outcome, detail, _ = self.run_it(box.docker_restart("web"))
        self.assertEqual((outcome, world.ran), ("not run", []))
        self.assertIn("Restart container db, approved by sam", detail)
        remedy.release(self.s, box.here)
        self.assertEqual(self.run_it(box.docker_restart("web"))[0], "fixed")

    def test_a_turn_left_behind_by_a_killed_run_does_not_block_for_ever(self):
        world = World([box_of("web", "exited", 1)])
        box = self.box(world)
        remedy.take(self.s, box.here, "old", "sam", 300)
        later = time.time() + 300 + remedy.STALE + 1
        with mock.patch.object(remedy.time, "time", lambda: later):
            self.assertEqual(remedy.take(self.s, box.here, "new", "pat", 300), "")

    def test_another_cluster_is_another_turn(self):
        self.assertEqual(remedy.take(self.s, "cluster-a", "x", "sam", 300), "")
        self.assertEqual(remedy.take(self.s, "cluster-b", "y", "pat", 300), "")
        self.assertIn("One change at a time", remedy.take(self.s, "cluster-a", "z", "pat", 300))

    def test_nothing_is_changed_that_cannot_be_recorded(self):
        world = World([box_of("web", "exited", 1)])
        change = self.box(world).docker_restart("web")
        blocked = os.path.join(tempfile.mkdtemp(), "a-file")
        open(blocked, "w").close()
        outcome, detail, _ = self.run_it(change, s=replace(self.s, log_dir=blocked))
        self.assertEqual((outcome, world.ran), ("not run", []))
        self.assertIn("can't be written", detail)

    def test_a_command_that_fails_is_recorded_and_not_watched(self):
        world = World([box_of("web", "exited", 1)])
        world.fail.add("restart")
        outcome, detail, told = self.run_it(self.box(world).docker_restart("web"))
        self.assertEqual(outcome, "failed to run")
        self.assertIn("cannot restart", detail)
        self.assertIn("Do not run it again", told)
        self.assertEqual(self.time.now, 0)
        self.assertEqual(remedy.records(self.s)[0]["outcome"], "failed to run")

    def test_something_else_going_wrong_afterwards_is_said(self):
        world = World([box_of("web", "exited", 1), box_of("db")])
        change = self.box(world).docker_restart("web")
        probe = change.probe

        def breaks_db():
            world.containers["db"]["State"].update(Status="exited", ExitCode=1)   # the restart took the database with it
            return probe()
        change.probe = breaks_db
        outcome, detail, told = self.run_it(change)
        self.assertEqual(outcome, "new problem")
        self.assertIn("db", detail)
        self.assertIn("do not change anything else", told)

    def test_what_was_wrong_before_and_the_thing_itself_are_not_new_problems(self):
        world = World([box_of("web", "exited", 1), box_of("old", "exited", 3)])
        change = self.box(world).docker_restart("web")
        self.assertEqual(self.run_it(change)[0], "fixed")                # "old" was down before: not new
        world.after["web"] = "exited"
        world.containers["web"]["State"]["Status"] = "exited"
        self.assertEqual(self.run_it(self.box(world).docker_restart("web"))[0], "did not help")   # its own trouble: not "new"

    def test_a_like_named_neighbour_going_down_is_still_a_new_problem(self):
        world = World([box_of("web", "exited", 1), box_of("web-api")])
        change = self.box(world).docker_restart("web")
        probe = change.probe

        def breaks_the_neighbour():
            world.containers["web-api"]["State"].update(Status="exited", ExitCode=1)
            return probe()
        change.probe = breaks_the_neighbour
        outcome, detail, _ = self.run_it(change)
        self.assertEqual(outcome, "new problem")
        self.assertIn("web-api", detail)

    def test_the_pod_made_in_place_of_a_deleted_one_is_not_a_new_problem(self):
        world = World(objects=[load("deployments", "web", want=3, ready=2), rs(),
                               owned("web-abc-1", ready=False, waiting="CrashLoopBackOff"), ("nodes", {"metadata": {"name": "n1"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}})])
        change = self.box(world).k8s_delete_pod(None, "web-abc-1", "shop")
        probe = change.probe

        def replaced():
            kind, new = owned("web-abc-2", ready=False, waiting="ContainerCreating")   # slow to start: an image to pull
            world.objects[(kind, "shop", "web-abc-2")] = new
            return probe()
        change.probe = replaced
        outcome, detail, _ = self.run_it(change)
        self.assertEqual(outcome, "not finished")                        # still starting: not "a new problem appeared"
        kind, other = owned("cart-1", owner=("ReplicaSet", "cart-x"), ready=False, waiting="CrashLoopBackOff", app="cart")
        change = self.box(world).k8s_delete_pod(None, "web-abc-2", "shop")
        probe2 = change.probe

        def neighbour_fails():
            world.objects[(kind, "shop", "cart-1")] = other
            return probe2()
        change.probe = neighbour_fails
        outcome, detail, _ = self.run_it(change)
        self.assertEqual(outcome, "new problem")
        self.assertIn("shop/cart-1", detail)

    def test_stopping_the_watch_keeps_the_change_and_says_it_is_unconfirmed(self):
        world = World([box_of("web", "exited", 1)])
        change = self.box(world).docker_restart("web")

        def interrupted(seconds):
            raise KeyboardInterrupt
        outcome, detail, told = remedy.carry_out(self.s, change, "pat", "r", self.said.append, self.logged.append, sleep=interrupted)
        self.assertEqual((outcome, world.ran), ("watch stopped", [["docker", "restart", "web"]]))
        self.assertIn("not confirmed", told)
        self.assertFalse(os.listdir(os.path.join(remedy.folder(self.s), "locks")))

    def test_a_stop_while_the_command_runs_is_recorded_as_unknown(self):
        world = World([box_of("web", "exited", 1)])
        change = self.box(world).docker_restart("web")

        def stopped(argv, **kw):
            if argv[:2] == ["docker", "restart"]:
                raise KeyboardInterrupt
            return world(argv, **kw)
        with mock.patch.object(remedy, "run", stopped):
            outcome, detail, told = self.run_it(change)
        self.assertEqual(outcome, "watch stopped")
        self.assertIn("whether it took effect is not known", detail)
        self.assertEqual(remedy.records(self.s)[0]["outcome"], "watch stopped")   # never left open in the record
        self.assertFalse(os.listdir(os.path.join(remedy.folder(self.s), "locks")))

    def test_no_watch_when_it_is_switched_off(self):
        world = World([box_of("web", "exited", 1)])
        outcome, _, told = self.run_it(self.box(world).docker_restart("web"), s=replace(self.s, fix_watch_minutes=0))
        self.assertEqual(outcome, "not watched")
        self.assertIn("check that it worked", told)

    def test_a_rollout_that_does_not_finish_in_time_is_said_as_such(self):
        world = World(objects=[load("deployments", "web", want=3)])
        change = self.box(world).k8s_restart(None, "deployments", "web", "shop")
        world.objects[("deployments", "shop", "web")]["status"].update(readyReplicas=1, updatedReplicas=1)
        change.again = None                                              # (the rollout began: not what this test is about)
        outcome, detail, told = self.run_it(change)
        self.assertEqual(outcome, "not finished")
        self.assertIn("1 of 3 pods ready", detail)
        self.assertIn("Do not repeat the fix", told)

    def test_the_record_reads_every_host_and_survives_a_broken_line(self):
        os.makedirs(remedy.folder(self.s))
        with open(os.path.join(remedy.folder(self.s), "other-host.jsonl"), "w") as f:
            f.write(json.dumps({"id": "1", "time": 100, "host": "other-host", "event": "approved", "title": "Stop container x",
                                "by": "sam", "lane": "other-host", "kind": "docker_stop", "name": "x"}) + "\n")
            f.write('{"id": "1", "time": 160, "event": "ended", "outcome": "fixed", "detail": "x is exited"}\n')
            f.write('{"id": "2", "time": 2')                             # the host died mid-write
        got = remedy.records(self.s)
        self.assertEqual([(r["id"], r["outcome"]) for r in got], [("1", "fixed")])
        text = remedy.line(got[0])
        self.assertIn("Stop container x  (on other-host)", text)
        self.assertIn("approved by sam. Fixed: x is exited.", text)

    def test_the_same_fix_within_the_hour_is_found(self):
        world = World([box_of("web", "exited", 1)])
        box = self.box(world)
        self.run_it(box.docker_restart("web"))
        self.assertEqual(remedy.recent(self.s, "docker_restart", "web", box.here)["outcome"], "fixed")
        self.assertIsNone(remedy.recent(self.s, "docker_restart", "db", box.here))
        self.assertIsNone(remedy.recent(self.s, "docker_restart", "web", box.here, now=time.time() + remedy.REPEAT + 5))


class TracePage(unittest.TestCase):
    """The Trace view reads like the terminal chat and always says what is happening now."""

    def chat(self, replies, **kw):
        s = Settings(llm_url="http://x", llm_model="m", kube_dir="/none", log_dir=tempfile.mkdtemp(), **kw)
        it = iter(replies)
        chat = autotrace.Chat("c1", "alice", s, lambda line: None)
        with mock.patch.object(llm, "chat", lambda *a, **k: (next(it), "stop")), World([box_of("web")]).on():
            chat.ask("why?", "")
        return chat

    def test_every_event_says_when_so_the_page_can_time_each_step(self):
        chat = self.chat([call("docker_list"), {"role": "assistant", "content": "fine"}])
        kinds = [e["t"] for e in chat.events]
        self.assertEqual(kinds, ["ask", "turn", "step", "result", "turn"])
        self.assertTrue(all(isinstance(e["at"], float) and abs(e["at"] - time.time()) < 60 for e in chat.events))
        step, result = chat.events[2], chat.events[3]
        self.assertLessEqual(step["at"], result["at"])
        self.assertTrue(result["ok"])

    def test_a_step_that_fails_still_ends_so_no_line_spins_for_ever(self):
        chat = self.chat([call("docker_inspect", container="web"), call("docker_inspect", container="bad name!"),
                          {"role": "assistant", "content": "fine"}])
        results = [e for e in chat.events if e["t"] == "result"]
        self.assertEqual(len(results), len([e for e in chat.events if e["t"] == "step"]))
        self.assertEqual([e["ok"] for e in results], [False, False])     # the pretend host gave nothing to read; a bad name
        self.assertIn("The tool failed", chat.outputs[1])
        self.assertIn("Refused", chat.outputs[2])

    def test_the_page_is_told_which_turn_of_how_many_and_the_time_allowed(self):
        chat = self.chat([call("docker_list"), {"role": "assistant", "content": "fine"}], max_steps=7, max_seconds=120)
        turns = [e for e in chat.events if e["t"] == "turn"]
        self.assertEqual([(e["n"], e["of"], e["limit"]) for e in turns], [(1, 7, 120), (2, 7, 120)])

    def test_a_terminal_is_not_asked_for_turns(self):
        ui = UI()
        self.assertFalse(hasattr(ui, "turn"))
        sess = engine.Session(Settings(llm_url="http://x", llm_model="m", kube_dir="/none"), ui)
        with mock.patch.object(llm, "chat", lambda *a, **k: ({"role": "assistant", "content": "ok"}, "stop")):
            sess.ask("q")
        self.assertEqual(sess.messages[-1]["content"], "ok")

    def test_the_view_is_a_terminal_with_a_status_line(self):
        page = webpage.INDEX
        for part in ('class="term"', 'id="talk" class="term-body"', 'id="question" rows="1"', 'class="term-status" role="status"',
                     'id="st-state"', 'id="st-turn"', 'id="st-bar"', 'id="st-time"', 'id="stop"', 'id="new"', 'id="report"',
                     'id="case"', 'id="host"', 'id="context"', 'id="trace-auto"', 'id="back-mine"'):
            self.assertIn(part, page)
        for gone in ('class="trail"', 'id="stage-1"', 'Case so far', 'id="case-cause"', 'class="bubble"', 'id="trace-title"'):
            self.assertNotIn(gone, page)                                 # each thing is said in one place now
        text = "\n".join(v for v in vars(webpage).values() if isinstance(v, str))
        for part in ("function drawStatus()", "turn \" + trace.turn + \" of \"", "Thinking about what to check next",
                     "writing the answer", "@keyframes spin", "prefers-reduced-motion", "var follow = true"):
            self.assertIn(part, text)
        for gone in ("drawTrail", "function stage(", ".chips", "confirm(", "alert("):
            self.assertNotIn(gone, text)

    def test_a_finished_answer_never_keeps_a_thinking_line(self):
        """Sending the next question made the page busy before its first event came: the answer above then showed
        "Thinking about what to check next" with a spinner, and kept it for good."""
        for part in ('if (turn) turn.think.hidden = true;', "turn.over = true;", "var thinking = busy && !turn.over && !open"):
            self.assertIn(part, webpage.JS)

    def test_the_events_answer_carries_the_hubs_clock(self):
        source = inspect.getsource(web)
        self.assertIn('"now": round(time.time(), 1)', source)


class FixGate(unittest.TestCase):
    """The chat's side of a fix: what the person is asked, and what the model is told."""

    def go(self, replies, ui, world, **kw):
        kw.setdefault("fix_watch_minutes", 0)
        kw.setdefault("log_dir", tempfile.mkdtemp())
        s = Settings(llm_url="http://x", llm_model="m", kube_dir="/none", **kw)
        it = iter(replies)
        sess = engine.Session(s, ui, toolbox=tools.Toolbox(s, clusters=ONE))
        with mock.patch.object(llm, "chat", lambda *a, **k: (next(it), "stop")), world.on():
            sess.ask("q")
        return sess

    def told(self, sess):
        return [m["content"] for m in sess.messages if m["role"] == "tool"]

    def done(self):
        return {"role": "assistant", "content": "finished"}

    def test_the_person_sees_what_was_checked_before_saying_yes(self):
        ui, world = UI(True), World([box_of("web", "exited", 137)])
        self.go([call("docker_restart", container="web", reason="it exited"), self.done()], ui, world)
        change = ui.changes[0]
        self.assertIn("exited with exit code 137", change.checked[0])
        self.assertTrue(change.effect and change.undo)
        self.assertEqual(world.ran, [["docker", "restart", "web"]])

    def test_a_refused_fix_is_shown_to_the_person_and_never_asked(self):
        ui, world = UI(True), World(objects=shop(ready=1))
        sess = self.go([call("k8s_delete_pod", pod="web-1", namespace="shop", reason="r"), self.done()], ui, world)
        self.assertEqual((ui.asked, world.ran), ([], []))
        title, why, instead = ui.refusals[0]
        self.assertIn("only ready pod", why)
        self.assertIn("rolling restart", instead)
        self.assertIn("Refused:", self.told(sess)[0])
        self.assertIn("do not try the same change another way", self.told(sess)[0])

    def test_a_fix_that_did_not_help_is_not_offered_again(self):
        ui, world = UI(True), World([box_of("web", "exited", 137)])
        world.after["web"] = "exited"
        again = call("docker_restart", container="web", reason="once more")
        with mock.patch.object(remedy.time, "sleep", lambda s: None), mock.patch.object(remedy, "WATCH_EVERY", 0), \
                mock.patch.object(remedy, "FIRST_LOOK", 0):
            sess = self.go([call("docker_restart", container="web", reason="r"), again, self.done()], ui, world, fix_watch_minutes=1)
        self.assertEqual(len(world.ran), 1)
        self.assertEqual(len(ui.asked), 1)
        self.assertIn("did not help", self.told(sess)[0])
        self.assertIn("already run in this conversation", self.told(sess)[1])
        self.assertIn("Not fixed: web is exited", " ".join(ui.steps))

    def test_the_same_fix_made_earlier_by_someone_is_pointed_out(self):
        ui, world, logs = UI(True), World([box_of("web", "exited", 1)]), tempfile.mkdtemp()
        self.go([call("docker_restart", container="web", reason="r"), self.done()], ui, world, log_dir=logs)
        world.containers["web"]["State"]["Status"] = "exited"
        self.go([call("docker_restart", container="web", reason="r"), self.done()], ui, world, log_dir=logs)   # a new chat
        self.assertIn("NOTE: the same fix was run", ui.changes[1].checked[-1])
        self.assertEqual(len(world.ran), 2)   # pointed out, not forbidden: the person decides

    def test_the_last_fix_can_be_put_back_once(self):
        ui, world = UI(True), World([box_of("web", "exited", 1)])
        sess = self.go([call("docker_start", container="web", reason="r"), self.done()], ui, world)
        with world.on():
            self.assertEqual(sess.undo(), "Put back: Start container web.")
            self.assertEqual(world.ran, [["docker", "start", "web"], ["docker", "stop", "web"]])
            self.assertEqual(ui.changes[-1].title, "Stop container web")          # asked like any fix
            self.assertEqual(sess.undo(), "There is no fix from this host to put back.")
        first, back = sorted(remedy.records(sess.s), key=lambda r: bool(r.get("puts_back")))
        self.assertTrue(first["undone"])
        self.assertEqual(back["puts_back"], first["id"])
        self.assertIn("put back an earlier fix", sess.note)

    def test_putting_back_asks_first_and_a_no_changes_nothing(self):
        ui, world = UI(True), World([box_of("web", "exited", 1)])
        sess = self.go([call("docker_start", container="web", reason="r"), self.done()], ui, world)
        ui.answer = False
        with world.on():
            self.assertEqual(sess.undo(), "Nothing was changed.")
        self.assertEqual(len(world.ran), 1)

    def test_a_restart_has_nothing_to_put_back(self):
        ui, world = UI(True), World([box_of("web")])
        sess = self.go([call("docker_restart", container="web", reason="r"), self.done()], ui, world)
        with world.on():
            self.assertIn("has nothing to put back", sess.undo())

    def test_time_spent_watching_does_not_use_up_the_question(self):
        ui, world = UI(True), World([box_of("web", "exited", 1)])
        clock = Ticks()

        def watched(*a, **k):
            clock.now += 600                                             # the watch took ten minutes
            return "fixed", "web is running", "Done, and it held."
        with mock.patch.object(engine.time, "monotonic", clock.clock), mock.patch.object(remedy, "carry_out", watched):
            sess = self.go([call("docker_restart", container="web", reason="r"), call("docker_logs", container="web"), self.done()],
                           ui, world, max_seconds=300)
        self.assertEqual(sess.messages[-1]["content"], "finished")
        self.assertEqual(ui.notices, [])                                 # no "reached the time limit"

    def test_the_terminal_prompt_shows_every_part(self):
        world = World([box_of("web", "exited", 137, oom=True)])
        with world.on():
            change = tools.Toolbox(Settings(), clusters={}).docker_restart("web")
        out = io.StringIO()
        asked = []

        def types_the_word(prompt):
            asked.append(prompt)
            return prompt.split()[1].upper() + " "   # the word shown, typed in capitals with a stray space
        with redirect_stdout(out), mock.patch.object(cli.sys.stdin, "isatty", lambda: True), \
                mock.patch("builtins.input", types_the_word):
            ui = cli.Terminal()
            self.assertTrue(ui.approve(change.title, "it was killed for memory", "docker restart web", change))
            self.assertIn(asked[0].split()[1], cli.WORDS)
            ui.refused("Delete pod web-1", "it is the only ready pod", "a rolling restart")
            ui.spinner.stop()
        text = out.getvalue()
        for part in ("== Fix proposed ==", "Action:  Restart container web", "Why:     it was killed",
                     "Checked: it exists and is exited with exit code 137, killed for memory",
                     "Effect:  starts it again", "Undo:    docker stop web", "Command: docker restart web",
                     "== Fix not offered ==", "Refused: it is the only ready pod", "Instead: a rolling restart"):
            self.assertIn(part, text)
        self.assertLessEqual(max(len(row) for row in text.splitlines()), 90)

    def test_only_the_word_shown_runs_a_fix(self):
        for typed in ("yes", "y", "", "ok", "YES", "run"):
            with redirect_stdout(io.StringIO()), mock.patch.object(cli.sys.stdin, "isatty", lambda: True), \
                    mock.patch("builtins.input", lambda prompt: typed):
                self.assertFalse(cli.Terminal().approve("t", "r", "c", None), typed)
        shown = set()
        with redirect_stdout(io.StringIO()), mock.patch.object(cli.sys.stdin, "isatty", lambda: True), \
                mock.patch("builtins.input", lambda prompt: shown.add(prompt.split()[1]) or "another"):
            for _ in range(60):
                cli.Terminal().approve("t", "r", "c", None)
        self.assertGreater(len(shown), 10)                               # a different word from one fix to the next
        self.assertEqual(len(set(cli.WORDS)), len(cli.WORDS))
        self.assertFalse({"yes", "y", "no", "ok", "run", "skip"} & set(cli.WORDS))
        self.assertTrue(all(w.isalpha() and w.islower() and 4 <= len(w) <= 8 for w in cli.WORDS))

    def test_piped_input_can_never_say_yes(self):
        with redirect_stdout(io.StringIO()), mock.patch.object(cli.sys.stdin, "isatty", lambda: False):
            self.assertFalse(cli.Terminal().approve("t", "r", "c", None))

    def test_the_list_of_fixes_reads_oldest_first(self):
        s = Settings(log_dir=tempfile.mkdtemp())
        self.assertIsNone(cli.fixes(s, out=lambda line: self.assertEqual(line, "No fix has been made yet.")))
        for n, title in enumerate(("first", "second")):
            remedy.note(s, str(n), "approved", title=title, by="pat", lane="h")
            with open(os.path.join(remedy.folder(s), config.here() + ".jsonl")) as f:
                rows = f.read().splitlines()
            rows[-1] = json.dumps({**json.loads(rows[-1]), "time": int(time.time()) - 7200 * (1 - n) - 10})
            with open(os.path.join(remedy.folder(s), config.here() + ".jsonl"), "w") as f:
                f.write("\n".join(rows) + "\n")
        said = []
        cli.fixes(s, out=said.append)
        self.assertIn("first", said[0])
        self.assertIn("second", said[1])
        self.assertIn("Ending not known: the watch was cut off", said[0])   # two hours old and no ending was written
        self.assertIn("Still being watched", said[1])                    # approved seconds ago, no ending yet

    def test_the_launcher_says_who_is_at_the_terminal(self):
        proxies = type("P", (), {"found": "", "current": ""})()
        with mock.patch.object(launcher.getpass, "getuser", lambda: "pat"):
            self.assertIn("TS_OPERATOR=pat", launcher.exec_args(proxies))
        with mock.patch.object(launcher.getpass, "getuser", lambda: "odd name;x"):
            self.assertIn("TS_OPERATOR=", launcher.exec_args(proxies))
        with mock.patch.dict(os.environ, {"TS_OPERATOR": "pat"}):
            self.assertEqual(cli.Terminal().who, "pat")
        with mock.patch.dict(os.environ, {"TS_OPERATOR": ""}):
            self.assertEqual(cli.Terminal().who, "someone at a terminal")


class Inline:
    """A thread that runs at once, where it is started: a fix on the other host is done before its answer comes back."""

    def __init__(self, target=None, daemon=None):
        self.target = target

    def start(self):
        self.target()


class Wire:
    """The hub host-01 and the agent host-02 in one process. What the hub asks goes straight to the agent, which
    answers as host-02; everything that crossed is kept in `sent`."""

    def __init__(self, test, world, logs=None, threads=False, **agent_settings):
        self.sent, self.world, self.names = [], world, threading.local()
        self.cut = set()        # requests that get no answer
        self.lose = set()       # requests that are carried out, but whose answer is lost
        logs = logs or tempfile.mkdtemp()
        common = dict(hub_host="host-01=10.0.0.11", agent_hosts=("host-02",), agent_key="k", log_dir=logs, fix_watch_minutes=0)
        self.hub_s = Settings(llm_url="http://x", llm_model="m", kube_dir="/none", **common)
        stack = contextlib.ExitStack()
        test.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(config.socket, "gethostname", lambda: getattr(self.names, "host", "host-01")))
        stack.enter_context(world.on())
        stack.enter_context(mock.patch.object(hosts, "ask", self.ask))
        stack.enter_context(mock.patch.object(hosts, "POLL", 0))
        stack.enter_context(mock.patch.object(hosts.time, "sleep", lambda seconds: None))
        if threads:   # the other host really works in the background, as host-02
            real = threading.Thread

            def thread(target=None, daemon=None):
                def run():
                    self.names.host = "host-02"
                    target()
                return real(target=run, daemon=daemon)
            stack.enter_context(mock.patch.object(hosts.threading, "Thread", thread))
        else:
            stack.enter_context(mock.patch.object(hosts.threading, "Thread", Inline))
        self.names.host = "host-02"
        self.logged = []
        self.agent = hosts.Agent(Settings(**{**common, **agent_settings}), self.logged.append)
        self.names.host = "host-01"
        self.box = tools.Toolbox(self.hub_s, clusters=ONE)

    def ask(self, settings, host, tool, args=None, timeout=90):
        self.sent.append((tool, json.loads(json.dumps(args or {}))))    # as it would cross the wire
        if host != "host-02" or tool in self.cut:
            raise hosts.Unreachable(f"{host} did not answer on port 8001: timed out")
        self.names.host = "host-02"
        try:
            ok, text = self.agent.run(tool, args or {})
        finally:
            self.names.host = "host-01"
        if tool in self.lose:
            self.lose.discard(tool)
            raise hosts.Unreachable(f"{host} did not answer on port 8001: timed out")
        return text

    def fix(self, tool, **args):
        t = self.box.tools[tool]
        return t.fn(**t.check({"host": "host-02", "reason": "r", **args}))


class FixOnAnotherHost(unittest.TestCase):
    """From the hub, a fix of another host's Docker or Swarm: that host looks, builds the command, runs and watches."""

    def carry(self, wire, change, sleep=None, **more):
        self.said, self.logged = [], []
        return remedy.carry_out(wire.hub_s, change, "pat", "because", self.said.append, self.logged.append,
                                sleep=sleep or (lambda seconds: None), **more)

    def test_the_other_host_looks_and_the_hub_shows_what_it_saw(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        change = wire.fix("docker_restart", container="web")
        self.assertEqual(change.title, "On host host-02: Restart container web")
        self.assertEqual((change.lane, change.command, change.kind), ("host-02", "docker restart web", "docker_restart"))
        self.assertIn("exited with exit code 137", change.checked[0])
        self.assertTrue(change.effect and change.undo)
        self.assertEqual(wire.world.ran, [])                             # looking changed nothing
        self.assertEqual(wire.sent, [("_fix_look", {"kind": "docker_restart", "args": {"container": "web"}})])
        self.assertEqual(change.argv, [])                                # the hub holds no command it could run itself
        self.assertTrue(any("The hub asked what this fix would do: Restart container web" in line for line in wire.logged))

    def test_nothing_the_hub_sends_is_a_command(self):
        wire = Wire(self, World([box_of("web", "exited", 1)]))
        self.carry(wire, wire.fix("docker_start", container="web"))
        for tool, args in wire.sent:
            self.assertLessEqual(set(args), {"kind", "args", "before", "who", "reason", "stop", "ref", "job", "after"}, tool)
            self.assertNotIn("docker start", json.dumps(args))
        for kind, args in (("docker_exec", {"container": "web"}), ("k8s_scale", {"cluster": "a"}), ("shell", {"command": "rm -rf /"}),
                           ("docker_restart", {"container": "web; rm -rf /"}), ("docker_restart", {}), ("swarm_scale", {"service": "x", "replicas": "many"})):
            ok, text = wire.agent.run("_fix_start", {"kind": kind, "args": args, "before": {}, "ref": "a" * 16, "who": "pat"})
            self.assertIn("refused", json.loads(text), (kind, args))
        self.assertEqual(wire.world.ran, [["docker", "start", "web"]])   # only the one that was approved

    def test_once_approved_the_other_host_runs_it_and_keeps_its_own_record(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        outcome, detail, told = self.carry(wire, wire.fix("docker_restart", container="web"))
        self.assertEqual(wire.world.ran, [["docker", "restart", "web"]])
        self.assertEqual(outcome, "not watched")                         # these settings watch for 0 minutes
        record = remedy.records(wire.hub_s)[0]                           # the log folder is shared here
        self.assertEqual((record["host"], record["lane"], record["by"], record["via"], record["command"]),
                         ("host-02", "host-02", "pat", "host-01", "docker restart web"))
        self.assertIn("through the hub host-01", remedy.line(record))
        self.assertIn("Done.", self.said)
        self.assertIn("pat approved: On host host-02: Restart container web. host-02 runs it: docker restart web", self.logged)
        self.assertTrue(any("pat approved: Restart container web. Ran: docker restart web" in line for line in wire.logged))
        self.assertFalse(os.listdir(os.path.join(remedy.folder(wire.hub_s), "locks")))

    def test_it_is_watched_there_and_the_hub_hears_each_line(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]), threads=True, fix_watch_minutes=1 / 60)
        with mock.patch.object(remedy, "FIRST_LOOK", 0), mock.patch.object(remedy, "WATCH_EVERY", 0.05), \
                mock.patch.object(hosts.Job, "sleep", lambda self, seconds: time.sleep(min(seconds, 0.05))):
            outcome, detail, told = self.carry(wire, wire.fix("docker_restart", container="web"), sleep=lambda s: time.sleep(0.05))
        self.assertEqual(outcome, "fixed")
        self.assertIn("web is running", detail)
        self.assertIn("held for 1 s", told)
        self.assertTrue(self.said[0].startswith("Done. Watching for 1 s; Ctrl-C stops the watch, not the change."))
        self.assertEqual(len([x for x in self.said if "web is running" in x]), 1)
        self.assertEqual(remedy.records(wire.hub_s)[0]["outcome"], "fixed")
        self.assertIn("Fixed: On host host-02: Restart container web: web is running, not restarted since", self.logged)

    def test_nothing_runs_if_it_changed_after_the_person_saw_it(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        change = wire.fix("docker_restart", container="web")
        wire.world.containers["web"]["State"]["Status"] = "running"      # someone started it meanwhile
        outcome, detail, told = self.carry(wire, change)
        self.assertEqual((outcome, wire.world.ran), ("not run", []))
        self.assertIn("changed after it was proposed (state was exited, now running)", detail)
        self.assertEqual(remedy.records(wire.hub_s), [])

    def test_a_host_with_changes_switched_off_refuses_and_protected_names_hold_there(self):
        wire = Wire(self, World([box_of("web", "exited", 1)]), allow_changes=False)
        with self.assertRaises(tools.Refused) as e:
            wire.fix("docker_start", container="web")
        self.assertIn("changes are switched off on host-02", str(e.exception))
        wire = Wire(self, World([box_of("db", "exited", 1)]), protected_names=("db",))
        with self.assertRaises(tools.Refused) as e:
            wire.fix("docker_start", container="db")
        self.assertIn("db is protected", str(e.exception))
        self.assertEqual(wire.world.ran, [])

    def test_a_refusal_there_reads_the_same_here(self):
        wire = Wire(self, World([box_of("web")]))
        with self.assertRaises(tools.Refused) as e:
            wire.fix("docker_start", container="web")
        self.assertEqual(e.exception.why, "web is already running: there is nothing to start")
        task = box_of("task", labels={"com.docker.swarm.service.name": "shop"})
        with self.assertRaises(tools.Refused) as e:
            Wire(self, World([task])).fix("docker_restart", container="task")
        self.assertIn("restart or scale the Swarm service shop", e.exception.instead)

    def test_an_older_tracer_or_a_silent_host_is_said_plainly(self):
        wire = Wire(self, World([box_of("web", "exited", 1)]))
        with mock.patch.object(wire.agent, "run", lambda tool, args: (False, f"Refused: {tool} is not a tool this agent answers.")):
            with self.assertRaises(tools.Refused) as e:
                wire.fix("docker_start", container="web")
        self.assertIn("older than this one", e.exception.why)
        self.assertEqual(e.exception.instead, "run ./ts on host-02")
        wire.cut.add("_fix_look")
        with self.assertRaises(tools.Refused) as e:
            wire.fix("docker_start", container="web")
        self.assertIn("host-02 could not be asked", e.exception.why)

    def test_stopping_at_the_hub_stops_the_watch_there_and_the_fix_stays(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]), threads=True, fix_watch_minutes=5)
        calls = []

        def sleep(seconds):                                             # the person presses Ctrl-C or Stop at the third wait
            calls.append(seconds)
            time.sleep(0.05)
            if len(calls) == 3:
                raise KeyboardInterrupt
        with mock.patch.object(remedy, "FIRST_LOOK", 0):
            outcome, detail, told = self.carry(wire, wire.fix("docker_restart", container="web"), sleep=sleep)
        self.assertEqual(outcome, "watch stopped")
        self.assertEqual(wire.world.ran, [["docker", "restart", "web"]])
        self.assertIn("_fix_stop", [tool for tool, _ in wire.sent])
        self.assertEqual(remedy.records(wire.hub_s)[0]["outcome"], "watch stopped")   # the other host wrote the ending
        self.assertIn("not confirmed", told)

    def test_a_host_that_goes_quiet_while_it_watches_is_not_confirmed(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        change = wire.fix("docker_restart", container="web")
        wire.cut.add("_fix_follow")
        with mock.patch.object(hosts, "LOST", 0):
            outcome, detail, told = self.carry(wire, change)
        self.assertEqual(outcome, "watch stopped")
        self.assertIn("host-02 stopped answering while it watched", detail)
        self.assertEqual(wire.world.ran, [["docker", "restart", "web"]])  # it did run: the hub must not say otherwise
        self.assertNotIn("Not run", told)

    def test_a_lost_answer_is_never_reported_as_not_run(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        change = wire.fix("docker_restart", container="web")
        wire.lose.add("_fix_start")                                      # it started there, but the hub never heard
        outcome, detail, told = self.carry(wire, change)
        self.assertEqual((outcome, wire.world.ran), ("not watched", [["docker", "restart", "web"]]))
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        change = wire.fix("docker_restart", container="web")
        wire.cut.add("_fix_start")                                       # it never arrived: the other host knows no such fix
        outcome, detail, told = self.carry(wire, change)
        self.assertEqual((outcome, wire.world.ran), ("not run", []))

    def test_asking_twice_runs_it_once(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        change = wire.fix("docker_restart", container="web")
        asked = {"kind": "docker_restart", "args": {"container": "web"}, "before": change.before, "who": "pat", "ref": "b" * 16}
        first = json.loads(wire.ask(wire.hub_s, "host-02", "_fix_start", asked))
        wire.world.containers["web"]["State"]["Status"] = "exited"
        second = json.loads(wire.ask(wire.hub_s, "host-02", "_fix_start", asked))
        self.assertEqual((first["job"], second["job"]), ("b" * 16, "b" * 16))
        self.assertEqual(len(wire.world.ran), 1)

    def test_putting_it_back_is_built_there_from_its_own_record(self):
        wire = Wire(self, World([box_of("web", "exited", 1)]))
        self.carry(wire, wire.fix("docker_start", container="web"))
        record = remedy.to_undo(wire.hub_s)                              # the hub's /undo finds what it made on host-02
        self.assertEqual((record["host"], record["via"]), ("host-02", "host-01"))
        wire.sent.clear()
        back = wire.box.undo_for(record)
        self.assertEqual((back.title, back.command), ("On host host-02: Stop container web", "docker stop web"))
        self.assertEqual(wire.sent, [("_fix_look", {"kind": "undo", "args": {"fix": record["id"]}})])
        outcome, _, _ = self.carry(wire, back, puts_back=record["id"])
        self.assertEqual(wire.world.ran, [["docker", "start", "web"], ["docker", "stop", "web"]])
        first, undo = sorted(remedy.records(wire.hub_s), key=lambda r: bool(r.get("puts_back")))
        self.assertTrue(first["undone"])
        self.assertEqual((undo["puts_back"], undo["host"]), (first["id"], "host-02"))
        with self.assertRaises(tools.Refused) as e:                      # once is all
            wire.box.undo_for(first)
        self.assertIn("already been put back", e.exception.why)
        with self.assertRaises(tools.Refused):
            wire.box._fix_there("host-02", "undo", {"fix": "no-such-fix"})

    def test_a_swarm_service_on_the_other_host(self):
        wire = Wire(self, World(services={"shop": {"replicas": 2}}))
        change = wire.fix("swarm_scale", service="shop", replicas=4)
        self.assertEqual((change.title, change.command), ("On host host-02: Scale Swarm service shop from 2 to 4",
                                                          "docker service scale --detach shop=4"))
        self.carry(wire, change)
        self.assertEqual(wire.world.services["shop"]["replicas"], 4)
        back = wire.box.undo_for(remedy.to_undo(wire.hub_s))
        self.assertEqual(back.title, "On host host-02: Scale Swarm service shop from 4 to 2")

    def test_a_chat_on_the_hub_fixes_the_other_host_only_after_approval(self):
        for answer, ran in ((False, []), (True, [["docker", "restart", "web"]])):
            wire, ui = Wire(self, World([box_of("web", "exited", 137)])), UI(answer)
            it = iter([call("docker_restart", container="web", host="host-02", reason="it exited"),
                       {"role": "assistant", "content": "finished"}])
            sess = engine.Session(wire.hub_s, ui, toolbox=wire.box)
            with mock.patch.object(llm, "chat", lambda *a, **k: (next(it), "stop")):
                sess.ask("q")
            self.assertEqual(wire.world.ran, ran)
            self.assertEqual(ui.asked, ["docker restart web"])
            self.assertEqual(ui.changes[0].title, "On host host-02: Restart container web")

    def test_rebuilding_a_prepared_fix_goes_to_the_same_host_and_checks_everything_again(self):
        wire = Wire(self, World([box_of("web", "exited", 137)]))
        change = wire.fix("docker_restart", container="web")
        self.assertEqual(change.args, {"container": "web", "host": "host-02"})
        again = wire.box.rebuild(change.kind, change.args)
        self.assertEqual((again.title, again.lane), (change.title, "host-02"))
        for kind, args in (("docker_restart", {"container": "web", "host": "host-99"}), ("k8s_scale", {"host": "host-02"}),
                           ("docker_run", {"container": "web"}), ("docker_restart", {"container": "a b"}), ("k8s_restart", {"cluster": "a", "kind": "secrets", "resource": "x", "namespace": "y"})):
            with self.assertRaises(tools.BadInput, msg=(kind, args)):
                wire.box.rebuild(kind, args)
        patch, s = on("host-01", allow_changes=False)
        with patch, self.assertRaises(tools.BadInput) as e:
            tools.Toolbox(s, clusters={}).rebuild("docker_restart", {"container": "web"})
        self.assertIn("switched off", str(e.exception))


def account(password=b"right password"):
    salt = "00" * 16
    return "pbkdf2.1000." + salt + "." + hashlib.pbkdf2_hmac("sha256", password, bytes.fromhex(salt), 1000).hex()


class FixOnThePage(unittest.TestCase):
    """On the page the model can only prepare a fix. It runs when an approver looks at it again and sends back the
    word that look showed."""

    def site(self, **more):
        kw = dict(llm_url="http://x", llm_model="m", kube_dir="/none", log_dir=tempfile.mkdtemp(), fix_watch_minutes=0,
                  web_users=f"pat:{account()},sam:{account()}", web_approvers=("pat",), hub_host=config.here())
        self.s = Settings(**{**kw, **more})
        self.logged = []
        with mock.patch.object(web.AutoTrace, "_work", lambda self: None):
            return web.Site(self.s, self.logged.append)

    def trace(self, site, world, user="pat", calls=None, after="It held."):
        """`user` asks on the page and the model answers with `calls`; the world and the model stay in place for
        what follows. Returns the chat, idle."""
        calls = calls or [call("docker_restart", container="web", reason="it exited")]
        replies = iter([*calls, {"role": "assistant", "content": "Cause: it exited.\nFix: prepared."},
                        {"role": "assistant", "content": after}, {"role": "assistant", "content": after}])
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(llm, "chat", lambda *a, **k: (next(replies), "stop")).start()
        self.addCleanup(world.on().close)
        chat = site.chat(user)
        chat.ask("web is down, fix it", "")
        return chat

    def settle(self, chat):
        with chat.cond:
            end = time.time() + 20
            while chat.busy and time.time() < end:
                chat.cond.wait(0.5)
        self.assertFalse(chat.busy)

    def of(self, chat, kind):
        return [e for e in chat.events if e["t"] == kind]

    def test_what_the_model_asks_for_is_only_prepared_and_nothing_changes(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        chat = self.trace(site, world)
        self.assertEqual(world.ran, [])
        fix = self.of(chat, "fix")[0]
        self.assertEqual((fix["n"], fix["title"], fix["command"], fix["why"]), (1, "Restart container web", "docker restart web", "it exited"))
        self.assertIn("exited with exit code 137", fix["checked"][0])
        self.assertTrue(fix["effect"] and fix["undo"])
        told = [m["content"] for m in chat.session.messages if m["role"] == "tool"][0]
        self.assertIn("Prepared, not run", told)
        self.assertEqual(remedy.records(self.s), [])
        self.assertTrue(any("Fix prepared, nothing run: Restart container web" in line for line in self.logged))
        self.assertNotIn("word", fix)                                    # the word belongs to a look by an approver, not to the card

    def test_it_runs_only_when_the_approver_sends_back_the_word_shown(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        chat = self.trace(site, world)
        shown = site.review("pat", chat, {"n": 1})
        self.assertIn(shown["word"], remedy.WORDS)
        self.assertEqual((shown["title"], shown["command"], shown["back"]), ("Restart container web", "docker restart web", False))
        self.assertEqual(world.ran, [])                                  # looking again changed nothing
        for wrong in ("yes", ""):
            with self.assertRaises(tools.BadInput) as e:
                chat.decide("pat", shown["token"], wrong)
            self.assertIn("not the word shown", str(e.exception))
        self.assertEqual(world.ran, [])
        chat.decide("pat", shown["token"], f" {shown['word'].upper()} ")
        self.settle(chat)
        self.assertEqual(world.ran, [["docker", "restart", "web"]])
        record = remedy.records(self.s)[0]
        self.assertEqual((record["by"], record["title"], record["reason"]), ("pat (page)", "Restart container web", "it exited"))
        run, end = self.of(chat, "fixrun")[0], self.of(chat, "fixend")[0]
        self.assertEqual((run["n"], run["by"], run["d"], run["back"]), (1, "pat", "Restart container web", False))
        self.assertEqual((end["outcome"], end["label"]), ("not watched", "Done, not watched"))
        self.assertEqual(chat.who, "pat")
        said = [m["content"] for m in chat.session.messages if m["role"] == "user"][-1]
        self.assertIn("The operator approved the fix you prepared: Restart container web", said)
        self.assertEqual(chat.session.messages[-1]["content"], "It held.")   # the model says what the result means
        self.assertTrue(any("pat (page) approved: Restart container web. Ran: docker restart web" in line for line in self.logged))
        self.assertTrue(any("pat typed a wrong word" in line for line in self.logged))

    def test_only_an_account_named_as_approver_may_open_or_run_a_fix(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        chat = self.trace(site, world)
        with self.assertRaises(tools.BadInput) as e:
            site.review("sam", chat, {"n": 1})
        self.assertIn("may look, but not approve", str(e.exception))
        shown = site.review("pat", chat, {"n": 1})
        with self.assertRaises(tools.BadInput):                          # the word is for the person who opened it
            chat.decide("sam", shown["token"], shown["word"])
        self.assertEqual(world.ran, [])
        self.assertIn("fix-run", inspect.getsource(web))
        self.assertIn("if user not in site.approvers:", inspect.getsource(web))   # checked again where it is run

    def test_someone_who_is_not_an_approver_gets_no_fix_tools_at_all(self):
        site = self.site()
        self.assertEqual(site.approvers, {"pat"})
        self.assertIn("docker_restart", site.chat("pat").session.box.tools)
        self.assertNotIn("docker_restart", site.chat("sam").session.box.tools)

    def test_the_page_looks_only_unless_approvers_are_named(self):
        for more in ({"web_approvers": ()}, {"web_approvers": ("ghost",)}, {"allow_changes": False}):
            site = self.site(**more)
            self.assertEqual(site.approvers, set(), more)
            self.assertNotIn("docker_restart", site.chat("pat").session.box.tools)
            self.assertFalse(autotrace.prepares(self.s) and site.approvers)
        with mock.patch.dict(os.environ, {"WEB_APPROVERS": " pat , sam "}):
            self.assertEqual(config.load().web_approvers, ("pat", "sam"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WEB_APPROVERS", None)
            self.assertEqual(config.load().web_approvers, ())            # the default: nobody

    def test_a_word_is_for_one_look_and_does_not_last(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        chat = self.trace(site, world)
        first = site.review("pat", chat, {"n": 1})
        second = site.review("pat", chat, {"n": 1})                      # opened again: the first look is over
        with self.assertRaises(tools.BadInput) as e:
            chat.decide("pat", first["token"], first["word"])
        self.assertIn("has ended", str(e.exception))
        third = site.review("pat", chat, {"n": 1})
        for _ in range(autotrace.WRONG):
            with self.assertRaises(tools.BadInput):
                chat.decide("pat", third["token"], "yes")
        with self.assertRaises(tools.BadInput) as e:                     # three wrong words closed it
            chat.decide("pat", third["token"], third["word"])
        self.assertIn("has ended", str(e.exception))
        late = site.review("pat", chat, {"n": 1})
        with mock.patch.object(autotrace.time, "time", lambda now=time.time(): now + autotrace.REVIEW + 1):
            with self.assertRaises(tools.BadInput):
                chat.decide("pat", late["token"], late["word"])
        self.assertEqual(world.ran, [])
        self.assertGreater(len({site.review("pat", chat, {"n": 1})["word"] for _ in range(40)}), 5)   # a new word each look

    def test_opening_a_fix_looks_at_the_thing_as_it_is_now(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        chat = self.trace(site, world, calls=[call("docker_start", container="web", reason="r")])
        world.containers["web"]["State"]["Status"] = "running"           # someone started it since the model looked
        with self.assertRaises(tools.BadInput) as e:
            site.review("pat", chat, {"n": 1})
        self.assertIn("It is not offered now: web is already running", str(e.exception))
        with self.assertRaises(tools.BadInput):
            site.review("pat", chat, {"n": 7})                           # no such fix in this trace

    def test_nothing_runs_if_it_changes_between_the_look_and_the_word(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        chat = self.trace(site, world)
        shown = site.review("pat", chat, {"n": 1})
        world.containers["web"]["State"]["Status"] = "running"
        chat.decide("pat", shown["token"], shown["word"])
        self.settle(chat)
        self.assertEqual(world.ran, [])
        end = self.of(chat, "fixend")[0]
        self.assertEqual(end["outcome"], "not run")
        self.assertIn("changed after it was proposed", end["d"])

    def test_a_fix_is_approved_once_and_a_failed_one_is_not_offered_again(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        again = call("docker_restart", container="web", reason="once more")
        chat = self.trace(site, world, calls=[call("docker_restart", container="web", reason="it exited"), again])
        self.assertEqual(len(self.of(chat, "fix")), 1)                   # asked twice by the model, shown once
        world.fail.add("restart")
        shown = site.review("pat", chat, {"n": 1})
        chat.decide("pat", shown["token"], shown["word"])
        self.settle(chat)
        self.assertEqual(self.of(chat, "fixend")[0]["outcome"], "failed to run")
        with self.assertRaises(tools.BadInput) as e:
            site.review("pat", chat, {"n": 1})
        self.assertIn("already approved here", str(e.exception))
        chat.approve("Restart container web", "r", "docker restart web", chat.session.box.docker_restart("web"))   # prepared anew
        with self.assertRaises(tools.BadInput) as e:
            site.review("pat", chat, {"n": 2})
        self.assertIn("already run in this trace and it ended: failed to run", str(e.exception))

    def test_a_fix_that_is_refused_is_shown_with_the_reason(self):
        site, world = self.site(), World([box_of("web")])
        chat = self.trace(site, world, calls=[call("docker_start", container="web", reason="r")])
        no = self.of(chat, "refused")[0]
        self.assertEqual((no["d"], no["why"]), ("Start container web", "web is already running: there is nothing to start"))
        self.assertEqual(self.of(chat, "fix"), [])

    def test_stop_ends_the_watch_and_the_fix_stays_done(self):
        site, world = self.site(fix_watch_minutes=5), World([box_of("web", "exited", 137)])
        chat = self.trace(site, world, after="Not confirmed yet.")
        shown = site.review("pat", chat, {"n": 1})
        with mock.patch.object(remedy, "FIRST_LOOK", 0):
            chat.decide("pat", shown["token"], shown["word"])
            end = time.time() + 20
            while time.time() < end and not any("web is running" in e["d"] for e in self.of(chat, "watch")):
                time.sleep(0.02)
            self.assertEqual(self.of(chat, "watch")[0]["d"], "Done. Watching for 5 min; Stop ends the watch, not the fix.")
            self.assertTrue(chat.busy)
            chat.stop()
            self.settle(chat)
        self.assertEqual(self.of(chat, "fixend")[0]["outcome"], "watch stopped")
        self.assertEqual(world.ran, [["docker", "restart", "web"]])
        self.assertEqual(remedy.records(self.s)[0]["outcome"], "watch stopped")
        self.assertEqual(chat.session.messages[-1]["content"], "Not confirmed yet.")   # that Stop was for the watch only
        self.assertFalse(chat.stopped)

    def test_the_list_of_fixes_and_putting_one_back(self):
        site, world = self.site(), World([box_of("web", "exited", 1)])
        chat = self.trace(site, world, calls=[call("docker_start", container="web", reason="r")])
        shown = site.review("pat", chat, {"n": 1})
        chat.decide("pat", shown["token"], shown["word"])
        self.settle(chat)
        row = site.fixes("pat")["fixes"][0]
        self.assertEqual((row["title"], row["by"], row["ending"], row["can_undo"]), ("Start container web", "pat (page)", "Done, not watched", True))
        self.assertFalse(site.fixes("sam")["fixes"][0]["can_undo"])      # everyone may read the list; only an approver may undo
        self.assertFalse(site.fixes("sam")["approver"])
        with self.assertRaises(tools.BadInput):
            site.review("sam", chat, {"undo": row["id"]})
        back = site.review("pat", chat, {"undo": row["id"]})
        self.assertEqual((back["title"], back["back"], back["why"]), ("Stop container web", True, "puts back what was changed by: Start container web"))
        chat.decide("pat", back["token"], back["word"])
        self.settle(chat)
        self.assertEqual(world.ran, [["docker", "start", "web"], ["docker", "stop", "web"]])
        self.assertEqual(self.of(chat, "fixrun")[-1]["back"], True)
        self.assertEqual(self.of(chat, "saved")[-1]["d"], "Put back: Start container web.")
        rows = site.fixes("pat")["fixes"]
        self.assertEqual([r["can_undo"] for r in rows], [False, False])  # put back once; the putting back is not undone
        self.assertTrue(rows[1]["undone"] and rows[0]["puts_back"])
        with self.assertRaises(tools.BadInput) as e:
            site.review("pat", chat, {"undo": row["id"]})
        self.assertIn("can't be put back", str(e.exception))

    def test_only_the_latest_fix_on_a_thing_can_be_put_back(self):
        def record(n, name, outcome="fixed", undo="docker stop x", **more):
            return {"id": str(n), "time": n, "lane": "h", "name": name, "outcome": outcome, "undo": undo, **more}
        found = [record(1, "web"), record(2, "web"), record(3, "db", undo=""), record(4, "api", outcome="not run"),
                 record(5, "cache", outcome=""), record(6, "old"), record(7, "old", outcome="failed to run"),
                 record(8, "gone", undone=9), record(9, "back", puts_back="8")]
        self.assertEqual(remedy.can_undo(found), {"2", "6"})

    def test_an_ending_written_by_another_host_still_finds_its_fix(self):
        s = Settings(log_dir=tempfile.mkdtemp())
        with mock.patch.object(config.socket, "gethostname", lambda: "zeta"):
            remedy.note(s, "f1", "approved", title="Scale", by="pat", lane="c", name="web", undo="x")
            remedy.note(s, "f1", "ended", outcome="fixed", detail="ok")
        with mock.patch.object(config.socket, "gethostname", lambda: "alpha"):   # its file is read first
            remedy.note(s, "f1", "undone", by="sam")
        self.assertEqual((remedy.records(s)[0]["undone_by"], remedy.records(s)[0]["outcome"]), ("sam", "fixed"))

    def test_an_auto_trace_may_prepare_a_fix_and_never_runs_it(self):
        site, world = self.site(), World([box_of("web", "exited", 137)])
        auto = site.health.auto
        self.assertTrue(auto.prepare)
        self.assertIn("only prepares the fix", auto.question({"since": 0, "lane": "h", "text": "docker: web: Exited (137)"}))
        replies = iter([call("docker_restart", container="web", reason="it exited"),
                        {"role": "assistant", "content": "Cause: it was killed.\nFix: restart prepared."}])
        marks = {}
        with mock.patch.object(llm, "chat", lambda *a, **k: (next(replies), "stop")), world.on(), \
                mock.patch.object(site.health, "mark", lambda k, trace: marks.update({k: trace})):
            auto.run("k1", {"text": "docker: web: Exited (137)", "lane": site.health.box.here, "since": int(time.time())})
            self.assertEqual(world.ran, [])
            self.assertEqual(marks["k1"]["prepared"], "Restart container web")
            self.assertEqual(autotrace.listing(self.s)[0]["prepared"], "Restart container web")
            chat = site.chat("pat", marks["k1"]["id"])                   # the approver opens the trace
            shown = site.review("pat", chat, {"n": 1})
            self.assertEqual(world.ran, [])
            more = iter([{"role": "assistant", "content": "It held."}])
            with mock.patch.object(llm, "chat", lambda *a, **k: (next(more), "stop")):
                chat.decide("pat", shown["token"], shown["word"])
                self.settle(chat)
            self.assertEqual(world.ran, [["docker", "restart", "web"]])
            self.assertEqual(remedy.records(self.s)[0]["by"], "pat (page)")
            saved = autotrace.load(self.s, chat.id)                      # the trace file keeps the fix and how it went
            self.assertEqual([e["t"] for e in saved["events"] if e["t"].startswith("fix")], ["fix", "fixrun", "fixend"])
            again = autotrace.restore(autotrace.fit(self.s, True), saved, lambda line: None)   # after a restart
            with self.assertRaises(tools.BadInput) as e:
                again.review("pat", n=1)
            self.assertIn("already approved here", str(e.exception))
        site = self.site(web_approvers=())
        self.assertFalse(site.health.auto.prepare)
        self.assertNotIn("prepares", site.health.auto.question({"since": 0, "lane": "h", "text": "x"}))

    def test_the_map_lists_all_containers_of_a_host(self):
        page = webpage.INDEX
        for part in ('id="host-pane"', 'id="hp-name"', 'id="hp-count"', 'id="hp-sub"', 'id="hp-find"', 'id="hp-list"', 'id="hp-close"',
                     "select a square, a host's name or a namespace"):
            self.assertIn(part, page)
        for part in ('var PANES = ["problems", "host", "container", "space", "pod"];', "function openHost(name)", "function drawHost()",
                     'el("button", "name hostname", host.name)', "containers running \\u00b7 list them", "if (hostOpen) drawHost();",
                     '"/back-to-" + from', "if (key === hostDrawn) return;", "those that need a look come first"):
            self.assertIn(part, webpage.JS)
        self.assertNotIn("/api/host", webpage.JS)                        # no new request: the Map already holds every container
        with mock.patch.object(tools, "run", lambda *a, **k: reply(True, "")):
            found = watch.local_map(tools.Toolbox(Settings(kube_dir="/none"), clusters={}))
        self.assertEqual(found["containers"], [])
        self.assertIn(".mrow .hostname", webpage.CSS)

    def test_the_map_is_two_lanes_and_a_cluster_shows_once(self):
        page, css, js = webpage.INDEX, webpage.CSS, webpage.JS
        for part in ('<div class="pane-main lanes">', '<div class="lane" role="group" aria-label="Hosts">', 'id="host-sum"',
                     '<div id="cluster-block" class="lane kube" role="group" aria-label="Kubernetes" hidden>', 'id="kube-sum"'):
            self.assertIn(part, page)
        self.assertLess(page.index('id="hostcards"'), page.index('id="clusters"'))   # hosts on the left, Kubernetes on the right
        for part in (".pane-main.lanes{flex-direction:row;flex-wrap:wrap", ".lane.kube .lane-head{background:var(--kube-ground)",
                     ".lane-head b{", ".kind.k{background:var(--kube-tag);color:var(--kube-text)}", "--host-text:#9cc0ff", "--kube-text:#cdb8ff",
                     ".mrow.hot{background:var(--hot-ground)}", ".tree{", ".grp.sub{", "position:sticky"):
            self.assertIn(part, css)
        for part in ("function clusterCard(v, inside)", "function insideOf(v)", "function groupRow(c, what, sub)", "function namespaceBlock(ns, sub)",
                     'ns.parent === sup.name', '"other clusters"', '"no login to look inside it"', "function whys(box, list, lead, cls)",
                     'el("span", "kind k", "cluster")', 'el("span", "kind", "host")', '" more in open problems"',
                     # two clusters of one name: the login is not guessed onto either
                     "if (by.vks.filter(function (x) { return tail(x) === t; }).length !== 1) return null;",
                     # the totals once, in the head line; a lane says only what needs a look in it
                     '$("host-sum").textContent = look(hostTrouble);', '$("kube-sum").textContent = look(kubeTrouble);'):
            self.assertIn(part, js)
        for gone in ("cardlinks", "goCard", '"Inside:"', '"VKS clusters:"', "each with its own card"):
            self.assertNotIn(gone, js + css)                             # the cards that pointed at each other are one card now
        self.assertIn('"parent": c.get("parent", "")', inspect.getsource(autotrace.Health.state))

    def test_every_page_is_a_panel_as_trace_is(self):
        """Map, What changed and the Library are each one panel that fills the window: a head line, the lines,
        and a status line. The Wall and Sign in are the same panel."""
        page, css, js = webpage.INDEX, webpage.CSS, webpage.JS
        for view in ("map", "changes", "library"):
            start = page.index(f'<section id="view-{view}" class="view full"')
            block = page[start:page.index("</section>", start)]
            for part in ('<div class="term">', '<div class="term-head">', 'class="term-status" role="status"', "st-state"):
                self.assertIn(part, block, view)
            self.assertNotIn("<h1", block, view)                         # no page title: the head line says where you are
            self.assertNotIn('class="card', block, view)                 # and no stack of cards
        wall = page[page.index('<section id="view-wall"'):page.index('<!-- ===== Library')]
        login = page[page.index('<main id="login"'):page.index('<div id="app"')]
        for block in (wall, login):
            self.assertIn("term-head", block)
            self.assertIn("term-status", block)
        for part in ('id="map-sum"', 'id="map-state"', 'id="map-checked"', 'id="map-when"', 'id="changes-span"', 'id="picked-state"',
                     'id="picked-count"', 'id="doc-state"', 'data-hours="168">/7d', 'data-kind="reports">/reports', 'for="login-user">name&gt;'):
            self.assertIn(part, page)
        for part in (".view.full{height:calc(100vh - var(--bar,61px))", ".term-split{", ".pane-side{", ".mrow{", ".prob{", ".cl{", ".li{", ".wrow{",
                     'body[data-view="map"] #status-pill,body[data-view="map"] #top-checked{display:none}', "@media (max-width:900px){.term-split{flex-direction:column"):
            self.assertIn(part, css)
        for part in ("document.body.dataset.view = name;", "function drawDoc(text)", "function wallRow(kind, name, state, cls)", '"/watch-it"', '"/open-the-fix"',
                     '"/trace-this"', '"[x]"', '$("map-sum").textContent', 'state.querySelector("b").textContent = "all clear"'):
            self.assertIn(part, js)
        for gone in ('class="two"', 'class="side-left"', "wallCard(", "bigNumber(", 'el("button", "item', '<h1 class="title">'):
            self.assertNotIn(gone, page + js)
        ids = __import__("re").findall(r'id="([^"]+)"', page)
        self.assertEqual(len(ids), len(set(ids)))                        # no id twice
        asked = set(__import__("re").findall(r'\$\("([a-zA-Z0-9-]+)"\)', js))
        self.assertEqual(sorted(asked - set(ids)), [])                   # the script asks for nothing the page lacks

    def test_the_page_has_the_card_the_word_dialog_and_the_list(self):
        page = webpage.INDEX
        for part in ('id="fixes" class="cmd"', 'id="dialog-body"', 'id="only-note"'):
            self.assertIn(part, page)
        text = "\n".join(v for v in vars(webpage).values() if isinstance(v, str))
        for part in ("== Fix prepared ==", "== Fix not offered ==", "function reviewFix(what)", "/fix-review", "/fix-run",
                     "Review and run", 'run.disabled = input.value.trim().toLowerCase() !== f.word', "watching the fix",
                     "Stop watching", "/api/fixes", "Fix prepared, not run", ".word{", "user-select:none"):
            self.assertIn(part, text)
        for gone in ("confirm(", "alert(", "prompt("):
            self.assertNotIn(gone, webpage.JS)
        self.assertNotIn("this page looks only</span>\n        <span class=\"grow\"></span>\n        <button type=\"button\" id=\"new\"", page)


COMPOSE = """services:
  web:
    image: shop/web:2.4.0
    environment:
      DB_TIMEOUT: "5"
    mem_limit: 512m
"""


class FileEdits(unittest.TestCase):
    """An edit of a file is a fix like the others: looked at first, shown whole as a diff, written only once
    approved, as the file's owner, with a copy saved so it can be put back."""

    def setUp(self):
        self.root = tempfile.mkdtemp()                                   # stands for the host's /
        os.makedirs(os.path.join(self.root, "apps", "web"))
        self.s = Settings(host_root=self.root, edit_root=self.root, edit_dirs=("/apps",), file_roots=("/apps",),
                          log_dir=tempfile.mkdtemp(), fix_watch_minutes=0, kube_dir="/none")
        self.world = World()
        self.addCleanup(self.world.on().close)
        self.said, self.logged = [], []

    def put(self, name, text, folder="apps/web"):
        path = os.path.join(self.root, folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return "/" + folder + "/" + name

    def text(self, path):
        with open(self.root + path) as f:
            return f.read()

    def box(self, **more):
        return tools.Toolbox(replace(self.s, **more), clusters={})

    def carry(self, change, s=None, **more):
        return remedy.carry_out(s or self.s, change, "pat", "the limit is too low", self.said.append, self.logged.append, **more)

    def refusal(self, fn):
        with self.assertRaises(tools.Refused) as e:
            fn()
        return e.exception

    def test_an_edit_is_shown_whole_as_a_diff_and_nothing_is_written(self):
        path = self.put("compose.yaml", COMPOSE)
        change = self.box().edit_file(path, "    mem_limit: 512m\n", "    mem_limit: 1g\n")
        self.assertEqual(change.title, "Edit /apps/web/compose.yaml: 1 line out, 1 line in")
        self.assertIn("-    mem_limit: 512m", change.diff)
        self.assertIn("+    mem_limit: 1g", change.diff)
        self.assertTrue(change.diff[0].startswith("--- /apps/web/compose.yaml"))
        self.assertIn("the lines to replace are in it exactly once", change.checked[0])
        self.assertIn("YAML can't be fully checked here", change.checked[1])
        self.assertIn("changes this file only. Nothing is restarted", change.effect)
        self.assertEqual((change.argv, change.kind, change.name, change.undo), ([], "edit_file", path, "the copy saved first is put back"))
        self.assertTrue(change.command.startswith("no command: Tracer writes the file itself, as "))
        self.assertEqual(self.text(path), COMPOSE)                       # looking wrote nothing
        self.assertFalse(os.path.exists(os.path.join(self.s.log_dir, "fixes")))
        self.assertEqual(remedy.described(change)["diff"], change.diff)   # the page and another host get the same lines

    def test_once_approved_it_is_written_in_place_with_a_copy_saved_first(self):
        path = self.put("compose.yaml", COMPOSE)
        real = self.root + path
        os.chmod(real, 0o640)
        before = os.stat(real)
        change = self.box().edit_file(path, "    mem_limit: 512m\n", "    mem_limit: 1g\n")
        outcome, detail, told = self.carry(change)
        self.assertEqual((outcome, detail), ("not watched", "the file is written and nothing was restarted"))
        self.assertEqual(self.text(path), COMPOSE.replace("512m", "1g"))
        after = os.stat(real)
        self.assertEqual((after.st_ino, after.st_uid, stat_mode(after)), (before.st_ino, before.st_uid, 0o640))   # the same file, not a new one
        record = remedy.records(self.s)[0]
        copy = os.path.join(self.s.log_dir, "fixes", "backups", record["args"]["copy"])
        with open(copy) as f:
            self.assertEqual(f.read(), COMPOSE)                          # as it was
        self.assertEqual(stat_mode(os.stat(copy)), 0o600)
        self.assertEqual((record["kind"], record["by"], record["outcome"], record["name"]), ("edit_file", "pat", "not watched", path))
        self.assertIn("+    mem_limit: 1g", record["diff"])              # the record keeps the edit, to carry it elsewhere
        self.assertTrue(self.said[0].startswith("Done. Wrote /apps/web/compose.yaml as "))
        self.assertIn("is saved in logs/fixes/backups/" + record["args"]["copy"], self.said[0])
        self.assertIn("pat approved: Edit /apps/web/compose.yaml: 1 line out, 1 line in. Tracer writes the file itself.", self.logged)
        self.assertIn("offer that as a separate fix: a restart, or compose_up for a compose file", told)

    def test_it_is_put_back_from_the_saved_copy_unless_it_changed_again(self):
        path = self.put("compose.yaml", COMPOSE)
        box = self.box()
        self.carry(box.edit_file(path, "512m", "1g"))
        record = remedy.to_undo(self.s)
        back = box.undo_for(record)
        self.assertEqual((back.title, back.kind), ("Put /apps/web/compose.yaml back as it was before the edit", "restore_file"))
        self.assertIn("-    mem_limit: 1g", back.diff)
        self.assertIn("+    mem_limit: 512m", back.diff)
        self.assertEqual(self.text(path), COMPOSE.replace("512m", "1g"))  # not yet
        outcome, detail, _ = self.carry(back, puts_back=record["id"])
        self.assertEqual((outcome, self.text(path)), ("not watched", COMPOSE))
        self.assertTrue(remedy.records(self.s)[1]["undone"])
        self.assertIsNone(remedy.to_undo(self.s))                        # the putting back is not itself put back
        self.carry(box.edit_file(path, "512m", "2g"))
        with open(self.root + path, "a") as f:
            f.write("# someone else's change\n")
        no = self.refusal(lambda: box.undo_for(remedy.to_undo(self.s)))
        self.assertIn("was changed again after that edit", no.why)
        self.assertIn("compare it by hand with logs/fixes/backups/", no.instead)
        with open(os.path.join(self.s.log_dir, "outside.txt"), "w") as f:
            f.write("not a copy Tracer saved\n")
        with open(self.root + path, "rb") as f:
            as_it_is = tools.Toolbox._sha(f.read())
        with self.assertRaises(tools.BadInput) as e:                     # only a copy Tracer saved, never another file
            box.restore_file(path, "../../outside.txt", as_it_is)
        self.assertIn("That is not a saved copy", str(e.exception))

    def test_where_it_will_not_write(self):
        box = self.box()
        ok = self.put("compose.yaml", COMPOSE)
        for path, why in ((self.put("x.yaml", "a: 1\n", "srv/other"), "is not in a folder Tracer may edit"),
                          (self.put(".env", "KEY=1\n"), "is a secret file"), (self.put("tls.key", "k\n"), "is a secret file"),
                          (self.put("config", "[core]\n", "apps/web/.git"), "is inside .git"),
                          (self.put("package.json", "{}\n", "apps/web/node_modules/x"), "is inside node_modules"),
                          ("/apps/web/nothing.yaml", "there is no file"), ("/apps/web", "is not an ordinary file"),
                          ("/apps/../etc/passwd", "is not in a folder Tracer may edit")):
            self.assertIn(why, self.refusal(lambda: box.edit_file(path, "a", "b")).why, path)
        self.put("engine.py", "x = 1\n", "apps/tracer/src/troubleshooter")
        mine = self.put("compose.yaml", COMPOSE, "apps/tracer")
        self.assertIn("belongs to Tracer itself", self.refusal(lambda: box.edit_file(mine, "512m", "1g")).why)
        os.symlink(os.path.join(self.root, "srv/other/x.yaml"), os.path.join(self.root, "apps/web/link.yaml"))
        self.assertIn("is not in a folder Tracer may edit", self.refusal(lambda: box.edit_file("/apps/web/link.yaml", "a: 1", "a: 2")).why)
        self.put("big.yaml", "a: 1\n" * 300_000)
        self.assertIn("more than the 1000 kB", self.refusal(lambda: box.edit_file("/apps/web/big.yaml", "a", "b")).why)
        self.assertIn("edit-dirs is empty", self.refusal(lambda: self.box(edit_dirs=()).edit_file(ok, "512m", "1g")).why)
        real = os.lstat
        root_owned = lambda p: os.stat_result((real(p).st_mode, real(p).st_ino, real(p).st_dev, 1, 0, 0, real(p).st_size, 0, 0, 0))
        with mock.patch.object(tools.os, "lstat", root_owned):
            self.assertIn("is owned by root", self.refusal(lambda: box.edit_file(ok, "512m", "1g")).why)
        no = self.refusal(lambda: self.box(edit_root=tempfile.mkdtemp()).edit_file(ok, "512m", "1g"))
        self.assertIn("is not mounted read-write in Tracer's container", no.why)
        self.assertIn('add "- /apps:', no.instead)                       # the line to add to compose
        with mock.patch.object(tools.Toolbox, "_may_write_as", staticmethod(lambda uid: False)):
            no = self.refusal(lambda: box.edit_file(ok, "512m", "1g"))
        self.assertIn("may not write as the file's owner", no.why)
        self.assertIn("add SETUID and SETGID to cap_add", no.instead)
        self.assertEqual(self.text(ok), COMPOSE)

    def test_programs_are_edited_only_when_that_is_switched_on(self):
        script = self.put("app.py", "TIMEOUT = 5\nprint(TIMEOUT)\n")
        no = self.refusal(lambda: self.box().edit_file(script, "TIMEOUT = 5", "TIMEOUT = 30"))
        self.assertIn("is a program or a script, and editing those is switched off", no.why)
        self.assertIn("as a diff for the operator to apply", no.instead)
        change = self.box(edit_code=True).edit_file(script, "TIMEOUT = 5", "TIMEOUT = 30")
        self.assertIn("it still reads as Python after the edit", change.checked[1])
        for name in ("run.sh", "Dockerfile", "main.go", "notes"):
            self.assertIn("switched off", self.refusal(lambda: self.box().edit_file(self.put(name, "a\n"), "a", "b")).why, name)
        for name in ("app.conf", "web.json", "x.toml", "x.ini", "unit.service", "README.md", "c.yaml", "d.yml"):
            text = {"web.json": '{"a": 1}\n', "x.toml": "a = 1\n", "x.ini": "[s]\na = 1\n"}.get(name, "a: 1\n")
            self.assertEqual(self.box().edit_file(self.put(name, text), "1", "2").kind, "edit_file", name)   # settings files: always

    def test_an_edit_that_would_break_the_file_is_not_offered(self):
        box = self.box(edit_code=True)
        for name, text, old, new, kind in (("web.json", '{"limit": 5}\n', "5}", "5", "JSON"), ("app.py", "x = (1)\n", "(1)", "(1", "Python"),
                                           ("x.toml", 'a = "1"\n', '"1"', '"1', "TOML"), ("x.ini", "[a]\nb = 1\n", "[a]", "[a", "an ini file"),
                                           ("c.yaml", "a:\n  b: 1\n", "  b: 1", "\tb: 1", "YAML")):
            no = self.refusal(lambda: box.edit_file(self.put(name, text), old, new))
            self.assertIn(f"would no longer read as {kind}", no.why, name)
        broken = self.put("old.json", '{"limit": 5\n')                   # it was already broken: the edit can't be judged
        self.assertIn("nothing here can check this kind of file", box.edit_file(broken, "5", "6").checked[1])
        self.assertIn("nothing here can check this kind of file", box.edit_file(self.put("haproxy.cfg", "global\n  maxconn 100\n"), "100", "200").checked[1])
        self.assertIn("it still reads as JSON", box.edit_file(self.put("ok.json", '{"limit": 5}\n'), "5", "6").checked[1])

    def test_an_edit_that_does_not_fit_goes_back_to_the_model_not_to_the_person(self):
        path, box = self.put("compose.yaml", COMPOSE + COMPOSE.replace("web:", "api:")), self.box()
        for old, new, why in (("    mem_limit: 512m", "x", "is in /apps/web/compose.yaml 2 times: quote more lines around it"),
                              ("mem_limit: 9g", "x", "old_text is not in /apps/web/compose.yaml"), ("  ", "x", "old_text is empty"),
                              ("web:", "web:", "are the same"), ("x" * 9000, "y", "8000 characters at most")):
            with self.assertRaises(tools.BadInput) as e:
                box.edit_file(path, old, new)
            self.assertNotIsInstance(e.exception, tools.Refused, old[:20])
            self.assertIn(why, str(e.exception))
        with self.assertRaises(tools.BadInput) as e:
            box.edit_file(path, "PASSWORD: ***", "PASSWORD: new")
        self.assertIn("shown as *** can't be matched", str(e.exception))   # the model never saw the real value
        big = self.put("many.conf", "".join(f"line {n}\n" for n in range(60)))
        no = self.refusal(lambda: box.edit_file(big, "".join(f"line {n}\n" for n in range(25)), "".join(f"row {n}\n" for n in range(25))))
        self.assertIn("it changes 50 lines, more than the 40 that can be read on one screen", no.why)

    def test_nothing_is_written_if_the_file_changed_after_it_was_shown(self):
        path = self.put("compose.yaml", COMPOSE)
        change = self.box().edit_file(path, "512m", "1g")
        with open(self.root + path, "a") as f:
            f.write("# changed by someone meanwhile\n")
        outcome, detail, _ = self.carry(change)
        self.assertEqual(outcome, "not run")
        self.assertIn("it changed after it was proposed (sha was", detail)
        self.assertNotIn("1g", self.text(path))
        change = self.box().edit_file(path, "512m", "1g")
        with open(self.root + path, "w") as f:
            f.write(COMPOSE.replace("512m", "768m"))                     # the very lines are gone
        self.assertEqual(self.carry(change)[0], "not run")
        self.assertEqual(remedy.records(self.s), [])

    def test_the_write_itself_checks_once_more(self):
        """Between the last look and the write there is a moment: the write reads the file again and stops if it moved."""
        path = self.put("compose.yaml", COMPOSE)
        change = self.box().edit_file(path, "512m", "1g")
        with open(self.root + path, "a") as f:
            f.write("# changed in that moment\n")
        done = change.do()
        self.assertFalse(done.ok)
        self.assertIn("changed just before it was written, so nothing was written", done.text)
        self.assertEqual(self.text(path), COMPOSE + "# changed in that moment\n")
        self.assertFalse(os.path.exists(os.path.join(self.s.log_dir, "fixes", "backups")))

    def test_it_says_which_containers_read_the_file(self):
        mounted = {**box_of("web-1"), "Mounts": [{"Type": "bind", "Source": "/apps/web"}]}
        started = {**box_of("web-2"), "Mounts": [{"Type": "bind", "Source": "/"}],
                   "Config": {"Labels": {"com.docker.compose.project.config_files": "/apps/web/compose.yaml"}}}
        other = {**box_of("db"), "Mounts": [{"Type": "bind", "Source": "/apps/db"}, {"Type": "volume", "Source": "/apps/web"}]}
        tracer = {**box_of("troubleshooter"), "Mounts": [{"Type": "bind", "Source": "/", "Destination": "/host"},
                                                         {"Type": "bind", "Source": "/apps", "Destination": self.root + "/apps"}]}
        self.s = replace(self.s, edit_root=self.root)
        self.world.containers.update({"web-1": mounted, "web-2": started, "db": other, "troubleshooter": tracer})
        effect = self.box().edit_file(self.put("compose.yaml", COMPOSE), "512m", "1g").effect
        self.assertIn("Used by: web-1, web-2.", effect)
        self.assertIn("A compose file changes nothing until it is applied (docker compose up -d): that is a separate fix", effect)
        effect = self.box().edit_file(self.put("app.conf", "limit 5\n"), "limit 5", "limit 9").effect
        self.assertIn("Used by: web-1.", effect)
        self.assertIn("restarting one is a separate fix", effect)
        self.assertNotIn("db", effect)
        self.assertNotIn("troubleshooter", effect)                       # its own read-write mount is not a use of the file

    def test_the_tool_is_there_only_where_a_folder_may_be_edited(self):
        self.assertIn("edit_file", self.box().tools)
        self.assertNotIn("edit_file", self.box(edit_dirs=()).tools)
        self.assertNotIn("edit_file", self.box(allow_changes=False).tools)
        self.assertNotIn("host", self.box().tools["edit_file"].params)
        patch, hub = on("host-01", hub_host="host-01", agent_hosts=("host-02",))
        with patch:
            box = tools.Toolbox(hub, clusters={})
        self.assertEqual(box.tools["edit_file"].params["host"].enum, ("host-01", "host-02"))   # the other host may allow it
        sess = engine.Session(replace(self.s, llm_url="http://x", llm_model="m"), UI())
        self.assertIn("prepare it with that tool", sess.messages[0]["content"])
        self.assertNotIn("You can't edit code", sess.messages[0]["content"])
        sess = engine.Session(replace(self.s, llm_url="http://x", llm_model="m", edit_dirs=()), UI())
        self.assertIn("You can't edit code", sess.messages[0]["content"])
        with mock.patch.dict(os.environ, {"EDIT_DIRS": "apps, /apps2/ ,", "EDIT_CODE": "on"}):
            self.assertEqual((config.load().edit_dirs, config.load().edit_code), (("/apps", "/apps2"), True))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EDIT_DIRS", None), os.environ.pop("EDIT_CODE", None)
            self.assertEqual((config.load().edit_dirs, config.load().edit_code), ((), False))   # the default: nothing is edited

    def test_what_the_record_keeps_is_masked(self):
        path = self.put("app.conf", "api_token = abcdef1234567890\nlimit = 5\n")
        self.carry(self.box().edit_file(path, "api_token = abcdef1234567890\nlimit = 5", "api_token = abcdef1234567890\nlimit = 9"))
        with open(os.path.join(remedy.folder(self.s), config.here() + ".jsonl")) as f:
            kept = f.read()
        self.assertNotIn("abcdef1234567890", kept)
        self.assertIn("limit = 9", kept)
        self.assertIn("abcdef1234567890", self.text(path))               # the file itself is as it should be

    def test_a_chat_asks_with_the_diff_and_a_no_writes_nothing(self):
        path = self.put("compose.yaml", COMPOSE)
        s = replace(self.s, llm_url="http://x", llm_model="m")
        for answer, want in ((False, COMPOSE), (True, COMPOSE.replace("512m", "1g"))):
            ui = UI(answer)
            it = iter([call("edit_file", path=path, old_text="512m", new_text="1g", reason="it is killed for memory at 512m"),
                       call("edit_file", path=path, old_text="no such line", new_text="x", reason="r"),
                       {"role": "assistant", "content": "finished"}])
            sess = engine.Session(s, ui, toolbox=tools.Toolbox(s, clusters={}))
            with mock.patch.object(llm, "chat", lambda *a, **k: (next(it), "stop")):
                sess.ask("raise the memory limit")
            self.assertEqual(self.text(path), want)
            self.assertEqual(len(ui.asked), 1)                           # the edit that did not fit never reached the person
            self.assertIn("+    mem_limit: 1g", ui.changes[0].diff)
            told = [m["content"] for m in sess.messages if m["role"] == "tool"]
            self.assertIn("old_text is not in", told[1])
            with open(self.root + path, "w") as f:
                f.write(COMPOSE)

    def test_the_terminal_shows_the_diff_before_the_word(self):
        change = self.box().edit_file(self.put("compose.yaml", COMPOSE), "512m", "1g")
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(cli.sys.stdin, "isatty", lambda: True), mock.patch("builtins.input", lambda prompt: "no"):
            self.assertFalse(cli.Terminal().approve(change.title, "it is killed for memory", remedy.command(change), change))
        text = out.getvalue()
        for part in ("Action:  Edit /apps/web/compose.yaml: 1 line out, 1 line in", "Undo:    the copy saved first is put back", "Diff:",
                     "  -    mem_limit: 512m", "  +    mem_limit: 1g", "Writes:  no command: Tracer writes the file itself"):
            self.assertIn(part, text)
        self.assertNotIn("Command:", text)
        self.assertLess(text.index("Diff:"), text.index("Writes:"))

    def test_on_the_page_it_is_prepared_with_its_diff_and_written_on_the_word(self):
        path = self.put("compose.yaml", COMPOSE)
        s = replace(self.s, llm_url="http://x", llm_model="m", web_users=f"pat:{account()}", web_approvers=("pat",), hub_host=config.here())
        with mock.patch.object(web.AutoTrace, "_work", lambda self: None):
            site = web.Site(s, self.logged.append)
        replies = iter([call("edit_file", path=path, old_text="512m", new_text="1g", reason="killed at 512m"),
                        {"role": "assistant", "content": "Fix: prepared."}, {"role": "assistant", "content": "Restart web-1 for it to take effect."}])
        with mock.patch.object(llm, "chat", lambda *a, **k: (next(replies), "stop")):
            chat = site.chat("pat")
            chat.ask("raise the limit", "")
            card = [e for e in chat.events if e["t"] == "fix"][0]
            self.assertIn("+    mem_limit: 1g", card["diff"])
            self.assertEqual(self.text(path), COMPOSE)
            shown = site.review("pat", chat, {"n": 1})
            self.assertIn("-    mem_limit: 512m", shown["diff"])
            self.assertTrue(shown["command"].startswith("no command"))
            chat.decide("pat", shown["token"], shown["word"])
            with chat.cond:
                while chat.busy:
                    chat.cond.wait(0.5)
        self.assertEqual(self.text(path), COMPOSE.replace("512m", "1g"))
        end = [e for e in chat.events if e["t"] == "fixend"][0]
        self.assertEqual((end["outcome"], end["d"]), ("not watched", "the file is written and nothing was restarted"))
        self.assertEqual(remedy.records(s)[0]["by"], "pat (page)")
        self.assertTrue(site.fixes("pat")["fixes"][0]["can_undo"])
        for part in ("function diffBox(rows)", ".diff .din{", ".diff .dout{", '"Writes" : "Command"'):
            self.assertIn(part, webpage.JS + webpage.CSS)

    def test_on_another_host_that_host_checks_writes_and_puts_back(self):
        path = self.put("compose.yaml", COMPOSE)
        wire = Wire(self, self.world, host_root=self.root, edit_root=self.root, edit_dirs=("/apps",))
        change = wire.fix("edit_file", path=path, old_text="512m", new_text="1g")
        self.assertEqual(change.title, "On host host-02: Edit /apps/web/compose.yaml: 1 line out, 1 line in")
        self.assertIn("+    mem_limit: 1g", change.diff)
        self.assertEqual(self.text(path), COMPOSE)
        self.assertEqual(wire.sent[0][0], "_fix_look")
        self.assertEqual(set(wire.sent[0][1]["args"]), {"path", "old_text", "new_text"})   # the lines, never a command
        outcome, detail, _ = remedy.carry_out(wire.hub_s, change, "pat", "r", self.said.append, self.logged.append, sleep=lambda n: None)
        self.assertEqual((outcome, self.text(path)), ("not watched", COMPOSE.replace("512m", "1g")))
        record = remedy.to_undo(wire.hub_s)
        self.assertEqual((record["host"], record["via"], record["kind"]), ("host-02", "host-01", "edit_file"))
        back = wire.box.undo_for(record)
        self.assertEqual(back.title, "On host host-02: Put /apps/web/compose.yaml back as it was before the edit")
        remedy.carry_out(wire.hub_s, back, "pat", "r", self.said.append, self.logged.append, sleep=lambda n: None, puts_back=record["id"])
        self.assertEqual(self.text(path), COMPOSE)
        quiet = Wire(self, self.world, host_root=self.root, edit_root=self.root)   # that host names no folder
        with self.assertRaises(tools.Refused) as e:
            quiet.fix("edit_file", path=path, old_text="512m", new_text="1g")
        self.assertIn("no folder on host-02 may be edited", e.exception.why)

    def test_the_write_never_follows_a_link_and_never_makes_a_file(self):
        from troubleshooter.run import write_as
        target = self.put("real.conf", "a\n")
        os.symlink(self.root + target, self.root + "/apps/web/link.conf")
        me = os.stat(self.root + target)
        self.assertFalse(write_as(self.root + "/apps/web/link.conf", b"b\n", me.st_uid, me.st_gid).ok)
        self.assertFalse(write_as(self.root + "/apps/web/new.conf", b"b\n", me.st_uid, me.st_gid).ok)
        self.assertFalse(os.path.exists(self.root + "/apps/web/new.conf"))
        self.assertEqual(self.text(target), "a\n")
        self.assertTrue(write_as(self.root + target, b"b\n", me.st_uid, me.st_gid).ok)
        self.assertEqual(self.text(target), "b\n")


STACK = json.dumps({"services": {
    "registry": {"image": "haproxy:lts", "environment": {"REGISTRY_HTTP_ADDR": "0.0.0.0:7443", "DB_PASSWORD": "alpha9"},
                 "ports": [{"published": "7443", "target": 7443, "protocol": "tcp"}],
                 "volumes": [{"type": "bind", "source": "/apps/shop/certs", "target": "/certs", "read_only": True}]},
    "cache": {"image": "redis:7"}}}, indent=1) + "\n"
WRONG, RIGHT = '"image": "haproxy:lts"', '"image": "registry:2"'
UP = ["up", "-d", "--no-deps", "--pull", "never", "--no-build", "registry"]


class ComposeApply(unittest.TestCase):
    """A compose file that Tracer edited is applied by a fix of its own: the host's docker compose makes the
    container again from it. Only Tracer's own edit is ever applied, and the whole of it can be put back."""

    def setUp(self):
        self.root = tempfile.mkdtemp()                                   # stands for the host's /
        self.logs = tempfile.mkdtemp()
        self.s = Settings(host_root=self.root, edit_root=self.root, edit_dirs=("/apps",), file_roots=("/apps",),
                          log_dir=self.logs, fix_watch_minutes=5, kube_dir="/none")
        self.plugin = self.root + tools.COMPOSE_PLUGINS[0]
        os.makedirs(os.path.dirname(self.plugin))
        with open(self.plugin, "wb") as f:
            f.write(b"\x7fELF\x02\x01")
        os.makedirs(self.root + "/apps/shop")
        self.path = "/apps/shop/compose.yaml"
        self.write(STACK)
        self.world = World([composed("registry", STACK, state="restarting"), composed("cache", STACK)])
        self.world.root, self.world.images = self.root, {"haproxy:lts", "registry:2", "redis:7"}
        self.addCleanup(self.world.on().close)
        self.box = tools.Toolbox(self.s, clusters={})
        self.said, self.logged, self.time = [], [], Ticks()

    def write(self, text):
        with open(self.root + self.path, "w") as f:
            f.write(text)

    def text(self):
        with open(self.root + self.path) as f:
            return f.read()

    def carry(self, change, **more):
        return remedy.carry_out(self.s, change, "pat", "the image is wrong", self.said.append, self.logged.append,
                                sleep=self.time.sleep, clock=self.time.clock, **more)

    def edit(self, old=WRONG, new=RIGHT):
        self.assertEqual(self.carry(self.box.edit_file(self.path, old, new))[0], "not watched")

    def refusal(self, fn=None):
        with self.assertRaises(tools.Refused) as e:
            (fn or (lambda: self.box.compose_up("registry")))()
        return e.exception

    def image(self, name="registry"):
        return self.world.containers[name]["Config"]["Image"]

    def record(self, kind):
        return next(r for r in remedy.records(self.s) if r["kind"] == kind)

    def test_after_its_own_edit_tracer_offers_to_apply_the_file(self):
        self.edit()
        change = self.box.compose_up("registry")
        self.assertEqual((change.title, change.kind, change.name, change.lane),
                         ("Apply /apps/shop/compose.yaml to container registry", "compose_up", "registry", config.here()))
        self.assertEqual(change.command, "docker compose -p shop -f /apps/shop/compose.yaml up -d --no-deps --pull never --no-build registry")
        self.assertIn("is restarting, and docker compose started it from /apps/shop/compose.yaml (service registry)", change.checked[0])
        self.assertIn("only Tracer changed that file since registry was made: its edit approved by pat at ", change.checked[1])
        self.assertEqual(change.checked[2], "applying it changes: image: haproxy:lts -> registry:2")
        self.assertIn("image registry:2 is on", change.checked[3])
        self.assertIn("nothing is pulled or built", change.checked[3])
        self.assertIn("accepts the change (dry run). It runs as ", change.checked[4])
        self.assertIn("removes registry and makes it again from the file: it is down meanwhile (up to 10 s to stop", change.effect)
        self.assertIn("Its volumes and the data in them stay. No other container is touched", change.effect)
        self.assertEqual(change.undo, "the file is put back as it was when this container was made, and applied again")
        self.assertEqual(change.before, {"id": "registryregi", "file": tools.Toolbox._sha(self.text().encode())})
        self.assertEqual(self.world.ran, [])                             # looking changed nothing
        self.assertEqual(self.image(), "haproxy:lts")
        self.assertEqual(remedy.described(change)["command"], change.command)   # the page and the hub read the same

    def test_compose_runs_as_the_files_owner_in_a_helper_that_can_touch_nothing_else(self):
        self.edit()
        argv = self.box.compose_up("registry").argv
        st = os.stat(self.root + self.path)
        self.assertEqual(argv[:3], ["docker", "run", "--rm"])
        for flag, value in (("--pull", "never"), ("--network", "none"), ("--cap-drop", "ALL"), ("--entrypoint", "/docker-compose"),
                            ("--user", f"{st.st_uid}:{st.st_gid}"), ("--label", "troubleshooter.helper=true"), ("-w", "/apps/shop")):
            self.assertEqual(argv[argv.index(flag) + 1], value, flag)
        self.assertIn("--read-only", argv)
        self.assertIn("/apps/shop:/apps/shop:ro", argv)                  # the app's folder, at its real path, read-only
        self.assertIn(tools.COMPOSE_PLUGINS[0] + ":/docker-compose:ro", argv)   # the host's own compose, not one of Tracer's
        at = argv.index(self.s.helper_image)
        self.assertEqual(argv[at + 1:], ["-p", "shop", "-f", self.path, "--project-directory", "/apps/shop", *UP])
        self.assertNotIn("-i", argv)
        for asked in self.world.helpers:                                 # every look only read: a sum, the settings, a dry run
            self.assertIn(asked[asked.index(self.s.helper_image) + 7], ("config", "--dry-run"))
        piped = [asked for asked in self.world.helpers if "-i" in asked]
        self.assertTrue(piped)                                           # the file as it was is read from the saved copy
        self.assertTrue(all(asked[asked.index("-f") + 1] == "-" for asked in piped))

    def test_on_the_word_the_container_is_made_again_and_watched(self):
        self.edit()
        change = self.box.compose_up("registry")
        self.said.clear()
        outcome, detail, told = self.carry(change)
        self.assertEqual(self.world.ran, [["docker", "compose", *UP]])
        self.assertEqual((outcome, detail), ("fixed", "registry is running, not restarted since"))
        self.assertEqual(self.image(), "registry:2")
        self.assertEqual(self.world.containers["cache"]["Id"], composed("cache", STACK)["Id"])   # the other service is as it was
        record = remedy.records(self.s)[0]
        self.assertEqual((record["kind"], record["name"], record["outcome"], record["command"]),
                         ("compose_up", "registry", "fixed", change.command))
        self.assertEqual(sorted(record["args"]), ["after", "base", "container", "file"])
        self.assertTrue(self.said[0].startswith("Done. Watching for 5 min"))
        self.assertIn("pat approved: Apply /apps/shop/compose.yaml to container registry. Ran: docker compose -p shop -f", "\n".join(self.logged))
        self.assertIn("it held for 5 min", told)
        self.assertIn("registry already runs what /apps/shop/compose.yaml says", self.refusal().why)   # asked again: nothing left

    def test_a_file_tracer_never_edited_is_not_applied(self):
        self.write(STACK.replace(WRONG, RIGHT))                          # changed by hand
        no = self.refusal()
        self.assertIn("Tracer has not edited /apps/shop/compose.yaml", no.why)
        self.assertIn("never one that was changed by hand", no.why)
        self.assertEqual(no.instead, f"run it yourself on {config.here()}: cd /apps/shop && docker compose up -d registry")
        self.assertEqual(self.world.helpers, [])                         # compose was not even asked

    def test_a_change_by_hand_after_the_edit_is_not_applied(self):
        self.edit()
        self.write(self.text().replace("7443", "7444"))
        no = self.refusal()
        self.assertIn("was changed again after Tracer's edit of it, and not by Tracer", no.why)
        self.assertIn("docker compose up -d registry", no.instead)

    def test_a_change_by_hand_before_the_edit_is_not_applied_along_with_it(self):
        self.write(STACK.replace("7443", "7444"))                        # by hand, and never applied
        self.edit()
        no = self.refusal()
        self.assertIn("registry was not made from /apps/shop/compose.yaml as it was before Tracer's edit", no.why)
        self.assertIn("Tracer could not put it back", no.why)
        self.assertIn("docker compose up -d registry", no.instead)
        self.assertEqual(self.world.ran, [])

    def test_several_edits_in_a_row_are_applied_together(self):
        self.edit()
        self.edit('"REGISTRY_HTTP_ADDR": "0.0.0.0:7443"', '"REGISTRY_HTTP_ADDR": "0.0.0.0:5000"')
        change = self.box.compose_up("registry")
        self.assertIn("only Tracer changed that file since registry was made: 2 changes, the last approved by pat at ", change.checked[1])
        self.assertEqual(change.checked[2], "applying it changes: image: haproxy:lts -> registry:2; "
                                            "environment REGISTRY_HTTP_ADDR: 0.0.0.0:7443 -> 0.0.0.0:5000")
        self.assertEqual(change.args["base"], remedy.records(self.s)[1]["args"]["copy"])   # the file before the first of them
        self.carry(change)
        back = self.box.undo_for(self.record("compose_up"))
        self.carry(back, puts_back=self.record("compose_up")["id"])
        self.assertEqual(self.text(), STACK)                             # both edits are put back, in one go

    def test_a_change_by_hand_between_two_edits_breaks_the_trail(self):
        self.edit()
        self.write(self.text().replace("7443", "7444"))
        self.edit('"DB_PASSWORD": "alpha9"', '"DB_PASSWORD": "bravo9"')
        self.assertIn("had been changed by hand already", self.refusal().why)

    def test_what_is_never_applied(self):
        self.edit()
        labels = lambda **more: composed("registry", STACK, **{"com.docker.compose." + k.replace("_", ".", 1): v for k, v in more.items()})
        for container, why in (
                (box_of("registry"), "was not started by docker compose"),
                (labels(oneoff="True"), "is a one-off run"),
                (labels(project_config_files="/apps/shop/compose.yaml,/apps/shop/more.yaml"), "more than one compose file"),
                (labels(project_working_dir="/apps/shop;x"), "can't be used as its labels name them"),
                (labels(project_config_files="/srv/elsewhere/compose.yaml"), "can't be used as its labels name them"),
                (labels(project_config_files="/apps/shop/../shop/compose.yaml"), "can't be used as its labels name them"),
                (labels(project_environment_file="/apps/shop/prod.env"), "was started with an env file of its own"),
                (labels(project_config_files="/apps/shop/gone.yaml"), "is not there any more"),
                (box_of("registry", labels={"com.docker.swarm.service.name": "shop_registry"}), "is a task of Swarm service")):
            self.world.containers["registry"] = container
            self.assertIn(why, self.refusal().why)
        self.assertEqual(self.world.ran, [])

    def test_it_must_be_safe_to_run_before_it_is_offered(self):
        self.edit()
        self.world.images.discard("registry:2")
        no = self.refusal()
        self.assertIn("image registry:2 is not on", no.why)
        self.assertIn("Tracer never pulls or builds an image", no.why)
        self.assertIn("load or pull registry:2", no.instead)
        self.world.images.add("registry:2")
        self.world.dry_also = [" DRY-RUN MODE -  Container cache  Recreate"]
        self.assertIn("it would also touch cache: Tracer makes one container again at a time", self.refusal().why)
        self.world.dry_also = [" DRY-RUN MODE -  Network shop_backend  Creating", " DRY-RUN MODE -  Volume shop_data  Created"]
        self.assertIn("It also makes: network shop_backend", self.box.compose_up("registry").effect)   # said, not hidden
        self.world.fail.add("compose dry")
        no = self.refusal()
        self.assertIn("too old to say first what it would do", no.why)
        self.assertIn("docker compose up -d registry", no.instead)
        self.world.fail.clear()
        os.unlink(self.plugin)
        self.assertIn("docker compose (version 2) was not found", self.refusal().why)
        self.assertEqual(self.world.ran, [])

    def test_a_file_compose_cannot_read_is_not_applied(self):
        self.edit(WRONG + ",", RIGHT)                                    # the edit left the file broken
        no = self.refusal()
        self.assertIn("docker compose can't read /apps/shop/compose.yaml: yaml: line 3: did not find expected key", no.why)
        self.assertEqual(no.instead, "correct the file first")

    def test_a_protected_container_is_left_alone(self):
        self.edit()
        box = tools.Toolbox(replace(self.s, protected_names=("registry",)), clusters={})
        with self.assertRaises(tools.BadInput) as e:
            box.compose_up("registry")
        self.assertIn("is protected", str(e.exception))

    def test_a_secret_in_the_file_is_never_shown(self):
        self.edit('"DB_PASSWORD": "alpha9"', '"DB_PASSWORD": "bravo9"')
        change = self.box.compose_up("registry")
        self.assertEqual(change.checked[2], "applying it changes: environment DB_PASSWORD: *** -> ***")
        self.carry(change)
        back = self.box.undo_for(self.record("compose_up"))
        for text in (json.dumps(remedy.described(change)), json.dumps(remedy.described(back)["checked"]),
                     json.dumps(self.record("compose_up")), "\n".join(self.logged)):
            self.assertNotIn("alpha9", text)
            self.assertNotIn("bravo9", text)

    def test_a_secret_next_to_the_change_is_masked_in_the_diff(self):
        old, new = '"REGISTRY_HTTP_ADDR": "0.0.0.0:7443"', '"REGISTRY_HTTP_ADDR": "0.0.0.0:5000"'
        edit = self.box.edit_file(self.path, old, new)                   # the line under it holds a password
        self.assertIn('     "DB_PASSWORD": "***"', edit.diff)
        self.assertTrue(any(row.startswith("+") and "0.0.0.0:5000" in row for row in edit.diff))   # the change itself is whole
        self.carry(edit)
        self.carry(self.box.compose_up("registry"))
        ways_back = [self.box.undo_for(self.record("compose_up")), self.box.restore_file(self.path, *[self.record("edit_file")["args"][k] for k in ("copy", "after")])]
        for change in (edit, *ways_back):
            self.assertNotIn("alpha9", "\n".join(change.diff))
            self.assertIn('     "DB_PASSWORD": "***"', change.diff)
        self.assertIn("alpha9", self.text())                             # the file itself is written whole

    def test_it_is_put_back_whole_the_file_and_the_container(self):
        self.edit()
        self.carry(self.box.compose_up("registry"))
        edited, record = self.text(), remedy.to_undo(self.s)
        self.assertEqual(record["kind"], "compose_up")                   # the newest fix is the one /undo offers
        back = self.box.undo_for(record)
        self.assertEqual((back.kind, back.title), ("compose_back", "Put container registry back as it was: /apps/shop/compose.yaml "
                                                                   "goes back, and is applied again"))
        self.assertIn("is still exactly as it was applied, and registry is the container made from it", back.checked[0])
        self.assertEqual(back.checked[2], "going back changes: image: registry:2 -> haproxy:lts")
        self.assertIn("image haproxy:lts is still on", back.checked[3])
        self.assertTrue(any(row.startswith("-") and "registry:2" in row for row in back.diff))
        self.assertTrue(any(row.startswith("+") and "haproxy:lts" in row for row in back.diff))
        self.assertIn("Tracer writes the file itself, as ", back.command)
        self.assertIn("; then: docker compose -p shop -f /apps/shop/compose.yaml up -d", back.command)
        self.assertIn("writes /apps/shop/compose.yaml back as it was, then removes registry and makes it again", back.effect)
        self.assertFalse(back.undo)
        self.assertEqual((self.text(), self.image()), (edited, "registry:2"))   # looking put nothing back
        self.said.clear()
        outcome, detail, _ = self.carry(back, puts_back=record["id"])
        self.assertEqual((outcome, self.text(), self.image()), ("fixed", STACK, "haproxy:lts"))
        self.assertTrue(self.said[0].startswith("Done. Wrote /apps/shop/compose.yaml as "))
        self.assertIn(". Watching for 5 min", self.said[0])
        self.assertTrue(self.record("compose_up")["undone"])
        done = self.record("compose_back")
        self.assertEqual((done["puts_back"], done["outcome"]), (record["id"], "fixed"))
        with open(os.path.join(self.logs, "fixes", "backups", done["args"]["saved"])) as f:
            self.assertEqual(f.read(), edited)                           # what was written over is kept too
        self.assertIn("Ran: Tracer writes the file itself, as ", "\n".join(self.logged))
        no = self.refusal(lambda: self.box.undo_for(self.record("edit_file")))   # the edit went back with it
        self.assertIn("is already as it was before that edit", no.why)
        self.assertIn("registry already runs what", self.refusal().why)

    def test_it_is_not_put_back_once_things_have_moved_on(self):
        self.edit()
        self.carry(self.box.compose_up("registry"))
        record, edited = self.record("compose_up"), self.text()
        undo = lambda: self.box.undo_for(record)
        self.world.images.discard("haproxy:lts")
        self.assertIn("image haproxy:lts is not on", self.refusal(undo).why)   # the image before was cleared away
        self.world.images.add("haproxy:lts")
        label = self.world.containers["registry"]["Config"]["Labels"]
        kept, label["com.docker.compose.config-hash"] = label["com.docker.compose.config-hash"], "f" * 64
        self.assertIn("registry is no longer the container that fix made", self.refusal(undo).why)
        label["com.docker.compose.config-hash"] = kept
        self.write(edited.replace("7443", "7444"))
        no = self.refusal(undo)
        self.assertIn("was changed again after it was applied", no.why)
        self.assertIn("compare it by hand with logs/fixes/backups/" + record["args"]["base"], no.instead)
        self.write(edited)
        os.unlink(os.path.join(self.logs, "fixes", "backups", record["args"]["base"]))
        self.assertIn("as it was before is gone", self.refusal(undo).why)
        self.assertEqual((self.text(), self.image()), (edited, "registry:2"))

    def test_with_only_the_edit_put_back_the_file_as_it_was_can_be_applied_again(self):
        self.edit()
        self.carry(self.box.compose_up("registry"))
        edit = self.record("edit_file")
        self.carry(self.box.undo_for(edit), puts_back=edit["id"])        # the file goes back; the container does not
        self.assertEqual((self.text(), self.image()), (STACK, "registry:2"))
        change = self.box.compose_up("registry")
        self.assertEqual(change.checked[2], "applying it changes: image: registry:2 -> haproxy:lts")
        self.assertEqual(change.args["base"], self.record("restore_file")["args"]["saved"])
        self.assertEqual(self.carry(change)[0], "fixed")
        self.assertEqual(self.image(), "haproxy:lts")

    def test_it_is_looked_at_again_just_before_it_runs(self):
        self.edit()
        change = self.box.compose_up("registry")
        edited = self.text()
        self.write(edited.replace("7443", "7444"))                       # changed by hand while the word was awaited
        outcome, detail, _ = self.carry(change)
        self.assertEqual(outcome, "not run")
        self.assertIn("was changed again after Tracer's edit", detail)
        self.write(edited)
        self.world.containers["registry"]["Id"] = "9" * 64                # made again by someone meanwhile
        outcome, detail, _ = self.carry(change)
        self.assertEqual(outcome, "not run")
        self.assertIn("it changed after it was proposed (id was registryregi, now 999999999999)", detail)
        self.assertEqual(self.world.ran, [])

    def test_an_apply_that_fails_or_does_not_hold_says_so(self):
        self.edit()
        self.world.fail.add("compose up")
        outcome, detail, told = self.carry(self.box.compose_up("registry"))
        self.assertEqual(outcome, "failed to run")
        self.assertIn("port is already allocated", detail)
        self.assertIn("Do not run it again", told)
        self.world.fail.clear()
        self.world.after["registry"] = "restarting"
        outcome, detail, told = self.carry(self.box.compose_up("registry"))
        self.assertEqual((outcome, detail), ("did not help", "registry is restarting"))
        self.assertIn("The operator can put it back with /undo", told)

    def test_a_proposal_names_only_the_container(self):
        self.edit()
        asked = self.box.compose_up("registry")
        again = self.box.rebuild("compose_up", {"container": "registry", "file": "/etc/passwd", "base": "../../outside", "after": "0"})
        self.assertEqual((again.args, again.command), (asked.args, asked.command))   # the rest is found again, never taken
        with self.assertRaises(tools.BadInput):
            self.box.rebuild("compose_back", {"container": "registry", "file": self.path, "base": "x", "after": "0"})

    def test_the_tool_is_there_only_where_files_may_be_edited(self):
        self.assertIn("compose_up", self.box.tools)
        self.assertTrue(self.box.tools["compose_up"].change)
        self.assertNotIn("compose_back", self.box.tools)                 # putting back is never the model's to ask for
        self.assertNotIn("compose_back", tools.FIXES)
        self.assertIn("compose_up", tools.HOST_FIXES)
        self.assertNotIn("compose_up", tools.Toolbox(replace(self.s, edit_dirs=()), clusters={}).tools)
        self.assertNotIn("compose_up", tools.Toolbox(replace(self.s, allow_changes=False), clusters={}).tools)
        self.assertIn("compose_up", engine.EDIT)

    def test_from_the_hub_the_other_host_applies_its_own_file(self):
        wire = Wire(self, self.world, logs=self.logs, host_root=self.root, edit_root=self.root, edit_dirs=("/apps",))
        carry = lambda change, **more: remedy.carry_out(wire.hub_s, change, "pat", "because", self.said.append, self.logged.append,
                                                        sleep=lambda seconds: None, **more)
        carry(wire.fix("edit_file", path=self.path, old_text=WRONG, new_text=RIGHT))
        change = wire.fix("compose_up", container="registry")
        self.assertEqual((change.title, change.lane, change.kind, change.argv),
                         ("On host host-02: Apply /apps/shop/compose.yaml to container registry", "host-02", "compose_up", []))
        self.assertIn("only Tracer changed that file since registry was made", change.checked[1])
        self.assertEqual(wire.sent[-1], ("_fix_look", {"kind": "compose_up", "args": {"container": "registry"}}))
        carry(change)
        self.assertEqual((self.world.ran, self.image()), ([["docker", "compose", *UP]], "registry:2"))
        record = next(r for r in remedy.records(wire.hub_s) if r["kind"] == "compose_up")
        self.assertEqual((record["host"], record["via"]), ("host-02", "host-01"))
        back = wire.box.undo_for(record)                                 # asked of the host that made it, by the fix's id
        self.assertEqual((back.kind, back.lane), ("compose_back", "host-02"))
        self.assertEqual(wire.sent[-1], ("_fix_look", {"kind": "undo", "args": {"fix": record["id"]}}))
        carry(back, puts_back=record["id"])
        self.assertEqual((self.text(), self.image()), (STACK, "haproxy:lts"))


class EarlierProblems(unittest.TestCase):
    """Asked about an earlier problem, the model reads Tracer's own record: what the watch found and when it
    cleared, the cause its trace found, and the fixes that were run."""

    def setUp(self):
        self.s = Settings(log_dir=tempfile.mkdtemp(), kube_dir="/none")
        self.box = tools.Toolbox(self.s, clusters={})
        self.here, self.now = self.box.here, int(time.time())

    def events(self, *rows, name=None):
        with open(os.path.join(self.s.log_dir, name or f"watch-events-{self.here}.jsonl"), "a") as f:
            f.write("".join(json.dumps(row) + "\n" for row in rows))

    def row(self, ago, kind, text, key="DOCKER|registry", lane=None, **more):
        return {"time": self.now - ago, "kind": kind, "text": text, "lane": lane or self.here, **({"key": key} if key else {}), **more}

    def trace(self, cid, **found):
        os.makedirs(os.path.join(self.s.log_dir, "traces", self.here), exist_ok=True)
        with open(os.path.join(self.s.log_dir, "traces", self.here, f"20261128-151907-{cid}.json"), "w") as f:
            json.dump({"id": cid, "host": self.here, **found}, f)

    def fix(self, ago, title, outcome="fixed", detail="registry is running, not restarted since", lane=None, **more):
        os.makedirs(os.path.join(self.s.log_dir, "fixes"), exist_ok=True)
        fix = f"f{ago}"
        with open(os.path.join(self.s.log_dir, "fixes", self.here + ".jsonl"), "a") as f:
            f.write(json.dumps({"id": fix, "event": "approved", "time": self.now - ago, "host": self.here, "lane": lane or self.here,
                                "title": title, "by": "pat (page)", "kind": "docker_start", "name": "registry", **more}) + "\n")
            f.write(json.dumps({"id": fix, "event": "ended", "time": self.now - ago + 300, "outcome": outcome, "detail": detail}) + "\n")

    def registry(self):
        link = {"strength": "linked", "gap": 12, "time": self.now - 3012, "text": "container registry: image registry:2 -> haproxy:lts"}
        self.events(self.row(3000, "new", "docker: registry: Restarting (1) 11 seconds ago", link=link),
                    self.row(2970, "traced", "docker: registry: Restarting (1) 11 seconds ago: likely the image was changed", id="Xq7example-Trace1"),
                    self.row(1500, "ok", "docker: registry: Restarting (1) 43 seconds ago"))

    def test_it_says_what_was_found_how_long_it_lasted_why_and_what_was_done(self):
        self.registry()
        self.trace("Xq7example-Trace1", cause="The image was changed from registry:2 to haproxy:lts, which has no config.",
                   fix="Put image: registry:2 back in /apps/registry/docker-compose.yml, then docker compose up -d.")
        self.fix(2700, "Edit /apps/registry/docker-compose.yml: 1 line out, 1 line in", "not watched", "the file is written and nothing was restarted")
        said = self.box.problem_history(None, None)
        self.assertIn("newest first: 1 since ", said)
        self.assertIn(f" on {self.here}: docker: registry: Restarting (1) 11 seconds ago\n  lasted 25 min, cleared ", said)
        self.assertIn("  it started at about the same time as: container registry: image registry:2 -> haproxy:lts", said)
        self.assertIn("  its trace found: The image was changed from registry:2 to haproxy:lts, which has no config.", said)
        self.assertIn("  its trace advised: Put image: registry:2 back in /apps/registry/docker-compose.yml", said)
        self.assertIn(": Edit /apps/registry/docker-compose.yml: 1 line out, 1 line in, approved by pat (page). Done, not watched: "
                      "the file is written and nothing was restarted", said)
        self.assertNotIn("Other fixes run", said)                        # that fix is told with its problem, once
        self.assertIn("cleared " + time.strftime("%H:%M", time.localtime(self.now - 1500))
                      + ": no fix run from Tracer did that, so something else changed then", said)   # the edit was 20 min before
        self.fix(1560, "Apply /apps/registry/docker-compose.yml to container registry")
        self.assertNotIn("no fix run from Tracer did that", self.box.problem_history(None, None))   # a fix a minute before it cleared
        self.assertIn("This is a record, not what is wrong now: overview shows that", said)

    def test_without_its_trace_file_the_cause_the_watch_noted_is_given(self):
        self.registry()
        self.assertIn("  its trace found: likely the image was changed", self.box.problem_history("2h", None))

    def test_lines_written_before_problems_had_a_key_are_paired_by_what_they_name(self):
        self.events(self.row(900, "new", "docker: web: Exited (137) 19 seconds ago", key=None),
                    self.row(880, "new", "docker: relay: Exited (1) 5 seconds ago", key=None),
                    self.row(870, "traced", "docker: web: Exited (137) 19 seconds ago: likely killed for memory", key=None, id="a" * 16),
                    self.row(600, "ok", "docker: web: Exited (137) 5 minutes ago", key=None))
        said = self.box.problem_history("1h", None)
        web = said[said.index("docker: web: Exited"):]
        self.assertIn("lasted 5 min, cleared ", web)
        self.assertIn("its trace found: likely killed for memory", web)
        relay = said[said.index("docker: relay: Exited"):said.index("docker: web: Exited")]
        self.assertIn("no clearing is on record: the watch was restarted meanwhile, or it is still there", relay)
        self.assertNotIn("killed for memory", relay)

    def test_only_what_is_asked_for(self):
        self.registry()
        self.events(self.row(5000, "new", "docker: web: Exited (1) 9 seconds ago", key="DOCKER|web"),
                    self.row(4000, "ok", "docker: web: Exited (1) 16 minutes ago", key="DOCKER|web"),
                    self.row(9 * 86400, "new", "docker: old: Exited (1) 2 seconds ago", key="DOCKER|old"),     # never cleared, long ago
                    self.row(3 * 86400, "new", "docker: demo: Exited (1) 2 seconds ago", key="DOCKER|demo"),
                    self.row(3 * 86400 - 60, "ok", "docker: demo: Exited (1) 1 minute ago", key="DOCKER|demo"))
        self.fix(4500, "Start container registry")                       # run while web was down, for another thing
        day = self.box.problem_history(None, None)                       # 24 hours unless told otherwise
        self.assertIn("newest first: 2 since ", day)
        self.assertNotIn("docker: demo", day)
        self.assertNotIn("docker: old", day)
        named = self.box.problem_history("1d", "Registry|nothing")
        self.assertIn("1 since ", named)
        self.assertIn("that name registry or nothing", named)
        self.assertNotIn("docker: web", named)                           # a fix named registry, run meanwhile, does not make web match
        week = self.box.problem_history("7d", None)
        self.assertIn("docker: demo", week)
        self.assertNotIn("docker: old", week)                            # with no clearing on record it counts from its start
        self.assertLess(week.index("docker: registry"), week.index("docker: web"))   # newest first
        with self.assertRaises(tools.BadInput):
            self.box.problem_history("yesterday", None)

    def test_a_fix_that_belongs_to_no_listed_problem_is_still_told(self):
        self.registry()
        self.fix(20000, "Restart container cache", lane="host-09")
        said = self.box.problem_history("1d", None)
        self.assertIn("Other fixes run in that time:\n", said)
        self.assertIn(" on host-09: Restart container cache, approved by pat (page). Fixed", said)

    def test_a_long_record_is_cut_to_the_newest_and_says_so(self):
        for n in range(tools.HISTORY_SHOWN + 3):
            self.events(self.row(5000 - n * 100, "new", f"docker: job-{n}: Exited (1) 2 seconds ago", key=f"DOCKER|job-{n}"),
                        self.row(4990 - n * 100, "ok", f"docker: job-{n}: Exited (1) 12 seconds ago", key=f"DOCKER|job-{n}"))
        said = self.box.problem_history("1d", None)
        self.assertIn(f"docker: job-{tools.HISTORY_SHOWN + 2}:", said)
        self.assertNotIn("docker: job-0:", said)
        self.assertIn("(3 older ones are not listed: narrow it with match or a shorter since.)", said)

    def test_a_line_kept_in_two_files_counts_once_and_a_broken_line_is_passed_over(self):
        self.registry()
        with open(os.path.join(self.s.log_dir, f"watch-events-{self.here}.jsonl")) as f:
            rows = f.read()
        with open(os.path.join(self.s.log_dir, "watch-events.jsonl"), "w") as f:     # the file's name before each host had its own
            f.write(rows + '{"time": 17958, "kind": "ne\n')
        self.assertIn("newest first: 1 since ", self.box.problem_history(None, None))

    def test_where_nothing_was_recorded_it_says_so(self):
        self.assertIn("Tracer's watch has recorded nothing yet on this host", self.box.problem_history(None, None))

    def test_the_watch_writes_what_the_record_reads(self):
        with mock.patch.object(web.AutoTrace, "_work", lambda self: None):
            site = web.Site(replace(self.s, llm_url="http://model", llm_model="m", web_users="alice:x"), lambda line: None)
        k = "DOCKER|registry"
        rounds = [{"problems": p, "lines": []} for p in ({}, {k: "docker: registry: Restarting (1) 11 seconds ago"}, {})]
        with mock.patch.object(watch, "survey", lambda box: rounds.pop(0)), mock.patch.object(web.Health, "_hosts", lambda self: []), \
                mock.patch.object(web.Health, "_link", lambda self, fresh, now: {}):
            for _ in range(3):
                site.health.round()
        self.assertEqual([(e["kind"], e["key"]) for e in site.health.events], [("new", k), ("ok", k)])
        said = self.box.problem_history("1h", "registry")
        self.assertIn("docker: registry: Restarting (1) 11 seconds ago\n  lasted ", said)

    def test_the_hub_reads_the_record_itself_and_the_model_is_told_to_use_it(self):
        patch, s = on("host-01", hub_host="host-01", agent_hosts=("host-02",), agent_key="k", log_dir=self.s.log_dir, kube_dir="/none")
        with patch:
            hub = tools.Toolbox(s, clusters={})
        self.assertNotIn("host", hub.tools["problem_history"].params)    # one record, shared: no other host is asked for it
        self.assertIn("problem_history", hosts.NOT_ASKED)
        self.assertIn("call problem_history first", engine.PROMPT)
        self.assertIn("Use it first for any question about an earlier problem", hub.tools["problem_history"].desc)

    def events_from_docker(self, rows):
        return mock.patch.object(tools, "run", lambda argv, timeout=30, parsed=False, data=None: reply(True, "\n".join(rows)))

    def test_docker_events_says_how_far_back_they_really_reach(self):
        checks = [f"{self.now - 90 + n // 3} container exec_start: /check web" for n in range(tools.DOCKER_EVENTS)]
        with self.events_from_docker(checks):
            said = self.box.docker_events("24h")
        self.assertTrue(said.startswith("NOTE: Docker keeps only its newest 256 events, health checks included. On this host they "
                                        "reach back only 1 min, to "), said[:160])
        self.assertIn("For earlier problems use problem_history, and what_changed for what changed.", said)
        self.assertIn("No start, stop, death or health change among the events Docker still holds.", said)
        self.assertNotIn("No events in that period", said)               # which would read as: nothing happened in 24 h
        with self.events_from_docker(checks[:-1] + [f"{self.now - 5} container die web"]):
            self.assertIn(" container die web", self.box.docker_events("2h"))
        with self.events_from_docker(checks):                            # asked only for what Docker still holds: no note
            self.assertEqual(self.box.docker_events("60s"), "No events in that period.")
        with self.events_from_docker([f"{self.now - 4000} container die web"]):   # a quiet host: its events do reach back
            self.assertNotIn("NOTE", self.box.docker_events("24h"))
        with self.events_from_docker([]):
            self.assertEqual(self.box.docker_events("24h"), "No events in that period.")


class WatchInterval(unittest.TestCase):
    """How often the watch looks is a setting; the page reads what it saw more often than that."""

    def test_it_is_twenty_seconds_unless_set_and_never_under_ten(self):
        self.assertEqual(Settings().watch_seconds, 20)
        for given, want in (("45", 45), ("3", 10), ("", 20)):
            with mock.patch.dict(os.environ, {"WATCH_SECONDS": given}):
                self.assertEqual(config.load().watch_seconds, want)
        with mock.patch.dict(os.environ):
            os.environ.pop("WATCH_SECONDS", None)
            self.assertEqual(config.load().watch_seconds, 20)

    def test_the_watch_rests_that_long_after_each_round_and_tells_the_page(self):
        s = Settings(log_dir=tempfile.mkdtemp(), kube_dir="/none", watch_seconds=35)
        health = autotrace.Health(s, lambda line: None, mapping=False)
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            if len(slept) == 2:
                raise KeyboardInterrupt
        with mock.patch.object(watch, "survey", lambda box: {"problems": {}, "lines": []}), mock.patch.object(autotrace.time, "sleep", sleep):
            with self.assertRaises(KeyboardInterrupt):
                health.forever()
        self.assertEqual(slept, [35, 35])
        self.assertEqual(health.state()["every"], 35)

    def test_the_page_reads_it_every_ten_seconds(self):
        self.assertIn("setInterval(refresh, 10000)", webpage.JS)
        self.assertIn("Math.max(120, 3 * (h.every || 20))", webpage.JS)   # late only after two minutes without a round
        self.assertIn("refreshed every 10 s", webpage.INDEX)

    def test_the_terminal_watch_uses_the_same_setting(self):
        box = mock.Mock(clusters={}, agents={}, here="host-01", s=Settings())
        box._disks.return_value, box._meminfo.return_value = [], {"MemAvailable": 8000, "MemTotal": 16000}
        box._docker_summary.return_value, box._swarm_summary.return_value = "DOCKER: 1 of 1 containers running; 0 need a look", "SWARM: not active"
        for argv, want in (([], "every 25 s"), (["--every", "40"], "every 40 s")):
            out = io.StringIO()
            with redirect_stdout(out), mock.patch.object(history, "record", lambda b: None):
                watch.main(Settings(watch_seconds=25), box, argv, lambda line: None, sleep=lambda s: None, rounds=1)
            self.assertIn(want, out.getvalue())


def stat_mode(st):
    return st.st_mode & 0o777


if __name__ == "__main__":
    unittest.main()
