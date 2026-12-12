"""Named shells for the bash tool: each command still runs in a fresh bash, and a shell's state is kept in files.

A command given a shell name runs inside a small wrapper script. The wrapper restores that shell's directory,
variables, functions and aliases, runs the command in the same bash (so `cd` and `export` take effect), and on exit
saves them again. Timeouts therefore keep killing one process group as before, nothing reads a terminal, and the
state is plain files under <session>/shells/<name>/ that the model can read or edit:

    cwd        the directory the next command starts in
    env.sh     what the shell's commands changed: `declare -p` of each variable they set or changed, `unset` of each
               one they removed, `export -n` of each one they stopped exporting, then `declare -f` and `alias -p`;
               sourced before the next command
    history    every command run in the shell, one after another
    jobs/      logs of commands started in the background (<n>.log)

The environment a command starts with is never saved (it holds API keys), so a named shell sees the same environment
as a fresh command, plus its own changes. Shell options (`set -e`, `shopt`) are not carried over, and a command killed
at its timeout saves nothing. Standard library only, Python 3.9: this directory is copied into benchmark containers.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")

# Variables bash maintains itself, or that describe one process: restoring them would be wrong or fail.
SKIP = ("BASH BASHOPTS BASHPID BASH_ALIASES BASH_ARGC BASH_ARGV BASH_ARGV0 BASH_CMDS BASH_COMMAND "
        "BASH_EXECUTION_STRING BASH_LINENO BASH_LOADABLES_PATH BASH_REMATCH BASH_SOURCE BASH_SUBSHELL BASH_VERSINFO "
        "BASH_VERSION COLUMNS COMP_WORDBREAKS DIRSTACK EPOCHREALTIME EPOCHSECONDS EUID FUNCNAME GROUPS HISTCMD "
        "HOSTNAME HOSTTYPE LINENO LINES MACHTYPE OLDPWD OPTARG OPTIND OSTYPE PIPESTATUS PPID PWD RANDOM SECONDS "
        "SHELLOPTS SHLVL SRANDOM UID _ FREEHAND_SESSION").split()

# The shell code below runs in bash 3.2 too (macOS): no associative arrays, no ${var@A}, no mapfile. It reads names
# line by line rather than splitting $(compgen -v) on IFS, which the command may have changed, and it uses no
# `local`, because `declare -p` inside a function would print a local in place of the global of the same name.

# Before env.sh is sourced: the variables this bash starts with (its environment, after the login profile), each
# value copied to __fh_b_<name>, and which of them are exported. The save compares against these.
_BASELINE = r"""__fh_base=" "
while IFS= read -r __fh_n; do
  __fh_base="$__fh_base$__fh_n "
  eval "__fh_b_$__fh_n=\"\${$__fh_n[*]-}\""
