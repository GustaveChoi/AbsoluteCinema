#!/bin/sh
resources=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1
arch=$(uname -m)
exec "$resources/$arch/python/bin/python3" -B -X utf8 "$resources/app/app.py" "$@"
