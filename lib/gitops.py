"""GitMonitor's git side: running git, the status of a repo, the actions (sync, pull, push, fetch, commit,
reset, discard, switch branch) and the uncommitted changes for the diff viewers. No Qt in here."""
import os
import re
import shutil
import subprocess
import threading

FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
# git must never wait for input nobody sees: fail instead of prompting for credentials
# (git itself and Git Credential Manager's login window)
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


class GitError(Exception):
  pass


def git(repo, *args):
  r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                     env=ENV, creationflags=FLAGS)
  if r.returncode:
    msg = "\n".join(l for l in r.stderr.strip().splitlines() if not l.startswith("hint:"))  # advice only
    raise GitError(f"git {args[0]}: " + (msg.strip() or f"exit code {r.returncode}"))
  return r.stdout


def headline(err):
  """The line of a git error message that says what went wrong (git push starts with "To <url>")."""
  lines = err.splitlines()
  cmd = lines[0].split(":")[0] + ": " if lines else ""
  for l in lines:
    l = l[len(cmd):] if l.startswith(cmd) else l
    if l.lstrip().startswith(("fatal:", "error:", "!")):
      return cmd + l.strip()
  return lines[0] if lines else ""


def setup_git():
  """Check that git can be run and finish ENV. Returns an error message, or "" when git works."""
  try:
    r = subprocess.run(["git", "config", "--get", "core.sshCommand"], capture_output=True, text=True,
                       creationflags=FLAGS)
  except OSError as e:
    return f"git could not be started: {e}\n\nInstall Git for Windows and make sure git is on the PATH."
  if r.returncode not in (0, 1):  # 1 = setting not present
    return f"git does not work:\n{r.stderr.strip()}"
  if not (os.environ.get("GIT_SSH_COMMAND") or os.environ.get("GIT_SSH") or r.stdout.strip()):
    # ssh: no password/host-key prompts (BatchMode), and no server banner in the error messages
    # (LogLevel). Skipped when the user configured their own ssh command.
    ENV["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o LogLevel=ERROR"
  return ""


def attempt(repo, *args):
  """Run git; return its error message, or "" when it succeeded."""
  try:
    git(repo, *args)
    return ""
  except GitError as e:
    return str(e)


on_step = None  # set by the GUI; called from the worker threads as on_step(repo, text)


def step(repo, text):
  """Tell the GUI what is being done to repo now (shown in the Status column while the action runs)."""
  if on_step:
    on_step(repo, text)


def run_parallel(fn, items, workers=4):
  """fn(item) for every item on a few daemon threads; returns the results in the order of items, or raises the
  exception of the first item that failed (after all items are done). Daemon threads: quitting doesn't wait for
  them (with concurrent.futures, Python finishes every queued item first, e.g. fetching all remaining repos)."""
  items = list(items)
  results, errors = [None] * len(items), [None] * len(items)
  todo = iter(range(len(items)))
  lock = threading.Lock()

  def worker():
    while True:
      with lock:
        i = next(todo, None)
      if i is None:
        return
      try:
        results[i] = fn(items[i])
      except Exception as e:
        errors[i] = e

  threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(workers, len(items)))]
  for t in threads:
    t.start()
  for t in threads:
    t.join()
  err = next((e for e in errors if e is not None), None)
  if err is not None:
    raise err
  return results


def git_state(repo):
  """Git operation left in progress in the work tree, as git status reports it: "rebase 2/5", "merge",
  "cherry-pick", ...; "" when there is none. Read from the files git keeps in the .git folder (no git run)."""
  d = os.path.join(repo, ".git")
  try:
    if os.path.isfile(d):  # worktree or submodule: .git is a file pointing to the real folder
      with open(d, encoding="utf-8") as f:
        line = f.read().strip()
      if line.startswith("gitdir:"):
        d = os.path.join(repo, line[len("gitdir:"):].strip())  # relative to the repo, or absolute
  except OSError:
    return ""
  has = lambda name: os.path.exists(os.path.join(d, name))

  def progress(folder, current, last):  # " 2/5" from the step files of a rebase or am, or ""
    try:
      with open(os.path.join(d, folder, current)) as f1, open(os.path.join(d, folder, last)) as f2:
        return f" {f1.read().strip()}/{f2.read().strip()}"
    except OSError:
      return ""
  if has("rebase-merge"):
    return "rebase" + progress(folder="rebase-merge", current="msgnum", last="end")
  if has("rebase-apply"):
    what = "rebase" if has("rebase-apply/rebasing") else "am" if has("rebase-apply/applying") else "am/rebase"
    return what + progress(folder="rebase-apply", current="next", last="last")
  for name, what in (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"),
                     ("BISECT_LOG", "bisect")):
    if has(name):
      return what
  return ""


