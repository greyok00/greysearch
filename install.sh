#!/usr/bin/env bash
# Installs greysearch for the current user. Run it again to update or repair.
#   curl -fsSL https://raw.githubusercontent.com/greyok00/greysearch/HEAD/install.sh | bash
set -euo pipefail

ARCHIVE="${GREYSEARCH_ARCHIVE:-https://github.com/greyok00/greysearch/archive/HEAD.tar.gz}"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/greysearch"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/greysearch"
BIN="$HOME/.local/bin"
VENV="$DATA/venv"
BROWSERS="$DATA/patchright-browsers"
WORK="$DATA/work"

say() { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
die() { printf 'greysearch: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

usage() {
    cat <<'EOF'
Usage: install.sh [--no-connect] [--uninstall] [--help]

  --no-connect   do not add the MCP server to the AI agents on this computer
                 (GREYSEARCH_NO_CONNECT=1 does the same)
  --uninstall    disconnect the agents and remove everything this script installed
EOF
}

ours() {
    [ -L "$BIN/greysearch" ] && [ "$(readlink "$BIN/greysearch")" = "$VENV/bin/greysearch" ] ||
        { [ -f "$BIN/greysearch" ] && grep -qs greysearch_cli.py "$BIN/greysearch"; }
}

uninstall() {
    if [ -x "$VENV/bin/greysearch" ]; then
        "$VENV/bin/greysearch" disconnect || say "Look at the lines above: an agent still has the greysearch entry."
    fi
    if ours; then rm -f "$BIN/greysearch"; fi
    rm -rf "$VENV" "$BROWSERS" "$WORK" "$CACHE" "$DATA/python"
    rmdir "$DATA/library" "$DATA" 2>/dev/null || true
    say "greysearch is removed. System packages stay, because other programs may use them."
    if [ -d "$DATA/library" ]; then say "Your libraries are still in $DATA/library. Delete that folder if you do not want them."; fi
    if [ -d "$HOME/greysearch-guides" ]; then say "Your articles are still in $HOME/greysearch-guides."; fi
}

fetch() {
    if have curl; then
        curl -fsSL --retry 3 -o "$2" "$1" && return
    elif have wget; then
        wget -q -O "$2" "$1" && return
    elif have python3; then
        python3 -c 'import sys, urllib.request as u; u.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$2" && return
    else
        die "curl is needed. Install the curl package of your system first."
    fi
    die "could not download $1. Check the network connection and run this again."
}

# The Python versions that all packages are published for.
fits() { "$1" -c 'import sys; sys.exit(not (3, 10) <= sys.version_info < (3, 15))' 2>/dev/null; }

# Sets PY to a Python of this computer that fits, else to one downloaded for this program only.
find_python() {
    local p
    for p in python3 python3.14 python3.13 python3.12 python3.11 python3.10 "$DATA/python/bin/python3"; do
        if have "$p" && fits "$p"; then PY="$(command -v "$p")"; return; fi
    done
    say "Python 3.10 to 3.14 is not on this computer; getting one for this program only."
    fetch "https://github.com/astral-sh/uv/releases/latest/download/uv-$ARCH-unknown-linux-gnu.tar.gz" "$WORK/uv.tar.gz"
    tar -xzf "$WORK/uv.tar.gz" -C "$WORK" --strip-components=1
    "$WORK/uv" python install --quiet --no-bin --no-cache --install-dir "$WORK/python" 3.13 || die "Python could not be downloaded; run this again."
    rm -rf "$DATA/python"
    mv "$WORK"/python/cpython-3.13.*/ "$DATA/python"
    PY="$DATA/python/bin/python3"
}

get_source() {
    local here=""
    if [ -f "${BASH_SOURCE[0]:-}" ]; then here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
    mkdir "$WORK/source"
    if [ -n "$here" ] && grep -qs '^name = "greysearch"' "$here/pyproject.toml"; then
        cp "$here"/*.py "$here/pyproject.toml" "$here/requirements.txt" "$here/README.md" "$here/LICENSE" "$WORK/source/"
    else
        fetch "$ARCHIVE" "$WORK/source.tar.gz"
        tar -xzmf "$WORK/source.tar.gz" -C "$WORK/source" --strip-components=1
    fi
}

make_venv() {
    if fits "$VENV/bin/python" && "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
        return
    fi
    rm -rf "$VENV"
    if "$PY" -m venv "$VENV" >/dev/null 2>&1 && "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then return; fi
    rm -rf "$VENV"
    "$PY" -m venv --without-pip "$VENV" || die "$PY cannot make a virtual environment."
    fetch https://bootstrap.pypa.io/get-pip.py "$WORK/get-pip.py"
    "$VENV/bin/python" "$WORK/get-pip.py" --quiet
}

missing_libraries() {
    local chrome name rest
    for chrome in "$BROWSERS"/chromium-*/chrome-linux*/chrome; do
        ldd "$chrome" 2>/dev/null | while read -r name rest; do
            case "$rest" in *"not found"*) say "$name" ;; esac
        done
    done | sort -u
}

no_fonts() { ! have fc-list || [ -z "$(fc-list 2>/dev/null | head -n 1)" ]; }

# Sets NEED to the command that installs what the browser lacks.
system_command() {
    local missing="$1" name late=""
    NEED=()
    if have apt-get; then
        if [ -n "$(dpkg-query -W 'lib*t64' 2>/dev/null)" ]; then late=t64; fi
        NEED=(apt-get install -y --no-install-recommends)
        for name in libasound2 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 libcups2 libglib2.0-0; do NEED+=("$name$late"); done
        NEED+=(libcairo2 libdbus-1-3 libdrm2 libgbm1 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 libxdamage1
               libxext6 libxfixes3 libxkbcommon0 libxrandr2 fontconfig fonts-liberation)
    elif have dnf || have zypper; then
        if have dnf; then NEED=(dnf install -y); else NEED=(zypper --non-interactive install); fi
        for name in $missing; do NEED+=("$name()(64bit)"); done
        NEED+=(fontconfig liberation-fonts)
    elif have pacman; then
        NEED=(pacman -S --needed --noconfirm nss nspr at-spi2-core cups libdrm libxkbcommon libxcomposite libxdamage libxrandr mesa
              alsa-lib pango cairo fontconfig ttf-liberation)
    fi
}

as_root() {
    if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi
}

can_be_root() {
    [ "$(id -u)" = 0 ] && return 0
    have sudo || return 1
    sudo -n true 2>/dev/null && return 0
    id -nG | grep -qwE 'sudo|wheel|admin' && { : </dev/tty; } 2>/dev/null || return 1
    say "Your password is needed to install them:"
    sudo -v </dev/tty
}

system_packages() {
    local missing
    missing="$(missing_libraries)"
    if [ -z "$missing" ] && ! no_fonts; then return; fi
    step "System packages for the browser"
    say "Not on this computer yet: $(printf '%s' "${missing:-fonts}" | tr '\n' ' ')"
    system_command "$missing"
    if [ ${#NEED[@]} = 0 ]; then return; fi
    if can_be_root; then
        if have apt-get; then as_root apt-get update -q || true; fi
        if have pacman && ! ls /var/lib/pacman/sync/*.db >/dev/null 2>&1; then as_root pacman -Sy; fi
        as_root env DEBIAN_FRONTEND=noninteractive "${NEED[@]}" || say "The packages could not be installed; see above."
    fi
}

finish() {
    local missing
    missing="$(missing_libraries)"
    case ":$PATH:" in
        *":$BIN:"*) ;;
        *) say; say "$BIN is not on your PATH. Add this line to ~/.profile or ~/.bashrc and open a new terminal:"
           say "  export PATH=\"$BIN:\$PATH\"" ;;
    esac
    say
    if [ -n "$missing" ]; then
        say "greysearch is installed, but its browser cannot start without system packages, and only an administrator can add them."
        say "Until then it reads plain pages and PDFs and searches Wikipedia and Stack Overflow. It cannot ask the other search"
        say "engines, read pages that need JavaScript, or make PDF guides."
        if [ ${#NEED[@]} != 0 ]; then
            say "This one command fixes it:"
            say
            if have apt-get; then say "  sudo apt-get update && sudo ${NEED[*]}"; else say "  sudo $(printf '%q ' "${NEED[@]}")"; fi
            say
            say "Then run: greysearch doctor"
        else
            say "Install the packages of your system that hold: $(printf '%s' "$missing" | tr '\n' ' ')"
        fi
        exit 1
    fi
    if [ "$CHECKED" = no ]; then
        say "greysearch is installed, but a check above failed. Try it again later with: greysearch doctor"
        exit 1
    fi
    say "greysearch is ready. Try:"
    say
    say "  greysearch ask \"Why is the sky blue?\""
}

main() {
    local connect=yes
    [ -n "${GREYSEARCH_NO_CONNECT:-}" ] && connect=no
    while [ $# -gt 0 ]; do
        case "$1" in
            --no-connect) connect=no ;;
            --uninstall) uninstall; exit 0 ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; die "unknown option $1" ;;
        esac
        shift
    done

    [ "$(uname -s)" = Linux ] || die "this runs on Linux only; this is $(uname -s)."
    case "$(uname -m)" in x86_64) ARCH=x86_64 ;; aarch64|arm64) ARCH=aarch64 ;; *) die "this needs a 64-bit Intel, AMD or ARM processor; this is $(uname -m)." ;; esac
    if ldd --version 2>&1 | grep -qi musl; then die "this needs a Linux with glibc; Alpine and other musl systems do not work."; fi
    have tar && have gzip || die "tar and gzip are needed. Install these two packages of your system first."
    if [ -e "$BIN/greysearch" ] && ! ours; then die "$BIN/greysearch belongs to something else. Move it away first."; fi

    mkdir -p "$DATA" "$BIN"
    rm -rf "$WORK"
    mkdir "$WORK"
    trap 'rm -rf "$WORK"' EXIT
    export TMPDIR="$WORK" PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PLAYWRIGHT_BROWSERS_PATH="$BROWSERS"
    NEED=()
    CHECKED=yes

    step "Program ($DATA)"
    find_python
    get_source
    make_venv
    "$VENV/bin/python" -m pip install --quiet --upgrade "$WORK/source" || die "the Python packages could not be installed; see above."
    ln -sfn "$VENV/bin/greysearch" "$BIN/greysearch"
    "$VENV/bin/greysearch" --version

    step "Browser (about 180 MB the first time)"
    "$VENV/bin/python" -m patchright install --no-shell --no-progress chromium || die "the browser could not be downloaded; run this again."
    system_packages

    step "Checks"
    "$VENV/bin/greysearch" doctor || CHECKED=no

    if [ "$connect" = yes ]; then
        step "AI agents"
        "$BIN/greysearch" connect || say "The lines above say what was not connected. greysearch itself works without it."
    fi
    finish
}

main "$@"
