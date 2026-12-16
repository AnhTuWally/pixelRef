#!/bin/sh
# Starts Qt WebEngine's own process (online videos) with pixelRef's libraries. pixelRef clears the library
# path from its environment so that browsers and file managers it opens don't get it
# (core.paths.release_child_environment); this one program does need it.
HERE=$(dirname "$(readlink -f "$0")")
LD_LIBRARY_PATH="$HERE/../../..${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export LD_LIBRARY_PATH
exec "$HERE/QtWebEngineProcess.bin" "$@"
