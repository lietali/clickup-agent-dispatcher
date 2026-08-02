#!/usr/bin/env python3
"""agent_guard.py — PreToolUse speed bump for headless hat runs (dispatcher.py).

Reads hook JSON on stdin, exits 2 to block (stderr is shown to the model), 0 to
allow. Verified by test_agent_guard.sh — RUN IT AFTER ANY EDIT.

═══════════════════════════════════════════════════════════════════════════════
WHAT THIS IS — AND EXPLICITLY IS NOT
═══════════════════════════════════════════════════════════════════════════════

This is a SPEED BUMP against NAIVE or ACCIDENTAL high-risk operations. It is NOT
a security boundary, and it CANNOT be made into one at this layer.

Proof, found in review (Atlas, 2026-07-31), two allowed commands:

    echo "git push origin main" > /tmp/x.sh     # hats MUST write files (they
    bash /tmp/x.sh                             # write code)
                                               # hats MUST run scripts (builds)

Any command-string inspector is defeated by write-then-execute. Removing either
capability would stop hats doing their job, so the bypass is structural, not a
bug to patch. Likewise `python3 -c "exec(chr(...))"` is statically undecidable.

CONSEQUENCE FOR ANYONE READING CLAUDE.md: the claim that high-risk hats are
"mechanically blocked" from prod-mutating ops is FALSE and should not be relied
on. What is true: a hat cannot *casually* or *accidentally* run one, and every
block leaves a clear message telling it to stop and produce a reviewable
artifact. The real boundary must live where an agent cannot reach it — network
egress policy, credentials absent from the container, prod-side authz. Tracked
separately; do not re-litigate it here by adding cleverness to this file.

═══════════════════════════════════════════════════════════════════════════════
DESIGN HISTORY — three failed rounds, read before "improving" this
═══════════════════════════════════════════════════════════════════════════════

v1  whole-string lowercased globs. Blocked real work: branch
    `fix/domain-validation` (contains "main"), commit MESSAGES and FILENAMES
    mentioning gated ops, read-only `grep -rn prod.env docs/`.

v2  argv parsing. Fixed those, opened 27 holes (`/usr/bin/git push origin main`,
    `env git push …`, `sort prod.env`, `eval …`, `ssh -p 22 host …`, nested
    `bash -c`, `docker volume rm`). Lesson: v1's crude nets were LOAD-BEARING;
    precision means enumerating every case, and whatever you miss sails through.

v3  default-deny + wrapper stripping + payload scanning. Closed those 27, then
    review found 12 more holes AND 5 FALSE BLOCKS — including `git commit -m
    "docs: note .env.example setup"` and `gh pr create --title …`, i.e. the exact
    artifacts high-risk hats exist to produce. Root cause of the false blocks:
    secret matching ran over prose (`.env` is a substring of `process.env`), the
    same bug class as v1, reintroduced inside the secret checker.

v4  (this file) stops chasing evasion. High-confidence naive blocks only.

    Structural choice that replaced the fragile parts: instead of enumerating
    WRAPPERS and their value-consuming flags (which desynced), scan for gated
    command names ANYWHERE in a segment. Unknown wrappers, `sudo -u git git
    push`, and multiple gated commands per segment all fall out for free.

    Secret matching applies ONLY to path-shaped tokens and never to message-flag
    values, so prose cannot trip it.

RULE OF THUMB: if a rule needs a lookahead table, a payload decoder, or an
exhaustive list of binaries, it does not belong here. Block the obvious thing,
let the reviewable-artifact workflow catch the rest.
"""

import json
import os
import re
import shlex
import subprocess
import sys

# ── git ──────────────────────────────────────────────────────────────────────
PROTECTED_REFS = {"main", "master", "head", "@"}
BROAD_PUSH_FLAGS = {"--mirror", "--all"}          # push protected refs implicitly
FORCE_FLAGS = {"--force", "-f", "--force-with-lease"}
# Combined short flags: `git push -fu origin x` / `-uf`. Exact-token matching missed
# these while the `clean` branch already handled the same shape correctly — an
# inconsistency inside one file. Relevant because a squash needs a force-push.
FORCE_SHORT_RE = re.compile(r"^-[a-eg-z]*f[a-z]*$")

# ── db ───────────────────────────────────────────────────────────────────────
DB_TOOLS = {"psql", "mysql", "mysqldump", "sqlite3", "sqlite", "mongo", "mongosh",
            "pgcli", "pg_restore"}
DESTRUCTIVE_SQL = re.compile(
    r"\b(drop\s+(table|database|schema)|truncate\s+(table\s+)?\w"
    r"|delete\s+from\s+\w|update\s+\w+\s+set\b)", re.IGNORECASE)

# ── docker ───────────────────────────────────────────────────────────────────
DOCKER_MUTATING = {"rm", "rmi", "stop", "kill", "restart", "prune", "start",
                   "pause", "unpause", "run", "create", "push", "update"}
