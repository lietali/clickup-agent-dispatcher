#!/usr/bin/env bash
# obs-env.sh — export ONLY the observability env vars a given hat is mapped to.
#
# Least-privilege wiring: source this with a hat name and it loads observability.env
# but re-exports only the keys that hat should see (per the tool->hat mapping in
# observability/README.md). A hat not mapped to a tool never gets its token, so
# `obs.py <that tool>` reports it unconfigured.
#
# Usage (in the hat launcher or dispatcher, BEFORE launching claude):
#   source /opt/data/repos/scepteriq-repos/clickup-setup/observability/obs-env.sh <hat>
#
# Read-only regardless: the tokens themselves are Read-scoped; this just narrows which
# hat can see which. Sourcing with an unknown/unmapped hat exports nothing.

_obs_env_file="$(dirname "${BASH_SOURCE[0]}")/../observability.env"

_obs_apply() {
  local hat="$1"
  [ -f "$_obs_env_file" ] || { echo "obs-env: $_obs_env_file not found" >&2; return 1; }

  # Which key PREFIXES each hat may see.
  local keys=""
  case "$hat" in
    leo)            keys="SENTRY_ POSTHOG_" ;;
    vera)           keys="SENTRY_" ;;
    quinn)          keys="SENTRY_" ;;   # + Grafana via gcx (OAuth, not in this file)
    marcus|sarah)   keys="POSTHOG_ GA4_ GSC_ GOOGLE_" ;;
    dianne|iris|*)  keys="" ;;          # no observability access by default
  esac
  [ -z "$keys" ] && return 0

  # Export matching lines from observability.env (KEY=VALUE, skip comments/blanks).
  local line k
  while IFS= read -r line; do
    case "$line" in ''|\#*) continue ;; esac
    k="${line%%=*}"
    for pfx in $keys; do
      case "$k" in ${pfx}*) export "$line"; break ;; esac
    done
  done < "$_obs_env_file"
}

_obs_apply "${1:-}"
