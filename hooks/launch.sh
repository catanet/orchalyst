#!/bin/sh
# Passes a hook of Claude Code on to `orchalyst hook start` or `orchalyst hook turn`.
# "start" runs before every shell command, so only one that might start a session costs more
# than a few milliseconds. The exit code is always 0, because 2 would block the call or the turn.
# The `|| true` in hooks.json is for this file: sh exits with 2 if an update has removed it.

input=$(cat) # first, since Claude Code reports a hook that leaves its input unread
[ -n "${AO_SESSION_ID-}" ] && [ -n "${AO_PROJECT_ID-}" ] || exit 0

if [ "$1" = start ]; then
    # Known limit: "ao" built from variables or substitutions. This prevents drift, not attacks.
    case $input in
        # A dot before "ao" or a slash or hyphen after it makes it a folder, such as ~/.ao/data.
        *[!.][Aa][Oo][!/-]* | *'"mcp__'*) ;;
        # To the shell, 'a'o, "a"o and a\o are "ao" too. In JSON, \" is a quote and \\ a backslash.
        *[Aa][\'\"\\][Oo]* | *[Aa][\'\"\\][\'\"\\][Oo]*) ;;
        *[Aa][\'\"\\][\'\"\\][\'\"\\][Oo]* | *[Aa][\'\"\\][\'\"\\][\'\"\\][\'\"\\][Oo]*) ;;
        *) exit 0 ;;
    esac
    case $input in
        *spawn* | *switch* | *fork* | *restore* | *start* | *call*) ;;
        *automation* | *trigger* | *execute*) ;;
        *[\'\$\`\\]*) ;; # The shell can put such a word together from these.
        *) exit 0 ;;
    esac
fi

orchalyst=$(command -v orchalyst) || orchalyst=$HOME/.local/bin/orchalyst
if answer=$(printf '%s\n' "$input" | "$orchalyst" hook "$1" 2>/dev/null); then
    [ -z "$answer" ] || printf '%s\n' "$answer"
    exit 0
fi

# Without an orchalyst that answers, nothing is checked. Say so once per chat, or on every turn
# if that cannot be noted.
[ "$1" = turn ] || exit 0
note=${CLAUDE_PLUGIN_DATA:-/dev/null}/notice-${CLAUDE_CODE_SESSION_ID:-$AO_SESSION_ID}
[ ! -d "$note" ] || exit 0
mkdir -p "$note" 2>/dev/null

if [ -x "$orchalyst" ]; then
    version=$("$orchalyst" --version 2>/dev/null) || version="of an unknown version"
    problem="orchalyst $version did not answer"
else
    problem="no orchalyst command was found on PATH or in ~/.local/bin"
fi
echo "The orchalyst plugin checks nothing in this chat: $problem." \
    "It needs orchalyst 1.1 or later. Let the user know."
