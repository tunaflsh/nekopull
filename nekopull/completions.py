"""Shell completion script generators (bash, zsh, PowerShell)."""

from __future__ import annotations

import argparse
import sys

from .constants import _CODEC_IDS, _LANGUAGES, _RESOLUTIONS, _SHOW_EDITABLE_KEYS
from .models import Config

_SHOW_OPTION_FLAGS = [
    "--title",
    "--begin",
    "--levels",
    "--codec",
    "--type",
    "--resolutions",
    "--groups",
    "--audio",
    "--subs",
    "--hardsub",
    "--no-hardsub",
    "--mtl",
    "--no-mtl",
    "--otl",
    "--no-otl",
    "--batch",
    "--no-batch",
    "--private-magnet",
    "--no-private-magnet",
    "--subdir",
    "--dry-run",
]

_COMPLETIONS = {
    "global": ["--config", "--version", "-v", "--verbose", "--log-file", "--log-backups"],
    "commands": {
        "run": ["--dry-run"],
        "lookup": ["--limit", "--group", "--episodes"],
        "list": [],
        "add": [*_SHOW_OPTION_FLAGS],
        "remove": ["--forget", "--dry-run"],
        "edit": [*_SHOW_OPTION_FLAGS, "--all", "--fetch-title", "--unset"],
        "forget": ["--episode", "--dry-run"],
        "daemon": ["--interval", "--dry-run"],
        "verify": [],
        "completion": [],
    },
}

_COMPLETION_NAMES = " ".join(_COMPLETIONS["commands"])
_COMPLETION_GLOBALS = " ".join(_COMPLETIONS["global"])
_COMPLETION_SHOW_KEYS = sorted(_SHOW_EDITABLE_KEYS)
_COMPLETION_LANGUAGES = sorted(_LANGUAGES)
_COMPLETION_RESOLUTIONS = _RESOLUTIONS
_COMPLETION_LEVELS = ("0", "1", "2", "3")
_COMPLETION_CODECS = tuple(_CODEC_IDS)
_COMPLETION_VIDEO_TYPES = (
    "bd_disc",
    "bd_mini",
    "bd_encode",
    "bd_remux",
    "web_dl",
    "web_encode",
    "web_mini",
    "tv_encode",
    "tv_raw",
    "dvd_disc",
    "dvd_encode",
    "dvd_raw",
    "hybrid",
    "laserdisc",
    "vhs",
    "other",
)
_COMPLETION_BASH_CASES = "\n".join(
    f'        {name}) opts="{" ".join(options)}" ;;' if options else f'        {name}) opts="" ;;'
    for name, options in _COMPLETIONS["commands"].items()
)
_COMPLETION_ZSH_CASES = "\n".join(
    f"        {name}) opts=({' '.join(options)});;" if options else f"        {name}) opts=();;"
    for name, options in _COMPLETIONS["commands"].items()
)
_COMPLETION_PWSH_CASES = "\n".join(
    f"        '{name}' {{ $opts = @({', '.join(repr(o) for o in options)}) }}"
    for name, options in _COMPLETIONS["commands"].items()
)