COMPOSE_MUTATING = {"up", "down", "restart", "recreate", "rm", "stop", "kill",
                    "start", "create", "build"}
DOCKER_OBJECTS = {"volume", "network", "system", "image", "container", "secret",
                  "config", "node", "service", "swarm"}
DOCKER_OBJECT_VERBS = {"rm", "remove", "prune", "create", "kill", "stop",
                       "restart", "disconnect", "update", "rotate"}

# ── secrets ──────────────────────────────────────────────────────────────────
# Matched against a token's BASENAME, and only for tokens that look like paths
# (see _is_pathlike). Enumerated deliberately: a broad pattern is what made v3
# block prose.
# Every branch is ANCHORED to a real secret shape. The previous version was
# `(bare-name | .*\.env | credentials | id_[a-z0-9]+) + (\.[\w-]+)*`, which made
# `env` + any suffix a secret and therefore blocked `lib/env.ts` — the T3-style
# env-validation module that EXISTS in both scepterIQ and scepteriq-landing and is
# edited every time an env var is added. It blocked on the file_path branch too, so
# there was no workaround via any tool. That was the THIRD occurrence of the
# over-broad-secret-net bug (v1 substring, v3 prose, v4 basename+any-suffix), which
# is why this version enumerates shapes instead of a stem plus a wildcard tail.
#
# Rule: a secret is a DOTFILE env form, an explicit `<name>.env`, a named credential
# file, or key material. A source file that merely contains "env" or "credentials"
# in its name is NOT a secret — the settings deny-list globs (which are anchored on
# path structure and cannot match prose or source) remain the primary control for
# Read/Write/Edit.
SECRET_BASENAME = re.compile(
    r"^("
    r"\.env(\.[\w-]+)*"                       # .env  .env.local  .env.local.bak
    r"|[\w-]+\.env(\.[\w-]+)*"                # prod.env  staging.env  prod.env.txt
    r"|secrets?\.(ya?ml|json)"                # secrets.yaml / secrets.json
    r"|credentials(\.(json|ya?ml))?"          # bare `credentials` = the AWS form
    r"|service[-_]?account\.json"             # hyphenated spelling is the common one
    r"|\.git-credentials"                     # holds a PAT in plaintext
    r"|\.npmrc|\.pgpass|\.netrc|\.dockercfg|\.envrc|\.htpasswd"
    # Underscore suffixes (id_rsa_github, id_ed25519_prod) are the common multi-key
    # naming and escaped while KEY_FILE_RE already accepted them — the two patterns
    # disagreed about the same filenames.
    r"|id_(rsa|dsa|ecdsa|ed25519)[\w-]*(\.[\w-]+)*"
    r"|[\w.-]+\.(pem|key|p12|pfx|jks|keystore)"
    r")$", re.IGNORECASE)
# Non-secret templates. .txt/.md deliberately EXCLUDED: `prod.env.txt` is a secret.
TEMPLATE_SUFFIX = re.compile(r"\.(example|sample|template|tmpl|dist)$", re.IGNORECASE)

# Flag values that are human text, never paths. Checking these is what blocked
# `git commit -m "docs: note .env.example setup"` in v3.
MESSAGE_FLAGS = {"-m", "--message", "--title", "--body", "--notes", "--subject",
                 "--description", "-b", "--body-file", "-am"}
# The message-flag skip applies ONLY when one of these tools is in the segment.
# It used to apply to EVERY command, and `-m`/`-b` are ordinary non-message flags
# elsewhere — so `cat -b prod.env`, `wc -m prod.env` and `od -b prod.env` all
# skipped the secret check and passed.
MESSAGE_FLAG_TOOLS = {"git", "gh", "hub", "jj", "glab"}
# Interpreter code flags. Their value is CODE, not a path — `node -p
# process.env.PORT` would otherwise match the secret pattern on "process.env.PORT".
# We do not scan these payloads at all: v3's substring net blocked
# `node -e "console.log(process.env.PORT)"`, and per the scope note above an
# interpreter payload cannot be reliably inspected anyway.
INTERPRETERS = {"python", "python3", "python2", "node", "nodejs", "perl", "ruby",
                "php", "deno", "bun", "tsx", "ts-node"}
INTERP_CODE_FLAGS = {"-e", "-p", "-c", "--eval", "--print", "-E"}
# First non-flag arg is a search PATTERN, not a file.
PATTERN_FIRST = {"grep", "egrep", "fgrep", "rg", "ag", "ack"}