done < <(compgen -v)
__fh_bx=" $(compgen -e | tr '\n' ' ') "
"""

# From the EXIT trap: keep what differs from the baseline (a new variable, a new value, a change of export) and
# record what was removed.
_SAVE = r"""__fh_save() {
  unset -f __fh_save
  __fh_names=()
  __fh_unexport=""
  __fh_now=" "
  __fh_nx=" $(compgen -e | tr '\n' ' ') "
  while IFS= read -r __fh_n; do
    __fh_now="$__fh_now$__fh_n "
    case " $__fh_skip " in *" $__fh_n "*) continue ;; esac
    case $__fh_n in __fh_*) continue ;; esac
    case $__fh_base in
      *" $__fh_n "*)
        __fh_was=no; __fh_is=no
        case $__fh_bx in *" $__fh_n "*) __fh_was=yes ;; esac
        case $__fh_nx in *" $__fh_n "*) __fh_is=yes ;; esac
        if eval "[ \"\${$__fh_n[*]-}\" = \"\${__fh_b_$__fh_n-}\" ]"; then
          # Same value: only an export taken away is news, and it is kept without the (inherited) value.
          if [ $__fh_was = yes ] && [ $__fh_is = no ]; then __fh_unexport="$__fh_unexport $__fh_n"; fi
          continue
        fi
        ;;
    esac
    __fh_names+=("$__fh_n")
  done < <(compgen -v)
  {
    if [ ${#__fh_names[@]} -gt 0 ]; then declare -p "${__fh_names[@]}" 2>/dev/null; fi
    IFS=' '                            # the command's IFS is saved above; the shell exits after this
    for __fh_n in $__fh_unexport; do echo "export -n $__fh_n"; done
    for __fh_n in $__fh_base; do
      case " $__fh_skip " in *" $__fh_n "*) continue ;; esac
      case $__fh_n in __fh_*) continue ;; esac
      case $__fh_now in *" $__fh_n "*) ;; *) echo "unset $__fh_n" ;; esac
    done
    declare -f
    alias -p
  } > "$__fh_d/env.sh.tmp" && mv -f "$__fh_d/env.sh.tmp" "$__fh_d/env.sh"
  pwd > "$__fh_d/cwd.tmp" && mv -f "$__fh_d/cwd.tmp" "$__fh_d/cwd"
}
"""


def valid(name: object) -> bool:
    return isinstance(name, str) and NAME.fullmatch(name) is not None


def shell_dir(session: Path, name: str) -> Path:
    return session / "shells" / name


def jobs_dir(session: Path, name: str | None) -> Path:
    return shell_dir(session, name) / "jobs" if name else session / "jobs"


def cwd(session: Path, name: str) -> str | None:
    try:
        return (shell_dir(session, name) / "cwd").read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def _restore(d: Path, workdir: str, name: str) -> str:
    q, w = shlex.quote(str(d)), shlex.quote(workdir)
    # expand_aliases: a non-interactive bash ignores aliases otherwise; `eval` parses the command after this, so the
    # shell's saved aliases work in it. env.sh is sourced quietly: a read-only variable cannot be set again, and
    # that is fine.
    return (f"__fh_d={q}\n"
            f"__fh_skip={shlex.quote(' '.join(SKIP))}\n"
            + _BASELINE +
            "shopt -s expand_aliases\n"
            'if [ -f "$__fh_d/env.sh" ]; then . "$__fh_d/env.sh" 2>/dev/null; fi\n'
            '__fh_c=$(cat "$__fh_d/cwd" 2>/dev/null)\n'
            'if [ -n "$__fh_c" ] && ! cd -- "$__fh_c" 2>/dev/null; then\n'
            f'  echo "[shell {name}: $__fh_c is gone; starting in {workdir}]"; cd -- {w}\n'
            f'elif [ -z "$__fh_c" ]; then cd -- {w}; fi\n'
            "unset __fh_c\n")


def _history(d: Path, cmd: str, background: bool) -> None:
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "history", "a", encoding="utf-8") as f:
        f.write(cmd.rstrip("\n") + (" &" if background else "") + "\n")


def script(session: Path, name: str, cmd: str, workdir: str) -> str:
    """The bash script that runs *cmd* in shell *name*, restoring its state first and saving it on exit."""
    d = shell_dir(session, name)
    _history(d, cmd, background=False)
    return (_restore(d, workdir, name) + _SAVE
            # set +eu: the command may have turned these on, and a failed save step must not cut the save short.
            + "trap '__fh_rc=$?; set +eu; __fh_save; exit $__fh_rc' EXIT\n"
            + f"eval {shlex.quote(cmd)}\n")


def background_script(session: Path, name: str | None, cmd: str, workdir: str) -> str:
    """The bash script for a background job: it starts from the shell's state (if named) but never saves it, since a
    job's `cd` must not move the shell. The log ends with the job's exit code."""
    head = ""
    if name:
        d = shell_dir(session, name)
        _history(d, cmd, background=True)
        head = _restore(d, workdir, name)
    return head + f"eval {shlex.quote(cmd)}\nprintf '\\n[exit %d]\\n' $?\n"


def next_log(session: Path, name: str | None) -> Path:
    d = jobs_dir(session, name)
    d.mkdir(parents=True, exist_ok=True)
    n = 1 + max((int(p.stem) for p in d.glob("*.log") if p.stem.isdigit()), default=0)
    return d / f"{n}.log"