def _bash_completion() -> str:
    template = r"""# bash completion for nekopull
# nekopull completion bash > ~/.local/share/bash-completion/completions/nekopull

_nekopull_config() {
    local i word
    for ((i = 1; i < COMP_CWORD; i++)); do
        word="${COMP_WORDS[i]}"
        case "$word" in
            --config)
                if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then
                    printf '%s\n' "${COMP_WORDS[i+2]}"
                else
                    printf '%s\n' "${COMP_WORDS[i+1]}"
                fi
                return ;;
            --config=*) printf '%s\n' "${word#--config=}"; return ;;
        esac
    done
}

_nekopull_list() {
    local config
    config="$(_nekopull_config)"
    if [[ -n "$config" ]]; then
        nekopull --config "$config" list "$@" 2>/dev/null
    else
        nekopull list "$@" 2>/dev/null
    fi
}

_nekopull_ids() {
    _nekopull_list | cut -f1
}

_nekopull_episodes() {
    local show
    show="$(_nekopull_show_arg)"
    [[ -n "$show" ]] || return 0
    _nekopull_list "$show" | cut -f1
}

_nekopull_show_arg() {
    local i=1 word
    while (( i < COMP_CWORD )); do
        [[ "${COMP_WORDS[i]}" == "forget" ]] && break
        (( i++ ))
    done
    (( i++ ))
    while (( i < COMP_CWORD )); do
        word="${COMP_WORDS[i]}"
        case "$word" in
            --episode|--config|--log-file|--log-backups)
                if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then (( i += 3 )); else (( i += 2 )); fi ;;
            -*) (( i++ )) ;;
            *) printf '%s\n' "$word"; return ;;
        esac
    done
}

_nekopull_offer() {
    local cur="$1" candidate
    shift
    COMPREPLY=()
    for candidate in "$@"; do
        [[ $candidate == "$cur"* ]] && COMPREPLY+=("$candidate")
    done
}

_nekopull_offer_eq() {
    local eq_prefix="$1" cur="$2" candidate
    shift 2
    COMPREPLY=()
    for candidate in "$@"; do
        [[ $candidate == "$cur"* ]] && COMPREPLY+=("${eq_prefix}${candidate}")
    done
}

_nekopull_offer_csv() {
    local eq_prefix="$1" cur="$2" prefix="" needle="$2" candidate
    shift 2
    if [[ "$cur" == *,* ]]; then
        prefix="${cur%,*},"
        needle="${cur##*,}"
    fi
    COMPREPLY=()
    for candidate in "$@"; do
        if [[ ",$prefix" != *",$candidate,"* && "$candidate" == "$needle"* ]]; then
            COMPREPLY+=("${eq_prefix}${prefix}${candidate}")
        fi
    done
}

_nekopull_lines() {
    local cur="$1" line
    shift
    COMPREPLY=()
    while IFS= read -r line; do
        [[ -n "$line" && $line == "$cur"* ]] && COMPREPLY+=("$line")
    done < <("$@")
}

_nekopull_lines_eq() {
    local eq_prefix="$1" cur="$2" line
    shift 2
    COMPREPLY=()
    while IFS= read -r line; do
        [[ -n "$line" && $line == "$cur"* ]] && COMPREPLY+=("${eq_prefix}${line}")
    done < <("$@")
}

_nekopull_files() {
    local cur="$1" eq_prefix="${2:-}" file
    COMPREPLY=()
    if [[ -z "$eq_prefix" ]]; then
        compopt -o filenames 2>/dev/null || true
    fi
    while IFS= read -r file; do
        COMPREPLY+=("${eq_prefix}${file}")
    done < <(compgen -f -- "$cur")
}

_nekopull() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    local prev=""
    (( COMP_CWORD > 0 )) && prev="${COMP_WORDS[COMP_CWORD-1]}"
    local opt="" eq_prefix="" val="$cur" has_eq=0 cmd="" cmd_pos=0 opts="" word i j has_all=0
    i=1
    while (( i < COMP_CWORD )); do
        word="${COMP_WORDS[i]}"
        case "$word" in
            --config|--log-file|--log-backups)
                if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then (( i += 3 )); else (( i += 2 )); fi ;;
            run|lookup|list|add|remove|edit|forget|daemon|verify|completion)
                cmd="$word"
                cmd_pos=$i
                for (( j = i + 1; j < COMP_CWORD; j++ )); do
                    [[ "${COMP_WORDS[j]}" == "--all" ]] && has_all=1
                done
                break ;;
            *) (( i++ )) ;;
        esac
    done
    if [[ "$cur" == "=" && COMP_CWORD -ge 2 ]]; then
        opt="$prev"
        val=""
        has_eq=1
    elif [[ "$prev" == "=" && COMP_CWORD -ge 2 ]]; then
        opt="${COMP_WORDS[COMP_CWORD-2]}"
        has_eq=1
    elif [[ "$cur" == --*=* ]]; then
        opt="${cur%%=*}"
        eq_prefix="${opt}="
        val="${cur#*=}"
        has_eq=1
    else
        opt="$prev"
    fi
    case "$opt" in
        --config|--log-file) _nekopull_files "$val" "$eq_prefix"; return 0 ;;
        --log-backups) return 0 ;;
        --episode) [[ "$cmd" == "forget" ]] && { _nekopull_lines_eq "$eq_prefix" "$val" _nekopull_episodes; return 0; } ;;
        --interval) [[ "$cmd" == "daemon" ]] && { _nekopull_offer_eq "$eq_prefix" "$val" 30m 1h 6h 1d; return 0; } ;;
        --unset) [[ "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @SHOW_KEYS@; return 0; } ;;
        --codec) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @CODECS@; return 0; } ;;
        --type) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @VIDEO_TYPES@; return 0; } ;;
        --resolutions) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @RESOLUTIONS@; return 0; } ;;
        --levels) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @LEVELS@; return 0; } ;;
        --audio|--subs) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @LANGUAGES@; return 0; } ;;
        --subdir) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_eq "$eq_prefix" "$val" true false; return 0; } ;;
        --title|--begin|--groups) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && return 0 ;;
        --limit|--group) [[ "$cmd" == "lookup" ]] && return 0 ;;
    esac
    (( has_eq )) && return 0
    if [[ -z "$cmd" ]]; then
        if [[ "$cur" == -* ]]; then
            _nekopull_offer "$cur" @GLOBALS@
        else
            _nekopull_offer "$cur" @NAMES@
        fi
        return 0
    fi
    if [[ "$cur" == -* ]]; then
        case "$cmd" in
@BASH_CASES@
        esac
        _nekopull_offer "$cur" $opts
        return 0
    fi
    case "$cmd" in
        run|forget|remove)
            _nekopull_lines "$cur" _nekopull_ids ;;
        list)
            (( COMP_CWORD == cmd_pos + 1 )) && _nekopull_lines "$cur" _nekopull_ids ;;
        edit)
            (( has_all )) || _nekopull_lines "$cur" _nekopull_ids ;;
        completion)
            (( COMP_CWORD == cmd_pos + 1 )) && _nekopull_offer "$cur" bash zsh powershell ;;
    esac
    return 0
}

complete -F _nekopull nekopull
"""
    return (
        template.replace("@NAMES@", _COMPLETION_NAMES)
        .replace("@GLOBALS@", _COMPLETION_GLOBALS)
        .replace("@SHOW_KEYS@", " ".join(_COMPLETION_SHOW_KEYS))
        .replace("@CODECS@", " ".join(_COMPLETION_CODECS))
        .replace("@VIDEO_TYPES@", " ".join(_COMPLETION_VIDEO_TYPES))
        .replace("@RESOLUTIONS@", " ".join(_COMPLETION_RESOLUTIONS))
        .replace("@LEVELS@", " ".join(_COMPLETION_LEVELS))
        .replace("@LANGUAGES@", " ".join(_COMPLETION_LANGUAGES))
        .replace("@BASH_CASES@", _COMPLETION_BASH_CASES)
    )


