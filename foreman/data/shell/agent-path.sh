# Read by every non-interactive bash an agent starts (BASH_ENV; FOR-321).
#
# A login shell (`bash -lc`, as Codex starts one) reads the machine's profile,
# which may set PATH anew. This puts the directory of Foreman's `git` first
# again. That directory holds nothing else, so no other program is hidden.
if [ -n "${FOREMAN_AGENT_BIN:-}" ]; then
    case "$PATH" in
        "$FOREMAN_AGENT_BIN" | "$FOREMAN_AGENT_BIN":*) ;;
        *) PATH="$FOREMAN_AGENT_BIN:$PATH" ;;
    esac
    export PATH
fi
