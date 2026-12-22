#!/bin/sh
# Start the server as the unprivileged `expance` user, with access to the
# host's GPU render nodes when they are passed in (/dev/dri).
#
# Started as root (the image's default), this joins the group that owns
# each /dev/dri/renderD* node, drops to `expance` and runs the server; no
# capabilities are kept and no-new-privs is set, so the server never runs
# with root rights. Started as another user (docker run --user ...), it
# runs the server as that user unchanged.
set -eu

if [ "$(id -u)" != 0 ]; then
    exec python -m expance_server "$@"
fi

groups=$(id -g expance)
for node in /dev/dri/renderD*; do
    [ -c "$node" ] || continue
    gid=$(stat -c %g "$node")
    case ",$groups," in
        *",$gid,"*) ;;
        *) groups="$groups,$gid" ;;
    esac
done

exec setpriv --reuid=expance --regid=expance --groups="$groups" \
    --inh-caps=-all --bounding-set=-all --no-new-privs \
    python -m expance_server "$@"
