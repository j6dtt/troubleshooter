# Tracer: a model that wants a login first (GPT-5.4)

Written on dev, 2026-12-07. Tried on prod the same day: the new
login works, and a fixed key works as before.

This is for a model server that no longer takes a fixed key. A
client id and secret are sent to a token address, and the access
token that comes back is what the model server accepts.

Nothing changes for a model with a fixed key (`LLM_API_KEY`) or
with no key at all (vLLM): there `llm-token-url` stays empty.


## How it works

Before it asks the model, Tracer sends the client id, the secret
and the scope to the token address and gets an access token. It
keeps the token in memory and sends it with every call. It logs
in again a minute before the token ends, or as soon as the model
server refuses the token, and then sends the same call once more.

```
Tracer asks the model
   |
   v
token in memory, not near its end?
   | no                      | yes
   v                         |
POST id + secret + scope     |
  -> token address           |
  <- access token            |
   |                         |
   v <-----------------------+
call the model, "Bearer <token>"
   |
   +-- answer      -> done
   +-- 401 or 403  -> log in again,
                      same call once more,
                      then the error is shown
```

- The token is never written to a file and never shown: not in
  the log, not in `./ts check`, not in an error.
- The secret goes only to the token address.
- Each Tracer process logs in for itself, at its first call to
  the model: the hub (watch, auto-trace and page) as one, each
  `./ts` chat as one. A restart simply logs in again.
- Where the login server does not say how long a token lasts,
  Tracer uses the token until the model server refuses it.
- A token that lasts under two minutes is used for half its life.
- `./ts learn` on another model server (`learn-llm-url`) never
  gets this token.


## What you need

From whoever runs the model, usually as an example call:

- the token address (`url_token` in such an example)
- the scope (`scope`), if the login asks for one
- the client id and the client secret

What Tracer sends is the usual request: a POST with the form
fields `grant_type=client_credentials`, `scope`, `client_id` and
`client_secret`. The reply must be JSON with `access_token`.
`expires_in` (seconds) is used when it is there.


## Step 1. Get the new files

"The Tracer folder" is the folder that holds `./ts` and
`compose.yaml`. On prod it is shared by every host, so steps 1 to
3 are done once.

### A. The Tracer folder is a git clone

```
git pull
git log --oneline -1
```

`compose.yaml` and `.env` are your own files and are not touched.

If the pull stops with "Your local changes to the following files
would be overwritten": files were copied into the clone by hand
before. Put those aside, pull, and look:

```
git stash push -- src/troubleshooter
git pull
git status --short
```

The stash is a way back, nothing is lost. Once Tracer runs:
`git stash drop`.

### B. Files are copied by hand

The login is these four files, into `src/troubleshooter/`:

```
llm.py
config.py
cli.py
help.txt
```

The same commit also changed `autotrace.py` and `webpage.py`
(auto-trace). Copy those two as well, then check the copy with
step 3 of `prod-update-fixes.md`: it gives the value to expect.

No new image is needed.


## Step 2. Edit `compose.yaml`

Tracer's own `compose.yaml`. Two places.

### In the settings block, inside the model's block

Right under the `llm-model:` line of the model that wants the
login. Keep the two spaces at the start of each line.

```yaml
  llm-token-url:   &llm-token-url https://<login-host>/<path>/token
  llm-token-scope: &llm-token-scope "<scope>"
```

No scope: `llm-token-scope: &llm-token-scope ""`.

Every other model block in the file, commented out or not, gets
the same two lines with empty values, right under its own
`llm-model:` line:

```yaml
  llm-token-url:   &llm-token-url ""
  llm-token-scope: &llm-token-scope ""
```

Why inside the block: you switch models by commenting a block
out and another in. With the two lines inside, that is still all
there is to do. Left outside, the token of one model would be
sent to the server of the other.

For example, GPT-5.4 on and vLLM off:

```yaml
  # Prod: Nemotron 3 Super on vLLM (no key, no login).
  # llm-url:   &llm-url http://<vllm-host>:8000/v1
  # llm-model: &llm-model nvidia/nemotron-3-super-120b-a12b
  # llm-token-url:   &llm-token-url ""
  # llm-token-scope: &llm-token-scope ""
  # Prod: GPT-5.4 (a login: LLM_CLIENT_ID and
  # LLM_CLIENT_SECRET in .env).
  llm-url:   &llm-url https://<gpt-host>/v1
  llm-model: &llm-model gpt-5.4
  llm-token-url:   &llm-token-url https://<login-host>/<path>/token
  llm-token-scope: &llm-token-scope "<scope>"
```

### Under `environment:`

Right under the `LLM_MODEL: *llm-model` line. Keep the six spaces
at the start of each line.

```yaml
      LLM_TOKEN_URL: *llm-token-url
      LLM_TOKEN_SCOPE: *llm-token-scope
```

Rule: these two lines need the two lines above in whichever
model block is switched on. With one missing, compose will not
start.

`llm-verify-tls` decides for the login server too: with `"false"`
neither certificate is checked.


## Step 3. Edit `.env`

Two new lines, in the Tracer folder's `.env`:

```
LLM_CLIENT_ID=<the client id>
LLM_CLIENT_SECRET=<the client secret>
```

- No quotes, no spaces around `=`.
- The old `LLM_API_KEY` line may stay. It is not used while
  `llm-token-url` is set, and it is used again when it is empty.


## Step 4. Check the file and restart

```
docker compose config --quiet && echo compose reads fine
```

It should print `compose reads fine`. An error names the line.

Then on each agent host first, and on the hub last:

```
docker compose up -d
```

`.env` and the settings block are read when the container
starts, so a change to either needs this again.


## Step 5. See that it works

On the hub:

```
./ts check
```

Three lines to look for:

```
[ok] Model login: https://... (the token is good for 60 minutes)
[ok] Model server: https://...
[ok] Tool calling: 1.2 s
```

- `Model login` is new. It shows only where `llm-token-url` is
  set, and it says how long this login server's tokens last.
- `(it does not say how long the token lasts)` is fine too:
  Tracer then logs in again when a token is refused.

After that, each login is one line in the day's log
(`logs/YYYY-MM-DD.log`):

```
09:14:02 Logged in for the model and got a new access token, good for 60 minutes.
```

To see how often it logs in:

```
grep "Logged in for the model" logs/$(date +%F).log
```

The hub logs in about once per token life while it has traces or
questions to answer. Each `./ts` chat logs in when it first calls
the model.


## When something is wrong

`./ts check` says it on the `Model login` line. In a chat, or
under an auto-trace, the same words show as a notice.

- **`llm-token-url is set, but LLM_CLIENT_ID or LLM_CLIENT_SECRET
  is missing in .env.`**
  Add the lines (step 3), then `docker compose up -d`.
- **`The login server for the model refused (HTTP 401) ...`**
  The id, the secret or the scope is not what the login server
  expects. Its own words are at the end of the line.
- **`Not found (HTTP 404) at the login address ...`**
  `llm-token-url` is not the token address.
- **`Cannot reach the login server for the model at ...`**
  The address, the name lookup or the network. Try it from the
  host: `curl -sk -o /dev/null -w '%{http_code}\n' <token address>`
  (any number means it is reachable).
- **`... certificate failed the check ...`**
  Put the CA in `./certs` and set `llm-ca-file`, or set
  `llm-verify-tls` to `"false"`.
- **`The login server for the model had a problem (HTTP 503).`**
  Tracer waits and tries again by itself. If it gives up, the
  login server is down.
- **`The login server at ... answered without an access_token.
  It sent: ...`**
  The address answers, but not with a token. The names after
  "It sent" are what came back: show them to whoever runs it.
- **`The model server refused a fresh access token (HTTP 403)`**
  The login works, but this client may not use the model. Check
  the scope, or ask whoever gave you the client id.


## Switching models, and going back

- **To vLLM, or to a model with a fixed key:** switch the model
  block as always (step 2 put empty values in the other blocks),
  then `docker compose up -d`. No login is made.
- **Back to a fixed key on the same model:** set
  `llm-token-url` to `""`, keep `LLM_API_KEY` in `.env`, then
  `docker compose up -d`.
- **Back to the code before this change:** see "To go back" in
  `prod-update-fixes.md`.
