"""Bounded log discovery. Submitted scripts are parsed as text, never executed."""
from pathlib import PurePosixPath
import posixpath
import re
import shlex

from .backend import quote

SCRIPT_MARKER = "__SCNET_WIDGET_SCRIPT__"


def relative_path(value: str, root: str, directory: str = "") -> str | None:
    if not value or any(ord(c) < 32 for c in value) or "\\" in value:
        return None
    path = posixpath.normpath(posixpath.join(root, directory, value))
    if not path.startswith(root.rstrip("/")+"/"):
        return None
    return posixpath.relpath(path, root)


def discovery_paths(output: str, identifier: str) -> tuple[str | None, list[str]]:
    """Resolve scheduler paths and simple stdout redirects without shell evaluation."""
    header, _, script = output.partition(SCRIPT_MARKER+"\n")
    root, _, metadata = header.partition("\n")
    if not root.startswith("/") or root == "/":
        return None, []
    fields = dict(re.findall(r"(?:^|\s)([A-Za-z][A-Za-z0-9]*)=(.*?)(?=\s[A-Za-z][A-Za-z0-9]*=|$)", metadata.strip()))
    work = fields.get("WorkDir", "")
    directory = relative_path(work, root) if work.startswith("/") else None
    # WorkDir equal to remote_root is valid, but scanning the entire home is not.
    if posixpath.normpath(work) == root:
        directory = "."
    candidates = []
    variables = {"SLURM_JOB_ID": identifier, "SLURM_JOBID": identifier,
                 "SLURM_SUBMIT_DIR": work, "PWD": work}
    if "_" in identifier:
        variables["SLURM_ARRAY_JOB_ID"], variables["SLURM_ARRAY_TASK_ID"] = identifier.split("_", 1)

    def expand(value):
        value = re.sub(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))",
                       lambda match: variables.get(match[1] or match[2], "$UNKNOWN"), value)
        return value if not any(c in value for c in "$`*?\n") else ""

    cwd = directory
    # Only straight-line literal assignments/cd and simple redirects are supported.
    # Unknown control flow/cd invalidates cwd until another literal absolute cd.
    for line in script.replace("\\\n", " ").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            tokens = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not tokens:
            continue
        if tokens[0] in {"if", "for", "while", "until", "case", "function"}:
            cwd = None
            continue
        assignment = re.fullmatch(r"(?:export\s+)?([A-Za-z_]\w*)=(.*)", line)
        if assignment:
            try:
                values = shlex.split(assignment[2], comments=True)
                if len(values) == 1:
                    variables[assignment[1]] = expand(values[0])
            except ValueError:
                pass
        if tokens[0] == "cd":
            target = expand(tokens[-1])
            cwd = relative_path(target, root, cwd or "") if target and (cwd is not None or target.startswith("/")) else None
            continue
        if cwd is None:
            continue
        # A lexer separates attached redirects too, while keeping quoted paths intact.
        lexer = shlex.shlex(line, posix=True, punctuation_chars="<>;&|")
        lexer.whitespace_split = True
        try:
            parts = list(lexer)
        except ValueError:
            continue
        for index, token in enumerate(parts[:-1]):
            if token not in {">", ">>", "&>"} or (index and parts[index-1] == "2"):
                continue
            target = expand(parts[index+1])
            path = relative_path(target, root, cwd) if target else None
            if path and PurePosixPath(path).suffix.lower() in {".out", ".log", ".txt"}:
                candidates.append(path)
    for key in ("StdOut", "StdErr"):
        target = fields.get(key, "").replace("%j", identifier)
        if "_" in identifier:
            parent, task = identifier.split("_", 1)
            target = target.replace("%A", parent).replace("%a", task)
        path = relative_path(target, root, directory or "") if target and "%" not in target else None
        if path:
            candidates.append(path)
    return directory, list(dict.fromkeys(candidates))[-6:]


def discovery_window(output: str, identifier: str) -> tuple[str, str] | None:
    header = output.partition(SCRIPT_MARKER+"\n")[0]
    start = re.search(r"\bStartTime=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", header)
    end = re.search(r"\bEndTime=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", header)
    work = re.search(r"\bWorkDir=(.*?)(?=\s[A-Za-z][A-Za-z0-9]*=|\n|$)", header)
    if not start or not work:
        return None
    for job, folder in re.findall(r"^__WIDGET_DIR__(\S+)\|(.*)$", header, re.M):
        if job != identifier and folder.strip() == work[1].strip():
            return None  # Fixed filenames cannot be attributed in a shared live directory.
    return start[1], end[1] if end else ""