def is_repo(path):
  return os.path.exists(os.path.join(path, ".git"))


def find_repos(root, depth):
  repos, base = [], root.rstrip("\\/").count(os.sep)
  for d, dirs, _ in os.walk(root):
    if is_repo(d):
      repos.append(d)
      dirs.clear()
    elif d.count(os.sep) - base >= depth:
      dirs.clear()
  return sorted(repos)


def pos(v):
  return v.isdigit() and v != "0"


def num(v):
  return int(v) if v.isdigit() else -1


def needs(r):  # r = (path, name, branch, ahead, behind, dirty, error, operation)
  return pos(r[3]) or pos(r[4]) or bool(r[5]) or bool(r[6])


def severity(r):
  """Most serious problem of a row: 3 = error or diverged (ahead and behind), 2 = ahead or behind (Sync fixes it),
  1 = only uncommitted changes, 0 = none."""
  ahead, behind = pos(r[3]), pos(r[4])
  return 3 if r[6] or (ahead and behind) else 2 if ahead or behind else 1 if r[5] else 0


def status(repo, err=""):
  """Row for repo; err = error of the git command run just before, shown along with any status error.
  The last field is the git operation in progress (merge, rebase, ...), with "(conflicts)" for unmerged files."""
  branch, ahead, behind, dirty, conflicts = "?", "-", "-", "", False  # dirty = number of changed files, "" = none
  op = git_state(repo=repo)
  try:
    out = git(repo, "status", "--porcelain=v2", "--branch", "--untracked-files=no")  # untracked files don't count
  except GitError as e:
    return (repo, os.path.basename(repo), branch, ahead, behind, dirty, "\n".join(filter(None, (err, str(e)))), op)
  for l in out.splitlines():
    if l.startswith("# branch.head"):
      branch = l.split()[2]
    elif l.startswith("# branch.ab"):
      a, b = l.split()[2:]
      ahead, behind = a[1:], b[1:]
    elif not l.startswith("#"):  # changed tracked file (staged, unstaged, renamed, conflict)
      dirty = str(int(dirty or 0) + 1)
      conflicts = conflicts or l.startswith("u ")
  if conflicts:
    op = f"{op} (conflicts)" if op else "conflicts"
  return (repo, os.path.basename(repo), branch, ahead, behind, dirty, err, op)


def refresh(repo):
  """Re-read the local status (a status run of its own; status() itself is also the last part of every action)."""
  step(repo=repo, text="refreshing...")
  return status(repo)


def fetch(repo):
  step(repo=repo, text="fetching...")
  return status(repo, attempt(repo, "fetch", "--quiet"))


def remote_rewritten(repo):
  """True when the upstream branch was force-pushed and every local commit was on it before: moving the local
  branch to the new upstream then loses nothing. Uses the reflog of the remote-tracking branch (its earlier tips).
  The reflog file is read directly: each line holds the old and the new tip, and `git reflog` only shows the new
  one, which misses the tip from before the first fetch after a clone."""
  try:
    ref = git(repo, "rev-parse", "--symbolic-full-name", "@{u}").strip()
    current = git(repo, "rev-parse", "@{u}").strip()
    log = os.path.join(repo, git(repo, "rev-parse", "--git-path", "logs/" + ref).strip())
    with open(log, encoding="utf-8", errors="replace") as f:
      lines = f.readlines()[-100:]
  except (GitError, OSError):
    return False
  tips = {sha for l in lines for sha in l.split()[:2]} - {current, "0" * 40}
  return any(not attempt(repo, "merge-base", "--is-ancestor", "HEAD", sha) for sha in tips)


def catch_up(repo, s):
  """Update a branch that is behind: fast-forward, or after a force push on the remote, move to the new upstream
  (reset --keep refuses when uncommitted changes would be overwritten). Branches with commits of their own that
  were never on the remote are left alone: the pull fails and the error is shown."""
  step(repo=repo, text="pulling...")
  if pos(s[3]) and remote_rewritten(repo):
    return status(repo, attempt(repo, "reset", "--keep", "--quiet", "@{u}"))
  # merge --ff-only instead of pull --ff-only: a pull.rebase setting would make pull refuse whenever there are
  # uncommitted changes, even when they don't conflict
  return status(repo, attempt(repo, "merge", "--ff-only", "--quiet", "@{u}"))


def pull(repo, fetch_first=True):
  """Fetch (unless fetch_first is off: then the last fetched state is used), then catch up if behind."""
  s = fetch(repo) if fetch_first else status(repo)
  if pos(s[4]) and not s[6]:
    s = catch_up(repo, s)
  return s


