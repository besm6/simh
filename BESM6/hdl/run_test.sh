#!/bin/sh
# Check au_divide.v against the Python model tools/b6div.py with Verilator.
#   sh run_test.sh [N]      # N vectors, default 100000
set -e
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 "$here/gen_vectors.py" "${1:-100000}" > "$work/vectors.hex"
verilator --binary -Wall -Wno-UNUSEDSIGNAL --top-module au_divide_tb \
    -Mdir "$work/obj" "$here/au_divide.v" "$here/au_divide_tb.sv" > "$work/build.log" 2>&1 \
    || { cat "$work/build.log"; exit 1; }
"$work/obj/Vau_divide_tb" +vectors="$work/vectors.hex"
