#!/bin/sh
# Installs abc and agent-bridge as a uv tool, on Python 3.12, with the package versions the project is tested with
# (constraints.txt of the same ref). Needs git on PATH. For macOS, Linux and Git Bash on Windows:
#
#   curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh
#   curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh -s -- --ref <tag>
#
# Options, or the environment variables in brackets (handy for the piped one-liner):
#   --ref REF          branch, tag or commit to install [ABC_INSTALL_REF]; default main
#   --source SOURCE    a Git URL on GitHub, or a local folder (its committed code at REF, and its constraints.txt)
#                      [ABC_INSTALL_SOURCE]; default https://github.com/Ashwin-RN/agent-bridge
#   --no-connect       do not ask whether to connect the bridge to the agent CLIs
#   --force            replace an abc or agent-bridge in uv's tool folder that this install did not put there
#   --no-modify-path   do not add uv's tool folder to your PATH; say how to add it instead
#
# To update, close abc and every agent window that runs the bridge, then run it again: on Windows a running bridge
# holds files in uv's tool folder, and the update then fails half way (run it again with --force once they are closed).
# To uninstall, remove the bridge from each agent CLI (claude mcp remove agent-bridge, codex mcp remove agent-bridge,
# agy mcp remove agent-bridge; docs/install.md, Uninstall), then: uv tool uninstall agent-bridge
#
# For tests only: ABC_INSTALL_UV_INSTALLER, when set, is the shell command run in place of uv's official installer,
# so tests never fetch it. ABC_INSTALL_TTY, when set, is the file read in place of /dev/tty for the two questions and
# for agent-bridge install, so tests can answer them. Leave both unset.
#
# Everything runs inside main, called on the last line, so under `curl | sh` the whole script is read before any
# command can read stdin.

REPO_URL=https://github.com/Ashwin-RN/agent-bridge
UV_INSTALLER_URL=https://astral.sh/uv/install.sh

say() { printf '%s\n' "$*"; }

die() {
    # die MESSAGE [EXIT_CODE]
    printf 'install.sh: %s\n' "$1" >&2
    exit "${2:-1}"
}

usage() {
    say "Usage: install.sh [--ref REF] [--source GIT_URL|FOLDER] [--no-connect] [--force] [--no-modify-path]"
    say "Installs abc and agent-bridge with uv on Python 3.12. To update, close abc and every agent window, then"
    say "run it again. To uninstall, remove the bridge from each agent CLI (claude mcp remove agent-bridge,"
    say "codex mcp remove agent-bridge, agy mcp remove agent-bridge), then: uv tool uninstall agent-bridge"
}

on_windows() {
    case $(uname -s 2>/dev/null) in
        MINGW* | MSYS* | CYGWIN*) return 0 ;;
    esac
    return 1
}

# Removes the temp files main made; run on every exit.
cleanup() {
    [ -z "$installer" ] || rm -f "$installer"
    [ -z "$constraints_tmp" ] || rm -f "$constraints_tmp"
}

# fetch URL FILE: download URL into FILE with curl, else wget.
fetch() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL -o "$2" "$1" </dev/null
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$2" "$1" </dev/null
    else
        die "neither curl nor wget was found: install one of them and run this again"
    fi
}

find_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
    fi
    # Where uv's installer puts it: UV_INSTALL_DIR, else the user executable folder (XDG_BIN_HOME,
    # XDG_DATA_HOME/../bin, ~/.local/bin); ~/.cargo/bin for older installs. It may not be on PATH in this shell yet.
    for dir in "${UV_INSTALL_DIR:-}" "${UV_INSTALL_DIR:+$UV_INSTALL_DIR/bin}" "${XDG_BIN_HOME:-}" \
        "${XDG_DATA_HOME:+$XDG_DATA_HOME/../bin}" "${HOME:+$HOME/.local/bin}" "${CARGO_HOME:-${HOME:-}/.cargo}/bin"; do
        if [ -n "$dir" ] && [ -f "$dir/uv" ] && [ -x "$dir/uv" ]; then
            printf '%s\n' "$dir/uv"
            return 0
        fi
    done
    return 1
}