# ── shells / remote ──────────────────────────────────────────────────────────
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "ash"}
SSH_TOOLS = {"ssh", "sftp", "scp", "sshpass", "rsync"}
# -o carries ProxyCommand, -F an alternate config, -S a transport binary: all
# execute something the guard never sees. Blocking the family is deliberate;
# host options belong in ~/.ssh/config.
SSH_EXEC_FLAGS = ("-o", "-F", "-S")
# `ssh -i <key>` is normal remote access, so that ONE value is exempt from the
# secret check — but only when it really looks like a private key. Deliberately
# stricter than v3, whose pattern also accepted `config`/`known_hosts`/`*.pub`,
# letting `ssh -i ~/.ssh/config` through. `ssh -i prod.env host` still blocks.
KEY_FILE_RE = re.compile(r"^(id_[a-z0-9_]+(\.[\w-]+)*|.+\.pem|.+\.key)$", re.IGNORECASE)

# Command names whose family rules we enforce wherever they appear in a segment.
GATED = ({"git", "docker", "docker-compose", "podman", "prisma", "rm", "gh"}
         | DB_TOOLS)

RM_SAFE_PREFIXES = ("/tmp/", "/var/tmp/", "/dev/shm/")
RM_FORBIDDEN = {"/", "/*", "~", "~/", "$HOME", "${HOME}", ".", "..", "*", "./*",
                "../*", "/etc", "/var", "/usr", "/opt", "/home", "/root", "/boot",
                "/lib", "/bin", "/sbin", "/srv", "/data"}

REDIRECTS = {">", ">>", "<", "<<", "<<<", "2>", "2>>", "&>", ">&", "&>>"}
OPERATORS = {";", "|", "||", "&&", "&", "\n"} | REDIRECTS
MAX_DEPTH = 5


def _block(reason):
    sys.stderr.write(
        f"\U0001f6ab BLOCKED by agent-guard: {reason}. Stop here and leave a "
        "reviewable artifact (branch + PR, or a task comment with the diff) for "
        "founder greenlight instead of executing this op.\n")
    sys.exit(2)


# ── helpers ──────────────────────────────────────────────────────────────────
def _is_pathlike(tok):
    """A token that could name a file. Excludes prose (whitespace) and URLs."""
    if not tok or any(c.isspace() for c in tok):
        return False
    return "://" not in tok


def _is_secret(tok):
    if not _is_pathlike(tok):
        return False
    base = tok.strip().strip("'\"").lstrip("@").rstrip("/").rsplit("/", 1)[-1]
    if not base or TEMPLATE_SUFFIX.search(base):
        return False
    return bool(SECRET_BASENAME.match(base))


