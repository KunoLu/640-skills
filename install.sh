#!/usr/bin/env bash
set -euo pipefail

PLATFORM=""
SOURCE_ROOT="./sbtd-workflow-onboard"
PROJECTS_ROOT=""
INIT_PROJECTS=""
PROJECTS_ONLY=0
PROJECT_ROOTS=()
ACTION=""
SKIP_PROJECT_AGENTS=0
NO_MCP=0
DRY_RUN=0
YES=0
NO_COLOR_REQUESTED=0
GLOBAL_AGENTS_PATH=""
GLOBAL_SKILLS_DIR=""
CHECK_JSON=""
AGENT_CLI_JSON=""
PROJECTS_JSON=""
OMP_WRITER=""
SYNC_DETECTED_HOSTS=0
PLAN_JSON=""

usage() {
  printf '%s\n' 'SBTD workflow installer

Usage:
  ./install.sh [options]
  ./install.sh migration|recovery|cleanup-legacy|upgrade [options]

Options:
  --platform <codex|claude|kimi|oh-my-pi|omp|antigravity|agy>
      Target Agent platform. "omp" is an alias for "oh-my-pi". "agy" is an
      alias for "antigravity". Antigravity covers the App and an optional
      agy CLI. This installer does not install agy with npm and does not
      write its MCP config. The selected platform names the native rules
      root. A missing native root stops the installer before any global
      write. --global-agents-path writes only that file. It does not mirror
      other hosts and does not authorize a missing native root.
      The installer may verify this CLI read-only immediately. Missing-CLI
      repair and npm bootstrap wait for complete selected-project preflight.
  --source-root <path>
      Path to the sbtd-workflow-onboard directory.
      Defaults to ./sbtd-workflow-onboard.
  --projects-root <abs-path[,abs-path...]>
      One or more absolute project root paths separated by English commas.
      When omitted, ask interactively unless --yes selects global-only setup.
  --init-projects <abs-path[,abs-path...]>
      Run only per-project checks and initialization for the listed absolute
      project roots. Global tools, Skills, Agent CLI, and MCP are not checked,
      installed, or configured in this mode.
  --action <init|reset>
      Onboard operation to run.
  --skip-project-agents
      Do not install project AGENTS.md.
  --global-agents-path <path>
      Write only this rules file. Do not probe or mirror other hosts.
      This does not authorize writes when the selected native root is missing.
  --sync-detected-hosts
      Back up and overwrite other detected host rules after a read-only plan.
      Not implied by --yes or --global-agents-path. Interactive approval
      defaults to no and re-runs the plan before apply.
  --global-skills-dir <path>
      Override global skills directory.
  --no-mcp
      Skip the generic MCP menu. Not forwarded to Onboard.
  --dry-run
      Print commands and MCP writes without making changes.
  --yes
      Answer yes to yes/no prompts within the selected scope.
      Normal init/reset without --projects-root is global-only; cwd is not
      implicitly selected as a project.
  --no-color
      Disable ANSI color.
  migration --phase <phase> [migration options]
      Forward directly to scripts/onboard.py migration without onboarding.
  recovery --phase <phase> [recovery options]
      Forward directly to scripts/onboard.py recovery without onboarding.
  cleanup-legacy --phase <plan|apply|rollback> [cleanup options]
      Plan accepts --retirement-evidence <descriptor-in-private-vault>. Rollback requires
      --plan <plan-file>, --cleanup-receipt <matching-receipt> and
      --confirm-cleanup <plan-id> to restore. No normal onboarding.
  upgrade --phase <plan|apply|verify|authorize-link> [upgrade options]
      Forward the selected upgrade phase. Link authorization is a separate opt-in.
  rollback-global-agents --receipt <path> --yes --json
      Forward directly to scripts/onboard.py rollback-global-agents.
      No normal onboarding.
  -h, --help
      Show this help.'
}

die() {
  printf 'Error: %s\n' "$*" >&2
  exit 1
}

warn() {
  printf 'Warning: %s\n' "$*" >&2
}

is_tty() {
  [[ -t 0 && -t 1 ]]
}

initialize_user_input() {
  if { exec 9<&0; } 2>/dev/null; then
    return
  fi
  exec 9</dev/null
}

supports_color() {
  [[ "$NO_COLOR_REQUESTED" -eq 0 && -z "${NO_COLOR:-}" && -t 1 ]]
}

color() {
  local code="$1"
  shift
  if supports_color; then
    printf '\033[%sm%s\033[0m' "$code" "$*"
  else
    printf '%s' "$*"
  fi
}

print_logo() {
  printf '\n'
  color '38;5;141' '╭─── SBTD Workflow Installer ─────────────────────────────────────────────────────────────╮'
  printf '\n'
  color '38;5;141' '│   ██╗  ██╗██╗   ██╗███╗   ██╗ ██████╗    │  Tips                                        │'
  printf '\n'
  color '38;5;141' '│   ██║ ██╔╝██║   ██║████╗  ██║██╔═══██╗   │  --platform <agent>       Target Agent       │'
  printf '\n'
  color '38;5;171' '│   █████╔╝ ██║   ██║██╔██╗ ██║██║   ██║   │  --projects-root <paths>  Set project roots  │'
  printf '\n'
  color '38;5;171' '│   ██╔═██╗ ██║   ██║██║╚██╗██║██║   ██║   │  --init-projects <paths>  Project-only mode  │'
  printf '\n'
  color '38;5;213' '│   ██║  ██╗╚██████╔╝██║ ╚████║╚██████╔╝   │  --action <init|reset>    Select workflow    │'
  printf '\n'
  color '38;5;213' '│   ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝ ╚═════╝    │  --dry-run                Preview changes    │'
  printf '\n'
  color '38;5;213' '╰──────────────────────────────────────────┴──────────────────────────────────────────────╯'
  printf '\n\n'
}

normalize_platform() {
  local value
  value="$(printf '%s' "$1" | tr '[:upper:]_' '[:lower:]-')"
  case "$value" in
    codex) printf 'codex' ;;
    claude|claude-code|claudecode) printf 'claude' ;;
    kimi|kimi-code|kimicode) printf 'kimi' ;;
    oh-my-pi|ohmypi|omp) printf 'oh-my-pi' ;;
    agy|antigravity) printf 'antigravity' ;;
    *) return 1 ;;
  esac
}

platform_label() {
  case "$1" in
    codex) printf 'Codex' ;;
    claude) printf 'Claude Code' ;;
    kimi) printf 'Kimi Code' ;;
    oh-my-pi) printf 'Oh My Pi' ;;
    antigravity) printf 'Antigravity' ;;
    *) printf '%s' "$1" ;;
  esac
}

