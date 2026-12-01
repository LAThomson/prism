#!/bin/bash
# Remove scaffold symlinks from a target repository.
#
# Only removes symlinks that point into this scaffold repo (either via the
# in-container mount path or via $SCAFFOLD_DIR directly, matching install.sh's
# two modes). Non-symlink files are never touched. Refuses while one of the
# target's investigations is still running, since removing the links (and a
# pinned copy) pulls the scaffold out from under its lead and helpers;
# --force skips that check, as for install.sh.
#
# Usage: ./uninstall.sh /path/to/target_repo [--force]
set -euo pipefail

SCAFFOLD_DIR="$(cd "$(dirname "$0")" && pwd)"
USAGE="Usage: ./uninstall.sh /path/to/target_repo [--force]"
TARGET_DIR=""
FORCE=0
for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        -*)      echo "Error: unknown option $arg"; echo "$USAGE"; exit 1 ;;
        *)
            if [ -n "$TARGET_DIR" ]; then echo "$USAGE"; exit 1; fi
            TARGET_DIR="$arg"
            ;;
    esac
done
if [ -z "$TARGET_DIR" ]; then
    echo "$USAGE"
    exit 1
fi

# Derive scaffold name and in-container mount path the same way install.sh
# does, so uninstall recognises symlinks created by either mode without
# being told which one was used.
SCAFFOLD_NAME="$(basename "$SCAFFOLD_DIR")"
CONTAINER_SCAFFOLD="/opt/$SCAFFOLD_NAME"

# The files install.sh links: one list shared with it
source "$SCAFFOLD_DIR/install_manifest.sh"

if [ ! -d "$TARGET_DIR" ]; then
    echo "Error: $TARGET_DIR is not a directory"
    exit 1
fi

TARGET_DIR="$(cd "$TARGET_DIR" && pwd)"

if [ "$FORCE" = "0" ] && ! python3 "$SCAFFOLD_DIR/scripts/_live_runs.py" "$TARGET_DIR"; then
    echo ""
    echo "Error: not uninstalling $SCAFFOLD_NAME while a run is going."
    echo "  Re-run once it has finished, or add --force if it is not really running."
    exit 1
fi

echo "Uninstalling $SCAFFOLD_NAME scaffold"
echo "  Scaffold: $SCAFFOLD_DIR"
echo "  Target:   $TARGET_DIR"
echo ""