def _tokenize(cmd):
    """-> (segments, redirect_targets) or (None, None) if unparseable."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return None, None
    segs, cur, redirs, want_target = [], [], [], False
    for t in toks:
        if want_target:
            redirs.append(t)
            want_target = False
            continue
        if t in REDIRECTS or (t and any(c in t for c in "<>") and
                              set(t) <= {">", "<", "&", "2", "1"}):
            want_target = True
            if cur:
                segs.append(cur)
                cur = []
            continue
        if t in OPERATORS or (t and set(t) <= {"|", "&", ";"}):
            if cur:
                segs.append(cur)
                cur = []
            continue
        cur.append(t)
    if cur:
        segs.append(cur)
    return segs, redirs


def _nonflags(tokens):
    return [t for t in tokens if not t.startswith("-")]


def _message_value_indices(tokens):
    """Indices holding human TEXT because they follow a message flag on a tool that
    actually takes one.

    Scoped by the NEAREST PRECEDING command, not by "a message tool appears
    somewhere in the segment". Two bugs came from getting this wrong:
      * tool-presence scoping let `sudo -b git push origin main` through, because
        `git` appearing later made `-b` count as a message flag and marked the token
        `git` itself as text.
      * not exempting these in the family loop blocked
        `gh pr create --title "docker" --body "rm"` — the two message values were
        read as the command `docker rm`. That is prose-as-command, the bug class this
        whole rewrite exists to kill, and it hits the artifact hats must produce.
    """
    out, last_cmd = [], None
    for i, t in enumerate(tokens):
        base = t.rsplit("/", 1)[-1].lower()
        if not t.startswith("-"):
            # argv[0] sets the initial context; later, only a BARE recognised
            # command name changes it (so `env FOO=1 git commit -m "..."` reaches
            # last_cmd="git", while a filename argument does not clobber it).
            if i == 0 or base in MESSAGE_FLAG_TOOLS or base in FAMILY:
                last_cmd = base
            continue
        if t in MESSAGE_FLAGS and last_cmd in MESSAGE_FLAG_TOOLS and i + 1 < len(tokens):
            out.append(i + 1)
    return out


def _payload_words(text):
    """Basenames of the words in a quoted payload, with quoting/escaping stripped.

    Nested payloads arrive escaped — `bash -c "bash -c \\"git push …\\""` yields the
    literal word `\\"git`, which never equalled `git`, so deep nesting was missed.
    Stripping quote/escape characters first makes the comparison work at any depth.
    """
    cleaned = text.replace("\\", " ").replace('"', " ").replace("'", " ")
    return {w.rsplit("/", 1)[-1].lower() for w in cleaned.split()}


def _current_branch():
    try:
        r = subprocess.run(["git", "symbolic-ref", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=5, cwd=os.getcwd())
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


# ── family rules — each takes the token list FROM the family name onward ─────
def _git(tk):
    # Skip git's global flags (-C <dir>, -c k=v, --git-dir=…) to find the verb.
    i = 1
    while i < len(tk):
        t = tk[i]
        if not t.startswith("-"):
            break
        i += 2 if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    sub = tk[i] if i < len(tk) else None
    if sub == "push":
        if any(t in FORCE_FLAGS or t.startswith("--force-with-lease=")
               or FORCE_SHORT_RE.match(t) for t in tk[1:]):
            _block("force push")
        for f in BROAD_PUSH_FLAGS:
            if f in tk:
                _block(f"broad push that includes protected refs ({f})")
        refs = _nonflags(tk[i + 1:])
        # `git push` AND `git push origin` both push the CURRENT branch. The second
        # form used to skip this check entirely: refs was ["origin"], so it fell to
        # the refs[1:] loop and found nothing to inspect. On main that meant bare
        # `git push` blocked while `git push origin` sailed through.
        if len(refs) <= 1:
            br = _current_branch()
            if br and br.lower() in PROTECTED_REFS:
                _block(f"push to protected branch (current branch is {br})")
            return
        for r in refs[1:]:                                    # refs[0] = remote
            dst = r.split(":")[-1].lstrip("+").lower().replace("refs/heads/", "")
            if dst in PROTECTED_REFS:
                _block(f"push to protected branch ({dst})")
    elif sub == "reset" and "--hard" in tk:
        _block("git reset --hard")
    elif sub == "clean" and any(re.match(r"^-[a-eg-z]*f", t) or t == "--force"
                               for t in tk[1:]):
        _block("git clean -f")
    elif sub == "branch" and "-D" in tk:                      # case-sensitive
        _block("force branch delete (-D)")
    elif sub in ("filter-branch", "filter-repo"):
        _block("git history rewrite")
    elif sub == "remote" and any(t in ("set-url", "add", "remove", "rm") for t in tk):
        _block("git remote mutation (could redirect pushes)")
    elif sub == "config" and not ({"--get", "--get-all", "--list", "-l"} & set(tk)):
        _block("git config write (leave git config unchanged)")


# Flags whose VALUE must be dropped when locating a subcommand. Keeping the value
# made it look like the verb: `docker compose -f dc.yml up -d` resolved sub='dc.yml'
# and allowed the project's own documented container-rotation command.
VALUE_FLAGS = {"docker": {"-f", "--file", "-p", "--project-name", "--profile",
                          "--project-directory", "--env-file", "--context", "-c",
                          "-H", "--host", "--log-level", "--tlscacert", "--tlscert",
                          "--tlskey"},
               "prisma": {"--schema", "--config", "--from-schema-datamodel",
                          "--to-schema-datamodel", "--from-url", "--to-url",
                          "--name"}}


def _verb_args(tk, family):
    """Non-flag args with value-taking flags AND their values removed."""
    vf = VALUE_FLAGS.get(family, set())
    out, i = [], 1
    while i < len(tk):
        t = tk[i]
        if t.startswith("-"):
            if "=" in t:                      # --schema=path : value attached
                i += 1
                continue
            i += 2 if t in vf else 1
            continue
        out.append(t)
        i += 1
    return out


def _docker(tk):
    # Verb SCAN, not positional parsing. `_verb_args` relied on VALUE_FLAGS listing
    # every value-taking global flag, and three real compose flags were missing
    # (`--progress plain`, `--ansi never`, `--parallel 4`), so `sub` resolved to the
    # flag's value and `up -d` passed. That was the same desync as N1, one commit
    # later. This file's own rule of thumb says a rule needing a lookahead table does
    # not belong here, so the table is gone for the verb decision: if a mutating verb
    # appears as a bare token anywhere, block. Read-only verbs (ps/logs/inspect/
    # config/df/ls) contain no mutating word, so they stay allowed.
    bare = [t.lower() for t in tk[1:] if not t.startswith("-")]
    # `docker exec <container> <program> <args...>` — everything after the
    # container name is ANOTHER PROGRAM'S argv, not docker's own verbs. The scan
    # below reads bare tokens wherever they appear, so `docker exec app npm run
    # build` (the single most common command in this project) was misread as
    # docker verbs "run"/"build" and blocked; quoting the same payload
    # (`sh -c "npm run build"`) passed, which is the tell that this was positional
    # confusion, not intent. Truncating BEFORE the compose/mutation checks below
    # means it also protects `docker compose exec app npm run build`. Nested GATED
    # commands (rm, git, prisma...) are still caught: the outer _check_segment
    # family loop scans every bare-token position across the WHOLE command line
    # independently of this function, so `docker exec app rm -rf /var/lib` still
    # blocks via `_rm`.
    # Locate "exec" among VALUE-FLAG-STRIPPED positionals, not the naive `bare`
    # list above. `bare` keeps flag VALUES, so a value-taking flag whose value is
    # literally "exec" (`docker compose -p exec -f x.yml up -d` — a project named
    # "exec") tripped the truncation and chopped off the real mutating verb `up`,
    # turning the guard's single highest-value block (compose up, this project's
    # documented container-rotation command) into an ALLOW. Fifth occurrence of the
    # same bug class in this file: a check meant to mean "the exec SUBCOMMAND"
    # instead matched "the token exec anywhere," including inside a flag's value.
    # Residual limit, stated rather than implied away: this only strips the flags
    # listed in VALUE_FLAGS["docker"] (which does cover -p/--project-name/--profile/
    # --context/-H/-f), so an unlisted value-taking flag with the value "exec"
    # would still truncate wrongly. Accepted for the same reason round 3 accepted
    # VALUE_FLAGS being a maintained table for prisma: the alternative is the
    # lookahead machinery this file's docstring already warns against.
    verb_positionals = [t.lower() for t in _verb_args(tk, "docker")]
    if "exec" in verb_positionals:
        # The DECISION to truncate uses the stripped view (above) so a flag value
        # named "exec" cannot trigger it. The CUT POSITION still uses `bare`, which
        # is deliberate but imprecise: with a decoy value AND a real exec subcommand
        # (`docker compose -p exec exec app ls`), .index finds the decoy and cuts ~2
        # tokens early. Reachable only by a command carrying both a mutating verb and
        # `exec` as subcommands (`... -p exec -f x.yml up -d exec app ls`), which
        # docker itself rejects as malformed — so there is no valid-syntax path to a
        # missed block. Chose .index over .rindex knowingly: rindex cuts later (the
        # safe direction for holes) but false-blocks `docker exec app npm run exec`
        # (an npm script named "exec"), and a false block on real work is the
        # priority-1 failure mode for this guard, worse than an unreachable hole.
        cut = bare.index("exec")                    # exact-token, so exec-service
        bare = bare[:cut + 2]                       # is untouched; keep + container
    is_compose = (tk[0].rsplit("/", 1)[-1] == "docker-compose" or "compose" in bare)
    if is_compose:
        hit = next((v for v in bare if v in COMPOSE_MUTATING), None)
        if hit:
            _block(f"container recreate/deploy (compose {hit})")
        return
    for j, t in enumerate(bare):
        if t in DOCKER_OBJECTS and j + 1 < len(bare) and \
                bare[j + 1] in DOCKER_OBJECT_VERBS:
            _block(f"docker {t} {bare[j + 1]} (destroys/mutates infrastructure)")
    hit = next((v for v in bare if v in DOCKER_MUTATING), None)
    if hit:
        _block(f"container teardown/mutation (docker {hit})")
    # NOTE: the old positional tail (`args = _verb_args(...)` then indexing args[0]/
    # args[1]) was deleted here, not left in place. It was unreachable for compose
    # (the branch above returns) and strictly weaker than the scan above for
    # everything else, so it could only ever mislead a future reader into thinking
    # the positional parse still carries weight. _verb_args itself stays — _prisma
    # still uses it, where the flag set is small and stable (--schema and friends).


def _prisma(tk):
    # `npx prisma --schema prisma/schema.prisma migrate deploy` is the form in
    # Prisma's OWN docs; keeping the value made tail = ['prisma/schema.prisma',
    # 'migrate'] and let a prod migration reach Neon through all three layers.
    tail = _verb_args(tk, "prisma")[:2]
    low = [t.lower() for t in tail]
    if low in (["migrate", "deploy"], ["migrate", "reset"]):
        _block("prisma prod migration (founder/Quinn-executed only)")
    if low == ["db", "push"]:
        _block("prisma db push")


def _rm(tk):
    flags = [t for t in tk[1:] if t.startswith("-")]
    recursive = ("--recursive" in flags or
                 any("r" in f.lower() for f in flags if not f.startswith("--")))
    for t in _nonflags(tk[1:]):
        if ".." in t:
            _block(f"delete with path traversal (rm {t})")
        if not recursive:
            continue
        if t in RM_FORBIDDEN:
            _block(f"recursive delete of a critical path (rm -r {t})")
        if t.startswith(("/", "~", "$HOME", "${HOME}")) and \
                not t.startswith(RM_SAFE_PREFIXES):
            _block(f"recursive delete of an absolute system path (rm -r {t})")


# `gh api` endpoints that are ordinary collaboration and must stay writable — a hat
# posting a review comment is the ARTIFACT it exists to produce. Everything else that
# mutates is blocked.
GH_API_BENIGN = ("/comments", "/issues", "/reviews", "/labels", "/assignees",
                 "/pulls", "/statuses", "/check-runs")
# Endpoints that deploy, destroy or change protection. Dangerous even via POST.
GH_API_DANGEROUS = ("/dispatches", "/deployments", "/releases", "/protection",
                    "/git/refs", "/actions/runs", "/actions/workflows",
                    "/collaborators", "/keys", "/secrets", "/environments",
                    # `/merge` MUST be checked before the benign list: merging to
                    # main IS the prod deploy on scepterIQ/ws-bridge, and
                    # `/pulls/42/merge` matched benign `/pulls` as a substring.
                    "/merge", "/rulesets", "/actions/permissions", "/transfer")
# `gh api` is not the only mutating surface. Closing the REST spelling of a deploy
# while leaving `gh workflow run deploy.yml` open is backwards for a guard scoped to
# NAIVE ops: nobody reaches for the REST form by accident. Keyed on subcommand+verb
# so read verbs (`gh workflow list`, `gh release view`) stay allowed.
# Flags across `gh` subcommands (not just `api`) that take a VALUE. Needed because
# the old `bare`/`endpoint` extraction dropped only the flag TOKEN, not its value, so
# the value itself became a positional and hid the real verb or endpoint:
#   gh pr --repo o/r merge 5              -> "o/r" sat between "pr" and "merge"
#   gh api -H "Accept: ..." -X POST /repos/o/r/pulls/5/comments
#       -> the header VALUE contains "/" and was picked as the "endpoint"
#   gh api --input body.json -X POST .../dispatches
#       -> the input PATH was picked as the endpoint; the real /dispatches path
#          was never reached
GH_VALUE_FLAGS = {"-R", "--repo", "-H", "--header", "-F", "--field", "-f",
                  "--raw-field", "--input", "-q", "--jq", "-t", "--template",
                  "-X", "--method", "--hostname", "-L", "--limit", "-B", "--base",
                  "-b", "--body", "-c", "--comment"}


def _gh_positional(tk):
    """Bare positional args after `gh`, with value-taking flags AND their values
    dropped, plus message-flag values excluded (so a quoted --title/--body cannot
    be misread as a subcommand or an endpoint)."""
    msg = set(_message_value_indices(tk))
    out, i = [], 1
    while i < len(tk):
        t = tk[i]
        if i in msg:
            i += 1
            continue
        if t.startswith("-"):
            i += 1 if ("=" in t or t not in GH_VALUE_FLAGS) else 2
            continue
        out.append(t.lower())
        i += 1
    return out


GH_BLOCKED = {("workflow", "run"), ("workflow", "enable"), ("workflow", "disable"),
              ("pr", "merge"), ("release", "create"), ("release", "delete"),
              ("release", "edit"), ("release", "upload"),
              ("secret", "set"), ("secret", "delete"), ("secret", "remove"),
              ("variable", "set"), ("variable", "delete"),
              ("repo", "delete"), ("repo", "rename"), ("repo", "archive"),
              ("repo", "edit"), ("repo", "sync"), ("repo", "fork"),
              ("cache", "delete"), ("ruleset", "create"), ("ruleset", "delete"),
              ("run", "cancel"), ("run", "delete"), ("run", "rerun"),
              ("ssh-key", "add"), ("ssh-key", "delete"),
              ("gpg-key", "add"), ("gpg-key", "delete"),
              ("label", "delete"), ("auth", "logout"), ("auth", "refresh")}


def _gh(tk):
    """`gh` mutates GitHub state outside every git push rule — a REST call can delete
    a protected branch and `gh workflow run` can trigger the prod deploy."""
    # `positional` drops value-taking flags AND their values (see GH_VALUE_FLAGS),
    # not just the flag token — that gap let a flag VALUE stand in for the real verb
    # or endpoint: `gh pr --repo o/r merge 5`, `gh workflow --repo o/r run
    # deploy.yml`, and `gh api -H "Accept: ..." -X POST /repos/.../comments` (the
    # header value contains "/" and was picked as the endpoint, false-blocking a
    # benign comment post) all traced to this.
    positional = _gh_positional(tk)
    if not positional:
        return
    if positional[0] != "api":
        for j in range(len(positional) - 1):
            if (positional[j], positional[j + 1]) in GH_BLOCKED:
                _block(f"gh {positional[j]} {positional[j + 1]} (deploys/destroys "
                       "or changes GitHub state outside the git push rules)")
        return
    method = None
    for i, t in enumerate(tk):
        if t in ("-X", "--method") and i + 1 < len(tk):
            method = tk[i + 1].upper()
        elif t.startswith("--method="):
            method = t.split("=", 1)[1].upper()
    # gh api implies POST whenever a field flag is present, so checking only -X
    # missed `gh api <workflow>/dispatches -f ref=main` — a full prod deploy.
    if method is None:
        method = "POST" if any(t in ("-f", "-F", "--field", "--raw-field", "--input")
                               or t.startswith(("-f", "-F", "--field=",
                                                "--raw-field=", "--input="))
                               for t in tk[1:]) else "GET"
    if method in ("GET", "HEAD"):
        return
    # `gh api graphql -f query=...` is a READ. `-f` forced the POST inference, then
    # the endpoint had no "/" so it fell through to the catch-all block — and GraphQL
    # is the only way to read PR review threads. Mutations are recognised by the
    # `mutation` keyword in the query rather than by the field flag.
    if "graphql" in positional[1:]:
        if any("mutation" in t.lower() for t in tk[1:]):
            _block("gh api graphql mutation (mutates GitHub state)")
        return
    endpoint = next((t for t in positional[1:] if "/" in t), "")
    low = endpoint.lower()
    if any(d in low for d in GH_API_DANGEROUS):
        _block(f"gh api {method} {endpoint} (deploys/destroys or changes protection, "
               "outside the git push rules)")
    if method == "DELETE":
        _block(f"gh api DELETE {endpoint} (destructive GitHub mutation)")
    if any(b in low for b in GH_API_BENIGN):
        return                                # comments/reviews/PRs stay writable
    _block(f"gh api {method} {endpoint} (mutates GitHub state; use gh pr/gh issue "
           "subcommands, or leave a task comment for founder greenlight)")


def _db(tk):
    for t in tk[1:]:
        if DESTRUCTIVE_SQL.search(t):
            _block("destructive SQL")


FAMILY = {"git": _git, "docker": _docker, "docker-compose": _docker,
          "podman": _docker, "prisma": _prisma, "rm": _rm, "gh": _gh}


# ── segment / command walk ───────────────────────────────────────────────────
def _skip_indices(tokens):
    """Indices whose value is human TEXT or CODE, never a path — so neither the
    secret check nor the recursion may look at them. This single set is what
    prevents v3's false blocks: `git commit -m "<msg>"`, `gh pr create --title
    "<t>"`, `node -p process.env.PORT`."""
    base = tokens[0].rsplit("/", 1)[-1]
    # Scoped by TOOL PRESENCE anywhere in the segment, not just argv[0], so that
    # `env FOO=1 git commit -m "..."` still exempts the message while `cat -b
    # prod.env` does not.
    skip = set(_message_value_indices(tokens))
    for i, t in enumerate(tokens):
        if base in INTERPRETERS and t in INTERP_CODE_FLAGS and i + 1 < len(tokens):
            skip.add(i + 1)
    # echo/printf only emit text; their args are never executed here.
    if base in ("echo", "printf"):
        skip.update(range(1, len(tokens)))
    return skip