prompt_text() {
  local prompt="$1"
  local default="${2:-}"
  local value
  if [[ -n "$default" ]]; then
    if ! read -r -p "$prompt [$default]: " value <&9; then
      die "Interactive input closed while waiting for: $prompt"
    fi
    printf '%s' "${value:-$default}"
  else
    if ! read -r -p "$prompt: " value <&9; then
      die "Interactive input closed while waiting for: $prompt"
    fi
    printf '%s' "$value"
  fi
}

prompt_yes_no() {
  local prompt="$1"
  local default="${2:-n}"
  local suffix answer
  if [[ "$YES" -eq 1 ]]; then
    return 0
  fi
  if [[ "$default" == "y" ]]; then
    suffix='[Y/n]'
  else
    suffix='[y/N]'
  fi
  while true; do
    if ! read -r -p "$prompt $suffix " answer <&9; then
      die "Interactive input closed while waiting for: $prompt"
    fi
    answer="${answer:-$default}"
    answer="$(printf '%s' "$answer" | tr '[:upper:]' '[:lower:]')"
    case "$answer" in
      y|yes) return 0 ;;
      n|no) return 1 ;;
      *) printf 'Please answer y or n.\n' ;;
    esac
  done
}

prompt_separate_no() {
  local prompt="$1"
  local answer
  # --yes must not approve cross-host rule overwrite.
  if ! is_tty; then
    return 1
  fi
  while true; do
    if ! read -r -p "$prompt [y/N] " answer <&9; then
      die "Interactive input closed while waiting for: $prompt"
    fi
    answer="${answer:-n}"
    answer="$(printf '%s' "$answer" | tr '[:upper:]' '[:lower:]')"
    case "$answer" in
      y|yes) return 0 ;;
      n|no) return 1 ;;
      *) printf 'Please answer y or n.\n' ;;
    esac
  done
}

