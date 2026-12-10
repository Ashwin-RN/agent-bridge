#!/bin/sh
# Installs abc and agent-bridge as a uv tool, on Python 3.12, with the package versions the project is tested with
# (constraints.txt of the same ref). For macOS, Linux and Git Bash on Windows:
#
#   curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh
#   curl -LsSf https://raw.githubusercontent.com/Ashwin-RN/agent-bridge/main/install.sh | sh -s -- --ref v0.2.0
#
# Options, or the environment variables in brackets (handy for the piped one-liner):
#   --ref REF          branch, tag or commit to install [ABC_INSTALL_REF]; default main
#   --source SOURCE    a Git URL on GitHub, or a local folder (its committed code at REF, and its constraints.txt)
#                      [ABC_INSTALL_SOURCE]; default https://github.com/Ashwin-RN/agent-bridge
#   --no-connect       do not ask whether to connect the bridge to the agent CLIs
#
# Run it again to update. To uninstall: uv tool uninstall agent-bridge
#
# For tests only: ABC_INSTALL_UV_INSTALLER, when set, is the shell command run in place of uv's official installer,
# so tests never fetch it. ABC_INSTALL_TTY, when set, is the file read in place of /dev/tty for the connect question
# and for agent-bridge install, so tests can answer it. Leave both unset.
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
    say "Usage: install.sh [--ref REF] [--source GIT_URL|FOLDER] [--no-connect]"
    say "Installs abc and agent-bridge with uv on Python 3.12. Run it again to update;"
    say "uninstall with: uv tool uninstall agent-bridge"
}

on_windows() {
    case $(uname -s 2>/dev/null) in
        MINGW* | MSYS* | CYGWIN*) return 0 ;;
    esac
    return 1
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

install_uv() {
    if [ -n "${ABC_INSTALL_UV_INSTALLER:-}" ]; then
        sh -c "$ABC_INSTALL_UV_INSTALLER" </dev/null || die "uv's installer failed (exit $?)" 1
        return 0
    fi
    installer=$(mktemp) || die "could not make a temporary file for uv's installer"
    if ! fetch "$UV_INSTALLER_URL" "$installer"; then
        rm -f "$installer"
        die "could not download uv's installer from $UV_INSTALLER_URL"
    fi
    sh "$installer" </dev/null
    code=$?
    rm -f "$installer"
    [ "$code" -eq 0 ] || die "uv's installer failed (exit $code)" "$code"
}

