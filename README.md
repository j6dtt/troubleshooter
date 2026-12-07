# Tracer

Terminal chat with an AI model that can inspect Docker, Swarm, Kubernetes,
the host and app files, and fix things once you approve.

    you ── ./ts ── engine ── model (OpenAI-compatible URL)
                     ├─ look tools: run freely
                     └─ fix tools: ask you first

Full guide with examples: `./ts --help`.

`./ts` is two lines that start `src/troubleshooter/launcher.py` with the
host's `python3` (3.6 or newer). Everything is in `src/`, so an update is
`.py` files and `help.txt`, never `./ts` itself.

## Use

    cp compose.example.yaml compose.yaml   once; then edit its settings block
    docker compose up -d
    ./ts check     test every connection
    ./ts           chat
    ./ts tools     list what it can do

In the chat: `/context` lists and switches Kubernetes contexts, `/new` forgets the conversation, `/tools` lists tools, `/quit`
leaves, Ctrl-C stops an answer. A fix shows the exact command and runs only
if you type the word it shows, a different one each time. Piped input can
never approve.

## Fixes

The model never writes a command that runs. It picks one of a fixed set of
fixes and names the thing; Tracer builds the command and looks first.

- **Before it asks:** the thing must be there and the fix must do something.
  It refuses to delete a pod that has no controller or is the only ready one,
  to restart on top of a running rollout, and anything the cluster itself would
  refuse (asked with a server-side dry run). A refused fix says why.
- **The prompt** shows what it checked, the effect (what is down meanwhile),
  how to undo it, and the command.
- **After you type the word:** it looks once more and runs nothing if the thing changed. One
  change at a time per host or cluster. The fix is recorded before it runs.
- **Then it watches** for `fix-watch-minutes` (5) and says how it ended: fixed,
  not fixed, a new problem appeared, or not settled yet. A fix that did not
  help is not run a second time.
- `/fixes` lists the fixes with who approved each and how it ended
  (`logs/fixes/<host>.jsonl`). `/undo` puts back the last start, stop, scale,
  rollback or uncordon; a restart or a deleted pod has nothing to put back.
- **Roll back a deployment:** when a rollout broke it, the version before is
  put back. The prompt lists what goes back (images first, secrets masked) and
  says that ConfigMaps, secrets and data do not. It passes over a version that
  was only restarted, and notes when Helm, Argo CD, Flux or kapp decides the
  version.
- **Uncordon a node:** lets a node that was left cordoned take pods again.
  Refused when it was cordoned minutes ago, is not ready or under pressure, or
  is being taken away (a VKS upgrade or repair, the autoscaler, kured).
- **On another host:** on the hub, a container or Swarm fix can name another
  host. The hub sends which fix and which thing, never a command. The other
  host looks, builds the command, runs it once you approve, watches it and
  keeps its own record. `AGENT_KEY` therefore allows these fixes, not only
  looking; `allow-changes: "false"` on a host makes its agent refuse them.
- **Editing a file:** off until folders are named in `edit-dirs` (and mounted
  read-write under `/edit`). An edit replaces lines that are in a file exactly
  once; the whole diff is shown before the word. It is written in place as the
  file's owner, never as root, after a copy is saved; `/undo` puts the copy
  back. Settings files only unless `edit-code: "on"`. Never `.env`, keys,
  root's files or Tracer's own. It restarts nothing and never commits.
- **Applying a compose file:** a restart does not apply one. After Tracer's
  own edit of a compose file, it can make the container again from it
  (`docker compose up -d` for that one service), run by the host's own compose
  as the file's owner. Only Tracer's own edit is applied: a file changed by
  hand is refused, with the command to run yourself. It says what changes,
  never pulls or builds an image, and `/undo` puts back the file and the
  container together.
- **On the page:** only accounts named in `web-approvers` may run a fix; with
  none, the page looks only. The model can only prepare a fix there: a card
  with what was checked, nothing changed. **Review and run** looks again and
  shows a random word; the hub runs the fix only when that word comes back.
  `/fixes` on the Trace view lists them, with **Undo**. An auto-trace may
  prepare one fix for an approver; it never runs it.

Settings are in the block at the top of `compose.yaml`, your own copy of
`compose.example.yaml`. It is never in git, so host names and ports stay local.
Secrets go in `.env` (`LLM_API_KEY`, empty for vLLM).

A model server that wants a login first (OAuth client credentials): set
`llm-token-url`, and `llm-token-scope` if it asks for one, and put
`LLM_CLIENT_ID` and `LLM_CLIENT_SECRET` in `.env`. Tracer asks for an access
token, keeps it in memory, and asks again before it ends or when the model
server refuses it. `./ts check` shows the login and how long a token lasts.
The steps are in [docs/model-login.md](docs/model-login.md).

