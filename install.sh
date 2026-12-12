#!/usr/bin/env bash
# Jarvis installer. Idempotent - safe to re-run.
set -uo pipefail

cd "$(dirname "$0")"
HERE="$(pwd)"
bold() { printf "\033[1m%s\033[0m\n" "$1"; }
ok()   { printf "  \033[32mok\033[0m    %s\n" "$1"; }
warn() { printf "  \033[33mtodo\033[0m  %s\n" "$1"; }
bad()  { printf "  \033[31mFAIL\033[0m  %s\n" "$1"; }

WITH_PYTHON=0
ENABLE_JOBS=0
for a in "$@"; do
  case "$a" in
    --with-python) WITH_PYTHON=1 ;;
    --enable-jobs) ENABLE_JOBS=1 ;;
    -h|--help)
      echo "usage: ./install.sh [--with-python] [--enable-jobs]"
      echo "  --with-python   also download and install Python 3.13 from python.org"
      echo "  --enable-jobs   install + start the background jobs (iMessage watcher, briefing, ...)"
      exit 0 ;;
  esac
done

bold "JARVIS INSTALL"
echo "  $HERE"
echo

# ---------- 1. python ----------
bold "1. Python"

PY_URL="https://www.python.org/ftp/python/3.13.15/python-3.13.15-macos11.pkg"
PY_SIGNER="Python Software Foundation"

# Version comparison is done by Python itself. BSD sort on macOS does not
# reliably support -V, and /usr/bin/python3 can be a stub that exits nonzero
# when Command Line Tools are absent - both of which look like "no Python".
find_python() {
  for c in python3.13 python3.12 python3.11 python3.10 python3 \
           /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
           /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    command -v "$c" >/dev/null 2>&1 || [ -x "$c" ] || continue
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' >/dev/null 2>&1; then
      echo "$c"; return 0
    fi
  done
  return 1
}

install_python_from_org() {
  local pkg; pkg="$(mktemp -d)/python.pkg"
  echo "  downloading Python 3.13 from python.org (~60MB)..."
  if ! curl -fL --progress-bar -o "$pkg" "$PY_URL"; then
    bad "download failed - check your connection, or use the manual option below"
    return 1
  fi

  # macOS verifies the Python Software Foundation's Developer ID signature and
  # notarization. A tampered or substituted package fails this check, so this
  # is a real integrity gate, not a formality.
  echo "  verifying Apple code signature..."
  if ! pkgutil --check-signature "$pkg" 2>/dev/null | grep -q "$PY_SIGNER"; then
    bad "signature check FAILED - not signed by $PY_SIGNER. Refusing to install."
    echo "     Delete $pkg and install manually from https://www.python.org/downloads/macos/"
    return 1
  fi
  ok "signed by $PY_SIGNER"

  echo
  echo "  Installing system-wide. macOS will ask for your password - that is sudo,"
  echo "  typed by you into your own terminal."
  echo
  sudo installer -pkg "$pkg" -target / || { bad "installer failed"; return 1; }
  rm -f "$pkg"
  hash -r 2>/dev/null || true
  return 0
}

PY_BIN="$(find_python || true)"

if [ -z "$PY_BIN" ] && [ "$WITH_PYTHON" = "1" ]; then
  install_python_from_org && PY_BIN="$(find_python || true)"
fi

if [ -z "$PY_BIN" ]; then
  bad "no Python 3.10 or newer on this Mac"
  echo
  echo "  What I found:"
  found_any=0
  for c in python3 python3.9 python3.10 python3.11 python3.12 python3.13 \
           /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    path="$(command -v "$c" 2>/dev/null || true)"
    [ -z "$path" ] && [ -x "$c" ] && path="$c"
    [ -z "$path" ] && continue
    found_any=1
    ver="$("$path" -V 2>&1 || echo "won't run")"
    printf "    %-46s %s\n" "$path" "$ver"
  done
  [ "$found_any" = "0" ] && echo "    (nothing named python3 anywhere on PATH)"
  echo
  echo "  Jarvis needs 3.10+ because the Claude Agent SDK and MCP both require it."
  echo "  Apple's bundled 3.9 also stopped getting security updates in Oct 2025,"
  echo "  so 'xcode-select --install' will not help - it has already given you all"
  echo "  the Python it has."
  echo
  bold "  Fix it in one command:"
  echo
  echo "      ./install.sh --with-python"
  echo
  echo "  That downloads Python 3.13 from python.org, verifies Apple's code"
  echo "  signature on it, installs it (you type your own password), and then"
  echo "  continues the rest of this install automatically."
  echo
  echo "  Or do it by hand: https://www.python.org/downloads/macos/"
  echo "  Download the 3.13 macOS 64-bit universal2 .pkg, run it, re-run ./install.sh"
  echo
  exit 1
fi
ok "$PY_BIN ($("$PY_BIN" -V 2>&1))"

# ---------- 2. venv ----------
bold "2. Virtualenv"
# A venv keeps this off system Python, which macOS marks externally-managed
# and refuses to pip into.
if [ ! -d .venv ]; then
  "$PY_BIN" -m venv .venv || { bad "venv creation failed"; exit 1; }
  ok "created .venv"
else
  ok ".venv already exists"
fi
VPY="$HERE/.venv/bin/python"
"$VPY" -m pip install --upgrade pip --quiet 2>/dev/null && ok "pip upgraded"

