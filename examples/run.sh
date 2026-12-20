#!/bin/sh
# Usage: ./examples/run.sh [output-directory]
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=${1:-"$here/build"}
case "$out" in
    /*) ;;
    *) out="$PWD/$out" ;;
esac
if [ -x "$here/../.venv/bin/csr_gen" ]; then
    PATH="$here/../.venv/bin:$PATH"
fi
cd "$here"
csr_gen lint inputs/soc.xlsx --strict -D TIMER_BASE=64
for block in vision access_demo channels; do
    csr_gen gen "inputs/$block.xlsx" -o "$out/$block" --strict
    printf '%s\n' "Block HTML  $out/$block/html/index.html"
done
# The register-only block can be exported to IP-XACT without losing memories.
csr_gen gen inputs/access_demo.xlsx -o "$out/access_demo" --strict --targets ipxact
csr_gen doc inputs/soc.xlsx -D TIMER_BASE=64 -o "$out/soc" --strict --targets summary,rdl,html,cheader,uvm
printf '\n%s\n' "地址表  $out/soc/soc_addr_map.md" "SoC HTML  $out/soc/html/index.html"