## Runbooks

`./ts learn /apps/myapp` drafts `runbooks/<host>/myapp.md` from the app's
source and what is running. Chat reads it when that app comes up. Each host
has its own folder. Every fact names its file:line, and a fact whose quoted
words aren't in the file is dropped. Review it, then change `Status: DRAFT`
to `Status: REVIEWED`. See `./ts --help`.
Log: `logs/<date>.log`, including every approval and refusal.

## What changed, watch and report

- **What changed:** the state is written down every 5 minutes: Docker all the
  time in the background, Kubernetes while a chat or `./ts watch` is open
  (images, replica counts, restarts, nodes, configmap versions, containers,
  VKS machines and VMs). Ask "what changed in the last 2
  hours?" to compare then with now. Snapshots are in the log folder under
  `snapshots/`: compressed, kept 7 days, never more than 50 MB in all (the
  oldest go first), with no settings values or Secrets.
  The page's log holds only what could explain a problem, one line per thing.
  Its times are Docker's or Kubernetes' own where they keep one; "new" must be
  proven by the cluster's own made-time, and a list that could not be read is
  unknown, never "gone". What rewrites itself all day (system namespaces'
  settings, kapp's notes) is left out; `./ts --help` has the full rules.
- **Earlier problems:** asked "what was the last issue?", the model reads
  Tracer's own record: what the watch found, when it cleared, the cause its
  trace found and the fixes that were run. (Docker keeps only its last 256
  events, which health checks fill in minutes.)
- **The watch** looks every `watch-seconds` (20), and the page reads what it
  saw every 10 seconds.
- **`./ts watch`:** checks health every `watch-seconds` (`--every N` to change) and
  prints only what is NEW or OK AGAIN. No model is used. Leave it running to
  always have a history for "what changed".
- **`/report`:** in a chat, writes up the findings as an incident report and
  saves it in the log folder under `reports/`, named after the problem as a
  case is.
- **`/case`:** when a problem is solved, saves a short note (symptom, cause,
  fix, how to recognise it) after you confirm it. Later chats search these
  first and still check the live system. Notes are in `runbooks/_cases/<host>/`,
  shared by every host that runs from the same folder; edit or delete the
  files to correct them.

## Several hosts and the web page

Every host runs the same code from one shared folder. One setting, `hub-host`,
names the hub; the hosts in `agent-hosts` are agents.

    browser ── https ── HUB: the page, the Kubernetes watch and
                        history, its own Docker and host
                         │  encrypted, shared key, hub only
                        AGENTS: their own Docker, host and app files

- **Agents** listen on `agent-port` (8001) and answer only the hub: the fixed
  read tools, and a named fix of their own Docker or Swarm once a person
  approved it at the hub (see Fixes). No Kubernetes, no shell.
- **`./ts setup`** makes the shared key and the certificate once; they go to
  `.env` and `certs/` and are never shown.
- **The page** is at `https://<hub>:<web-port>` (9001). Everyone may look;
  only accounts in `web-approvers` may run a fix (see Fixes). Accounts:
  `./ts user add NAME`, kept in `.env` as hashes.
- **Your own certificate for the page:** `./ts setup --web-cert CERT KEY`, so
  browsers don't warn. Hosts keep talking to each other with the one
  `./ts setup` made.
- **`./ts` on the hub** can look at the other hosts ("why is relay unhealthy
  on host-02?") and fix a container or Swarm service there. On an agent host
  it sees only that host.
- **Docker only:** `kubernetes: "off"` removes every cluster tool and mention.

The page's files live in `webpage.py`, so an update is `.py` files only, and
nothing is loaded from the internet.

## Kubernetes and VKS

Log in as usual, then run `./ts`. It starts on your current kubectl context
and can reach every context in your kubeconfig:

    you log in ── kubectl proxy per context ── ./ts ── clusters
                  (host, only while the chat is open)

In the chat, `/context` lists contexts (`*` = active, with whether each login
works) and `/context NAME` switches. You can also just ask: "switch to the
Supervisor". Switching lasts for this chat only and never changes your
kubeconfig or other terminals. The prompt shows the active context, and every
approval names it.

`/context` marks a Supervisor context ("supervisor"). That is where VMware
keeps each VKS cluster, its machines and their VMs. Ask "why is node X
missing?" or "is the upgrade stuck?" from any context: `vks_cluster_health`
finds the Supervisor itself and lists only what is not ready, with VMware's
reason. For storage, `vks_volume_check` follows a claim (PVC) from its pod to
the volume, the attach, and the Supervisor's side. See [ROADMAP.md](ROADMAP.md) for what comes next.

Contexts can be workload clusters or the Supervisor, with your permissions. If
a login is refused, log in again in another terminal; no restart needed. New
contexts appear the next time you run `./ts`. Needs kubectl on this host.

While the chat is open, anyone logged in to this host can reach those local
proxy ports and act as you. The app blocks Secrets and system namespaces, but
Kubernetes only limits it to your own rights. `pod_check` is not available
through the proxy.

**On shared hosts, or for tight limits:** put a
kubeconfig per cluster in `./kube`, using `scripts/make-kubeconfig.sh <name>
[--look-only]`. This makes a service account, and Kubernetes itself refuses it
Secrets and anything outside `k8s/*.yaml`. To cut access: `kubectl delete
namespace troubleshooter`.

### Renewing logins: `./ts login`

A `kubectl vsphere login` token lasts about 10 hours. `./ts login` reads the
logins already in your kubeconfig (each Supervisor, its vSphere namespaces,
each VKS cluster), asks for your password once, and logs in to each again.
Your current context is kept, and the page shows the new logins within a
minute. The password goes to kubectl only, in its environment; it is never
stored. A refused password stops it at once, so it is tried one time only.

Two hours before a login ends, its card and the top bar say "login ends in
50 min", and `./ts` says so when it starts.

### A login that does not expire (workload clusters)

A `kubectl vsphere login` token lasts about 10 hours; then the cards say
"login expired". `scripts/make-kubeconfig.sh` gives Tracer its own account
inside a cluster instead. Its token is a secret in that cluster, with no
vSphere time limit: it works until you delete it.

    you: logged in to the cluster as admin
      |  scripts/make-kubeconfig.sh NAME --look-only
      v
    in the cluster:  namespace, service account,
                     token and role "troubleshooter"
    on this host:    kube/NAME.yaml (mode 600)
      |
      v
    the page and ./ts both read ./kube

Once per workload cluster:

    kubectl vsphere login --server=<supervisor> \
      --tanzu-kubernetes-cluster-namespace <namespace> \
      --tanzu-kubernetes-cluster-name <cluster>
    kubectl config use-context <cluster>
    scripts/make-kubeconfig.sh <cluster> --look-only
    ./ts check

- `--look-only`: get, list and watch on pods, logs, events, nodes, workloads
  and storage in every namespace (`k8s/look.yaml`). No Secrets, no changes.
- Without it, the fix rights too (`k8s/fix.yaml`): delete a pod, exec, restart,
  scale and roll back, and uncordon a node, for fixes you approve in `./ts` or,
  as an approver, on the page.
- Nothing runs in the cluster: no pod and no image, so it works air-gapped.
- Name it after the cluster: a file in `./kube` wins over a context of the
  same name in `~/.kube`, so the card stays the same.
- `kube/NAME.yaml` holds the token: keep the folder readable only by you.
- It needs `scripts/make-kubeconfig.sh`, `k8s/look.yaml` and `k8s/fix.yaml`
  on the host where you run it.
- It covers what is inside the cluster. VKS health (machines, paused,
  version) is asked through the Supervisor login, which still expires.
- To cut access: `kubectl delete namespace troubleshooter` on that cluster.

Cluster nodes are VMs: the `host_` tools see only the Docker host running this.

## Safety

- It never runs shell commands, but it can suggest them. Commands it suggests
  are not checked by anything: read them before you run them.
- `llm-verify-tls` turns the model server's certificate check on or off. It is
  off by default, so traffic to the model can be intercepted on that network.
- No shell tool. Each tool runs one fixed command with checked arguments.
- Masked before the model, screen or log: passwords, keys, tokens.
- Never read: Kubernetes Secrets, `.env`, key files, anything outside
  `file-roots`.
- `protected-names` can't be changed, even if approved: by default the
  system namespaces, including `vmware-system-*`.
- `allow-changes: "false"` removes the fix tools.
- Masking is pattern-based, and the Docker socket and kubeconfig give this
  container admin rights on Docker. Treat access to `./ts` as Docker admin
  access. On clusters, `k8s/*.yaml` sets the real limit.

The model can be wrong. Check its evidence before approving a fix.

## Air-gapped install

    scripts/make-bundle.sh      on dev: tests, then dist/*.tar

The bundle script stops if Trivy finds any HIGH or CRITICAL issue in the image.
Copy the tar over and follow `INSTALL.txt` inside. It has no model weights
and no secrets, and pulls nothing at install or run time.

## Tests

    PYTHONPATH=src python3 -m unittest discover -s tests

## Layout

- `src/troubleshooter/tools.py`: every tool and its argument checks
- `engine.py`: conversation loop, no terminal code (a web page can reuse it)
- `cli.py`: the terminal; `llm.py`: model client; `redact.py`: masking