# ---------- 3. python deps ----------
bold "3. Dependencies"
echo "  installing (this takes a minute)..."
if "$VPY" -m pip install -r requirements.txt --quiet; then
  ok "all Python packages installed"
else
  bad "pip install failed - scroll up for the error"
  exit 1
fi

# ---------- 4. claude code cli ----------
bold "4. Claude Code CLI"
# claude-agent-sdk shells out to this binary; without it Jarvis cannot start.
# The native installer is Anthropic's recommended method and needs no Node.
if command -v claude >/dev/null 2>&1; then
  ok "claude found ($(command -v claude))"
else
  echo "  installing via the official native installer (no Node required)..."
  if curl -fsSL https://claude.ai/install.sh | bash; then
    # the installer puts it in ~/.local/bin, which may not be on PATH yet
    for d in "$HOME/.local/bin" "$HOME/.claude/bin"; do
      [ -d "$d" ] && case ":$PATH:" in *":$d:"*) ;; *) PATH="$d:$PATH";; esac
    done
    hash -r 2>/dev/null || true
    if command -v claude >/dev/null 2>&1; then
      ok "claude installed ($(command -v claude))"
      CLAUDE_DIR="$(dirname "$(command -v claude)")"
      # make it stick for future shells
      for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do
        [ -f "$rc" ] || continue
        if ! grep -q "$CLAUDE_DIR" "$rc" 2>/dev/null; then
          printf '\nexport PATH="%s:$PATH"\n' "$CLAUDE_DIR" >> "$rc"
          ok "added $CLAUDE_DIR to PATH in $(basename "$rc")"
        fi
      done
    else
      warn "installed but not on PATH - open a new terminal, then re-run ./install.sh"
    fi
  else
    warn "install failed - run manually: curl -fsSL https://claude.ai/install.sh | bash"
  fi
fi

# ---------- 5. config ----------
bold "5. Config"
[ -f .env ] || { cp .env.example .env; ok "created .env from template"; }
[ -f .env ] && ok ".env present"
[ -f config/contacts.json ] || { cp config/contacts.example.json config/contacts.json; ok "created config/contacts.json"; }
if [ ! -f config/owner.json ]; then
  cp config/owner.example.json config/owner.json
  warn "created config/owner.json - fill in YOUR name, iMessage address, phone and home before running"
elif grep -q "Your first name" config/owner.json; then
  warn "config/owner.json still has the example values - fill it in"
else
  ok "config/owner.json filled in"
fi
mkdir -p logs && ok "logs/ ready"

# ---------- 6. whatsapp bridge (optional) ----------
bold "6. WhatsApp bridge (optional)"
# Node is needed ONLY for this. Everything else in Jarvis runs without it.
if command -v npm >/dev/null 2>&1; then
  if [ -d bridges/whatsapp/node_modules ]; then
    ok "bridge deps already installed"
  else
    echo "  installing Baileys..."
    if (cd bridges/whatsapp && npm install --silent >/dev/null 2>&1); then
      ok "bridge deps installed (not linked yet - SETUP.md section 6)"
    else
      warn "bridge install failed - optional, skip unless you want WhatsApp"
    fi
  fi
else
  warn "no Node - WhatsApp skipped. Nothing else needs it. To add WhatsApp later:"
  echo "        install Node from https://nodejs.org (LTS .pkg), then re-run ./install.sh"
fi

# ---------- 7. launcher ----------
bold "7. Launcher"
# jarvis is kept in the repo (self-healing PATH + CLI bootstrap); just ensure +x
chmod +x jarvis 2>/dev/null && ok "./jarvis ready" || warn "could not chmod ./jarvis"

# ---------- 8. preflight ----------
echo
bold "8. Pre-flight"
"$VPY" doctor.py

# ---------- 9. background jobs (opt-in) ----------
if [ "$ENABLE_JOBS" = "1" ]; then
  bold "9. Background jobs"
  if grep -q "Your first name" config/owner.json 2>/dev/null; then
    bad "fill in config/owner.json first - the jobs text whoever is listed there"
    exit 1
  fi
  LA="$HOME/Library/LaunchAgents"
  mkdir -p "$LA"
  for tpl in launchd/*.plist; do
    name="$(basename "$tpl")"
    sed -e "s#__BASE__#$HERE#g" -e "s#__HOME__#$HOME#g" "$tpl" > "$LA/$name"
    launchctl unload "$LA/$name" 2>/dev/null
    launchctl load "$LA/$name" && ok "${name%.plist}" || warn "could not load $name"
  done
  echo "  Stop them all:  for f in ~/Library/LaunchAgents/com.personalagent.jarvis.*.plist; do launchctl unload \"\$f\"; done"
fi

cat <<'NEXT'
NEXT STEPS

  The only thing standing between you and working iMessage access:

    System Settings > Privacy & Security > Full Disk Access
      -> add Terminal, then QUIT AND REOPEN Terminal completely

  Then:

    ./jarvis

  When that works, turn on the always-on features (texting "jarvis: ..."
  to yourself, morning briefing, etc.):

    ./install.sh --enable-jobs

  Everything else (Telegram, Slack, Google, Signal, WhatsApp) is optional
  and documented in SETUP.md. Re-run ./install.sh any time; it is idempotent.

NEXT