def reset_upstream(repo):
  """Fetch, then make the branch match its upstream: local commits and changes to tracked files are discarded,
  untracked files are kept. Nothing is reset when the fetch fails."""
  s = fetch(repo)
  if not s[6]:
    step(repo=repo, text="resetting...")
    s = status(repo, attempt(repo, "reset", "--hard", "--quiet", "@{u}"))
  return s


def discard_changes(repo):
  """Discard staged and unstaged changes to tracked files. Newly added files are unstaged, not deleted, and
  untracked files are kept. Also ends a merge in progress."""
  step(repo=repo, text="discarding...")
  err = attempt(repo, "reset", "--quiet") or attempt(repo, "checkout", "--quiet", "--", ".")
  return status(repo, err)


def push(repo, fetch_first=False):
  """Push when ahead; fetch_first: fetch before, so the ahead/behind counts are current (a push onto newer
  remote commits is rejected by git and its error shown)."""
  s = fetch(repo) if fetch_first else status(repo)
  if pos(s[3]) and not s[6]:
    step(repo=repo, text="pushing...")
    s = status(repo, attempt(repo, "push", "--quiet"))
  return s


def committer(message, then_push):
  """Action for run(): commit all changes to tracked files (git commit -a: untracked files are not added) with
  message, then push when then_push is set and the commit worked."""
  def commit(repo):
    step(repo=repo, text="committing...")
    try:
      git_bytes(repo, "commit", "-a", "--quiet", "-F", "-", stdin=message)
    except GitError as e:
      return status(repo, str(e))
    return push(repo) if then_push else status(repo)
  return commit


def sync(repo, fetch_first=True):
  """Fetch (unless fetch_first is off: then the last fetched state is used), catch up if behind, then push if
  ahead. Diverged branches stop at the (failing) pull; after a force push on the remote the branch is no longer
  ahead, so the old commits are not pushed back."""
  s = fetch(repo) if fetch_first else status(repo)
  if pos(s[4]) and not s[6]:
    s = catch_up(repo, s)
  if pos(s[3]) and not s[6]:
    step(repo=repo, text="pushing...")
    s = status(repo, attempt(repo, "push", "--quiet"))
  return s


def switcher(branch):
  """Task that switches a repo to branch (a remote-only branch gets a local tracking branch)."""
  def task(repo):
    step(repo=repo, text="switching...")
    return status(repo, attempt(repo, "switch", "--quiet", branch))
  return task