select_one() {
  local prompt="$1"
  shift
  local options=("$@")
  local choice
  printf '%s\n' "$prompt" >&2
  for index in "${!options[@]}"; do
    printf '  %d) %s\n' "$((index + 1))" "${options[$index]}" >&2
  done
  while true; do
    if ! read -r -p 'Select one: ' choice <&9; then
      die "Interactive input closed while waiting for a selection."
    fi
    if [[ "$choice" =~ ^[0-9]+$ ]] && (( choice >= 1 && choice <= ${#options[@]} )); then
      printf '%s' "${options[$((choice - 1))]}"
      return 0
    fi
    printf 'Invalid choice.\n' >&2
  done
}

split_csv_numbers() {
  local raw="$1"
  local max="$2"
  local item trimmed
  CSV_SELECTIONS=()
  raw="${raw// /}"
  [[ -z "$raw" ]] && return 0
  IFS=',' read -ra parts < <(printf '%s\n' "$raw")
  for item in "${parts[@]}"; do
    trimmed="$item"
    if [[ ! "$trimmed" =~ ^[0-9]+$ ]] || (( trimmed < 1 || trimmed > max )); then
      return 1
    fi
    CSV_SELECTIONS+=("$trimmed")
  done
}

resolve_existing_dir() {
  local path="$1"
  [[ -d "$path" ]] || return 1
  (cd "$path" && pwd -P)
}

validate_source_root() {
  local source="$1"
  if [[ ! -d "$source" ]]; then
    printf '%s\n' "SBTD Onboard skill was not found.

Expected:
  $source

This installer requires --source-root to point directly to the
sbtd-workflow-onboard directory." >&2
    exit 1
  fi

  local resolved
  resolved="$(resolve_existing_dir "$source")" || die "Unable to resolve source root: $source"
  local missing=()
  local required=(
    "SKILL.md"
    "REFERENCE.md"
    "catalog.json"
    "catalog.schema.json"
    "scripts/onboard.py"
    "scripts/sbtd_project.py"
    "templates/agents/AGENTS.global.md"
    "templates/agents/AGENTS.project.md"
    "templates/skills"
    "assets/external-skills/stable/MANIFEST.json"
  )
  for item in "${required[@]}"; do
    if [[ ! -e "$resolved/$item" ]]; then
      missing+=("$item")
    fi
  done
  if (( ${#missing[@]} > 0 )); then
    printf '%s\n' "SBTD Onboard skill was not found or is incomplete.

Provided:
  $resolved

Missing:" >&2
    for item in "${missing[@]}"; do
      printf '  %s\n' "$item" >&2
    done
    printf '\nPlease pass a valid sbtd-workflow-onboard directory.\n' >&2
    exit 1
  fi
  SOURCE_ROOT="$resolved"
}

find_python() {
  if command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
  elif command -v python >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python)"
  else
    die "python3 or python is required to run $SOURCE_ROOT/scripts/onboard.py"
  fi
}

assert_source_compatibility() {
  local installer_root
  installer_root="$(resolve_existing_dir "$(dirname "${BASH_SOURCE[0]}")")" ||
    die "Unable to resolve the root installer directory."
  if ! "$PYTHON_BIN" -IB "$installer_root/installer_source_check.py" "$SOURCE_ROOT/scripts/onboard.py" "$@"; then
    die "The selected Onboard source is not compatible with this action. Pass --source-root for a current package. No onboarding or workflow actions were run."
  fi
}

forward_workflow_mode() {
  local mode="$1"
  shift
  local source="$SOURCE_ROOT"
  local forwarded=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --source-root)
        [[ $# -ge 2 ]] || die "--source-root requires a value"
        source="$2"
        shift 2
        ;;
      --source-root=*)
        source="${1#*=}"
        shift
        ;;
      *)
        forwarded+=("$1")
        shift
        ;;
    esac
  done
  validate_source_root "$source"
  find_python
  assert_source_compatibility "$mode" ${forwarded[@]+"${forwarded[@]}"}
  exec "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" "$mode" ${forwarded[@]+"${forwarded[@]}"}
}

command_string() {
  local quoted=()
  local arg
  for arg in "$@"; do
    quoted+=("$(printf '%q' "$arg")")
  done
  printf '%s' "${quoted[*]}"
}

run_cmd() {
  printf '+ %s\n' "$(command_string "$@")"
  if [[ "$DRY_RUN" -eq 0 ]]; then
    "$@"
  fi
}

run_cmd_in_dir() {
  local directory="$1"
  shift
  printf '+ cd %q && %s\n' "$directory" "$(command_string "$@")"
  if [[ "$DRY_RUN" -eq 0 ]]; then
    (cd "$directory" && "$@")
  fi
}

onboard_common_args() {
  local args=()
  if [[ -n "$PLATFORM" ]]; then
    args+=(--platform "$PLATFORM")
  fi
  if [[ -n "$PROJECTS_ROOT" ]]; then
    args+=(--projects-root "$PROJECTS_ROOT")
  fi
  if [[ "$SKIP_PROJECT_AGENTS" -eq 1 ]]; then
    args+=(--skip-project-agents)
  fi
  if [[ -n "$GLOBAL_AGENTS_PATH" ]]; then
    args+=(--global-agents-path "$GLOBAL_AGENTS_PATH")
  fi
  if [[ -n "$GLOBAL_SKILLS_DIR" ]]; then
    args+=(--global-skills-dir "$GLOBAL_SKILLS_DIR")
  fi
  if (( ${#args[@]} > 0 )); then
    printf '%s\0' "${args[@]}"
  fi
}

read_common_args() {
  COMMON_ARGS_OUT=()
  while IFS= read -r -d '' arg; do
    COMMON_ARGS_OUT+=("$arg")
  done < <(onboard_common_args)
}

run_onboard() {
  local mode="$1"
  shift
  if [[ "$mode" == "check" || "$mode" == "check-projects" || "$mode" == "check-agent-cli" || "$mode" == "plan" ]]; then
    printf '+ %s\n' "$(command_string "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" "$mode" "$@")"
    "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" "$mode" "$@"
  else
    run_cmd "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" "$mode" "$@"
  fi
}

refresh_check_json() {
  local args=()
  read_common_args
  args=(${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"})
  if [[ -n "${CHECK_JSON:-}" && -f "$CHECK_JSON" ]]; then
    rm -f "$CHECK_JSON"
  fi
  CHECK_JSON="$(mktemp "${TMPDIR:-/tmp}/sbtd-onboard-check.XXXXXX")"
  # check exits 4 on a Ponytail provider conflict while still printing valid
  # JSON; assert_ponytail_provider_clear turns that state into a clear error.
  # Any other non-zero exit is a real check failure and must abort.
  local rc=0
  "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" check ${args[@]+"${args[@]}"} --json > "$CHECK_JSON" || rc=$?
  if [[ "$rc" -ne 0 && "$rc" -ne 4 ]]; then
    printf 'Onboard check failed with exit code %s.\n' "$rc" >&2
    exit "$rc"
  fi
}

refresh_agent_cli_json() {
  if [[ -n "$AGENT_CLI_JSON" && -f "$AGENT_CLI_JSON" ]]; then
    rm -f "$AGENT_CLI_JSON"
  fi
  AGENT_CLI_JSON="$(mktemp "${TMPDIR:-/tmp}/sbtd-onboard-agent-cli.XXXXXX")"
  "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" check-agent-cli --platform "$PLATFORM" --json > "$AGENT_CLI_JSON"
}

refresh_projects_json() {
  [[ -n "$PROJECTS_ROOT" ]] || return 0
  if [[ -n "$PROJECTS_JSON" && -f "$PROJECTS_JSON" ]]; then
    rm -f "$PROJECTS_JSON"
  fi
  PROJECTS_JSON="$(mktemp "${TMPDIR:-/tmp}/sbtd-onboard-projects.XXXXXX")"
  local rc=0
  local args=(--projects-root "$PROJECTS_ROOT" --json)
  if [[ "$SKIP_PROJECT_AGENTS" -eq 1 ]]; then
    args+=(--skip-project-agents)
  fi
  "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" check-projects \
    "${args[@]}" > "$PROJECTS_JSON" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    cat "$PROJECTS_JSON" >&2
    return "$rc"
  fi
}

project_check_lines() {
  "$PYTHON_BIN" -B - "$PROJECTS_JSON" < <(printf '%s\n' '
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
for item in data.get("projects", []):
    playwright = item.get("playwright", {})
    react_bits = item.get("reactBits", {})
    print(
        "\t".join(
            (
                str(item.get("projectRoot") or ""),
                "true" if playwright.get("applicable") else "false",
                "true" if playwright.get("installed") else "false",
                "true" if react_bits.get("applicable") else "false",
            )
        )
    )
')
}

configure_project_optional_items() {
  [[ -n "$PROJECTS_ROOT" ]] || return 0
  refresh_projects_json
  local project_root playwright_applicable playwright_installed react_bits_applicable
  while IFS=$'\t' read -r project_root playwright_applicable playwright_installed react_bits_applicable; do
    [[ -n "$project_root" ]] || continue
    if [[ "$playwright_applicable" == "true" && "$playwright_installed" != "true" ]]; then
      if prompt_yes_no "Playwright project tooling is applicable but missing in $project_root. Install @playwright/test in this project?" "n"; then
        run_onboard install-playwright-cli --project-root "$project_root" --yes
      fi
    fi

    if [[ "$react_bits_applicable" == "true" ]]; then
      local decision registry_item
      decision="$(select_one "React Bits decision for $project_root:" \
        'keep shadcn/ui only' \
        'configure React Bits Free from an existing registry item' \
        'configure an existing paid React Bits entitlement')"
      case "$decision" in
        'configure React Bits Free from an existing registry item')
          registry_item="$(prompt_text 'Configured free React Bits shadcn registry item, or blank to skip' '')"
          if [[ -n "$registry_item" ]]; then
            run_cmd_in_dir "$project_root" npx shadcn@latest add "$registry_item"
          else
            warn "React Bits Free was not installed for $project_root because no configured registry item was provided."
          fi
          ;;
        'configure an existing paid React Bits entitlement')
          if [[ -z "${REACTBITS_LICENSE_KEY:-}" ]]; then
            warn "REACTBITS_LICENSE_KEY is unavailable; skipped paid React Bits setup for $project_root."
          else
            local react_bits_skill_dir=".agents/skills/react-bits-pro"
            run_cmd_in_dir "$project_root" npx shadcn@latest add @reactbits-starter/skill \
              --path "$react_bits_skill_dir" --overwrite --yes
            if [[ "$DRY_RUN" -eq 0 && ! -f "$project_root/$react_bits_skill_dir/SKILL.md" ]]; then
              die "React Bits setup did not create $project_root/$react_bits_skill_dir/SKILL.md"
            fi
          fi
          ;;
      esac
    fi
  done < <(project_check_lines)
}

agent_cli_json() {
  "$PYTHON_BIN" -B - "$AGENT_CLI_JSON" "$1" < <(printf '%s\n' '
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
field = sys.argv[2]
if field == "installed":
    print("true" if data.get("installed") else "false")
elif field == "npm-installed":
    runtime = data.get("runtime") or {}
    npm = runtime.get("npm") if isinstance(runtime, dict) else None
    npm = npm if isinstance(npm, dict) else {}
    print("true" if npm.get("installed") else "false")
elif field == "label":
    print(data.get("label") or data.get("platform") or "Target Agent")
elif field == "command":
    print(data.get("command") or "")
elif field == "install-command":
    print(data.get("installCommand") or "")
elif field == "advice":
    print(data.get("advice") or "")
else:
    raise SystemExit(f"unknown Agent CLI query: {field}")
')
}

ensure_target_agent_cli() {
  refresh_agent_cli_json
  local installed label command install_command advice
  installed="$(agent_cli_json installed)"
  label="$(agent_cli_json label)"
  command="$(agent_cli_json command)"
  install_command="$(agent_cli_json install-command)"

  printf '\n'
  color '1;36' 'Target Agent CLI check'
  printf '\n'
  if [[ "$PLATFORM" == antigravity ]]; then
    if [[ "$installed" == "true" ]]; then
      printf '%s CLI passed verification: %s\n' "$label" "$command"
    else
      printf '%s CLI is not installed.\n' "$label"
      printf 'Antigravity App-only setup continues. This installer does not install agy with npm and does not write MCP.\n'
      advice="$(agent_cli_json advice)"
      if [[ -n "$advice" ]]; then
        printf 'Optional CLI note: %s\n' "$advice"
      fi
    fi
    return 0
  fi
  if [[ "$installed" == "true" ]]; then
    printf '%s CLI passed verification: %s\n' "$label" "$command"
    return 0
  fi

  printf '%s CLI is missing or failed verification.\n' "$label"
  if [[ -n "$install_command" ]]; then
    printf 'Required install: %s\n' "$install_command"
  fi
  local npm_installed
  npm_installed="$(agent_cli_json npm-installed)"
  if [[ "$npm_installed" != "true" ]]; then
    if ! prompt_yes_no "npm is required to install the selected $label CLI. Bootstrap Node.js LTS + npm now?" "n"; then
      die "$label CLI is required before collecting the remaining onboard inputs."
    fi
    run_onboard ensure-npm --yes
    if [[ "$DRY_RUN" -eq 0 ]]; then
      refresh_agent_cli_json
      if [[ "$(agent_cli_json npm-installed)" != "true" ]]; then
        die "npm bootstrap did not make npm available; cannot install $label CLI."
      fi
    fi
  fi

  if ! prompt_yes_no "Install the latest $label CLI globally with npm now?" "n"; then
    die "$label CLI is required before collecting the remaining onboard inputs."
  fi
  run_onboard install-agent-cli --platform "$PLATFORM" --yes
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf 'Dry run: skipped %s CLI installation verification.\n' "$label"
    return 0
  fi

  refresh_agent_cli_json
  if [[ "$(agent_cli_json installed)" != "true" ]]; then
    die "$label CLI installation completed but command verification failed."
  fi
  printf '%s CLI installation and command verification passed.\n' "$label"
}

print_check() {
  local args=()
  read_common_args
  args=(${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"})
  local rc=0
  run_onboard check ${args[@]+"${args[@]}"} || rc=$?
  # Exit 4 means a Ponytail provider conflict; the follow-up assert reports it.
  if [[ "$rc" -ne 0 && "$rc" -ne 4 ]]; then
    return "$rc"
  fi
}

json_python() {
  "$PYTHON_BIN" -B - "$CHECK_JSON" "$@" < <(printf '%s\n' '
import json
import sys

path = sys.argv[1]
mode = sys.argv[2]
args = sys.argv[3:]
data = json.load(open(path, encoding="utf-8"))

def find_tool(name):
    for item in data.get("tools", []):
        if item.get("name") == name:
            return item
    return {}


def find_manual_check(name):
    for item in data.get("manualChecks", []):
        if item.get("name") == name:
            return item
    return {}

if mode == "runtime-installed":
    print("true" if data.get("runtime", {}).get(args[0], {}).get("installed") else "false")
elif mode == "tool-installed":
    print("true" if find_tool(args[0]).get("installed") else "false")
elif mode == "tool-flag":
    print("true" if find_tool(args[0]).get(args[1]) else "false")
elif mode == "ponytail-provider":
    print(data.get("ponytailProvider", {}).get("provider", "unknown"))
elif mode == "maestro-env-json":
    config = find_manual_check("Maestro MCP").get("mcpServerConfig") or {}
    print(json.dumps(config.get("env") or {}, ensure_ascii=False))
elif mode == "tool-field":
    value = find_tool(args[0]).get(args[1])
    if value is None:
        value = ""
    print(value)
else:
    raise SystemExit(f"unknown json query: {mode}")
')
}

trim_spaces() {
  local value="$1"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s' "$value"
}

normalize_projects_root() {
  local raw="$1"
  local item path existing joined
  local -a parts=()
  PROJECT_ROOTS=()
  IFS=',' read -ra parts < <(printf '%s\n' "$raw")
  for item in "${parts[@]}"; do
    path="$(trim_spaces "$item")"
    [[ -n "$path" ]] || continue
    [[ "$path" == /* ]] || die "Project roots must be absolute paths: $path"
    [[ -d "$path" ]] || die "Project root does not exist: $path"
    path="$(resolve_existing_dir "$path")"
    existing=0
    local known
    for known in ${PROJECT_ROOTS[@]+"${PROJECT_ROOTS[@]}"}; do
      [[ "$known" == "$path" ]] && existing=1
    done
    [[ "$existing" -eq 0 ]] && PROJECT_ROOTS+=("$path")
  done
  (( ${#PROJECT_ROOTS[@]} > 0 )) || die "At least one absolute project root is required."
  joined="$(IFS=','; printf '%s' "${PROJECT_ROOTS[*]}")"
  PROJECTS_ROOT="$joined"
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --platform)
        [[ $# -ge 2 ]] || die "--platform requires a value"
        PLATFORM="$2"
        shift 2
        ;;
      --platform=*)
        PLATFORM="${1#*=}"
        shift
        ;;
      --source-root)
        [[ $# -ge 2 ]] || die "--source-root requires a value"
        SOURCE_ROOT="$2"
        shift 2
        ;;
      --source-root=*)
        SOURCE_ROOT="${1#*=}"
        shift
        ;;
      --projects-root)
        [[ $# -ge 2 ]] || die "--projects-root requires a value"
        PROJECTS_ROOT="$2"
        shift 2
        ;;
      --projects-root=*)
        PROJECTS_ROOT="${1#*=}"
        shift
        ;;
      --init-projects)
        [[ $# -ge 2 ]] || die "--init-projects requires a value"
        INIT_PROJECTS="$2"
        PROJECTS_ONLY=1
        shift 2
        ;;
      --init-projects=*)
        INIT_PROJECTS="${1#*=}"
        PROJECTS_ONLY=1
        shift
        ;;
      --action)
        [[ $# -ge 2 ]] || die "--action requires a value"
        ACTION="$2"
        shift 2
        ;;
      --action=*)
        ACTION="${1#*=}"
        shift
        ;;
      --skip-project-agents)
        SKIP_PROJECT_AGENTS=1
        shift
        ;;
      --global-agents-path)
        [[ $# -ge 2 ]] || die "--global-agents-path requires a value"
        GLOBAL_AGENTS_PATH="$2"
        shift 2
        ;;
      --global-agents-path=*)
        GLOBAL_AGENTS_PATH="${1#*=}"
        shift
        ;;
      --global-skills-dir)
        [[ $# -ge 2 ]] || die "--global-skills-dir requires a value"
        GLOBAL_SKILLS_DIR="$2"
        shift 2
        ;;
      --global-skills-dir=*)
        GLOBAL_SKILLS_DIR="${1#*=}"
        shift
        ;;
      --sync-detected-hosts)
        SYNC_DETECTED_HOSTS=1
        shift
        ;;
      --no-mcp)
        NO_MCP=1
        shift
        ;;
      --dry-run)
        DRY_RUN=1
        shift
        ;;
      --yes)
        YES=1
        shift
        ;;
      --no-color)
        NO_COLOR_REQUESTED=1
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        die "Unknown option: $1"
        ;;
    esac
  done
  if [[ -n "$INIT_PROJECTS" && -n "$PROJECTS_ROOT" ]]; then
    die "Use either --projects-root or --init-projects, not both."
  fi
  if [[ "$PROJECTS_ONLY" -eq 1 && -n "$ACTION" ]]; then
    die "--init-projects is a standalone mode and cannot be combined with --action."
  fi
}

resolve_interactive_inputs() {
  if [[ -n "$PLATFORM" ]]; then
    PLATFORM="$(normalize_platform "$PLATFORM")" || die "Unsupported platform: $PLATFORM"
  else
    local selected
    selected="$(select_one 'Target coding agent tool:' 'Codex' 'Claude Code' 'Kimi Code' 'Oh My Pi' 'Antigravity')"
    case "$selected" in
      Codex) PLATFORM="codex" ;;
      'Claude Code') PLATFORM="claude" ;;
      'Kimi Code') PLATFORM="kimi" ;;
      'Oh My Pi') PLATFORM="oh-my-pi" ;;
      Antigravity) PLATFORM="antigravity" ;;
    esac
  fi

  if [[ "$PROJECTS_ONLY" -eq 1 ]]; then
    ACTION="init-projects"
    PROJECTS_ROOT="$INIT_PROJECTS"
  else
    if [[ "$PLATFORM" == oh-my-pi && "$NO_MCP" -eq 0 && "$DRY_RUN" -eq 0 ]]; then
      OMP_WRITER="$SOURCE_ROOT/scripts/sbtd_installer_omp.py"
      assert_source_compatibility omp-mcp "$OMP_WRITER"
    fi
    refresh_agent_cli_json
    if [[ -n "$ACTION" ]]; then
      case "$ACTION" in
        init|reset) ;;
        *) die "--action must be init or reset" ;;
      esac
    else
      ACTION="$(select_one 'Onboard action:' 'init' 'reset')"
    fi
  fi

  if [[ -n "$PROJECTS_ROOT" ]]; then
    normalize_projects_root "$PROJECTS_ROOT"
  elif [[ "$YES" -eq 1 ]]; then
    SKIP_PROJECT_AGENTS=1
  else
    local cwd provided
    cwd="$(pwd -P)"
    if prompt_yes_no "Use $cwd as the project root? You may also provide multiple absolute paths separated by English commas." "y"; then
      normalize_projects_root "$cwd"
    else
      provided="$(prompt_text 'Enter one or more absolute project root paths separated by English commas, or leave blank for global-only onboarding' '')"
      if [[ -n "$provided" ]]; then
        normalize_projects_root "$provided"
      else
        SKIP_PROJECT_AGENTS=1
      fi
    fi
  fi

  if (( ${#PROJECT_ROOTS[@]} > 0 )) && [[ "$SKIP_PROJECT_AGENTS" -eq 0 ]]; then
    if ! prompt_yes_no "Install project AGENTS.md into every selected project root?" "y"; then
      SKIP_PROJECT_AGENTS=1
    fi
  fi
  if (( ${#PROJECT_ROOTS[@]} == 0 )); then
    SKIP_PROJECT_AGENTS=1
  fi
}

assert_ponytail_provider_clear() {
  local provider
  provider="$(json_python ponytail-provider)"
  if [[ "$provider" == "conflict" ]]; then
    die "Ponytail provider conflict: the official Ponytail plugin is enabled. Disable or remove that plugin, then rerun the installer; Onboard installs and manages the vendored stable Ponytail Skills."
  fi
}

install_missing_runtime() {
  refresh_check_json
  assert_ponytail_provider_clear

  if [[ "$(json_python tool-installed rtk)" != "true" ]]; then
    local wrong verification
    wrong="$(json_python tool-flag rtk wrongPackageSuspected)"
    verification="$(json_python tool-flag rtk verificationFailed)"
    if [[ "$wrong" == "true" ]]; then
      if prompt_yes_no "rtk exists but may be the wrong package. Replace with rtk-ai/rtk?" "n"; then
        run_onboard install-rtk --replace-wrong --yes
      fi
    elif [[ "$verification" == "true" ]]; then
      if prompt_yes_no "rtk verification failed. Reinstall rtk-ai/rtk?" "n"; then
        run_onboard install-rtk --reinstall --yes
      fi
    elif prompt_yes_no "rtk is missing. Install rtk-ai/rtk?" "n"; then
      run_onboard install-rtk --yes
    fi
    refresh_check_json
  fi
}

prompt_env_pairs() {
  ENV_PAIRS_OUT=()
  local key value secret
  while true; do
    key="$(prompt_text 'Env key for this MCP server, or blank to finish' '')"
    [[ -z "$key" ]] && break
    if [[ "$key" =~ (TOKEN|PASSWORD|SECRET|KEY) ]]; then
      if ! read -r -s -p "Value for $key: " value <&9; then
        die "Interactive input closed while waiting for: Value for $key"
      fi
      printf '\n'
    else
      value="$(prompt_text "Value for $key" '')"
    fi
    ENV_PAIRS_OUT+=("$key=$value")
  done
}

ensure_maestro_ready() {
  refresh_check_json
  if [[ "$(json_python tool-installed java)" != "true" ]]; then
    if prompt_yes_no "Maestro MCP requires Java 17+. Install Temurin 21 JDK now?" "n"; then
      run_onboard install-java --major 21 --yes
      refresh_check_json
    else
      warn "Java 17+ is unavailable; skipping Maestro MCP."
      return 1
    fi
  fi

  if [[ "$(json_python tool-installed maestro)" != "true" ]]; then
    local failed
    failed="$(json_python tool-flag maestro verificationFailed)"
    if [[ "$failed" == "true" ]]; then
      if prompt_yes_no "A maestro command exists but failed verification. Reinstall Maestro CLI?" "n"; then
        run_onboard install-maestro --reinstall --yes
      else
        warn "Maestro CLI verification failed; skipping Maestro MCP."
        return 1
      fi
    elif prompt_yes_no "Maestro CLI is missing. Install Maestro CLI now?" "n"; then
      run_onboard install-maestro --yes
    else
      warn "Maestro CLI is unavailable; skipping Maestro MCP."
      return 1
    fi
    refresh_check_json
  fi

  if [[ "$(json_python tool-installed java)" != "true" || "$(json_python tool-installed maestro)" != "true" ]]; then
    warn "Java 17+ and Maestro CLI are required; skipping Maestro MCP."
    return 1
  fi
  return 0
}

env_array_to_json() {
  "$PYTHON_BIN" -B - "$@" < <(printf '%s\n' '
import json
import sys

env = {}
for item in sys.argv[1:]:
    if "=" not in item:
        continue
    key, value = item.split("=", 1)
    env[key] = value
print(json.dumps(env, ensure_ascii=False))
')
}

args_array_to_json() {
  "$PYTHON_BIN" -B - "$@" < <(printf '%s\n' '
import json
import sys
print(json.dumps(sys.argv[1:], ensure_ascii=False))
')
}

json_env_to_array() {
  local json="$1"
  ENV_ARRAY_OUT=()
  while IFS= read -r line; do
    [[ -n "$line" ]] && ENV_ARRAY_OUT+=("$line")
  done < <("$PYTHON_BIN" -B - "$json" < <(printf '%s\n' '
import json
import sys
env = json.loads(sys.argv[1])
for key, value in env.items():
    print(f"{key}={value}")
')
)
}

run_installer_step() {
  local kind="$1" target="$2"
  shift 2
  read_common_args
  # Bash 3.2 may put a here-document in system temp despite TMPDIR.
  "$PYTHON_BIN" -ESB -X utf8 - "$SOURCE_ROOT/scripts/onboard.py" "$kind" "$target" \
    "$@" ${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"} < <(printf '%s\n' '
import sys

# Python 3.10 has no -P; stdin can prepend a cwd spelling even under -E.
if not getattr(sys.flags, "safe_path", sys.flags.isolated):
    del sys.path[0]

import os
import site
from runpy import run_path

# Restore conventional installed packages after the bootstrap imports.
os.environ.pop("PYTHONUSERBASE", None)
if os.environ.get("PYTHONNOUSERSITE"):
    site.ENABLE_USER_SITE = False
site.main()
sys.path.insert(0, os.path.dirname(os.path.realpath(sys.argv[1])))

script, kind, target, *args = sys.argv[1:]
module = run_path(script, run_name="_sbtd_installer_preflight")
if kind != "setup" and target != "-" and module.get("INSTALLER_OMP_WRITE_CONTRACT") != 7:
    raise SystemExit("The selected Onboard does not provide the current OMP MCP installer write contract.")
name = f"installer_{kind}_preflight"
handler = module.get(name)
if not callable(handler):
    raise SystemExit(f"onboard.py does not expose {name}().")
if kind == "mcp":
    server_name, *args = args
    raise SystemExit(handler(target, args, server_name=server_name))
raise SystemExit(handler(target, args))
')
}

sync_args() {
  SYNC_ARGS_OUT=()
  if [[ "$SYNC_DETECTED_HOSTS" -eq 1 ]]; then
    SYNC_ARGS_OUT+=(--sync-detected-hosts)
  fi
}

report_direct_plan() {
  sync_args
  read_common_args
  printf '\n'
  run_onboard plan ${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"} --action "$ACTION" \
    ${SYNC_ARGS_OUT[@]+"${SYNC_ARGS_OUT[@]}"} --json || true
}

capture_plan_json() {
  if [[ -n "${PLAN_JSON:-}" && -f "$PLAN_JSON" ]]; then
    rm -f "$PLAN_JSON"
  fi
  PLAN_JSON="$(mktemp "${TMPDIR:-/tmp}/sbtd-onboard-plan.XXXXXX")"
  sync_args
  read_common_args
  local rc=0
  "$PYTHON_BIN" "$SOURCE_ROOT/scripts/onboard.py" plan \
    ${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"} \
    --action "$ACTION" \
    ${SYNC_ARGS_OUT[@]+"${SYNC_ARGS_OUT[@]}"} \
    --json > "$PLAN_JSON" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    cat "$PLAN_JSON" >&2 || true
    die "Onboard plan failed. No global writes were started."
  fi
}

assert_global_agents_open() {
  capture_plan_json
  "$PYTHON_BIN" -B - "$PLAN_JSON" < <(printf '%s\n' '
import json
import sys

document = json.load(open(sys.argv[1], encoding="utf-8"))
agents = document.get("globalAgents")
if (
    not isinstance(agents, dict)
    or not isinstance(agents.get("blocked"), bool)
    or not isinstance(agents.get("targets"), list)
):
    print("Onboard plan did not report globalAgents. No global writes were started.", file=sys.stderr)
    raise SystemExit(1)
blocked = agents["blocked"] or any(
    isinstance(row, dict) and row.get("action") == "blocked" for row in agents["targets"]
)
if not blocked:
    raise SystemExit(0)
for warning in agents.get("warnings") or []:
    print(warning, file=sys.stderr)
for row in agents["targets"]:
    if isinstance(row, dict):
        print(
            "{}: {} ({}, {}, {})".format(*(row.get(key) for key in ("platform", "path", "source", "state", "action"))),
            file=sys.stderr,
        )
print("Initialize the selected host native root before any global write.", file=sys.stderr)
raise SystemExit(1)
')
}

plan_needs_sync() {
  [[ -n "${PLAN_JSON:-}" && -f "$PLAN_JSON" ]] || return 1
  "$PYTHON_BIN" -B - "$PLAN_JSON" < <(printf '%s\n' '
import json
import sys

document = json.load(open(sys.argv[1], encoding="utf-8"))
agents = document.get("globalAgents") or {}
targets = agents.get("targets") if isinstance(agents, dict) else None
raise SystemExit(0 if any(
    isinstance(row, dict) and row.get("action") == "needs-sync" for row in targets or []
) else 1)
')
}

approve_detected_host_sync() {
  [[ "$PROJECTS_ONLY" -eq 0 ]] || return 0
  [[ -z "$GLOBAL_AGENTS_PATH" ]] || return 0
  [[ "$SYNC_DETECTED_HOSTS" -eq 0 ]] || return 0
  plan_needs_sync || return 0
  if ! prompt_separate_no "Back up and overwrite other detected host rules that differ from the template?"; then
    return 0
  fi
  SYNC_DETECTED_HOSTS=1
  printf '\n'
  color '1;36' 'Re-preview with --sync-detected-hosts'
  printf '\n'
  sync_args
  read_common_args
  run_onboard plan ${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"} --action "$ACTION" \
    ${SYNC_ARGS_OUT[@]+"${SYNC_ARGS_OUT[@]}"}
  assert_global_agents_open || die "Selected host native root is missing. No global writes were started."
}

preflight_mcp_scope() {
  if [[ "$NO_MCP" -eq 1 || "$DRY_RUN" -eq 1 || "$PLATFORM" == kimi || "$PLATFORM" == antigravity ]]; then
    return 0
  fi
  local target=-
  if [[ "$PLATFORM" == oh-my-pi ]]; then
    target="$HOME/.omp/agent/mcp.json"
  fi
  run_installer_step mcp_scope "$target" --action "$ACTION" ||
    die "$(platform_label "$PLATFORM") MCP configuration was not changed. Resolve the selected Onboard preflight above."
}

configure_stdio_mcp() {
  local name="$1"
  local command="$2"
  local args_json="$3"
  local env_json="$4"
  local args=()
  local env_pairs=()
  while IFS= read -r line; do
    [[ -n "$line" ]] && args+=("$line")
  done < <("$PYTHON_BIN" -B - "$args_json" < <(printf '%s\n' '
import json
import sys
for item in json.loads(sys.argv[1]):
    print(item)
')
)
  json_env_to_array "$env_json"
  env_pairs=(${ENV_ARRAY_OUT[@]+"${ENV_ARRAY_OUT[@]}"})

  case "$PLATFORM" in
    codex)
      command -v codex >/dev/null 2>&1 || { warn "codex CLI not found; skipped MCP server $name."; return 1; }
      local cmd=(codex mcp add "$name")
      local pair
      for pair in ${env_pairs[@]+"${env_pairs[@]}"}; do
        cmd+=(--env "$pair")
      done
      cmd+=(-- "$command")
      cmd+=(${args[@]+"${args[@]}"})
      if [[ "$DRY_RUN" -eq 0 ]]; then
        run_installer_step mcp - "$name" --action "$ACTION" ||
          die "Codex MCP configuration was not changed. Resolve the selected Onboard preflight above."
      fi
      run_cmd "${cmd[@]}"
      ;;
    claude)
      command -v claude >/dev/null 2>&1 || { warn "claude CLI not found; skipped MCP server $name."; return 1; }
      local cmd=(claude mcp add --transport stdio --scope user)
      local pair
      for pair in ${env_pairs[@]+"${env_pairs[@]}"}; do
        cmd+=(--env "$pair")
      done
      cmd+=("$name" -- "$command")
      if [[ "$DRY_RUN" -eq 0 ]]; then
        run_installer_step mcp - "$name" --action "$ACTION" ||
          die "Claude Code MCP configuration was not changed. Resolve the selected Onboard preflight above."
      fi
      cmd+=(${args[@]+"${args[@]}"})
      run_cmd "${cmd[@]}"
      ;;
    kimi)
      command -v kimi >/dev/null 2>&1 || { warn "kimi CLI not found; skipped MCP server $name."; return 1; }
      local cmd=(kimi mcp add --transport stdio)
      local pair
      for pair in ${env_pairs[@]+"${env_pairs[@]}"}; do
        cmd+=(--env "$pair")
      done
      cmd+=("$name" -- "$command")
      cmd+=(${args[@]+"${args[@]}"})
      run_cmd "${cmd[@]}"
      ;;
    oh-my-pi)
      configure_omp_stdio "$name" "$command" "$args_json" "$env_json"
      ;;
  esac
}

configure_omp_stdio() {
  local name="$1"
  local command="$2"
  local args_json="$3"
  local env_json="$4"
  local target="$HOME/.omp/agent/mcp.json"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '+ write Oh My Pi MCP server %s to %s\n' "$name" "$target"
    return 0
  fi
  local checked
  if ! checked="$(run_installer_step mcp "$target" "$name" --action "$ACTION")"; then
    if [[ -n "$checked" ]]; then printf '%s\n' "$checked"; fi
    die "Oh My Pi MCP configuration was not changed. Resolve the selected Onboard preflight above."
  fi

  if ! "$PYTHON_BIN" -IB -X utf8 "$OMP_WRITER" \
      "$target" "$checked" "$name" "$command" "$args_json" "$env_json"; then
    die "Oh My Pi MCP setup did not complete."
  fi
}

select_and_configure_mcp() {
  if [[ "$NO_MCP" -eq 1 || "$PLATFORM" == antigravity ]]; then
    if [[ "$PLATFORM" == antigravity ]]; then
      printf '\nAntigravity MCP is not configured by this installer.\n'
    else
      printf '\nMCP configuration skipped by --no-mcp.\n'
    fi
    return 0
  fi
  if ! prompt_yes_no "Configure MCP servers for $(platform_label "$PLATFORM") now?" "y"; then
    printf 'MCP configuration skipped by user.\n'
    return 0
  fi

  printf '\nAvailable MCP options:\n'
  printf '  1) Chrome DevTools MCP\n'
  printf '  2) Playwright MCP\n'
  printf '  3) Maestro MCP\n'
  printf '  4) Custom stdio MCP server\n'
  local raw selections=()
  if ! read -r -p 'Select comma-separated options, or blank for none: ' raw <&9; then
    die "Interactive input closed while waiting for an MCP selection."
  fi
  split_csv_numbers "$raw" 4 || die "Invalid MCP selection: $raw"
  selections=(${CSV_SELECTIONS[@]+"${CSV_SELECTIONS[@]}"})
  (( ${#selections[@]} == 0 )) && return 0

  local selected
  for selected in ${selections[@]+"${selections[@]}"}; do
    case "$selected" in
      1)
        configure_stdio_mcp "chrome-devtools" "npx" "$(args_array_to_json -y chrome-devtools-mcp@latest)" "{}" || true
        ;;
      2)
        configure_stdio_mcp "playwright" "npx" "$(args_array_to_json -y @playwright/mcp@latest)" "{}" || true
        ;;
      3)
        if ensure_maestro_ready; then
          local env_json
          env_json="$(json_python maestro-env-json)"
          configure_stdio_mcp "maestro" "maestro" "$(args_array_to_json mcp)" "$env_json" || true
        fi
        ;;
      4)
        local name command args_line env_pairs=()
        name="$(prompt_text 'MCP server name' '')"
        command="$(prompt_text 'MCP command' '')"
        [[ -n "$name" && -n "$command" ]] || { warn "Skipped custom MCP: name and command are required."; continue; }
        args_line="$(prompt_text 'MCP args as a simple space-separated list' '')"
        prompt_env_pairs
        env_pairs=(${ENV_PAIRS_OUT[@]+"${ENV_PAIRS_OUT[@]}"})
        # shellcheck disable=SC2206
        local command_args=( $args_line )
        configure_stdio_mcp "$name" "$command" "$(args_array_to_json ${command_args[@]+"${command_args[@]}"})" "$(env_array_to_json ${env_pairs[@]+"${env_pairs[@]}"})" || true
        ;;
    esac
  done
}

show_plan_and_execute() {
  local common=()
  read_common_args
  common=(${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"})

  printf '\n'
  color '1;36' 'Final plan'
  printf '\n'
  sync_args
  if [[ "$PROJECTS_ONLY" -eq 0 ]]; then
    run_onboard plan ${common[@]+"${common[@]}"} --action "$ACTION" \
      ${SYNC_ARGS_OUT[@]+"${SYNC_ARGS_OUT[@]}"}
  else
    printf 'Project-only mode will run init-projects without global writes.\n'
  fi

  printf '\nTarget platform: %s\n' "$(platform_label "$PLATFORM")"
  printf 'Source root: %s\n' "$SOURCE_ROOT"
  printf 'Action: %s\n' "$ACTION"
  printf 'Project roots: %s\n' "${PROJECTS_ROOT:-<none>}"
  printf 'Project AGENTS: %s\n' "$([[ "$SKIP_PROJECT_AGENTS" -eq 1 ]] && printf 'skip' || printf 'install')"
  printf 'Bundled and external Skills: %s\n' "$([[ "$PROJECTS_ONLY" -eq 1 ]] && printf 'not touched' || printf 'required global')"
  printf 'External Skill source: %s\n' "$([[ "$PROJECTS_ONLY" -eq 1 ]] && printf 'not touched' || printf 'auto (vendored stable; upstream is explicit opt-in)')"
  printf 'MCP: %s\n' "$([[ "$PROJECTS_ONLY" -eq 1 || "$NO_MCP" -eq 1 || "$PLATFORM" == antigravity ]] && printf 'skip' || printf 'configure interactively')"
  if [[ "$SYNC_DETECTED_HOSTS" -eq 1 ]]; then
    printf 'Detected host rules: sync approved.\n'
  elif [[ -n "$GLOBAL_AGENTS_PATH" ]]; then
    printf 'Detected host rules: not probed. --global-agents-path is exclusive.\n'
  fi

  approve_detected_host_sync
  sync_args
  read_common_args
  common=(${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"})

  if [[ "$YES" -eq 0 ]]; then
    prompt_yes_no "Proceed with onboard $ACTION?" "n" || die "Installation cancelled."
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '\nDry run: skipped onboard %s writes.\n' "$ACTION"
  else
    run_onboard "$ACTION" ${common[@]+"${common[@]}"} ${SYNC_ARGS_OUT[@]+"${SYNC_ARGS_OUT[@]}"} --yes
  fi
}

final_checks() {
  local common=()
  read_common_args
  common=(${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"})
  printf '\n'
  color '1;36' 'Final check'
  printf '\n'
  if [[ "$PROJECTS_ONLY" -eq 1 ]]; then
    local project_args=(--projects-root "$PROJECTS_ROOT")
    if [[ "$SKIP_PROJECT_AGENTS" -eq 1 ]]; then
      project_args+=(--skip-project-agents)
    fi
    run_onboard check-projects "${project_args[@]}"
    return 0
  fi
  run_onboard check-agent-cli --platform "$PLATFORM"
  run_onboard check ${common[@]+"${common[@]}"}

  case "$PLATFORM" in
    codex)
      command -v codex >/dev/null 2>&1 && run_cmd codex mcp list || warn "codex CLI not found; MCP list skipped."
      ;;
    claude)
      command -v claude >/dev/null 2>&1 && run_cmd claude mcp list || warn "claude CLI not found; MCP list skipped."
      ;;
    kimi)
      command -v kimi >/dev/null 2>&1 && run_cmd kimi mcp list || warn "kimi CLI not found; MCP list skipped."
      ;;
    oh-my-pi)
      printf 'Oh My Pi MCP config: %s\n' "$HOME/.omp/agent/mcp.json"
      ;;
    antigravity)
      printf 'Antigravity MCP is not configured by this installer.\n'
      ;;
  esac
}

cleanup() {
  if [[ -n "${CHECK_JSON:-}" && -f "$CHECK_JSON" ]]; then
    rm -f "$CHECK_JSON"
  fi
  if [[ -n "${AGENT_CLI_JSON:-}" && -f "$AGENT_CLI_JSON" ]]; then
    rm -f "$AGENT_CLI_JSON"
  fi
  if [[ -n "${PROJECTS_JSON:-}" && -f "$PROJECTS_JSON" ]]; then
    rm -f "$PROJECTS_JSON"
  fi
  if [[ -n "${PLAN_JSON:-}" && -f "$PLAN_JSON" ]]; then
    rm -f "$PLAN_JSON"
  fi
}

main() {
  trap cleanup EXIT
  if [[ $# -gt 0 && ( "$1" == "migration" || "$1" == "recovery" || "$1" == "cleanup-legacy" || "$1" == "upgrade" || "$1" == "rollback-global-agents" ) ]]; then
    forward_workflow_mode "$@"
  fi
  parse_args "$@"
  initialize_user_input
  validate_source_root "$SOURCE_ROOT"
  find_python
  assert_source_compatibility setup
  print_logo
  resolve_interactive_inputs
  refresh_projects_json
  if ! run_installer_step setup "$ACTION"; then
    if [[ "$PROJECTS_ONLY" -eq 0 ]]; then
      report_direct_plan
    fi
    die "Onboard setup preflight failed. No installation or configuration changes were started."
  fi
  if [[ "$PROJECTS_ONLY" -eq 0 ]]; then
    printf '\nOnboard preflight:\n'
    sync_args
    read_common_args
    run_onboard plan ${COMMON_ARGS_OUT[@]+"${COMMON_ARGS_OUT[@]}"} --action "$ACTION" \
      ${SYNC_ARGS_OUT[@]+"${SYNC_ARGS_OUT[@]}"}
    assert_global_agents_open || die "Selected host native root is missing. No global writes were started."
    preflight_mcp_scope
    printf '\n'
    color '1;36' 'Preflight check'
    printf '\n'
    print_check
    ensure_target_agent_cli
    install_missing_runtime
  else
    printf '\nProject-only mode: skipped all global tool, Skill, Agent CLI, and MCP checks/installations.\n'
  fi
  configure_project_optional_items
  show_plan_and_execute
  if [[ "$PROJECTS_ONLY" -eq 0 ]]; then
    select_and_configure_mcp
  fi
  final_checks
}

main "$@"