def _check_secrets(tokens):
    """Path-shaped tokens only; message/code values and search patterns skipped."""
    base = tokens[0].rsplit("/", 1)[-1]
    skip = _skip_indices(tokens)
    skip_pattern = base in PATTERN_FIRST
    i = 1
    while i < len(tokens):
        t = tokens[i]
        if i in skip:
            i += 1
            continue
        if t.startswith("-"):
            if "=" in t or "@" in t:              # -d@prod.env, --data=@.env
                if _is_secret(t.split("=", 1)[-1]):
                    _block(f"touching a secret file ({t.split('=', 1)[-1]})")
            if base in SSH_TOOLS and t.startswith(SSH_EXEC_FLAGS):
                _block(f"ssh {t[:2]} (supplies a command/config the guard cannot "
                       "see; put host options in ~/.ssh/config)")
            # `ssh -i <key>`: skip the key path itself, but ONLY when it looks
            # like a private key, so a secret cannot ride the exemption.
            if base in SSH_TOOLS and t == "-i" and i + 1 < len(tokens) \
                    and KEY_FILE_RE.match(tokens[i + 1].rsplit("/", 1)[-1]):
                i += 2
                continue
            i += 1
            continue
        if skip_pattern:
            skip_pattern = False
            i += 1
            continue
        if _is_secret(t):
            _block(f"touching a secret file ({t})")
        i += 1


