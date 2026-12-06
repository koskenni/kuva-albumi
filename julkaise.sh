#!/bin/sh
# Old name of kuva-publish, kept so that existing shortcuts keep working.
exec sh "$(dirname "$0")/kuva/publish.sh" "$@"