def branches(repo):
  """Local branch names plus remote branch names (without the remote prefix)."""
  names = set()
  try:
    out = git(repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
  except GitError:
    return names
  for ref in out.split():
    parts = ref.split("/")
    name = "/".join(parts[2:] if parts[1] == "heads" else parts[3:])
    if name and name != "HEAD":
      names.add(name)
  return names


def diff_tool_args(repo):
  """git arguments that pick the diff tool: [] when git has its own diff.tool (or merge.tool) setting, else
  WinMerge or Meld when found, with its path; None when there is no diff tool."""
  for key in ("diff.tool", "merge.tool"):
    try:
      if git(repo, "config", "--get", key).strip():
        return []
    except GitError:  # setting not present
      pass
  pf, pf86, local = (os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"))
  candidates = (("winmerge", [shutil.which("WinMergeU"), os.path.join(pf, "WinMerge", "WinMergeU.exe"),
                              os.path.join(pf86, "WinMerge", "WinMergeU.exe"),
                              os.path.join(local, "Programs", "WinMerge", "WinMergeU.exe")]),
                ("meld", [shutil.which("meld"), os.path.join(pf, "Meld", "Meld.exe"),
                          os.path.join(pf86, "Meld", "Meld.exe")]))
  for tool, paths in candidates:
    for path in paths:
      if path and os.path.isfile(path):
        return ["-c", f"difftool.{tool}.path={path}", "-c", f"diff.tool={tool}"]
  return None


NOTHING_TO_COMPARE = ("Nothing to compare: git lists uncommitted changes, but their content is the same as the last "
                      "commit (e.g. only line endings or file timestamps differ).\n\"git add --renormalize .\" or "
                      "reverting the files clears them.")


def content_changed(repo):
  """False when git status lists uncommitted changes whose content git sees as unchanged (e.g. only CRLF line
  endings with core.autocrlf): a diff then has nothing to show."""
  r = subprocess.run(["git", "-C", repo, "diff", "--quiet", "HEAD"],
                     capture_output=True, text=True, env=ENV, creationflags=FLAGS)
  return r.returncode != 0


def open_diff(repo, tool_args):
  """Show the uncommitted changes (staged and unstaged, against HEAD) of repo as a folder compare in the diff tool.
  Waits until the tool is closed; files changed and saved on the working-tree side are copied back by git.
  Returns an error message, or "" when it worked."""
  if not content_changed(repo):  # difftool would have nothing to show and exit silently
    return NOTHING_TO_COMPARE
  r = subprocess.run(["git", "-C", repo, *tool_args, "difftool", "--dir-diff", "--no-prompt", "HEAD"],
                     capture_output=True, text=True, env=ENV, creationflags=FLAGS)
  err = "\n".join(l for l in r.stderr.strip().splitlines() if not l.startswith("hint:"))
  return f"git difftool: {err}" if r.returncode and err else ""  # some tools exit non-zero when files differ


def git_bytes(repo, *args, stdin=None):
  """git output as text decoded from UTF-8 (git() uses the locale's code page, which garbles file contents);
  stdin = text to send to git, as UTF-8."""
  r = subprocess.run(["git", "-C", repo, "-c", "core.quotepath=off", *args], capture_output=True,
                     input=None if stdin is None else stdin.encode("utf-8"), env=ENV, creationflags=FLAGS)
  if r.returncode:
    # git commit reports some failures (nothing to commit, hook output) on stdout
    msg = r.stderr.decode("utf-8", "replace").strip() or r.stdout.decode("utf-8", "replace").strip()
    raise GitError(f"git {args[0]}: " + (msg or f"exit code {r.returncode}"))
  return r.stdout.decode("utf-8", "replace")


def changed_files(repo):
  """Tracked files with uncommitted changes (staged and unstaged, against HEAD), untracked files left out: a list
  of (status letter, old path, new path); old and new path differ only for a rename or copy."""
  fields = git_bytes(repo, "diff", "HEAD", "--name-status", "-z", "-M", "--no-ext-diff").split("\0")
  files, i = [], 0
  while i + 1 < len(fields) and fields[i]:
    status = fields[i]
    if status[0] in "RC":
      files.append((status[0], fields[i + 1], fields[i + 2]))
      i += 3
    else:
      files.append((status[0], fields[i + 1], fields[i + 1]))
      i += 2
  return files


HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def diff_rows(repo, old, new):
  """One file's uncommitted changes side by side, from git diff with the whole file as context. Returns (rows, note):
  rows = [(kind, left number, left text, right number, right text)], kind "same", "change" (lines replaced) or
  "insert" (lines only on one side: added or removed); number None = filler row, so both sides stay aligned.
  note = why there are no lines to show (binary file, only the file mode changed, ...), else ""."""
  text = git_bytes(repo, "diff", "HEAD", "--no-color", "--no-ext-diff", "-M", "--unified=100000000",
                   "--", *dict.fromkeys((old, new)))
  lines = text.split("\n")
  rows, minus, plus = [], [], []

  def flush():  # a run of removed lines, then added lines: one chunk
    kind = "change" if minus and plus else "insert"
    for k in range(max(len(minus), len(plus))):
      left = minus[k] if k < len(minus) else (None, "")
      right = plus[k] if k < len(plus) else (None, "")
      rows.append((kind, *left, *right))
    minus.clear()
    plus.clear()

  i = 0
  while i < len(lines):
    m = HUNK_RE.match(lines[i])
    i += 1
    if not m:
      continue
    left_no, right_no = int(m[1]), int(m[3])
    left_left, right_left = int(m[2] or 1), int(m[4] or 1)  # lines of the hunk still to read per side
    while (left_left or right_left) and i < len(lines):
      line = lines[i]
      i += 1
      tag, body = line[:1], line[1:].rstrip("\r")
      if tag == " ":
        flush()
        rows.append(("same", left_no, body, right_no, body))
        left_no, right_no, left_left, right_left = left_no + 1, right_no + 1, left_left - 1, right_left - 1
      elif tag == "-":
        if plus:
          flush()
        minus.append((left_no, body))
        left_no, left_left = left_no + 1, left_left - 1
      elif tag == "+":
        plus.append((right_no, body))
        right_no, right_left = right_no + 1, right_left - 1
      elif tag != "\\":  # "\ No newline at end of file" is skipped; anything else ends the hunk
        break
    flush()
  if rows:
    return rows, ""
  if any(l.startswith(("Binary files", "GIT binary patch")) for l in lines):
    return rows, "Binary file: contents not shown"
  modes = [l.split()[-1] for l in lines if l.startswith(("old mode ", "new mode "))]
  if len(modes) == 2:
    return rows, f"Only the file mode changed ({modes[0]} -> {modes[1]})"
  if any(l.startswith("similarity index 100%") for l in lines):
    return rows, "Renamed, contents unchanged"
  if any(l.startswith(("new file mode", "deleted file mode")) for l in lines):
    return rows, "Empty file"
  return rows, "No text changes to show"