def log_read_script(identifier: str, directory: str | None, candidates: list[str], *, window=None) -> str:
    """Read at most six small tails, checking real paths including symlinks."""
    body = r'''
widget_read_log() {
  local file
  file=$(realpath -e -- "$1" 2>/dev/null) || return 0
  case "$file" in "$root"/*) ;; *) return 0;; esac
  test -f "$file" && test -r "$file" || return 0
  printf '%s\0%s\0' "${file#"$root"/}" "$(stat -c %Y -- "$file")"
  if [[ "$file" == */monitor-progress.json ]]; then
    head -c 8192 -- "$file"
  elif test "$(stat -c %s -- "$file")" -gt 8192; then
    head -c 2048 -- "$file"
    printf '\n'
    tail -c 6144 -- "$file" | tail -n 160
  else
    cat -- "$file"
  fi
  printf '\0'
}
'''
    if window:
        start, end = window
        body += f"widget_since=$(date -d {quote(start)} +%s 2>/dev/null) || widget_since=0\n"
        body += f"widget_until=$(date -d {quote(end)} +%s 2>/dev/null) || widget_until=0\n" if end else "widget_until=0\n"
    # Explicit/scheduler paths and job-id-matched files are sorted together by mtime.
    body += "{\n"
    for path in candidates:
        body += f"printf '%s\\0' {quote(path)}\n"
    if directory and directory != ".":
        # Drivers can give each allocation its own directory under runs/.
        # The directory name ties fixed filenames to one job even in a shared WorkDir.
        body += f'''widget_runs=$(realpath -e -- {quote(directory+"/runs")} 2>/dev/null) || widget_runs=''
case "$widget_runs" in "$root"/*)
  if test -d "$widget_runs"; then
    find "$widget_runs" -mindepth 1 -maxdepth 1 -type d -name '*{identifier}*' -print0 2>/dev/null |
    while IFS= read -r -d '' widget_run; do
      widget_name=${{widget_run##*/}}
      if [[ "$widget_name" =~ (^|[-_]){identifier}(-r[0-9]+)?$ ]]; then
        find "$widget_run" -maxdepth 1 -type f \\( -name '*.out' -o -name '*.log' -o -name '*.err' -o -name 'monitor-progress.json' \\) -print0 2>/dev/null
      fi
    done
  fi;;
esac
'''
        for folder in (directory, directory+"/logs"):
            body += f'''widget_dir=$(realpath -e -- {quote(folder)} 2>/dev/null) || widget_dir=''
case "$widget_dir" in "$root"/*)
  if test -d "$widget_dir"; then
    find "$widget_dir" -maxdepth 1 -type f \
      \\( -name '*.out' -o -name '*.log' -o -name '*.txt' -o -name '*.err' \\) \
      -name '*{identifier}*' -print0 2>/dev/null |
    while IFS= read -r -d '' widget_file; do
      widget_name=${{widget_file##*/}}
      if [[ "$widget_name" =~ (^|[^0-9]){identifier}([^0-9]|$) ]]; then
        printf '%s\\0' "$widget_file"
      fi
    done
  fi;;
esac
'''
            if window:
                body += f'''if test "$widget_since" -gt 0 && test -d "$widget_dir"; then
case "$widget_dir" in "$root"/*)
  find "$widget_dir" -maxdepth 1 -type f \\( -name '*.out' -o -name '*.log' -o -name '*.err' -o -name 'monitor-progress.json' \\) -print0 2>/dev/null |
  while IFS= read -r -d '' widget_file; do
    widget_name=${{widget_file##*/}}
    # Ignore filenames belonging to another numeric job or a dated archive.
    [[ ! "$widget_name" =~ [0-9]{{6,}} ]] || continue
    widget_mtime=$(stat -c %Y -- "$widget_file") || continue
    if test "$widget_mtime" -ge "$widget_since" && {{ test "$widget_until" -eq 0 || test "$widget_mtime" -le "$((widget_until+2))"; }}; then
      printf '%s\\0' "$widget_file"
    fi
  done;;
esac
fi
'''
    body += r'''} | sort -zu | while IFS= read -r -d '' widget_file; do
  widget_real=$(realpath -e -- "$widget_file" 2>/dev/null) || continue
  case "$widget_real" in "$root"/*) ;; *) continue;; esac
  test -f "$widget_real" || continue
  printf '%s\t%s\0' "$(stat -c %Y -- "$widget_real")" "$widget_real"
done | sort -zrn | {
widget_count=0
while IFS= read -r -d '' widget_entry; do
  widget_read_log "${widget_entry#*$'\t'}"
  widget_count=$((widget_count+1))
  if test "$widget_count" -ge 6; then break; fi
done
}
'''
    return body


def read_log_records(output: str) -> list[tuple[str, int, str]]:
    records = output.split("\0")
    return [(records[i], int(records[i+1]), records[i+2])
            for i in range(0, len(records)-2, 3) if records[i+1].isdigit()]
