#!/usr/bin/env bash
# Proves the browser suite can fail: applies one deliberate regression at a time
# to a TEMP COPY of the panel (production code is never modified) and expects
# the suite to go red for each. Usage: tests/browser/mutation-check.sh
set -u
here="$(cd "$(dirname "$0")" && pwd)"
src="$here/../../custom_components/ai_plugin/frontend/history-panel.js"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$here"

# name | python regex | replacement
mutations=(
  "no-request-bump-on-identity-change|    \+\+this\.request;\n    \+\+this\.identity;|    ++this.identity;"
  "identity-keeps-groups|    this\.groups = \[\];\n    this\.group = null;\n    this\.error = \"\";\n    this\.render\(\);|    this.error = \"\";\n    this.render();"
  "clear-does-not-invalidate-refresh|    const identity = this\.identity;\n    \+\+this\.request;|    const identity = this.identity;"
  "clear-ignores-identity|this\.entry === entry && this\.identity === identity && this\.isConnected\) \{\n        \+\+this\.request|this.entry === entry \&\& this.isConnected) {\n        ++this.request"
  "stale-list-accepted|const result = await this\.call\(\"list\", this\.entry \? \{ entry_id: this\.entry \} : \{\}\);\n      if \(request !== this\.request\) return;|const result = await this.call(\"list\", this.entry ? { entry_id: this.entry } : {});"
  "stale-get-accepted|if \(request !== this\.request\) return;\n      this\.group = result\.group;|this.group = result.group;"
  "innerHTML-transcript|this\.node\(\"pre\", turn\.prompt \+|card.insertAdjacentHTML('beforeend', '<pre>' + turn.prompt + '</pre>'); this.node(\"pre\", turn.prompt +"
  "admin-check-dropped-in-render|if \(!this\._hass\?\.user\?\.is_admin\) \{|if (false) {"
  "error-keeps-transcript|      this\.group = null;\n      this\.groups = \[\];\n      if \(recover|      if (recover"
  "unmount-keeps-state|\+\+this\.request; this\.group = null; this\.groups = \[\]; this\.render\(\); \}|this.render(); }"
  "clear-no-confirm|!window\.confirm\(\"Clear recent Assist history for this integration\? This cannot be undone\.\"\)|false"
)

fail=0
for m in "${mutations[@]}"; do
  IFS='|' read -r name pattern repl <<<"$m"
  python3 - "$src" "$tmp/panel.js" "$pattern" "$repl" <<'PY'
import re, sys
src, dst, pat, rep = sys.argv[1:5]
text = open(src, encoding="utf-8").read()
new, n = re.subn(pat, lambda _m: rep.replace("\\n", "\n"), text, count=1)
if n != 1:
    sys.exit("mutation did not apply")
open(dst, "w", encoding="utf-8").write(new)
PY
  if [ $? -ne 0 ]; then echo "SKIP  $name (pattern no longer matches the panel; update this script)"; fail=1; continue; fi
  if HISTORY_PANEL_JS="$tmp/panel.js" npx playwright test --reporter=dot >/dev/null 2>&1; then
    echo "SURVIVED  $name  <-- suite stayed green: coverage gap"; fail=1
  else
    echo "killed    $name"
  fi
done
exit $fail