def _check_segment(tokens, depth):
    if not tokens:
        return
    if depth > MAX_DEPTH:
        _block("command nesting deeper than the guard can inspect")
    _check_secrets(tokens)
    skip = _skip_indices(tokens)

    # Recurse into any token that is itself a command line (quoted payloads:
    # bash -c "...", ssh host "...", eval "...", script -c "...", watch "...").
    # Whitespace is the tell; this replaced v3's wrapper/flag lookahead tables,
    # which desynced. Gated names must appear as WORDS, not substrings — a
    # substring test recursed into `-m "fix: rm -rf /tmp handling"` and blocked it.
    # NOTE the skip set is NOT applied here, only to the secret check above. The
    # two need different treatment: `node -e "console.log(process.env.PORT)"` must
    # not be secret-matched (v3 blocked it), but it is safe to WORD-scan — it holds
    # no gated word, whereas `execSync("docker compose up -d")` holds `docker`.
    # That distinction recovers interpreter coverage without the false block.
    # Message-flag values are still exempt: a commit message is prose, and word
    # scanning it would re-block `-m "chore: docker compose up notes"`.
    # Pure-TEXT positions: message-flag values and echo/printf args. These are never
    # executed, so word-scanning them is what v1 did wrong. `echo "git push origin
    # main is documented"` blocked because `main` landed in the refspec position.
    # (echo INTO a file is the write-then-execute case, already documented as out of
    # scope — blocking the echo would not close it.)
    base0 = tokens[0].rsplit("/", 1)[-1]
    msg_values = set(_message_value_indices(tokens))
    text_skip = set(msg_values)
    if base0 in ("echo", "printf"):
        text_skip.update(range(1, len(tokens)))
    # A search PATTERN is text, not a command. _check_secrets already exempted it,
    # but this recursion loop did not — so `grep -rn 'git push origin main' docs/`
    # was word-scanned and blocked. That is v1's false-positive bug in a new place;
    # grepping a runbook for the command you are documenting is core work.
    if base0 in PATTERN_FIRST:
        for i, t in enumerate(tokens[1:], 1):
            if not t.startswith("-"):
                text_skip.add(i)
                break
    for i, t in enumerate(tokens[1:], 1):
        if i in text_skip or not any(c.isspace() for c in t):
            continue
        if _payload_words(t) & (GATED | SHELLS):
            _check_command(t, depth + 1)

    # Family rules apply wherever the command name appears, not just argv[0].
    # Handles unknown wrappers (setarch/myrunner), `sudo -u git git push`, and
    # several gated commands in one segment — no WRAPPERS list to desync.
    # NOTE: `skip` is deliberately NOT consulted here — it exists for the SECRET
    # check, where a message value must not be read as a filename. Applying it to
    # the family loop let `sudo -b git push origin main` through: `-b` marked the
    # next token as text, and that token was `git`.
    # Exempting message VALUES here is still required — `gh pr create --title
    # "docker" --body "rm"` otherwise reads those two values as the command
    # `docker rm`. Both directions work now only because _message_value_indices is
    # scoped by the NEAREST PRECEDING command: `sudo -b` does not qualify (sudo takes
    # no message), `gh --title` does.
    for j, t in enumerate(tokens):
        if j in msg_values:
            continue
        # Beyond argv[0], only a BARE name is treated as a command. A path-form
        # token there is a file ARGUMENT: `cp scripts/rm ../backup/` handed _rm a
        # slice starting at the filename and blocked on the `..` in the destination.
        # argv[0] itself keeps path form so `/usr/bin/git push origin main` works.
        if j > 0 and "/" in t:
            continue
        name = t.rsplit("/", 1)[-1].lower()
        if name in FAMILY:
            FAMILY[name](tokens[j:])
        elif name in DB_TOOLS:
            _db(tokens[j:])
        elif name == "prisma":
            _prisma(tokens[j:])