# install_uv: uv's installer, which adds uv to PATH (shell profiles) itself unless UV_NO_MODIFY_PATH is set;
# --no-modify-path sets it for the installer.
install_uv() {
    if [ "$modify_path" = no ]; then
        no_modify=1
    else
        no_modify=${UV_NO_MODIFY_PATH:-}
    fi
    if [ -n "${ABC_INSTALL_UV_INSTALLER:-}" ]; then
        if [ -n "$no_modify" ]; then
            UV_NO_MODIFY_PATH=$no_modify sh -c "$ABC_INSTALL_UV_INSTALLER" </dev/null || die "uv's installer failed (exit $?)" 1
        else
            sh -c "$ABC_INSTALL_UV_INSTALLER" </dev/null || die "uv's installer failed (exit $?)" 1
        fi
        return 0
    fi
    installer=$(mktemp) || die "could not make a temporary file for uv's installer"
    fetch "$UV_INSTALLER_URL" "$installer" || die "could not download uv's installer from $UV_INSTALLER_URL"
    if [ -n "$no_modify" ]; then
        UV_NO_MODIFY_PATH=$no_modify sh "$installer" </dev/null
    else
        sh "$installer" </dev/null
    fi
    code=$?
    rm -f "$installer"
    installer=
    [ "$code" -eq 0 ] || die "uv's installer failed (exit $code)" "$code"
}

# canon_dirs: each line of stdin, a folder, in one form to compare: on Windows as C:/... (whether written /c/...,
# C:/... or C:\...) and without case; everywhere without doubled or trailing slashes. Empty lines are dropped.
canon_dirs() {
    if on_windows && command -v cygpath >/dev/null 2>&1; then
        sed '/^$/d' | cygpath -m -f - | tr 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' 'abcdefghijklmnopqrstuvwxyz' |
            sed 's#\(.\)//*#\1/#g; s#\(.\)/$#\1#'
    else
        sed '/^$/d; s#\(.\)//*#\1/#g; s#\(.\)/$#\1#'
    fi
}

# on_path DIR: DIR is one of PATH's folders, as canon_dirs compares them. On Windows a C:/... or C:\... entry is split
# at its colon too, so a lone drive letter is joined to what follows it.
on_path() {
    want=$(printf '%s\n' "$1" | canon_dirs)
    [ -n "$want" ] || return 1
    if on_windows; then
        entries=$(printf '%s\n' "$PATH" | awk -F: '{
            for (i = 1; i <= NF; i++) {
                if ($i ~ /^[A-Za-z]$/ && i < NF && $(i + 1) ~ /^[\/\\]/) { print $i ":" $(i + 1); i++ } else print $i
            } }')
    else
        entries=$(printf '%s\n' "$PATH" | tr ':' '\n')
    fi
    printf '%s\n' "$entries" | canon_dirs | grep -Fxq -- "$want"
}

# uv_too_old: uv's version (uv --version), when it can be read, is older than 0.5.6, the first whose uv tool install
# takes -c. A version that cannot be read is left to uv.
uv_too_old() {
    version=$("$uv" --version </dev/null 2>/dev/null |
        sed -n 's/^uv \([0-9][0-9]*\)\.\([0-9][0-9]*\)\.\([0-9][0-9]*\).*/\1 \2 \3/p' | sed -n 1p)
    [ -n "$version" ] || return 1
    # shellcheck disable=SC2086
    set -- $version
    [ "$1" -eq 0 ] || return 1
    [ "$2" -lt 5 ] && return 0
    [ "$2" -eq 5 ] && [ "$3" -lt 6 ] && return 0
    return 1
}