main() {
    ref=${ABC_INSTALL_REF:-main}
    source=${ABC_INSTALL_SOURCE:-$REPO_URL}
    connect=ask
    while [ $# -gt 0 ]; do
        case $1 in
            --ref) [ $# -ge 2 ] || die "--ref needs a branch, tag or commit" 2; ref=$2; shift 2 ;;
            --ref=*) ref=${1#--ref=}; shift ;;
            --source) [ $# -ge 2 ] || die "--source needs a Git URL or a folder" 2; source=$2; shift 2 ;;
            --source=*) source=${1#--source=}; shift ;;
            --no-connect) connect=no; shift ;;
            -h | --help) usage; exit 0 ;;
            *) die "unknown option $1 (the options are --ref REF, --source GIT_URL|FOLDER and --no-connect)" 2 ;;
        esac
    done
    [ -n "$ref" ] || die "the ref is empty: give a branch, tag or commit" 2
    [ -n "$source" ] || die "the source is empty: give a Git URL or a folder" 2

    # 1. uv
    if uv=$(find_uv); then
        say "==> uv: $uv"
    else
        say "==> uv not found: installing it with uv's official installer ($UV_INSTALLER_URL)"
        install_uv
        uv=$(find_uv) || die "uv's installer ran, but uv was not found: open a new terminal and run this again"
        say "==> uv: $uv"
    fi

    # 2. The tested versions of the same ref, and the source to install from.
    if [ -d "$source" ]; then
        if on_windows; then
            folder=$(cd "$source" && pwd -W) || die "cannot open the folder $source"
        else
            folder=$(cd "$source" && pwd) || die "cannot open the folder $source"
        fi
        constraints=$folder/constraints.txt
        [ -f "$constraints" ] || die "$source has no constraints.txt"
        case $folder in
            /*) url_path=$folder ;;
            *) url_path=/$folder ;;
        esac
        url_path=$(printf '%s' "$url_path" | sed 's/%/%25/g; s/ /%20/g')
        spec_source=git+file://$url_path
        say "==> Tested versions: $constraints"
    else
        case $source in
            https://github.com/*) ;;
            *) die "the tested versions (constraints.txt) can only be fetched from a GitHub URL; for another Git host, clone it and give the folder with --source" ;;
        esac
        repo=${source#https://github.com/}
        repo=${repo%/}
        repo=${repo%.git}
        raw_url=https://raw.githubusercontent.com/$repo/$ref/constraints.txt
        constraints=$(mktemp) || die "could not make a temporary file for constraints.txt"
        trap 'rm -f "$constraints"' EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        fetch "$raw_url" "$constraints" || die "could not download the tested versions from $raw_url"
        spec_source=git+$source
        say "==> Tested versions: $raw_url"
    fi

    # 3. Install.
    spec="agent-bridge[chat] @ $spec_source@$ref"
    say "==> Installing $spec on Python 3.12"
    "$uv" tool install --python 3.12 --force -c "$constraints" "$spec" </dev/null
    code=$?
    [ "$code" -eq 0 ] || die "uv tool install failed (exit $code)" "$code"

    # 4. PATH. abc is called by its full path for the rest of the run.
    bin=$("$uv" tool dir --bin </dev/null) || die "uv tool dir --bin failed"
    if on_windows && command -v cygpath >/dev/null 2>&1; then
        bin=$(cygpath -u "$bin")
    fi
    bin=${bin%/}
    abc=$bin/abc
    agent_bridge=$bin/agent-bridge
    case ":$PATH:" in
        *":$bin:"* | *":$bin/:"*)
            later="agent-bridge install"
            start="Done. Start it with"
            ;;
        *)
            say "==> $bin is not on PATH: running uv tool update-shell; open a new terminal to use abc"
            "$uv" tool update-shell </dev/null || say "    uv tool update-shell failed: add $bin to PATH yourself"
            later="$agent_bridge install (or agent-bridge install in a new terminal)"
            start="Done. In a new terminal, start it with"
            ;;
    esac

    # 5. Connect the bridge to the agent CLIs. Under `curl | sh` stdin is the script, so the question and
    # agent-bridge install's own questions go to the terminal (/dev/tty) when there is one.
    tty=${ABC_INSTALL_TTY:-/dev/tty}
    if [ "$connect" = no ]; then
        say "==> Not connecting the bridge to your agent CLIs (--no-connect). To do it later: $later"
    elif [ -t 0 ] || (: <"$tty") 2>/dev/null; then
        if [ -t 0 ]; then
            input=/dev/stdin
        else
            input=$tty
        fi
        printf '%s ' "Connect the bridge to your agent CLIs (Claude Code, Codex, agy) now? It shows every change and asks before writing. [y/N]"
        answer=
        if [ "$input" = /dev/stdin ]; then
            read -r answer || answer=
        else
            read -r answer <"$input" || answer=
        fi
        case $answer in
            y | Y | yes | Yes | YES)
                if [ "$input" = /dev/stdin ]; then
                    "$agent_bridge" install
                else
                    "$agent_bridge" install <"$input"
                fi || say "    agent-bridge install ended with exit $?: run it again with: $later"
                ;;
            *) say "==> Not connected. To do it later: $later" ;;
        esac
    else
        say "==> No terminal to ask on: to connect the bridge to your agent CLIs, run: $later"
    fi

    # 6. Check. Its rows say what is missing; the install itself worked.
    say "==> abc doctor"
    "$abc" doctor </dev/null || true
    say "$start: abc (Claude Code) or abc --orchestrator codex|nvidia|agy. To update, run this script again; to uninstall: uv tool uninstall agent-bridge"
    exit 0
}

main "$@"
