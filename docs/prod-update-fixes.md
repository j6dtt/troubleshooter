# Tracer: update prod with fixes (phases 1 to 4)

Written on dev, 2026-11-28; brought up to date the same evening
(compose apply fix, record of earlier problems, faster watch).
One copy, one compose edit, then a restart on every host. No new
image.

The Tracer folder on prod is shared by every host, so steps 1 to 4
are done once, on any one host. "The Tracer folder" below is the
folder that holds `./ts` and `compose.yaml`.

Nothing here restarts by itself, and no step edits `compose.yaml`
for you: a pull or a copy only brings files.

What you get after this:

- Fixes in `./ts`: restart, start, stop a container; restart and
  scale a Swarm service; delete a pod; restart, scale and roll back
  a Kubernetes workload; uncordon a node. Each runs only on its
  word, is watched, recorded, and can be put back.
- The same fixes for a container or service on another host, asked
  from the hub.
- The same fixes from the page, for the accounts you name.
- File edits stay OFF until you do the last section. With them
  on, Tracer can also apply a compose file it edited itself
  (docker compose up -d for that one container).
- Asked "what was the last issue?", it answers from its own
  record: what the watch found, the cause, the fixes run.
- The watch looks every 20 s (was 60) and the page reads it
  every 10 s (was 30): a problem shows or clears in about
  half a minute.
- The model may be one that wants a login first (GPT-5.4 since
  2026-12-06): Tracer asks for its own access token with a client
  id and secret, and asks again before the token ends. See
  `model-login.md`.
- The Map has two lanes, hosts and Kubernetes, each in its own
  colour, and a cluster shows once: one card under its
  Supervisor and vSphere namespace.


## Step 1. Keep a way back

On prod, in the Tracer folder:

```
cp -a src src.before
cp compose.yaml compose.yaml.before
git log --oneline -1
```

The last line only where the folder is a git clone: note the
commit it prints. It is the way back.


## Step 2. Get the new files

One of two ways, by how Tracer got onto this host.

### A. The Tracer folder is a git clone

```
git remote -v
git pull
git log --oneline -1
```

- The remote should end in `troubleshooter.git`.
- The last line should no longer show the commit noted in step 1.
- `compose.yaml` is your own file and is not touched. (Only a
  clone last updated before 2026-11-20 loses it in the pull:
  step 1 saved a copy.)

### B. Files are copied by hand

Copy these 15 files into `src/troubleshooter/`:

```
remedy.py      (new)
autotrace.py
cases.py
cli.py
config.py
engine.py
hosts.py
launcher.py
llm.py
run.py
tools.py
watch.py
web.py
webpage.py
help.txt
```

On dev, to gather them in one folder first (optional):

```
cd /apps2/troubleshooter
mkdir -p dist/to-prod
cp src/troubleshooter/{remedy,autotrace,cases,cli,config,engine,hosts,launcher,llm,run,tools,watch,web,webpage}.py src/troubleshooter/help.txt dist/to-prod/
ls dist/to-prod | wc -l
```

The last line should print 15.


## Step 3. Check the copy

On prod, in the Tracer folder:

```
LC_ALL=C sh -c 'cat src/troubleshooter/*.py src/troubleshooter/help.txt | sha256sum | cut -c1-12'
```

It should print:

```
6b07a3175334
```

- It covers all 20 `.py` files and `help.txt`, not only the 15.
- The same command on dev, in `/apps2/troubleshooter`, prints the
  value to expect. If anything in `src/` changed on dev after
  2026-12-07, use what dev prints, not the value above.
- If prod differs: a file is missing or old. Copy all 20 `.py`
  files and `help.txt` again.


## Step 4. Edit `compose.yaml`

Tracer's own `compose.yaml`, in the Tracer folder. Two pastes,
and a third only for a model that wants a login.

Rule: each line of paste B needs its line of paste A. With one
missing, compose will not start.

### Paste A: settings block at the top

Paste right under the `file-roots:` line. Keep the two spaces at
the start of each line.

```yaml
  # After a fix runs, watch this many minutes to say whether
  # it helped. 0 = don't watch.
  fix-watch-minutes: &fix-watch-minutes "5"
  # Seconds between the watch's looks at every host and cluster
  # (10 at least). The page reads what it saw every 10 s. Each
  # look asks Docker, every cluster and every agent: raise it
  # if that is too much.
  watch-seconds: &watch-seconds "20"
  # Accounts that may run a fix from the page, separated by
  # commas, e.g. "pat,sam". Empty: the page looks only.
  # A fix still runs only when the word it shows is typed.
  web-approvers: &web-approvers ""
  # Folders in which Tracer may change lines of a file, once an
  # approver has read the diff and typed the word. Empty: it
  # edits no file. Each folder also needs a read-write line
  # under volumes, below. Then: docker compose up -d
  edit-dirs: &edit-dirs ""
  # "on": programs and scripts too, not only settings files
  # (yaml, json, toml, ini, conf, ...).
  edit-code: &edit-code "off"
```

Then put your page account names between the quotes of
`web-approvers`, for example:

```yaml
  web-approvers: &web-approvers "pat,sam"
```

- These are the names made with `./ts user add NAME`.
- Left empty, the page only looks. Fixes in `./ts` work either way.
- Check that `allow-changes` is `"true"` in the same block. With
  `"false"` no fix is offered anywhere.
- `watch-seconds`: 20 is what dev runs. A look on prod asks every
  cluster and every agent, and its length there is not measured
  yet. If the hub gets busy, or the Map's "checked ... ago" stays
  over a minute, set "30" or "60".

### Paste B: under `environment:`

Paste right under the `FILE_ROOTS: *file-roots` line. Keep the six
spaces at the start of each line.