def _zsh_completion() -> str:
    template = r"""#compdef nekopull
# nekopull completion zsh > ~/.zfunc/_nekopull

_nekopull_config() {
    local i word
    for (( i = 2; i < CURRENT; i++ )); do
        word=$words[i]
        case $word in
            --config) print -r -- $words[i+1]; return ;;
            --config=*) print -r -- ${word#--config=}; return ;;
        esac
    done
}

_nekopull_list() {
    local config
    config="$(_nekopull_config)"
    if [[ -n $config ]]; then
        nekopull --config $config list "$@" 2>/dev/null
    else
        nekopull list "$@" 2>/dev/null
    fi
}

_nekopull_ids() { _nekopull_list | cut -f1 }

_nekopull_episodes() {
    local show
    show="$(_nekopull_show_arg)"
    [[ -n $show ]] || return 0
    _nekopull_list $show | cut -f1
}

_nekopull_show_arg() {
    local -a argv
    argv=(${words[2,CURRENT-1]})
    local i=1 word
    while (( i <= $#argv )); do
        [[ $argv[i] == forget ]] && break
        (( i++ ))
    done
    (( i++ ))
    while (( i <= $#argv )); do
        word=$argv[i]
        case $word in
            --episode|--config|--log-file|--log-backups) (( i += 2 )) ;;
            -*) (( i++ )) ;;
            *) print -r -- $word; return ;;
        esac
    done
}

_nekopull_shows() {
    local -a ids shows
    local -A titles
    local id title
    while IFS=$'\t' read -r id title _; do
        if [[ -n $id ]]; then
            ids+=("$id")
            titles[$id]=$title
        fi
    done < <(_nekopull_list)
    (( $#ids )) || return 1
    for id in $ids; do
        title=${titles[$id]:-}
        if [[ -z $title || $title == $id ]]; then
            shows+=("$id")
        else
            title=${title//\\/\\\\}
            title=${title//:/\\:}
            shows+=("$id:$title")
        fi
    done
    _describe 'show' shows
}

_nekopull() {
    local cur=${words[CURRENT]} prev=${words[CURRENT-1]} cmd="" word i j cmd_pos=0 has_all=0
    local -a opts ids
    if [[ $prev == --config || $prev == --log-file ]]; then
        _files
        return
    fi
    if [[ $cur == --config=* || $cur == --log-file=* ]]; then
        compset -P '*='
        _files
        return
    fi
    if [[ $prev == --episode || $cur == --episode=* ]]; then
        ids=(${(f)"$(_nekopull_episodes)"})
        if (( $#ids )); then
            if [[ $cur == --episode=* ]]; then
                local -a cand
                local ep
                for ep in $ids; do
                    cand+=("--episode=$ep")
                done
                compadd -a cand
            else
                compadd -a ids
            fi
        else
            _message 'episode or pack spec, e.g. S03E09 or S04E01-E16'
        fi
        return
    fi
    if [[ $prev == --interval ]]; then
        compadd -- 30m 1h 6h 1d
        return
    fi
    if [[ $cur == --interval=* ]]; then
        compset -P '*='
        compadd -- 30m 1h 6h 1d
        return
    fi
    if [[ $prev == --limit || $prev == --group || $prev == --log-backups || $cur == --limit=* || $cur == --group=* || $cur == --log-backups=* ]]; then
        return
    fi
    if [[ $prev == --title || $prev == --begin || $prev == --groups || $cur == --title=* || $cur == --begin=* || $cur == --groups=* ]]; then
        return
    fi
    i=2
    while (( i < CURRENT )); do
        word=$words[i]
        case $word in
            --config|--log-file|--log-backups) (( i += 2 )) ;;
            run|lookup|list|add|remove|edit|forget|daemon|verify|completion)
                cmd=$word
                cmd_pos=$i
                for (( j = i + 1; j < CURRENT; j++ )); do
                    [[ $words[j] == --all ]] && has_all=1
                done
                break ;;
            *) (( i++ )) ;;
        esac
    done
    if [[ -z $cmd ]]; then
        if [[ $cur == -* ]]; then
            compadd -- @GLOBALS@
        else
            compadd -- @NAMES@
        fi
        return
    fi
    if [[ $cmd == edit && $prev == --unset ]]; then
        compset -P '*,'
        compadd -- @SHOW_KEYS@
        return
    fi
    if [[ $cmd == edit && $cur == --unset=* ]]; then
        compset -P '*='
        compset -P '*,'
        compadd -- @SHOW_KEYS@
        return
    fi
    if [[ $cmd == add || $cmd == edit ]]; then
        case $prev in
            --codec) compset -P '*,'; compadd -- @CODECS@; return ;;
            --type) compset -P '*,'; compadd -- @VIDEO_TYPES@; return ;;
            --resolutions) compset -P '*,'; compadd -- @RESOLUTIONS@; return ;;
            --levels) compset -P '*,'; compadd -- @LEVELS@; return ;;
            --audio|--subs) compset -P '*,'; compadd -- @LANGUAGES@; return ;;
            --subdir) compadd -- true false; return ;;
        esac
        case $cur in
            --codec=*) compset -P '*='; compset -P '*,'; compadd -- @CODECS@; return ;;
            --type=*) compset -P '*='; compset -P '*,'; compadd -- @VIDEO_TYPES@; return ;;
            --resolutions=*) compset -P '*='; compset -P '*,'; compadd -- @RESOLUTIONS@; return ;;
            --levels=*) compset -P '*='; compset -P '*,'; compadd -- @LEVELS@; return ;;
            --audio=*|--subs=*) compset -P '*='; compset -P '*,'; compadd -- @LANGUAGES@; return ;;
            --subdir=*) compset -P '*='; compadd -- true false; return ;;
        esac
    fi
    if [[ $cur == -* ]]; then
        case $cmd in
@ZSH_CASES@
        esac
        compadd -- $opts
        return
    fi
    case $cmd in
        run|forget|remove)
            _nekopull_shows ;;
        list)
            (( CURRENT == cmd_pos + 1 )) && _nekopull_shows ;;
        edit)
            (( has_all )) || _nekopull_shows ;;
        completion)
            (( CURRENT == cmd_pos + 1 )) && compadd -- bash zsh powershell ;;
    esac
}

_nekopull "$@"
"""
    return (
        template.replace("@NAMES@", _COMPLETION_NAMES)
        .replace("@GLOBALS@", _COMPLETION_GLOBALS)
        .replace("@SHOW_KEYS@", " ".join(_COMPLETION_SHOW_KEYS))
        .replace("@CODECS@", " ".join(_COMPLETION_CODECS))
        .replace("@VIDEO_TYPES@", " ".join(_COMPLETION_VIDEO_TYPES))
        .replace("@RESOLUTIONS@", " ".join(_COMPLETION_RESOLUTIONS))
        .replace("@LEVELS@", " ".join(_COMPLETION_LEVELS))
        .replace("@LANGUAGES@", " ".join(_COMPLETION_LANGUAGES))
        .replace("@ZSH_CASES@", _COMPLETION_ZSH_CASES)
    )


