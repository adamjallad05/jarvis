#!/usr/bin/env bash
# Log the Claude Code CLI in, without needing `claude` on your PATH.
cd "$(dirname "$0")"

for d in "$HOME/.local/bin" "$HOME/.claude/bin"; do
  [ -d "$d" ] && case ":$PATH:" in *":$d:"*) ;; *) PATH="$d:$PATH";; esac
done
export PATH
hash -r 2>/dev/null || true

if ! command -v claude >/dev/null 2>&1; then
  echo "The Claude Code CLI isn't installed. Run ./jarvis once - it installs it."
  exit 1
fi

CLAUDE_BIN="$(command -v claude)"
CLAUDE_DIR="$(dirname "$CLAUDE_BIN")"
echo "Using: $CLAUDE_BIN"
echo

# Make it permanent so `claude` works in any new terminal from now on.
for rc in "$HOME/.zshrc" "$HOME/.bash_profile"; do
  [ -e "$rc" ] || touch "$rc" 2>/dev/null || continue
  if ! grep -qF "$CLAUDE_DIR" "$rc" 2>/dev/null; then
    printf '\n# added by Jarvis so the claude CLI is on PATH\nexport PATH="%s:$PATH"\n' "$CLAUDE_DIR" >> "$rc"
    echo "Added $CLAUDE_DIR to PATH in $rc (permanent from your next terminal)."
  fi
done
echo
echo "Starting Claude Code. Sign in through the browser, then type /exit."
echo "If the browser gives you a CODE, paste it back into this terminal."
echo
exec claude