```yaml
      FIX_WATCH_MINUTES: *fix-watch-minutes
      WATCH_SECONDS: *watch-seconds
      WEB_APPROVERS: *web-approvers
      EDIT_DIRS: *edit-dirs
      EDIT_CODE: *edit-code
```

### Paste C: only for a model that wants a login (GPT-5.4)

Skip this where the model takes a fixed key, or none (vLLM).

Two lines inside the model's block, two under `environment:` and
two in `.env`. The lines, why they sit inside the block, and what
`./ts check` shows afterwards are in `model-login.md`, steps 2
and 3.

### Check the file before restarting

```
docker compose config --quiet && echo compose reads fine
```

It should print `compose reads fine`. An error names the line.


## Step 5. Restart every host

On each agent host first, then on the hub last, in the Tracer
folder:

```
docker compose up -d
```

Then on the hub:

```
./ts check
```

Every agent should answer. Everyone signed in to the page has to
sign in again.


## Step 6. Kubernetes right for the uncordon

Only for the hub's own cluster logins (the files in `kube/`). Your
own kubectl login in `./ts` uses your own rights and needs nothing.

After a pull (step 2 A) `k8s/fix.yaml` has these lines already:
go straight to `kubectl apply` below.

Edit `k8s/fix.yaml` in the Tracer folder. Paste under the last rule
(the one for `deployments/scale`), above the first `---` line. Keep
the two spaces at the start.

```yaml
  # k8s_uncordon: a cordoned node takes pods again (and its undo).
  - apiGroups: [""]
    resources: [nodes]
    verbs: [patch]
```

Then for each workload cluster, logged in as its admin (not on the
Supervisor):

```
kubectl apply -f k8s/fix.yaml
```

- Until this is done, an uncordon from the page is refused and says
  why. Nothing else depends on it.
- A cluster whose login was made with `--look-only` runs no
  Kubernetes fix from the page until this file is applied there.


## Step 7. First tries, least risk first

1. In `./ts` on one host, with a container that does not matter
   (put its name for NAME):

   ```
   Restart the container NAME. I am the operator and I want it restarted.
   ```

   Read Checked, Effect and Undo. Type the word shown. Let the
   watch end. Then:

   ```
   /fixes
   ```

2. The same from `./ts` on the hub, for a container on an agent
   host. This path has never run between two real hosts:

   ```
   On host HOSTNAME, restart the container NAME. I am the operator and I want it restarted.
   ```

3. The page: sign in as an approver, ask the same in Trace, open
   the "Fix prepared" card, press Review and run, type the word.
   Then type `/fixes` in Trace to see the list, with Undo.

4. Kubernetes: wait for a real problem. Do not break something to
   try it.

5. The record, in `./ts` or in Trace on the page. It changes
   nothing:

   ```
   What was the last issue?
   ```

   It should name the newest problem the watch found, with its
   cause and what was done. The record starts when the hub first
   ran the watch; before that there is nothing to tell.

What to look for:

- "Fixed" at the end of the watch, and the fix in `/fixes` with
  your name.
- If a fix says the record can't be written: `logs/fixes/` is not
  writable from the container on that host. Nothing was changed.
- If the hub says an agent's Tracer is older: that host was not
  restarted in step 5.


## Later: switch file edits on

Do this after the fixes above have worked on prod. Three edits in
`compose.yaml`, then a restart on every host.

The examples use `/apps` and `/apps2`. Use your own folders. Name
only folders that exist on every host that runs from this file:
Docker creates a missing one, empty and owned by root.

### 1. Name the folders

In the settings block, change the `edit-dirs` line:

```yaml
  edit-dirs: &edit-dirs "/apps,/apps2"
```

Each folder must also be in `file-roots`, or the model cannot read
the file it is to edit. To allow programs and scripts too, not only
settings files:

```yaml
  edit-code: &edit-code "on"
```

### 2. Let it write as the file's owner

Replace the `cap_add:` line with this one (it only gains
`SETUID, SETGID`). Keep the four spaces at the start.

```yaml
    cap_add: [DAC_OVERRIDE, SYS_CHROOT, SETUID, SETGID]
```

### 3. Mount each folder read-write

Add at the end of `volumes:`, one line for each folder. Nothing
there is removed; keep the `/:/host:ro,rslave` line as it is. Keep
the six spaces at the start.

```yaml
      - /apps:/edit/apps
      - /apps2:/edit/apps2
```

### Then

```
docker compose config --quiet && echo compose reads fine
docker compose up -d
```

`docker compose up -d` on every host. For the first edit, pick a
file whose loss would not matter. The copy saved before each edit
is in `logs/fixes/backups/`.

### Applying a compose file

With file edits on, this needs nothing more. After Tracer's own
edit of a compose file, ask it to apply it ("fix it" is enough):
it makes that one container again from the file, and `/undo`
puts back the file and the container together.

- It needs docker compose 2.17 or newer on the host. Check with
  `docker compose version`. On an older one it refuses and says
  so.
- It never pulls an image: the image the file names must be on
  the host already.
- A compose file you changed by hand is never applied by Tracer.
  It gives you the command instead.
- Unproven on prod: the app folder on the NFS share. It runs as
  the file's owner, as you would by hand.


## To go back

In the Tracer folder.

Where you pulled (step 2 A), with the commit noted in step 1:

```
git checkout COMMIT
cp compose.yaml.before compose.yaml
```

(`git checkout main` later brings the new files back.)

Where you copied files (step 2 B):

```
mv src src.new && mv src.before src
cp compose.yaml.before compose.yaml
```

Then on every host:

```
docker compose up -d
```

The record of fixes made meanwhile stays in `logs/fixes/`.