main() {
    # Every variable main reads is set here or before it is read, so none comes in from the environment.
    installer=
    constraints_tmp=
    folder=
    repo=
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    ref=${ABC_INSTALL_REF:-main}
    source=${ABC_INSTALL_SOURCE:-$REPO_URL}
    connect=ask
    force=no
    modify_path=yes
    while [ $# -gt 0 ]; do
        case $1 in
            --ref) [ $# -ge 2 ] || die "--ref needs a branch, tag or commit" 2; ref=$2; shift 2 ;;
            --ref=*) ref=${1#--ref=}; shift ;;
            --source) [ $# -ge 2 ] || die "--source needs a Git URL or a folder" 2; source=$2; shift 2 ;;
            --source=*) source=${1#--source=}; shift ;;
            --no-connect) connect=no; shift ;;
            --force) force=yes; shift ;;
            --no-modify-path) modify_path=no; shift ;;
            -h | --help) usage; exit 0 ;;
            *) die "unknown option $1 (the options are --ref REF, --source GIT_URL|FOLDER, --no-connect, --force and --no-modify-path)" 2 ;;
        esac
    done
    [ -n "$ref" ] || die "the ref is empty: give a branch, tag or commit" 2
    case $ref in -*) die "the ref $ref starts with -: give a branch, tag or commit" 2 ;; esac
    [ -n "$source" ] || die "the source is empty: give a Git URL or a folder" 2
    [ -z "${ABC_INSTALL_UV_INSTALLER:-}" ] ||
        say "==> ABC_INSTALL_UV_INSTALLER is set (a test hook): if uv is missing, this runs in place of uv's installer: $ABC_INSTALL_UV_INSTALLER"
    [ -z "${ABC_INSTALL_TTY:-}" ] ||
        say "==> ABC_INSTALL_TTY is set (a test hook): $ABC_INSTALL_TTY is read in place of /dev/tty"

    # The source: a URL (anything with ://, never taken for a folder), a folder, or a GitHub URL made plain
    # (no trailing /, no .git).
    github_only="the tested versions (constraints.txt) can only be fetched from a GitHub URL; for another Git host, clone it and give the folder with --source"
    case $source in
        *://*)
            case $(printf '%s' "$source" | sed -n 1p | tr 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' 'abcdefghijklmnopqrstuvwxyz') in
                https://github.com/?*) ;;
                *) die "$github_only" ;;
            esac
            repo=$(printf '%s' "$source" | sed 's#^[^/]*//[^/]*/##; s#/*$##; s#\.git$##')
            ;;
        *)
            if [ -d "$source" ]; then
                if on_windows && command -v cygpath >/dev/null 2>&1; then
                    folder=$(cd "$source" && cygpath -m "$(pwd)") || die "cannot open the folder $source"
                else
                    folder=$(cd "$source" && pwd) || die "cannot open the folder $source"
                fi
            else
                case $source in
                    /* | .* | '~'* | [A-Za-z]:* | *\\*) die "no folder $source" ;;
                esac
                die "$github_only"
            fi
            ;;
    esac
    # Git: uv needs it to install from a Git source, and a folder's constraints.txt is read with it.
    command -v git >/dev/null 2>&1 ||
        die "git was not found on PATH: install Git, then run this again; uv needs it to install from a Git source"

    # 1. uv
    if uv=$(find_uv); then
        say "==> uv: $uv"
    else
        if [ "$modify_path" = no ] || [ -n "${UV_NO_MODIFY_PATH:-}" ]; then
            say "==> uv not found: installing it with uv's official installer ($UV_INSTALLER_URL), told to leave your PATH alone (UV_NO_MODIFY_PATH=1)"
        else
            say "==> uv not found: installing it with uv's official installer ($UV_INSTALLER_URL), which adds uv to your PATH"
        fi
        install_uv
        uv=$(find_uv) || die "uv's installer ran, but uv was not found: open a new terminal and run this again"
        say "==> uv: $uv"
    fi
    if uv_too_old; then
        die "uv $(printf '%s' "$version" | tr ' ' .) is older than 0.5.6, which this install needs: run uv self update, then run this again"
    fi

    # 2. The tested versions of the same ref, and the source to install from.
    if [ -n "${folder:-}" ]; then
        # REF's own constraints.txt as committed, not the copy in the folder, into a temp file.
        constraints_tmp=$(mktemp) || die "could not make a temporary file for constraints.txt"
        constraints=$constraints_tmp
        said=$(git -C "$folder" rev-parse --git-dir 2>&1 </dev/null) ||
            die "$source is not a Git repository git can read (git: $(printf '%s\n' "$said" | sed -n '/[^[:space:]]/{p;q;}')): give the folder of a clone"
        git -C "$folder" rev-parse --verify --quiet "$ref^{commit}" >/dev/null 2>&1 </dev/null ||
            die "$source has no branch, tag or commit $ref"
        git -C "$folder" show "$ref:constraints.txt" >"$constraints" 2>/dev/null </dev/null ||
            die "$source has no constraints.txt at $ref (git show $ref:constraints.txt failed)"
        grep -q '[^[:space:]]' "$constraints" || die "constraints.txt of $ref in $source is empty"
        case $folder in
            /*) url_path=$folder ;;
            *) url_path=/$folder ;;
        esac
        # A file URI: every byte outside RFC 3986's unreserved characters, / and : (a drive letter's) percent-encoded,
        # so a space, %, # or ? stays part of the path.
        url_path=$(printf '%s' "$url_path" | od -A n -t x1 -v | awk '
            BEGIN { for (i = 0; i < 256; i++) byte[sprintf("%02x", i)] = i }
            { for (f = 1; f <= NF; f++) {
                c = byte[$f]
                if ((c >= 48 && c <= 58) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122) || c == 45 || c == 46 ||
                    c == 47 || c == 95 || c == 126) printf "%c", c
                else printf "%%%s", toupper($f)
            } }')
        [ -n "$url_path" ] || die "could not make a file URL of $folder"
        spec_source=git+file://$url_path
        say "==> Tested versions: constraints.txt of $ref in $folder"
    else
        raw_url=https://raw.githubusercontent.com/$repo/$ref/constraints.txt
        constraints_tmp=$(mktemp) || die "could not make a temporary file for constraints.txt"
        constraints=$constraints_tmp
        fetch "$raw_url" "$constraints" || die "could not download the tested versions from $raw_url"
        grep -q '[^[:space:]]' "$constraints" || die "the tested versions downloaded from $raw_url are empty"
        spec_source=git+https://github.com/$repo
        say "==> Tested versions: $raw_url"
    fi

    # 3. uv's tool folder. An abc or agent-bridge there that uv does not list as agent-bridge's is not replaced
    # unless --force says so.
    bin_out=$("$uv" tool dir --bin </dev/null) || die "uv tool dir --bin failed"
    bin_out=$(printf '%s\n' "$bin_out" | tr -d '\r' | sed '/^[[:space:]]*$/d')
    lines=$(printf '%s' "$bin_out" | sed -n '$=')
    [ -n "$bin_out" ] || die "uv tool dir --bin gave no folder"
    [ "${lines:-0}" -eq 1 ] || die "uv tool dir --bin gave $lines lines, not one folder"
    bin=$bin_out
    if on_windows && command -v cygpath >/dev/null 2>&1; then
        bin=$(cygpath -u "$bin")
    fi
    while [ "$bin" != / ] && [ "${bin%/}" != "$bin" ]; do bin=${bin%/}; done
    abc=$bin/abc
    agent_bridge=$bin/agent-bridge
    exe=
    if on_windows; then exe=.exe; fi
    ours=$("$uv" tool list </dev/null 2>/dev/null | tr -d '\r' |
        awk '/^- / { if (tool == "agent-bridge") print $2; next } { tool = $1 }' | sed 's/\.exe$//') || ours=
    others=
    for name in abc agent-bridge; do
        if [ -e "$bin/$name$exe" ] || [ -L "$bin/$name$exe" ]; then
            printf '%s\n' "$ours" | grep -Fxq -- "$name" || others="${others:+$others and }$bin/$name$exe"
        fi
    done
    if [ -n "$others" ]; then
        if [ "$force" = yes ]; then
            say "==> Replacing $others (--force)"
        else
            die "$others: not from this install (uv tool list does not name it for agent-bridge): remove it, or run this again with --force to replace it"
        fi
    fi

    # 4. Install.
    spec="agent-bridge[chat] @ $spec_source@$ref"
    say "==> Installing $spec on Python 3.12"
    "$uv" tool install --python 3.12 --force -c "$constraints" "$spec" </dev/null
    code=$?
    [ "$code" -eq 0 ] ||
        die "uv tool install failed (exit $code). If uv says access is denied, a running abc or bridge holds the tool folder: close abc and every agent window, then run this again with --force (piped: curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh -s -- --force)" "$code"
    [ -x "$abc" ] || die "uv tool install ended, but there is no abc to run at $abc"

    # 5. PATH. abc is called by its full path for the rest of the run.
    later="$agent_bridge install (or agent-bridge install in a new terminal)"
    if on_path "$bin"; then
        later="agent-bridge install"
        start="Done. Start it with"
    elif on_windows && ! command -v cygpath >/dev/null 2>&1; then
        # Without cygpath the folder cannot be told apart from PATH's own spelling of it, so PATH is left alone.
        say "==> cygpath was not found, so it cannot be told whether $bin is on your PATH: if it is not, add it by hand, then open a new terminal"
        start="Done. Once $bin is on your PATH, start it in a new terminal with"
    elif [ "$modify_path" = no ]; then
        say "==> $bin is not on your PATH, and --no-modify-path leaves it so: add it yourself, for example with the line export PATH=\"$bin:\$PATH\" in your shell's profile, then open a new terminal"
        start="Done. Once $bin is on your PATH, start it in a new terminal with"
    else
        say "==> Adding $bin to your user PATH (uv tool update-shell)"
        if "$uv" tool update-shell </dev/null; then
            start="Done. In a new terminal, start it with"
        else
            say "    uv tool update-shell failed (exit $?): add $bin to your PATH by hand"
            start="Done. Once $bin is on your PATH, start it in a new terminal with"
        fi
    fi

    # 6. Connect the bridge to the agent CLIs. Under `curl | sh` stdin is the script, so the question and
    # agent-bridge install's own questions go to the terminal (/dev/tty) when there is one.
    tty=${ABC_INSTALL_TTY:-/dev/tty}
    question="Connect the bridge to your agent CLIs (Claude Code, Codex, agy) now? It shows every change and asks before writing. [y/N]"
    if [ "$connect" = no ]; then
        say "==> Not connecting the bridge to your agent CLIs (--no-connect). To do it later: $later"
    elif ! [ -t 0 ] && ! (: <"$tty") 2>/dev/null; then
        say "==> No terminal to ask on: to connect the bridge to your agent CLIs, run: $later"
    elif ! [ -t 1 ] && ! (: >>"$tty") 2>/dev/null; then
        say "==> Output goes to a file or a pipe, where you would not see the changes agent-bridge install shows before it asks: to connect the bridge to your agent CLIs, run: $later"
    else
        if [ -t 0 ]; then
            input=/dev/stdin
        else
            input=$tty
        fi
        # What the user must see (the question, and agent-bridge install's changes and questions) goes to stdout
        # when it is a terminal, else to the terminal itself; stdout still gets the question for the log.
        show=
        [ -t 1 ] || show=$tty
        printf '%s ' "$question"
        if [ -n "$show" ]; then
            { printf '%s ' "$question" >>"$show"; } 2>/dev/null || true
        fi
        answer=
        if [ "$input" = /dev/stdin ]; then
            read -r answer || answer=
        else
            read -r answer <"$input" || answer=
        fi
        case $answer in
            y | Y | yes | Yes | YES)
                if [ -n "$show" ]; then
                    "$agent_bridge" install <"$input" >>"$show" 2>&1
                elif [ "$input" = /dev/stdin ]; then
                    "$agent_bridge" install
                else
                    "$agent_bridge" install <"$input"
                fi || say "    agent-bridge install ended with exit $?: run it again with: $later"
                ;;
            *) say "==> Not connected. To do it later: $later" ;;
        esac
    fi

    # 7. abc's work record (abc recall) and its usage counts (/usage) are off until abc migrate --apply makes their
    # files. abc migrate lists what is pending and changes nothing: the question is asked only when something is, on
    # the terminal as the one above.
    records=on
    migrate_code=0
    listed=$("$abc" migrate </dev/null) || migrate_code=$?
    if [ "$migrate_code" -ne 0 ]; then
        records=unknown
    elif printf '%s\n' "$listed" | grep -q '^Pending for '; then
        records=off
        question="Turn on abc's work record (abc recall) and usage counts (/usage) now? It makes their files in abc's state folder. [y/N]"
        if ! [ -t 0 ] && ! (: <"$tty") 2>/dev/null; then
            say "==> No terminal to ask whether to turn on abc's work record and usage counts, so they stay off."
        else
            printf '%s ' "$question"
            if ! [ -t 1 ]; then
                { printf '%s ' "$question" >>"$tty"; } 2>/dev/null || true
            fi
            answer=
            if [ -t 0 ]; then
                read -r answer || answer=
            else
                read -r answer <"$tty" || answer=
            fi
            case $answer in
                y | Y | yes | Yes | YES) if "$abc" migrate --apply </dev/null; then records=on; fi ;;
            esac
        fi
    fi

    # 8. Check. Its rows say what is missing; the install itself worked.
    say "==> abc doctor (checks your setup; writes nothing itself)"
    doctor_code=0
    "$abc" doctor </dev/null || doctor_code=$?
    if on_windows; then
        say "$start: abc (Claude Code) or abc --orchestrator codex|nvidia|agy."
    else
        # The package holds abc-window.exe only: no window for macOS or Linux yet (chat/cli.py NO_WINDOW).
        say "$start: abc -p \"MESSAGE\" (Claude Code) or abc --orchestrator codex|nvidia|agy -p \"MESSAGE\". abc's window is built for Windows only so far, so abc without -p does not open here; abc -p and the bridge in your agent CLIs work."
    fi
    case $records in
        off) say "abc's work record (abc recall) and usage counts (/usage) are off: abc migrate --apply turns them on." ;;
        unknown) say "abc migrate ended with exit $migrate_code, so it is not known whether abc's work record (abc recall) and usage counts (/usage) are on: abc migrate tells, and abc migrate --apply turns them on." ;;
    esac
    say "To update, close abc and every agent window, then run this script again. To uninstall, remove the bridge from each agent CLI (claude mcp remove agent-bridge, codex mcp remove agent-bridge, agy mcp remove agent-bridge), then: uv tool uninstall agent-bridge"
    [ "$doctor_code" -eq 0 ] ||
        say "abc doctor reported a failure above: abc may not start until you do what its To fix lines say."
    exit 0
}

main "$@"