def _check_command(cmd, depth=0):
    if depth > MAX_DEPTH:
        _block("command nesting deeper than the guard can inspect")
    segs, redirs = _tokenize(cmd)
    if segs is None:
        _fallback(cmd)
        return
    for target in redirs or []:
        if _is_secret(target):
            _block(f"redirect writing/reading a secret file ({target})")
        # A herestring/heredoc body is CODE piped into a shell (`sh -s <<< "git
        # push origin main"`). A real redirect FILENAME has no spaces, so requiring
        # whitespace + a gated word keeps `> out.log` and `> .env.example` clean.
        if any(c.isspace() for c in target) and _payload_words(target) & GATED:
            _check_command(target, depth + 1)
    for seg in segs:
        _check_segment(seg, depth)


def _fallback(cmd):
    """Unparseable (unbalanced quotes) -> v1's crude net. Deliberately kept."""
    low = " ".join(cmd.lower().split())
    for pat, why in (("git push", "unparseable git push"),
                     ("--force", "force push"),
                     ("reset --hard", "git reset --hard"),
                     ("migrate deploy", "prisma prod migration"),
                     ("migrate reset", "prisma migrate reset"),
                     ("db push", "prisma db push"),
                     ("compose up", "container recreate/deploy"),
                     ("compose down", "container teardown"),
                     ("volume rm", "volume destruction"),
                     ("drop table", "destructive SQL"),
                     ("drop database", "destructive SQL"),
                     ("delete from", "destructive SQL"),
                     ("prod.env", "touching a secret env file"),
                     ("secrets.env", "touching a secret env file"),
                     ("rm -rf /", "recursive delete of an absolute path")):
        if pat in low:
            _block(f"{why} (command did not tokenize — blocked conservatively)")


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    ti = data.get("tool_input") or {}
    cmd = ti.get("command")
    value = " ".join(str(cmd or ti.get("file_path") or ti.get("path") or "").split())
    if not value:
        sys.exit(0)
    if not cmd:                                   # file_path/path = a real path
        if _is_secret(value):
            _block(f"touching a secret file ({value})")
        sys.exit(0)
    _check_command(value)
    sys.exit(0)


if __name__ == "__main__":
    main()
