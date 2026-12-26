#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
here="$PWD"
py="${PYTHON:-python3}"
"$py" -c 'import sys; sys.exit(sys.platform != "linux" or sys.version_info < (3, 11))' ||
    { echo "Grey Search needs Linux and Python 3.11 or newer" >&2; exit 1; }
[ -x .venv/bin/python ] || "$py" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt
command -v chromium >/dev/null || .venv/bin/python -m patchright install chromium
mkdir -p "$HOME/.local/bin"
printf '#!/usr/bin/env bash\nexec "%s/.venv/bin/python" "%s/greysearch_cli.py" "$@"\n' "$here" "$here" > "$HOME/.local/bin/greysearch"
chmod +x "$HOME/.local/bin/greysearch"
"$HOME/.local/bin/greysearch" doctor
echo 'Installed. Try: greysearch ask "your question"'