# --- Helper: remove a symlink only if it points into the scaffold ---
# Accepts symlinks created in any install mode: host-mode symlinks point at
# $CONTAINER_SCAFFOLD/<rel_path>, in_container-mode symlinks at
# $SCAFFOLD_DIR/<rel_path>, and --pin symlinks at the target's own pinned
# copy by a relative path (scripts/spend.py -> ../.prism/scripts/spend.py).
# Any other target is left alone to avoid removing user-managed symlinks
# that happen to share a relative path.
PIN_DIR="$TARGET_DIR/.$SCAFFOLD_NAME"
unlink_file() {
    local rel_path="$1"
    local dst="$TARGET_DIR/$rel_path"
    local up="" slashes="${rel_path//[^\/]/}" i
    for ((i = 0; i < ${#slashes}; i++)); do up="../$up"; done

    if [ -L "$dst" ]; then
        local link_target
        link_target="$(readlink "$dst")"
        if [ "$link_target" = "$CONTAINER_SCAFFOLD/$rel_path" ] \
           || [ "$link_target" = "$SCAFFOLD_DIR/$rel_path" ] \
           || [ "$link_target" = "$up.$SCAFFOLD_NAME/$rel_path" ]; then
            rm "$dst"
            echo "  Removed: $rel_path"
        else
            echo "  SKIP (points elsewhere: $link_target): $rel_path"
        fi
    elif [ -e "$dst" ]; then
        echo "  SKIP (not a symlink): $rel_path"
    fi
}

# --- Helper: reverse directory localizations recorded by install.sh ---
# For each promoted symlink recorded in the marker file, attempt to restore
# the original symlink. Reversal only proceeds when the promoted directory
# contains nothing but per-item symlinks pointing back to the original
# upstream — any extras (user additions, leftover scaffold content) leave
# the localization in place. The directory is still usable either way;
# a skipped reversal just means the target keeps the per-item mirror shape
# rather than the single-symlink shape.
reverse_localizations() {
    local marker="$TARGET_DIR/.scaffold-localizations"
    [ -f "$marker" ] || return 0

    echo ""
    echo "Reversing directory localizations..."

    local path upstream entry name safe
    # Read deepest-first so inner promotions are unwound before their outer
    # parents (install appends in outer-first order; tac reverses).
    while IFS=$'\t' read -r path upstream; do
        if [ -L "$path" ] || [ ! -d "$path" ]; then
            echo "  SKIP (not a real dir): ${path#$TARGET_DIR/}"
            continue
        fi
        if [ ! -d "$upstream" ]; then
            echo "  SKIP (upstream missing): ${path#$TARGET_DIR/}"
            continue
        fi

        safe=1
        shopt -s dotglob nullglob
        for entry in "$path"/*; do
            name="$(basename "$entry")"
            if [ ! -L "$entry" ] || [ "$(readlink "$entry")" != "$upstream/$name" ]; then
                safe=0
                break
            fi
        done
        shopt -u dotglob nullglob

        if [ "$safe" -eq 1 ]; then
            rm -rf "$path"
            ln -s "$upstream" "$path"
            echo "  Restored symlink: ${path#$TARGET_DIR/} -> $upstream"
        else
            echo "  SKIP (extra content): ${path#$TARGET_DIR/}"
        fi
    done < <(tac "$marker")

    rm -f "$marker"
}

echo "Removing symlinks..."
for rel_path in "${LINKED_FILES[@]}"; do
    unlink_file "$rel_path"
done

# --- Remove the pinned copy (install.sh --pin) ---
# Only a folder carrying install's marker file, so a user's own folder of the
# same name is never deleted.
if [ -f "$PIN_DIR/PINNED_COMMIT" ]; then
    rm -rf "$PIN_DIR"
    echo "  Removed pinned copy: .$SCAFFOLD_NAME/"
fi

# --- Restore devcontainer.json from backup ---
DEVCONTAINER="$TARGET_DIR/.devcontainer/devcontainer.json"
if [ -f "$DEVCONTAINER.pre-scaffold" ]; then
    echo ""
    echo "Restoring devcontainer.json..."
    mv "$DEVCONTAINER.pre-scaffold" "$DEVCONTAINER"
    echo "  Restored: devcontainer.json (from backup)"
fi

# --- Restore .gitignore from backup ---
if [ -f "$TARGET_DIR/.gitignore.pre-scaffold" ]; then
    echo ""
    echo "Restoring .gitignore..."
    mv "$TARGET_DIR/.gitignore.pre-scaffold" "$TARGET_DIR/.gitignore"
    echo "  Restored: .gitignore (from backup)"
fi


# --- Clean up empty directories left by symlink removal ---
echo ""
echo "Cleaning up empty directories..."
# Every folder that holds a linked file, deepest first (from install_manifest.sh)
while IFS= read -r rel_dir; do
    dir="$TARGET_DIR/$rel_dir"
    if [ -d "$dir" ] && [ -z "$(ls -A "$dir")" ]; then
        rmdir "$dir"
        echo "  Removed empty directory: $rel_dir"
    fi
done < <(linked_dirs_deepest_first)

# --- Reverse directory localizations (promoted symlinks) ---
reverse_localizations

# --- Undo assume-unchanged on restored files ---
echo ""
echo "Restoring git tracking on patched files..."
if [ -d "$TARGET_DIR/.git" ]; then
    git -C "$TARGET_DIR" update-index --no-assume-unchanged \
        .devcontainer/devcontainer.json \
        .gitignore \
        2>/dev/null || true
    echo "  Done"
fi

echo ""
echo "Uninstallation complete."
