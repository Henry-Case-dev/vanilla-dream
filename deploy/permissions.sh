#!/usr/bin/env bash
# Shared at-rest permission policy for the Vanilla Dream Radio application tree.
#
# The application tree lives entirely under /opt/vanilla-dream-radio. It holds
# source releases, the per-release virtualenvs and the built frontend. None of it
# is user data, so an unprivileged service user must be able to read it but must
# never be able to change it.
#
# Why this file exists: the frontend artifact is built on Windows, where bsdtar
# records every entry as 0777 (directories) or 0666 (files). GNU tar restores
# those modes verbatim when it runs as root, and `rsync -a` preserves them, so a
# plain deploy used to leave /opt/vanilla-dream-radio/frontend-dist world
# writable. A legacy installation can also carry a historical `chmod -R 777`.
#
# Policy (root:root everywhere):
#
#   /opt/vanilla-dream-radio                 0755  traversable, not writable
#   /opt/vanilla-dream-radio/releases        0755  directories 0755, files 0644
#   /opt/vanilla-dream-radio/venvs           0755  executable bits are preserved
#   /opt/vanilla-dream-radio/frontend-dist   0755  directories 0755, files 0644
#   /opt/vanilla-dream-radio/current         symlink, root owned, never followed
#
# This is deliberately not `chmod -R 777` and not `chmod -R 755`: only the
# group/other write bits are removed and only read/traverse bits are added
# (`a+rX,go-w`). Executable files (virtualenv entry points, shared objects)
# keep their execute bit, owner bits are untouched, and deploy scratch
# directories are never visited because they can contain /etc snapshots with
# secrets.

VDR_DEFAULT_APP_DIR=/opt/vanilla-dream-radio

vdr_secure_config() {
  local dir="$1" group="$2" file mode
  [[ -d "$dir" && ! -L "$dir" ]] || return 1
  chown "root:$group" "$dir" && chmod 0750 "$dir" || return 1
  for file in env icecast.xml liquidsoap.liq liquidsoap.env.liq icecast-source-password icecast-relay-password encoder.liq station.liq; do
    [[ ! -L "$dir/$file" ]] || return 1
    [[ -e "$dir/$file" ]] || continue
    [[ -f "$dir/$file" && $(stat -c %h "$dir/$file") == 1 ]] || return 1
    mode=0640
    case "$file" in encoder.liq|station.liq) mode=0660 ;; esac
    chown "root:$group" "$dir/$file" && chmod "$mode" "$dir/$file" || return 1
  done
}

# Normalize one code tree. The root is included, symlinks are not followed and
# only real files/directories are touched.
vdr_harden_tree() {
  local root="$1"
  [[ -n "$root" ]] || return 2
  # Never dereference a command-line symlink (chown/chmod would follow it).
  [[ -d "$root" && ! -L "$root" ]] || return 0
  chown -R root:root "$root" || return 1
  find "$root" -xdev \( -type d -o -type f \) -exec chmod a+rX,go-w {} + || return 1
}

# Normalize the whole application layout. Idempotent: a second run applies the
# same modes and changes nothing else.
vdr_harden_app_layout() {
  local app="${1:-${VDR_APP_DIR:-$VDR_DEFAULT_APP_DIR}}"
  local dir

  # Refuse to follow a symlinked root or top-level directory: chmod/chown on a
  # command-line symlink would dereference and could touch an unrelated path.
  [[ -d "$app" && ! -L "$app" ]] || {
    printf 'vdr_harden_app_layout: %s is not a plain directory\n' "$app" >&2
    return 1
  }

  chown root:root "$app" || return 1
  chmod 0755 "$app" || return 1

  for dir in "$app/releases" "$app/venvs" "$app/frontend-dist"; do
    [[ -e "$dir" || -L "$dir" ]] || continue
    [[ -d "$dir" && ! -L "$dir" ]] || {
      printf 'vdr_harden_app_layout: %s is not a plain directory\n' "$dir" >&2
      return 1
    }
    chown root:root "$dir" || return 1
    chmod 0755 "$dir" || return 1
    vdr_harden_tree "$dir" || return 1
  done

  # Legacy layouts: a real (non-symlink) venv directory from before per-release
  # environments, and leftovers of the symlink switch. A `venv` symlink points
  # into venvs/ and is skipped here; its target is covered above.
  for dir in "$app/venv" "$app"/venv.previous.*; do
    [[ -d "$dir" && ! -L "$dir" ]] || continue
    vdr_harden_tree "$dir" || return 1
  done

  # Symlink ownership only. chmod on a symlink would follow the target.
  for dir in "$app/current" "$app/venv"; do
    [[ -L "$dir" ]] || continue
    chown -h root:root "$dir" || return 1
  done

  return 0
}