def _powershell_completion() -> str:
    pwsh_names = ", ".join(repr(name) for name in _COMPLETIONS["commands"])
    pwsh_globals = ", ".join(repr(flag) for flag in _COMPLETIONS["global"])
    pwsh_show_keys = ", ".join(repr(k) for k in _COMPLETION_SHOW_KEYS)
    pwsh_codecs = ", ".join(repr(c) for c in _COMPLETION_CODECS)
    pwsh_video_types = ", ".join(repr(t) for t in _COMPLETION_VIDEO_TYPES)
    pwsh_resolutions = ", ".join(repr(r) for r in _COMPLETION_RESOLUTIONS)
    pwsh_levels = ", ".join(repr(lv) for lv in _COMPLETION_LEVELS)
    pwsh_languages = ", ".join(repr(lang) for lang in _COMPLETION_LANGUAGES)
    template = r"""# PowerShell completion for nekopull
# nekopull completion powershell | Out-String | Invoke-Expression

Register-ArgumentCompleter -Native -CommandName @('nekopull', 'nekopull.exe') -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)

    $tokens = @()
    $csvText = $null
    $elements = $commandAst.CommandElements
    for ($i = 1; $i -lt $elements.Count; $i++) {
        $el = $elements[$i]
        $rawText = $el.Extent.Text
        if ($el.Extent.StartOffset -le $cursorPosition -and $el.Extent.EndOffset -ge $cursorPosition -and $rawText -like '*,*' -and $rawText -notmatch '^[''"]') {
            $csvText = $rawText.Substring(0, $cursorPosition - $el.Extent.StartOffset)
            continue
        }
        if ($el.Extent.EndOffset -lt $cursorPosition -or ($el.Extent.EndOffset -eq $cursorPosition -and -not $wordToComplete)) {
            if ($el -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
                $tokens += $el.Value
            } else {
                $tokens += $rawText
            }
        }
    }
    $prev = if ($tokens.Count -gt 0) { $tokens[$tokens.Count - 1] } else { '' }

    function Get-NekopullConfig {
        for ($i = 0; $i -lt $tokens.Count; $i++) {
            $t = $tokens[$i]
            if ($t -eq '--config' -and ($i + 1) -lt $tokens.Count) {
                return $tokens[$i + 1]
            }
            if ($t -like '--config=*') {
                return $t.Substring(9)
            }
        }
        return $null
    }

    function Invoke-NekopullList([string[]]$ExtraArgs) {
        $cfg = Get-NekopullConfig
        if ($cfg) {
            return (& nekopull --config $cfg list @ExtraArgs 2>$null)
        }
        return (& nekopull list @ExtraArgs 2>$null)
    }

    function Get-NekopullShowArg {
        $i = 0
        while ($i -lt $tokens.Count -and $tokens[$i] -ne 'forget') { $i++ }
        $i++
        while ($i -lt $tokens.Count) {
            $w = $tokens[$i]
            if ($w -in @('--episode', '--config', '--log-file', '--log-backups')) {
                $i += 2
                continue
            }
            if ($w -like '-*') {
                $i++
                continue
            }
            return $w
        }
        return $null
    }

    function Complete-NekopullFiles([string]$Prefix, [string]$EqPrefix) {
        foreach ($res in [System.Management.Automation.CompletionCompleters]::CompleteFilename($Prefix)) {
            if ($EqPrefix) {
                [System.Management.Automation.CompletionResult]::new(
                    "$EqPrefix$($res.CompletionText)",
                    $res.ListItemText,
                    'ParameterValue',
                    $res.ToolTip
                )
            } else {
                $res
            }
        }
    }

    function Complete-NekopullShows([string]$EqPrefix) {
        foreach ($line in (Invoke-NekopullList @())) {
            if (-not $line) { continue }
            $parts = $line -split "`t", 3
            $id = $parts[0]
            if (-not $id) { continue }
            $title = if ($parts.Count -gt 1) { $parts[1] } else { $id }
            $text = "$EqPrefix$id"
            if ($text -notlike "$wordToComplete*") { continue }
            $label = if ($title -and $title -ne $id) { "$id -- $title" } else { $id }
            $tip = if ($title) { $title } else { $id }
            [System.Management.Automation.CompletionResult]::new($text, $label, 'ParameterValue', $tip)
        }
    }

    function Complete-NekopullEpisodes([string]$EqPrefix) {
        $show = Get-NekopullShowArg
        if (-not $show) { return }
        foreach ($line in (Invoke-NekopullList @($show))) {
            if (-not $line) { continue }
            $parts = $line -split "`t", 2
            $ep = $parts[0]
            if (-not $ep) { continue }
            $title = if ($parts.Count -gt 1 -and $parts[1]) { $parts[1] } else { $ep }
            $text = "$EqPrefix$ep"
            if ($text -like "$wordToComplete*") {
                [System.Management.Automation.CompletionResult]::new($text, $ep, 'ParameterValue', $title)
            }
        }
    }

    function Complete-NekopullWords([string[]]$Candidates) {
        foreach ($cand in $Candidates) {
            if ($cand -like "$wordToComplete*") {
                [System.Management.Automation.CompletionResult]::new($cand, $cand, 'ParameterValue', $cand)
            }
        }
    }

    function Complete-NekopullCsv([string[]]$Candidates, [string]$EqPrefix) {
        if ($null -ne $csvText) {
            $rawVal = if ($EqPrefix) { $csvText.Substring($EqPrefix.Length) } else { $csvText }
            $comma = $rawVal.LastIndexOf(',')
            $needle = $rawVal.Substring($comma + 1)
            $seen = $rawVal.Substring(0, $comma).Split(',')
            foreach ($cand in $Candidates) {
                if ($cand -notin $seen -and $cand -like "$needle*") {
                    [System.Management.Automation.CompletionResult]::new($cand, $cand, 'ParameterValue', $cand)
                }
            }
            return
        }
        $val = if ($EqPrefix) { $wordToComplete.Substring($EqPrefix.Length) } else { $wordToComplete }
        $csvPrefix = ''
        $needle = $val
        $seen = @()
        $comma = $val.LastIndexOf(',')
        if ($comma -ge 0) {
            $csvPrefix = $val.Substring(0, $comma + 1)
            $needle = $val.Substring($comma + 1)
            $seen = $val.Substring(0, $comma).Split(',')
        }
        foreach ($cand in $Candidates) {
            if ($cand -notin $seen -and $cand -like "$needle*") {
                $text = "$EqPrefix$csvPrefix$cand"
                [System.Management.Automation.CompletionResult]::new($text, $cand, 'ParameterValue', $cand)
            }
        }
    }

    if ($prev -eq '--config' -or $prev -eq '--log-file') {
        return Complete-NekopullFiles $wordToComplete ''
    }
    if ($prev -eq '--log-backups') {
        return
    }
    if ($wordToComplete -like '--config=*') {
        return Complete-NekopullFiles $wordToComplete.Substring(9) '--config='
    }
    if ($wordToComplete -like '--log-file=*') {
        return Complete-NekopullFiles $wordToComplete.Substring(11) '--log-file='
    }
    if ($wordToComplete -like '--log-backups=*') {
        return
    }
    if ($wordToComplete -like '--episode=*') {
        return Complete-NekopullEpisodes '--episode='
    }
    if ($wordToComplete -like '--interval=*') {
        return Complete-NekopullWords @('--interval=30m', '--interval=1h', '--interval=6h', '--interval=1d')
    }
    if ($wordToComplete -like '--limit=*' -or $wordToComplete -like '--group=*' -or $wordToComplete -like '--title=*' -or $wordToComplete -like '--begin=*' -or $wordToComplete -like '--groups=*') {
        return
    }
    $showKeys = @(@PWSH_SHOW_KEYS@)
    $codecs = @(@PWSH_CODECS@)
    $videoTypes = @(@PWSH_VIDEO_TYPES@)
    $resolutions = @(@PWSH_RESOLUTIONS@)
    $levels = @(@PWSH_LEVELS@)
    $languages = @(@PWSH_LANGUAGES@)
    $matchTarget = if ($null -ne $csvText) { $csvText } else { $wordToComplete }
    if ($matchTarget -like '--unset=*') {
        return Complete-NekopullCsv $showKeys '--unset='
    }
    if ($matchTarget -like '--codec=*') {
        return Complete-NekopullCsv $codecs '--codec='
    }
    if ($matchTarget -like '--type=*') {
        return Complete-NekopullCsv $videoTypes '--type='
    }
    if ($matchTarget -like '--resolutions=*') {
        return Complete-NekopullCsv $resolutions '--resolutions='
    }
    if ($matchTarget -like '--levels=*') {
        return Complete-NekopullCsv $levels '--levels='
    }
    if ($matchTarget -like '--audio=*') {
        return Complete-NekopullCsv $languages '--audio='
    }
    if ($matchTarget -like '--subs=*') {
        return Complete-NekopullCsv $languages '--subs='
    }
    if ($wordToComplete -like '--subdir=*') {
        return Complete-NekopullWords @('--subdir=true', '--subdir=false')
    }

    $cmd = $null
    $cmdIndex = -1
    $hasAll = $false
    for ($i = 0; $i -lt $tokens.Count; $i++) {
        $w = $tokens[$i]
        if ($w -in @('--config', '--log-file', '--log-backups')) { $i++; continue }
        if ($w -match '^(run|lookup|list|add|remove|edit|forget|daemon|verify|completion)$') {
            $cmd = $w
            $cmdIndex = $i
            for ($j = $i + 1; $j -lt $tokens.Count; $j++) {
                if ($tokens[$j] -eq '--all') { $hasAll = $true; break }
            }
            break
        }
    }

    if (-not $cmd) {
        if ($wordToComplete -like '-*') {
            return Complete-NekopullWords @(@GLOBALS@)
        }
        return Complete-NekopullWords @(@NAMES@)
    }

    switch ($prev) {
        '--episode' { if ($cmd -eq 'forget') { return Complete-NekopullEpisodes '' } }
        '--interval' { if ($cmd -eq 'daemon') { return Complete-NekopullWords @('30m', '1h', '6h', '1d') } }
        '--unset' { if ($cmd -eq 'edit') { return Complete-NekopullCsv $showKeys '' } }
        '--codec' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $codecs '' } }
        '--type' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $videoTypes '' } }
        '--resolutions' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $resolutions '' } }
        '--levels' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $levels '' } }
        '--audio' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $languages '' } }
        '--subs' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $languages '' } }
        '--subdir' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullWords @('true', 'false') } }
        '--title' { if ($cmd -in @('add', 'edit')) { return } }
        '--begin' { if ($cmd -in @('add', 'edit')) { return } }
        '--groups' { if ($cmd -in @('add', 'edit')) { return } }
        '--limit' { if ($cmd -eq 'lookup') { return } }
        '--group' { if ($cmd -eq 'lookup') { return } }
    }

    if ($wordToComplete -like '-*') {
        $opts = @()
        switch ($cmd) {
@PWSH_CASES@
        }
        return Complete-NekopullWords $opts
    }

    switch ($cmd) {
        { $_ -in @('run', 'forget', 'remove') } { return Complete-NekopullShows '' }
        'list' {
            if ($tokens.Count -eq ($cmdIndex + 1)) { return Complete-NekopullShows '' }
        }
        'edit' {
            if (-not $hasAll) { return Complete-NekopullShows '' }
        }
        'completion' {
            if ($tokens.Count -eq ($cmdIndex + 1)) {
                return Complete-NekopullWords @('bash', 'zsh', 'powershell')
            }
        }
    }
}
"""
    return (
        template.replace("@NAMES@", pwsh_names)
        .replace("@GLOBALS@", pwsh_globals)
        .replace("@PWSH_SHOW_KEYS@", pwsh_show_keys)
        .replace("@PWSH_CODECS@", pwsh_codecs)
        .replace("@PWSH_VIDEO_TYPES@", pwsh_video_types)
        .replace("@PWSH_RESOLUTIONS@", pwsh_resolutions)
        .replace("@PWSH_LEVELS@", pwsh_levels)
        .replace("@PWSH_LANGUAGES@", pwsh_languages)
        .replace("@PWSH_CASES@", _COMPLETION_PWSH_CASES)
    )


def command_completion(config: Config | None, options: argparse.Namespace) -> int:
    if options.shell == "bash":
        script = _bash_completion()
    elif options.shell == "zsh":
        script = _zsh_completion()
    else:
        script = _powershell_completion()
    sys.stdout.write(script)
    return 0
